from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from iac_agent.repository import RepositoryScanner


class RepositoryScannerTests(unittest.TestCase):
    def test_scanner_tolerates_malformed_package_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "package.json").write_text("{ invalid json", encoding="utf-8")
            (root / "server.js").write_text(
                """
const express = require("express");
const app = express();
app.listen(3000);
                """.strip(),
                encoding="utf-8",
            )

            facts = RepositoryScanner(root).scan()

            self.assertEqual(facts.framework, "express")
            self.assertEqual(facts.runtime, "node")
            self.assertEqual(facts.service_type, "api")

    def test_scanner_tolerates_malformed_pyproject(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "pyproject.toml").write_text("[project\nname = 'broken'", encoding="utf-8")
            (root / "main.py").write_text(
                """
from fastapi import FastAPI
app = FastAPI()
                """.strip(),
                encoding="utf-8",
            )

            facts = RepositoryScanner(root).scan()

            self.assertEqual(facts.primary_language, "python")
            self.assertEqual(facts.framework, "fastapi")
            self.assertEqual(facts.runtime, "python")

    def test_scanner_detects_python_api_with_database(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "pyproject.toml").write_text(
                """
[project]
name = "demo-api"
dependencies = ["fastapi", "uvicorn", "psycopg[binary]"]
                """.strip(),
                encoding="utf-8",
            )
            (root / "main.py").write_text(
                """
from fastapi import FastAPI
app = FastAPI()
PORT = 9000
                """.strip(),
                encoding="utf-8",
            )
            (root / "Dockerfile").write_text(
                """
FROM python:3.12-slim
EXPOSE 9000
                """.strip(),
                encoding="utf-8",
            )

            facts = RepositoryScanner(root).scan()

            self.assertEqual(facts.primary_language, "python")
            self.assertEqual(facts.framework, "fastapi")
            self.assertEqual(facts.service_type, "api")
            self.assertTrue(facts.containerized)
            self.assertTrue(facts.needs_database)
            self.assertEqual(facts.database_engine, "postgres")
            self.assertEqual(facts.ports, [9000])

    def test_scanner_marks_compose_based_repository_as_containerized(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "package.json").write_text(
                """
{
  "name": "demo-worker",
  "dependencies": {
    "express": "^4.0.0"
  }
}
                """.strip(),
                encoding="utf-8",
            )
            (root / "compose.yaml").write_text(
                """
services:
  app:
    image: demo-worker:latest
    ports:
      - "8080:8080"
                """.strip(),
                encoding="utf-8",
            )

            facts = RepositoryScanner(root).scan()

            self.assertTrue(facts.containerized)
            self.assertEqual(facts.ports, [8080])

    def test_scanner_prioritizes_backend_framework_for_mixed_fullstack_repository(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "package.json").write_text(
                """
{
  "name": "demo-fullstack",
  "dependencies": {
    "react": "^18.0.0",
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

            facts = RepositoryScanner(root).scan()

            self.assertEqual(facts.framework, "express")
            self.assertEqual(facts.service_type, "api")
            self.assertEqual(facts.runtime, "node")

    def test_scanner_detects_worker_repository_from_entrypoint_and_dependencies(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "package.json").write_text(
                """
{
  "name": "demo-worker",
  "dependencies": {
    "bullmq": "^5.0.0"
  }
}
                """.strip(),
                encoding="utf-8",
            )
            (root / "worker.js").write_text(
                """
const { Worker } = require("bullmq");
new Worker("jobs", async () => {});
                """.strip(),
                encoding="utf-8",
            )

            facts = RepositoryScanner(root).scan()

            self.assertEqual(facts.framework, "unknown")
            self.assertEqual(facts.runtime, "node")
            self.assertEqual(facts.service_type, "worker")
            self.assertIn("worker.js", facts.entrypoints)
            self.assertEqual(facts.ports, [])

    def test_scanner_detects_python_cli_repository_as_headless_workload(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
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

            facts = RepositoryScanner(root).scan()

            self.assertEqual(facts.primary_language, "python")
            self.assertEqual(facts.runtime, "python")
            self.assertEqual(facts.framework, "unknown")
            self.assertEqual(facts.service_type, "worker")
            self.assertEqual(facts.ports, [])
            self.assertIn("src/demo_tool/cli.py", facts.entrypoints)

    def test_scanner_detects_laravel_repository_from_composer_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "composer.json").write_text(
                """
{
  "name": "demo/portal",
  "require": {
    "php": "^8.3",
    "laravel/framework": "^11.0"
  }
}
                """.strip(),
                encoding="utf-8",
            )
            (root / "index.php").write_text(
                """
<?php
echo "hello";
                """.strip(),
                encoding="utf-8",
            )

            facts = RepositoryScanner(root).scan()

            self.assertEqual(facts.primary_language, "php")
            self.assertEqual(facts.framework, "laravel")
            self.assertEqual(facts.runtime, "php")
            self.assertEqual(facts.service_type, "webapp")
            self.assertIn("composer", facts.package_managers)

    def test_scanner_detects_mongodb_repository_from_dependencies(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "package.json").write_text(
                """
{
  "name": "demo-events",
  "dependencies": {
    "express": "^4.0.0",
    "mongoose": "^8.0.0"
  }
}
                """.strip(),
                encoding="utf-8",
            )
            (root / "server.js").write_text(
                """
const express = require("express");
const mongoose = require("mongoose");
const app = express();
mongoose.connect(process.env.MONGODB_URI);
app.listen(3000);
                """.strip(),
                encoding="utf-8",
            )

            facts = RepositoryScanner(root).scan()

            self.assertEqual(facts.framework, "express")
            self.assertEqual(facts.runtime, "node")
            self.assertEqual(facts.service_type, "api")
            self.assertTrue(facts.needs_database)
            self.assertEqual(facts.database_engine, "mongodb")

    def test_scanner_returns_sorted_manifests_and_entrypoints(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            nested = root / "src"
            nested.mkdir()
            (root / "pyproject.toml").write_text(
                """
                [project]
                name = "demo-tool"
                dependencies = ["fastapi"]
                """.strip(),
                encoding="utf-8",
            )
            (root / "Dockerfile").write_text(
                """
                FROM python:3.12-slim
                """.strip(),
                encoding="utf-8",
            )
            (nested / "server.py").write_text(
                """
                print("server")
                """.strip(),
                encoding="utf-8",
            )
            (root / "main.py").write_text(
                """
                print("main")
                """.strip(),
                encoding="utf-8",
            )

            facts = RepositoryScanner(root).scan()

            self.assertEqual(facts.manifests, ["Dockerfile", "pyproject.toml"])
            self.assertEqual(facts.entrypoints, ["main.py", "src/server.py"])


if __name__ == "__main__":
    unittest.main()
