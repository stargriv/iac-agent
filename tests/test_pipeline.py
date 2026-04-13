from __future__ import annotations

import asyncio
import importlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import MagicMock, patch

import yaml

from iac_agent.analysis import HeuristicAnalyzer, merge_metadata
from iac_agent.copilot_analysis import CopilotRepositoryAnalyzer
from iac_agent.models import (
    ApplicationMetadata,
    ModuleSelection,
    RepositoryFacts,
    ValidationOutcome,
    ValidationResult,
)
from iac_agent.module_catalog import select_modules
from iac_agent.pipeline import GenerationPipeline
from iac_agent.repository import RepositoryScanner
from iac_agent.terraform_generator import TerraformGenerator
from iac_agent.validator import TerraformValidator


class FakeValidator:
    def __init__(self) -> None:
        self.calls = 0
        self.terraform_inputs: list[str] = []

    def validate(self, terraform: str, metadata: dict[str, object]) -> ValidationResult:
        self.calls += 1
        self.terraform_inputs.append(terraform)
        if self.calls == 1:
            return ValidationResult(
                valid=False,
                summary="Validation failed with 1 warning.",
                outcomes=[
                    ValidationOutcome(
                        rule_id="required-tags",
                        passed=False,
                        severity="warning",
                        message="Missing required tags.",
                        details={},
                    )
                ],
                error_count=0,
                warning_count=1,
            )
        return ValidationResult(
            valid=True,
            summary="Validation passed.",
            outcomes=[],
            error_count=0,
            warning_count=0,
        )


class AlwaysFailValidator:
    def __init__(self) -> None:
        self.calls = 0

    def validate(self, terraform: str, metadata: dict[str, object]) -> ValidationResult:
        self.calls += 1
        return ValidationResult(
            valid=False,
            summary="Validation failed with 1 error.",
            outcomes=[
                ValidationOutcome(
                    rule_id="aws-provider",
                    passed=False,
                    severity="error",
                    message="AWS provider block is invalid.",
                    details={},
                )
            ],
            error_count=1,
            warning_count=0,
        )


class CountingGenerator(TerraformGenerator):
    def __init__(self) -> None:
        super().__init__()
        self.calls = 0

    def generate_files(
        self,
        metadata: ApplicationMetadata,
        repair_hints: set[str] | None = None,
    ) -> dict[str, str]:
        self.calls += 1
        return super().generate_files(metadata, repair_hints=repair_hints)


class _ValidatorHandler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(length).decode("utf-8"))
        terraform = payload.get("terraform", "")
        body = {
            "valid": 'provider "aws"' in terraform and "terraform {" in terraform,
            "summary": "Validation passed.",
            "outcomes": [],
            "error_count": 0,
            "warning_count": 0,
        }
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(body).encode("utf-8"))

    def log_message(self, format: str, *args: object) -> None:
        return


