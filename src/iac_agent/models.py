from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
import unicodedata


@dataclass(slots=True)
class RepositoryFacts:
    root_path: str
    repository_name: str
    languages: list[str]
    primary_language: str
    manifests: list[str]
    entrypoints: list[str]
    containerized: bool
    framework: str
    runtime: str
    service_type: str
    ports: list[int]
    package_managers: list[str]
    needs_database: bool
    database_engine: str | None
    key_files: list[str]
    snippets: dict[str, str]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ModuleSelection:
    name: str
    reason: str
    source: str | None = None
    version: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ApplicationMetadata:
    repository_name: str
    repository_path: str
    summary: str
    primary_language: str
    languages: list[str]
    runtime: str
    framework: str
    service_type: str
    entrypoints: list[str]
    ports: list[int]
    containerized: bool
    package_managers: list[str]
    needs_database: bool
    database_engine: str | None
    selected_modules: list[ModuleSelection] = field(default_factory=list)
    infrastructure_provider: str = "aws"
    compute_platform: str = "ecs-fargate"
    environment_name: str = "dev"
    owner: str = "platform-team"
    validation_attempts: int = 0
    validation_summary: str | None = None
    analysis_mode: str = "copilot"
    analysis_notes: list[str] = field(default_factory=list)
    source_files_considered: list[str] = field(default_factory=list)

    @property
    def application_name(self) -> str:
        return _slugify(self.repository_name or Path(self.repository_path).name)

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["application_name"] = self.application_name
        return payload


@dataclass(slots=True)
class ValidationOutcome:
    rule_id: str
    passed: bool
    severity: str
    message: str
    details: dict[str, Any]


@dataclass(slots=True)
class ValidationResult:
    valid: bool
    summary: str
    outcomes: list[ValidationOutcome]
    error_count: int
    warning_count: int

    def repair_hints(self) -> set[str]:
        hints: set[str] = set()
        for outcome in self.outcomes:
            if outcome.passed:
                continue
            if outcome.rule_id == "terraform-block":
                hints.add("force_terraform_header")
            if outcome.rule_id == "aws-provider":
                hints.add("force_provider")
            if outcome.rule_id == "aws-resources":
                hints.add("force_anchor_resource")
            if outcome.rule_id == "required-tags":
                hints.add("force_required_tags")
        return hints


def _slugify(value: str) -> str:
    normalized = (
        unicodedata.normalize("NFKD", value.strip())
        .encode("ascii", "ignore")
        .decode("ascii")
    )
    cleaned = [
        char.lower() if char.isalnum() else "-"
        for char in normalized
    ]
    slug = "".join(cleaned).strip("-")
    while "--" in slug:
        slug = slug.replace("--", "-")
    return slug or "application"
