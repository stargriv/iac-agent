from __future__ import annotations

from dataclasses import replace
from typing import Protocol

from .models import ApplicationMetadata, RepositoryFacts


class Analyzer(Protocol):
    def analyze(self, facts: RepositoryFacts) -> ApplicationMetadata:
        ...


class HeuristicAnalyzer:
    def analyze(self, facts: RepositoryFacts) -> ApplicationMetadata:
        summary_bits = [
            f"{facts.repository_name} looks like a {facts.service_type}",
            f"built with {facts.runtime}",
        ]
        if facts.framework != "unknown":
            summary_bits.append(f"using {facts.framework}")
        if facts.needs_database and facts.database_engine:
            summary_bits.append(f"and a {facts.database_engine} data store")

        compute_platform = "s3-static" if facts.service_type == "static-site" else "ecs-fargate"
        notes = [
            "Metadata generated from deterministic repository inspection.",
        ]
        if facts.containerized:
            notes.append("Docker assets were detected in the repository.")

        return ApplicationMetadata(
            repository_name=facts.repository_name,
            repository_path=facts.root_path,
            summary=" ".join(summary_bits) + ".",
            primary_language=facts.primary_language,
            languages=facts.languages,
            runtime=facts.runtime,
            framework=facts.framework,
            service_type=facts.service_type,
            entrypoints=facts.entrypoints,
            ports=facts.ports,
            containerized=facts.containerized,
            package_managers=facts.package_managers,
            needs_database=facts.needs_database,
            database_engine=facts.database_engine,
            compute_platform=compute_platform,
            analysis_mode="heuristic",
            analysis_notes=notes,
            source_files_considered=facts.key_files,
        )


def merge_metadata(base: ApplicationMetadata, overrides: dict[str, object]) -> ApplicationMetadata:
    fields = {
        "summary": _normalize_string(overrides.get("summary"), base.summary),
        "runtime": _normalize_string(overrides.get("runtime"), base.runtime),
        "framework": _normalize_string(overrides.get("framework"), base.framework),
        "service_type": _normalize_string(overrides.get("service_type"), base.service_type),
        "ports": _normalize_ports(overrides.get("ports"), base.ports),
        "needs_database": _normalize_bool(overrides.get("needs_database"), base.needs_database),
        "database_engine": _normalize_optional_string(overrides.get("database_engine"), base.database_engine),
        "analysis_notes": _normalize_notes(overrides.get("analysis_notes"), base.analysis_notes),
    }
    compute_platform = _normalize_string(overrides.get("compute_platform"), base.compute_platform)
    if compute_platform != base.compute_platform:
        fields["compute_platform"] = compute_platform
    return replace(base, **fields, analysis_mode="copilot")


def _normalize_string(value: object, default: str) -> str:
    if isinstance(value, str):
        normalized = value.strip()
        if normalized:
            return normalized
    return default


def _normalize_optional_string(value: object, default: str | None) -> str | None:
    if value is None:
        return default
    if isinstance(value, str):
        normalized = value.strip()
        if normalized:
            return normalized
    return default


def _normalize_bool(value: object, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"true", "yes", "1"}:
            return True
        if normalized in {"false", "no", "0"}:
            return False
    return default


def _normalize_ports(value: object, default: list[int]) -> list[int]:
    candidates = value if isinstance(value, list) else [value]
    ports: list[int] = []
    for item in candidates:
        if isinstance(item, int) and _is_valid_port(item):
            ports.append(item)
        elif isinstance(item, str) and item.isdigit():
            port = int(item)
            if _is_valid_port(port):
                ports.append(port)
    fallback = sorted({port for port in default if _is_valid_port(port)})
    return sorted(set(ports)) or fallback


def _normalize_notes(value: object, default: list[str]) -> list[str]:
    if isinstance(value, list):
        return [str(item) for item in value if str(item).strip()]
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    return default


def _is_valid_port(port: int) -> bool:
    return 1 <= port <= 65535