class ValidatorServer:
    def __enter__(self) -> str:
        self._server = HTTPServer(("127.0.0.1", 0), _ValidatorHandler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        host, port = self._server.server_address
        return f"http://{host}:{port}"

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join()


class GenerationPipelineTests(unittest.TestCase):
    def test_pipeline_writes_metadata_and_retries_on_validation_feedback(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir) / "app"
            output = Path(tmpdir) / "out"
            root.mkdir()
            (root / "package.json").write_text(
                """
{
  "name": "demo-web",
  "dependencies": {
    "express": "^4.0.0"
  }
}
                """.strip(),
                encoding="utf-8",
            )
            (root / "server.js").write_text(
                """
const express = require("express");
const app = express();
const PORT = 3000;
                """.strip(),
                encoding="utf-8",
            )

            validator = FakeValidator()
            pipeline = GenerationPipeline(
                analysis_mode="heuristic",
                analyzer=HeuristicAnalyzer(),
                validator=validator,  # type: ignore[arg-type]
                max_validation_attempts=3,
            )

            metadata, validation = pipeline.run(root, output)

            self.assertEqual(validation.summary, "Validation passed.")
            self.assertEqual(validator.calls, 2)
            self.assertTrue((output / "main.tf").exists())
            self.assertTrue((output / "metadata.yaml").exists())

            metadata_yaml = yaml.safe_load((output / "metadata.yaml").read_text(encoding="utf-8"))
            self.assertEqual(metadata_yaml["framework"], "express")
            self.assertIn("container_service", [item["name"] for item in metadata_yaml["selected_modules"]])
            networking_module = next(
                item for item in metadata_yaml["selected_modules"] if item["name"] == "networking"
            )
            self.assertEqual(networking_module["source"], "terraform-aws-modules/vpc/aws")
            self.assertEqual(metadata.validation_attempts, 2)
            self.assertNotEqual(validator.terraform_inputs[0], validator.terraform_inputs[1])
            self.assertIn("default_tags", validator.terraform_inputs[1])
            self.assertIn('module "networking"', (output / "main.tf").read_text(encoding="utf-8"))

    def test_package_import_succeeds_without_copilot_sdk_installed(self) -> None:
        package = importlib.import_module("iac_agent")
        self.assertIs(package.GenerationPipeline, GenerationPipeline)

    def test_cli_module_is_executable_via_python_m(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir, ValidatorServer() as endpoint:
            root = Path(tmpdir) / "app"
            output = Path(tmpdir) / "out"
            root.mkdir()
            (root / "package.json").write_text(
                """
{
  "name": "demo-web",
  "dependencies": {
    "express": "^4.0.0"
  }
}
                """.strip(),
                encoding="utf-8",
            )
            (root / "server.js").write_text(
                """
const express = require("express");
const app = express();
app.listen(3000);
                """.strip(),
                encoding="utf-8",
            )

            env = os.environ.copy()
            src_path = str(Path(__file__).resolve().parents[1] / "src")
            env["PYTHONPATH"] = src_path + os.pathsep + env.get("PYTHONPATH", "")

            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "iac_agent.cli",
                    str(root),
                    "--analysis-mode",
                    "heuristic",
                    "--validation-endpoint",
                    endpoint,
                    "--output-dir",
                    str(output),
                ],
                capture_output=True,
                text=True,
                check=False,
                env=env,
            )

            self.assertEqual(result.returncode, 0, msg=result.stderr)
            self.assertTrue((output / "metadata.yaml").exists())
            self.assertIn("Generated Terraform in", result.stdout)

    def test_copilot_mode_raises_clear_error_when_sdk_is_missing(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "github-copilot-sdk package"):
            GenerationPipeline()

    def test_pipeline_rejects_missing_repository_path(self) -> None:
        pipeline = GenerationPipeline(analysis_mode="heuristic", analyzer=HeuristicAnalyzer())

        with self.assertRaisesRegex(FileNotFoundError, "Repository path does not exist"):
            pipeline.run("/tmp/iac-agent-missing-repository", "/tmp/iac-agent-output")

    def test_pipeline_clones_git_repository_url_before_analysis(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            source = Path(tmpdir) / "source"
            output = Path(tmpdir) / "out"
            source.mkdir()
            (source / "package.json").write_text(
                """
{
  "name": "demo-web",
  "dependencies": {
    "express": "^4.0.0"
  }
}
                """.strip(),
                encoding="utf-8",
            )
            (source / "server.js").write_text(
                """
const express = require("express");
const app = express();
app.listen(3000);
                """.strip(),
                encoding="utf-8",
            )
            subprocess.run(["git", "init", "-q", str(source)], check=True)
            subprocess.run(["git", "-C", str(source), "config", "user.name", "Test User"], check=True)
            subprocess.run(["git", "-C", str(source), "config", "user.email", "test@example.com"], check=True)
            subprocess.run(["git", "-C", str(source), "add", "."], check=True)
            subprocess.run(["git", "-C", str(source), "commit", "-qm", "Initial commit"], check=True)

            validator = FakeValidator()
            pipeline = GenerationPipeline(
                analysis_mode="heuristic",
                analyzer=HeuristicAnalyzer(),
                validator=validator,  # type: ignore[arg-type]
            )

            metadata, validation = pipeline.run(source.as_uri(), output)

            self.assertEqual(validation.summary, "Validation passed.")
            self.assertEqual(metadata.repository_name, "source")
            self.assertEqual(metadata.framework, "express")
            self.assertTrue((output / "metadata.yaml").exists())
            self.assertIn('resource "aws_ecs_service" "app"', (output / "main.tf").read_text(encoding="utf-8"))

    def test_pipeline_persists_latest_outputs_when_validation_never_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir) / "app"
            output = Path(tmpdir) / "out"
            root.mkdir()
            (root / "package.json").write_text(
                """
{
  "name": "demo-web",
  "dependencies": {
    "express": "^4.0.0"
  }
}
                """.strip(),
                encoding="utf-8",
            )
            (root / "server.js").write_text(
                """
const express = require("express");
const app = express();
app.listen(3000);
                """.strip(),
                encoding="utf-8",
            )

            validator = AlwaysFailValidator()
            pipeline = GenerationPipeline(
                analysis_mode="heuristic",
                analyzer=HeuristicAnalyzer(),
                validator=validator,  # type: ignore[arg-type]
                max_validation_attempts=2,
            )

            with self.assertRaisesRegex(RuntimeError, "Validation failed with 1 error."):
                pipeline.run(root, output)

            self.assertEqual(validator.calls, 2)
            self.assertTrue((output / "main.tf").exists())
            self.assertTrue((output / "metadata.yaml").exists())

            metadata_yaml = yaml.safe_load((output / "metadata.yaml").read_text(encoding="utf-8"))
            self.assertEqual(metadata_yaml["validation_attempts"], 2)
            self.assertEqual(metadata_yaml["validation_summary"], "Validation failed with 1 error.")

    def test_pipeline_routes_cli_repository_to_worker_generation_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir) / "app"
            output = Path(tmpdir) / "out"
            package_dir = root / "src" / "demo_tool"
            package_dir.mkdir(parents=True)
            (root / "pyproject.toml").write_text(
                """
                [project]
                name = "demo-tool"
                dependencies = ["typer"]

                [project.scripts]
                demo-tool = "demo_tool.cli:main"
                """.strip(),
                encoding="utf-8",
            )
            (package_dir / "cli.py").write_text(
                """
                import typer

                app = typer.Typer()

                @app.command()
                def main() -> None:
                    app()
                """.strip(),
                encoding="utf-8",
            )

            validator = FakeValidator()
            pipeline = GenerationPipeline(
                analysis_mode="heuristic",
                analyzer=HeuristicAnalyzer(),
                validator=validator,  # type: ignore[arg-type]
            )

            metadata, validation = pipeline.run(root, output)

            self.assertEqual(validation.summary, "Validation passed.")
            self.assertEqual(metadata.service_type, "worker")
            self.assertEqual(metadata.ports, [])
            self.assertNotIn('resource "aws_lb" "app"', (output / "main.tf").read_text(encoding="utf-8"))
            self.assertNotIn('variable "container_port"', (output / "variables.tf").read_text(encoding="utf-8"))

    def test_merge_metadata_preserves_heuristics_when_copilot_returns_sparse_values(self) -> None:
        base = ApplicationMetadata(
            repository_name="demo-service",
            repository_path="/tmp/demo-service",
            summary="Heuristic summary.",
            primary_language="python",
            languages=["python"],
            runtime="python",
            framework="fastapi",
            service_type="api",
            entrypoints=["main.py"],
            ports=[8000],
            containerized=False,
            package_managers=["pip"],
            needs_database=True,
            database_engine="postgres",
            analysis_notes=["heuristic note"],
        )

        merged = merge_metadata(
            base,
            {
                "summary": None,
                "runtime": "  ",
                "framework": None,
                "service_type": 42,
                "ports": "3001",
                "needs_database": "false",
                "database_engine": "",
                "analysis_notes": "copilot note",
                "compute_platform": None,
            },
        )

        self.assertEqual(merged.summary, base.summary)
        self.assertEqual(merged.runtime, base.runtime)
        self.assertEqual(merged.framework, base.framework)
        self.assertEqual(merged.service_type, base.service_type)
        self.assertEqual(merged.ports, [3001])
        self.assertFalse(merged.needs_database)
        self.assertEqual(merged.database_engine, base.database_engine)
        self.assertEqual(merged.analysis_notes, ["copilot note"])
        self.assertEqual(merged.compute_platform, base.compute_platform)
        self.assertEqual(merged.analysis_mode, "copilot")

    def test_merge_metadata_discards_invalid_ports(self) -> None:
        base = ApplicationMetadata(
            repository_name="demo-service",
            repository_path="/tmp/demo-service",
            summary="Heuristic summary.",
            primary_language="python",
            languages=["python"],
            runtime="python",
            framework="fastapi",
            service_type="api",
            entrypoints=["main.py"],
            ports=[8000],
            containerized=False,
            package_managers=["pip"],
            needs_database=False,
            database_engine=None,
        )

        merged = merge_metadata(base, {"ports": [0, "65536", "3001", 3001]})

        self.assertEqual(merged.ports, [3001])

    def test_repository_scanner_discards_invalid_detected_ports(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "package.json").write_text(
                """
{
  "name": "demo-web",
  "dependencies": {
    "express": "^4.0.0"
  }
}
                """.strip(),
                encoding="utf-8",
            )
            (root / "server.js").write_text(
                """
const express = require("express");
const app = express();
// port 99999 should be ignored
app.listen(3000);
                """.strip(),
                encoding="utf-8",
            )

            facts = RepositoryScanner(root).scan()

            self.assertEqual(facts.ports, [3000])

    def test_database_generation_without_container_service_uses_networking_and_rds_modules(self) -> None:
        metadata = ApplicationMetadata(
            repository_name="docs-site",
            repository_path="/tmp/docs-site",
            summary="Static site with a managed MySQL database.",
            primary_language="javascript",
            languages=["javascript"],
            runtime="node",
            framework="react",
            service_type="static-site",
            entrypoints=["src/index.js"],
            ports=[3000],
            containerized=False,
            package_managers=["npm"],
            needs_database=True,
            database_engine="mysql",
            selected_modules=[
                ModuleSelection(
                    name="networking",
                    reason="Needs VPC connectivity.",
                    source="terraform-aws-modules/vpc/aws",
                    version="~> 5.0",
                ),
                ModuleSelection(name="static_site", reason="Static assets."),
                ModuleSelection(
                    name="relational_database",
                    reason="Requires managed MySQL.",
                    source="terraform-aws-modules/rds/aws",
                    version="~> 6.0",
                ),
            ],
        )

        files = TerraformGenerator().generate_files(metadata)

        self.assertIn('module "networking"', files["main.tf"])
        self.assertIn('module "relational_database"', files["main.tf"])
        self.assertIn("cidr_blocks = [var.vpc_cidr]", files["main.tf"])
        self.assertIn("port                 = 3306", files["main.tf"])
        self.assertIn('output "database_endpoint"', files["outputs.tf"])
        self.assertNotIn('variable "database_allowed_cidrs"', files["variables.tf"])

    def test_container_service_generation_inlines_tags_and_attaches_execution_policy(self) -> None:
        metadata = ApplicationMetadata(
            repository_name="orders-api",
            repository_path="/tmp/orders-api",
            summary="Express API deployed to ECS.",
            primary_language="javascript",
            languages=["javascript"],
            runtime="node",
            framework="express",
            service_type="api",
            entrypoints=["server.js"],
            ports=[3000],
            containerized=True,
            package_managers=["npm"],
            needs_database=False,
            database_engine=None,
            selected_modules=[
                ModuleSelection(
                    name="networking",
                    reason="Needs VPC networking.",
                    source="terraform-aws-modules/vpc/aws",
                    version="~> 5.0",
                ),
                ModuleSelection(name="container_service", reason="Runs on ECS Fargate."),
            ],
        )

        main_tf = TerraformGenerator().generate_files(metadata)["main.tf"]

        self.assertIn('resource "aws_iam_role_policy_attachment" "ecs_execution"', main_tf)
        self.assertIn('policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"', main_tf)
        self.assertNotIn("managed_policy_arns", main_tf)
        self.assertIn("Environment = var.environment", main_tf)
        self.assertIn("Owner       = var.owner", main_tf)

    def test_mongodb_metadata_selects_document_database_resources(self) -> None:
        metadata = ApplicationMetadata(
            repository_name="events-api",
            repository_path="/tmp/events-api",
            summary="Node API backed by MongoDB.",
            primary_language="javascript",
            languages=["javascript"],
            runtime="node",
            framework="express",
            service_type="api",
            entrypoints=["server.js"],
            ports=[3000],
            containerized=True,
            package_managers=["npm"],
            needs_database=True,
            database_engine="mongodb",
        )
        metadata.selected_modules = select_modules(metadata)

        self.assertIn("document_database", [item.name for item in metadata.selected_modules])

        files = TerraformGenerator().generate_files(metadata)

        self.assertIn('resource "aws_docdb_cluster" "database"', files["main.tf"])
        self.assertIn('resource "aws_docdb_cluster_instance" "database"', files["main.tf"])
        self.assertIn("default     = \"5.0.0\"", files["variables.tf"])
        self.assertIn('output "database_endpoint"', files["outputs.tf"])
        self.assertNotIn('module "relational_database"', files["main.tf"])

    def test_required_tags_repair_avoids_undefined_common_tags_local(self) -> None:
        metadata = ApplicationMetadata(
            repository_name="orders-api",
            repository_path="/tmp/orders-api",
            summary="Express API deployed to ECS.",
            primary_language="javascript",
            languages=["javascript"],
            runtime="node",
            framework="express",
            service_type="api",
            entrypoints=["server.js"],
            ports=[3000],
            containerized=True,
            package_managers=["npm"],
            needs_database=False,
            database_engine=None,
            selected_modules=[
                ModuleSelection(
                    name="networking",
                    reason="Needs VPC networking.",
                    source="terraform-aws-modules/vpc/aws",
                    version="~> 5.0",
                ),
                ModuleSelection(name="container_service", reason="Runs on ECS Fargate."),
            ],
        )

        main_tf = TerraformGenerator().generate_files(
            metadata,
            repair_hints={"force_required_tags"},
        )["main.tf"]

        self.assertIn('provider "aws" {\n  region = var.aws_region\n\n  default_tags {\n    tags = {', main_tf)
        self.assertNotIn("local.common_tags", main_tf)

    def test_terraform_generator_escapes_variable_defaults(self) -> None:
        metadata = ApplicationMetadata(
            repository_name='Málaga "Orders"',
            repository_path="/tmp/orders-api",
            summary="Express API deployed to ECS.",
            primary_language="javascript",
            languages=["javascript"],
            runtime="node",
            framework="express",
            service_type="api",
            entrypoints=["server.js"],
            ports=[3000],
            containerized=True,
            package_managers=["npm"],
            needs_database=True,
            database_engine="postgres",
            environment_name='prod"\nblue',
            owner='team "platform"',
        )
        metadata.selected_modules = select_modules(metadata)

        variables_tf = TerraformGenerator().generate_files(metadata)["variables.tf"]

        self.assertIn('default     = "prod\\"\\nblue"', variables_tf)
        self.assertIn('default     = "team \\"platform\\""', variables_tf)
        self.assertIn('default     = "malaga-orders"', variables_tf)
        self.assertIn('default     = "malaga_orders"', variables_tf)

    def test_combined_terraform_starts_with_terraform_header_for_validation(self) -> None:
        metadata = ApplicationMetadata(
            repository_name="orders-api",
            repository_path="/tmp/orders-api",
            summary="Express API deployed to ECS.",
            primary_language="javascript",
            languages=["javascript"],
            runtime="node",
            framework="express",
            service_type="api",
            entrypoints=["server.js"],
            ports=[3000],
            containerized=True,
            package_managers=["npm"],
            needs_database=False,
            database_engine=None,
            selected_modules=[
                ModuleSelection(
                    name="networking",
                    reason="Needs VPC networking.",
                    source="terraform-aws-modules/vpc/aws",
                    version="~> 5.0",
                ),
                ModuleSelection(name="container_service", reason="Runs on ECS Fargate."),
            ],
        )

        terraform = TerraformGenerator().combined_terraform(
            metadata,
            repair_hints={"force_terraform_header"},
        )

        self.assertTrue(terraform.startswith("terraform {"))
        self.assertLess(terraform.index("terraform {"), terraform.index('provider "aws"'))
        self.assertLess(terraform.index('provider "aws"'), terraform.index('resource "aws_ecs_cluster" "app"'))

    def test_worker_generation_omits_load_balancer_and_service_url_outputs(self) -> None:
        metadata = ApplicationMetadata(
            repository_name="jobs-worker",
            repository_path="/tmp/jobs-worker",
            summary="BullMQ worker deployed to ECS.",
            primary_language="javascript",
            languages=["javascript"],
            runtime="node",
            framework="unknown",
            service_type="worker",
            entrypoints=["worker.js"],
            ports=[],
            containerized=True,
            package_managers=["npm"],
            needs_database=False,
            database_engine=None,
            selected_modules=[
                ModuleSelection(
                    name="networking",
                    reason="Needs VPC networking.",
                    source="terraform-aws-modules/vpc/aws",
                    version="~> 5.0",
                ),
                ModuleSelection(name="container_service", reason="Runs on ECS Fargate."),
            ],
        )

        files = TerraformGenerator().generate_files(metadata)

        self.assertNotIn('variable "container_port"', files["variables.tf"])
        self.assertNotIn('resource "aws_lb" "app"', files["main.tf"])
        self.assertNotIn('resource "aws_lb_listener" "http"', files["main.tf"])
        self.assertNotIn("load_balancer {", files["main.tf"])
        self.assertNotIn("portMappings", files["main.tf"])
        self.assertIn('output "ecs_service_name"', files["outputs.tf"])
        self.assertNotIn('output "service_url"', files["outputs.tf"])

    def test_pipeline_defaults_to_latest_copilot_model(self) -> None:
        pipeline = GenerationPipeline(analysis_mode="heuristic")

        self.assertEqual(pipeline.model, "gpt-5.4")

    def test_copilot_analyzer_falls_back_to_latest_supported_model(self) -> None:
        analyzer = CopilotRepositoryAnalyzer(model="not-available")

        class FakeClient:
            async def list_models(self) -> list[object]:
                return [
                    type("Model", (), {"id": "gpt-4.1"})(),
                    type("Model", (), {"id": "gpt-5.4"})(),
                ]

        resolved = asyncio.run(analyzer._resolve_model(FakeClient()))

        self.assertEqual(resolved, "gpt-5.4")

    def test_copilot_analyzer_can_run_inside_existing_event_loop(self) -> None:
        facts = RepositoryFacts(
            root_path="/tmp/orders-api",
            repository_name="orders-api",
            languages=["python"],
            primary_language="python",
            manifests=["pyproject.toml"],
            entrypoints=["main.py"],
            containerized=False,
            framework="fastapi",
            runtime="python",
            service_type="api",
            ports=[8000],
            package_managers=["pip"],
            needs_database=False,
            database_engine=None,
            key_files=["main.py"],
            snippets={"main.py": "from fastapi import FastAPI"},
        )

        class StubAnalyzer(CopilotRepositoryAnalyzer):
            async def _analyze_async(self, facts: RepositoryFacts) -> dict[str, object]:
                return {
                    "summary": "Copilot summary.",
                    "runtime": "python",
                    "framework": "fastapi",
                    "service_type": "api",
                    "compute_platform": "ecs-fargate",
                    "ports": [8080],
                    "needs_database": True,
                    "database_engine": "postgres",
                    "analysis_notes": ["copilot note"],
                }

        async def run_analysis() -> ApplicationMetadata:
            return StubAnalyzer().analyze(facts)

        metadata = asyncio.run(run_analysis())

        self.assertEqual(metadata.summary, "Copilot summary.")
        self.assertEqual(metadata.ports, [8080])
        self.assertTrue(metadata.needs_database)
        self.assertEqual(metadata.database_engine, "postgres")
        self.assertEqual(metadata.analysis_notes, ["copilot note"])
        self.assertEqual(metadata.analysis_mode, "copilot")

    def test_copilot_analyzer_surfaces_timeout_with_clear_error(self) -> None:
        facts = RepositoryFacts(
            root_path="/tmp/orders-api",
            repository_name="orders-api",
            languages=["python"],
            primary_language="python",
            manifests=["pyproject.toml"],
            entrypoints=["main.py"],
            containerized=False,
            framework="fastapi",
            runtime="python",
            service_type="api",
            ports=[8000],
            package_managers=["pip"],
            needs_database=False,
            database_engine=None,
            key_files=["main.py"],
            snippets={"main.py": "from fastapi import FastAPI"},
        )

        class TimeoutAnalyzer(CopilotRepositoryAnalyzer):
            async def _analyze_async(self, facts: RepositoryFacts) -> dict[str, object]:
                raise asyncio.TimeoutError

        with self.assertRaisesRegex(RuntimeError, "timed out after 120 seconds"):
            TimeoutAnalyzer().analyze(facts)

    def test_pipeline_reuses_generated_files_for_validation_payload(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir) / "app"
            output = Path(tmpdir) / "out"
            root.mkdir()
            (root / "package.json").write_text(
                """
{
  "name": "demo-web",
  "dependencies": {
    "express": "^4.0.0"
  }
}
                """.strip(),
                encoding="utf-8",
            )
            (root / "server.js").write_text(
                """
const express = require("express");
const app = express();
app.listen(3000);
                """.strip(),
                encoding="utf-8",
            )

            validator = FakeValidator()
            generator = CountingGenerator()
            pipeline = GenerationPipeline(
                analysis_mode="heuristic",
                analyzer=HeuristicAnalyzer(),
                validator=validator,  # type: ignore[arg-type]
                generator=generator,
                max_validation_attempts=2,
            )

            metadata, validation = pipeline.run(root, output)

            self.assertEqual(validation.summary, "Validation passed.")
            self.assertEqual(metadata.validation_attempts, 2)
            self.assertEqual(generator.calls, 2)

    def test_validator_rejects_malformed_payload(self) -> None:
        response = MagicMock()
        response.read.return_value = json.dumps(
            {
                "valid": True,
                "summary": "ok",
                "error_count": 0,
                "warning_count": 0,
            }
        ).encode("utf-8")
        context_manager = MagicMock()
        context_manager.__enter__.return_value = response
        context_manager.__exit__.return_value = None

        with patch("iac_agent.validator.urlopen", return_value=context_manager):
            with self.assertRaisesRegex(RuntimeError, "missing required fields: outcomes"):
                TerraformValidator("http://127.0.0.1:8000").validate("terraform {}", {})


if __name__ == "__main__":
    unittest.main()
