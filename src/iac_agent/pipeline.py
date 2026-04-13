from __future__ import annotations
import importlib.util
from pathlib import Path
from typing import Any

import yaml

from .analysis import Analyzer, HeuristicAnalyzer
from .models import ApplicationMetadata, ValidationResult
from .module_catalog import select_modules
from .repository import RepositoryScanner
from .repository_input import RepositoryInputResolver
from .terraform_generator import TerraformGenerator
from .validator import TerraformValidator


class GenerationPipeline:
    def __init__(
        self,
        *,
        analysis_mode: str = "copilot",
        model: str = "gpt-5.4",
        validation_endpoint: str = "http://127.0.0.1:8000",
        max_validation_attempts: int = 3,
        analyzer: Analyzer | None = None,
        validator: TerraformValidator | None = None,
        generator: TerraformGenerator | None = None,
        repository_resolver: RepositoryInputResolver | None = None,
    ) -> None:
        self.analysis_mode = analysis_mode
        self.model = model
        if max_validation_attempts < 1:
            raise ValueError("max_validation_attempts must be at least 1.")
        self.max_validation_attempts = max_validation_attempts
        self.analyzer = analyzer or self._build_analyzer()
        self.validator = validator or TerraformValidator(validation_endpoint)
        self.generator = generator or TerraformGenerator()
        self.repository_resolver = repository_resolver or RepositoryInputResolver()

    def run(self, repository_path: str | Path, output_dir: str | Path) -> tuple[ApplicationMetadata, ValidationResult]:
        destination = Path(output_dir).resolve()
        with self.repository_resolver.resolve(repository_path) as repository:
            facts = RepositoryScanner(repository).scan()
            metadata = self.analyzer.analyze(facts)
            metadata.selected_modules = select_modules(metadata)

            repair_hints: set[str] = set()
            validation: ValidationResult | None = None
            files: dict[str, str] = {}
            for attempt in range(1, self.max_validation_attempts + 1):
                files = self.generator.generate_files(metadata, repair_hints=repair_hints)
                terraform = self.generator.combined_terraform(
                    metadata,
                    repair_hints=repair_hints,
                    files=files,
                )
                validation = self.validator.validate(terraform, metadata.to_dict())
                metadata.validation_attempts = attempt
                metadata.validation_summary = validation.summary
                repair_hints |= validation.repair_hints()
                if validation.valid:
                    break

            self._write_outputs(destination, files, metadata)

            if not validation or not validation.valid:
                raise RuntimeError(validation.summary if validation else "Terraform validation did not complete.")

            return metadata, validation

    def _write_outputs(
        self,
        destination: Path,
        files: dict[str, str],
        metadata: ApplicationMetadata,
    ) -> None:
        destination.mkdir(parents=True, exist_ok=True)
        for name, content in files.items():
            (destination / name).write_text(content, encoding="utf-8")
        (destination / "metadata.yaml").write_text(
            yaml.safe_dump(metadata.to_dict(), sort_keys=False),
            encoding="utf-8",
        )

    def _build_analyzer(self) -> Analyzer:
        if self.analysis_mode == "heuristic":
            return HeuristicAnalyzer()
        if importlib.util.find_spec("copilot") is None:
            raise RuntimeError(
                "Copilot analysis requires the github-copilot-sdk package. "
                "Install the optional 'copilot' dependency group or run with --analysis-mode heuristic."
            )
        try:
            from .copilot_analysis import CopilotRepositoryAnalyzer
        except ModuleNotFoundError as exc:
            if exc.name != "copilot":
                raise
            raise RuntimeError(
                "Copilot analysis requires the github-copilot-sdk package. "
                "Install the optional 'copilot' dependency group or run with --analysis-mode heuristic."
            ) from exc
        return CopilotRepositoryAnalyzer(model=self.model)
