from __future__ import annotations

import json
import os
import re
import tomllib
from collections import Counter
from pathlib import Path

from .analysis import _is_valid_port
from .models import RepositoryFacts

IGNORED_DIRS = {
    ".git",
    ".hg",
    ".svn",
    ".terraform",
    ".venv",
    "__pycache__",
    "node_modules",
    "dist",
    "build",
    "coverage",
}

MANIFEST_NAMES = (
    "package.json",
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "pyproject.toml",
    "requirements.txt",
    "go.mod",
    "Cargo.toml",
    "pom.xml",
    "composer.json",
    "Gemfile",
    "Dockerfile",
    "docker-compose.yml",
    "docker-compose.yaml",
    "compose.yml",
    "compose.yaml",
    "Procfile",
)

CONTAINER_MANIFEST_NAMES = {
    "Dockerfile",
    "docker-compose.yml",
    "docker-compose.yaml",
    "compose.yml",
    "compose.yaml",
}

ENTRYPOINT_NAMES = (
    "main.py",
    "__main__.py",
    "app.py",
    "cli.py",
    "manage.py",
    "server.py",
    "index.js",
    "cli.js",
    "server.js",
    "main.ts",
    "cli.ts",
    "server.ts",
    "main.go",
    "Program.cs",
    "worker.py",
    "worker.js",
    "worker.ts",
    "main.js",
    "app.js",
    "index.ts",
    "index.php",
)

TEXT_EXTENSIONS = {
    ".py",
    ".js",
    ".ts",
    ".tsx",
    ".jsx",
    ".json",
    ".toml",
    ".yaml",
    ".yml",
    ".tf",
    ".md",
    ".go",
    ".rs",
    ".java",
    ".cs",
    ".rb",
    ".php",
    ".txt",
    ".ini",
    ".cfg",
    ".env",
}


class RepositoryScanner:
    def __init__(self, root: Path, max_files: int = 500, snippet_chars: int = 2500) -> None:
        self.root = root.resolve()
        self.max_files = max_files
        self.snippet_chars = snippet_chars

    def scan(self) -> RepositoryFacts:
        files = self._list_files()
        language_counts = self._language_counts(files)
        manifests = sorted(self._relative(path) for path in files if path.name in MANIFEST_NAMES)
        entrypoints = sorted(
            self._relative(path)
            for path in files
            if path.name in ENTRYPOINT_NAMES
        )
        snippets = self._collect_snippets(files)
        dependency_tokens = self._dependency_tokens(files)
        framework = self._detect_framework(snippets, dependency_tokens)
        runtime = self._detect_runtime(language_counts, framework, manifests)
        service_type = self._detect_service_type(
            framework,
            snippets,
            entrypoints,
            files,
            dependency_tokens,
        )
        package_managers = self._detect_package_managers(manifests)
        ports = self._detect_ports(snippets, framework, service_type)
        needs_database, database_engine = self._detect_database(snippets, dependency_tokens)

        languages = [item for item, _ in language_counts.most_common()] or ["unknown"]
        primary_language = languages[0]

        return RepositoryFacts(
            root_path=str(self.root),
            repository_name=self.root.name,
            languages=languages,
            primary_language=primary_language,
            manifests=manifests,
            entrypoints=entrypoints,
            containerized=any(Path(path).name in CONTAINER_MANIFEST_NAMES for path in manifests),
            framework=framework,
            runtime=runtime,
            service_type=service_type,
            ports=ports,
            package_managers=package_managers,
            needs_database=needs_database,
            database_engine=database_engine,
            key_files=sorted(snippets.keys()),
            snippets=snippets,
        )

    def _list_files(self) -> list[Path]:
        files: list[Path] = []
        for current_root, dirnames, filenames in os.walk(self.root):
            dirnames[:] = sorted(name for name in dirnames if name not in IGNORED_DIRS)
            current_path = Path(current_root)
            if any(part in IGNORED_DIRS for part in current_path.parts):
                continue
            for filename in sorted(filenames):
                if len(files) >= self.max_files:
                    return files
                path = current_path / filename
                if any(part in IGNORED_DIRS for part in path.parts):
                    continue
                files.append(path)
        return files

    def _collect_snippets(self, files: list[Path]) -> dict[str, str]:
        priority_files = sorted(
            (
                path for path in files
                if path.name in MANIFEST_NAMES or path.name in ENTRYPOINT_NAMES
            ),
            key=lambda path: (path.name not in MANIFEST_NAMES, len(path.parts)),
        )
        snippets: dict[str, str] = {}
        for path in priority_files[:15]:
            content = self._read_text(path)
            if content:
                snippets[self._relative(path)] = content[: self.snippet_chars]
        return snippets

    def _language_counts(self, files: list[Path]) -> Counter[str]:
        suffix_map = {
            ".py": "python",
            ".js": "javascript",
            ".jsx": "javascript",
            ".ts": "typescript",
            ".tsx": "typescript",
            ".go": "go",
            ".rs": "rust",
            ".java": "java",
            ".cs": "dotnet",
            ".rb": "ruby",
            ".php": "php",
        }
        counts: Counter[str] = Counter()
        for path in files:
            language = suffix_map.get(path.suffix.lower())
            if language:
                counts[language] += 1
        if not counts and any(path.name == "Dockerfile" for path in files):
            counts["docker"] += 1
        return counts

    def _detect_framework(self, snippets: dict[str, str], dependency_tokens: set[str]) -> str:
        text = "\n".join(snippets.values()).lower()
        entrypoint_text = "\n".join(
            content
            for path, content in snippets.items()
            if Path(path).name in ENTRYPOINT_NAMES
        ).lower()

        if self._matches_signal(dependency_tokens, "next") or '"next"' in text:
            return "nextjs"

        framework_signals = (
            (("express",), "express"),
            (("@nestjs/core", "nestjs", "nest"), "nestjs"),
            (("fastify",), "fastify"),
            (("fastapi",), "fastapi"),
            (("flask",), "flask"),
            (("django",), "django"),
            (("gin-gonic/gin", "gin-gonic"), "gin"),
            (("labstack/echo",), "echo"),
            (("spring-boot", "springframework.boot"), "spring-boot"),
            (("laravel/framework", "laravel"), "laravel"),
            (("rails", "railties", "activerecord"), "rails"),
            (("react",), "react"),
            (("vue",), "vue"),
            (("@angular/core", "angular"), "angular"),
            (("@sveltejs/kit", "svelte", "sveltekit"), "svelte"),
        )
        for candidate_text in (entrypoint_text, text):
            for needles, framework in framework_signals:
                if any(needle in candidate_text for needle in needles):
                    return framework
        for needles, framework in framework_signals:
            if any(self._matches_signal(dependency_tokens, needle) for needle in needles):
                return framework
        return "unknown"

    def _detect_runtime(
        self,
        language_counts: Counter[str],
        framework: str,
        manifests: list[str],
    ) -> str:
        manifest_names = {Path(path).name for path in manifests}
        if framework in {"fastapi", "flask", "django"}:
            return "python"
        if framework in {"express", "nestjs", "fastify", "nextjs", "react", "vue", "angular", "svelte"}:
            return "node"
        if framework == "spring-boot":
            return "java"
        if framework == "laravel":
            return "php"
        if framework == "rails":
            return "ruby"
        if "package.json" in manifest_names:
            return "node"
        if "pyproject.toml" in manifest_names or "requirements.txt" in manifest_names:
            return "python"
        if "pom.xml" in manifest_names:
            return "java"
        if "composer.json" in manifest_names:
            return "php"
        if "Gemfile" in manifest_names:
            return "ruby"
        if language_counts:
            primary = language_counts.most_common(1)[0][0]
            if primary == "dotnet":
                return ".net"
            return primary
        if "Dockerfile" in manifest_names:
            return "container"
        return "unknown"

    def _detect_service_type(
        self,
        framework: str,
        snippets: dict[str, str],
        entrypoints: list[str],
        files: list[Path],
        dependency_tokens: set[str],
    ) -> str:
        text = "\n".join(snippets.values()).lower()
        worker_signals = ("bullmq", "celery", "dramatiq", "huey", "rq", "sidekiq", "worker")
        if any("worker" in Path(entry).stem.lower() for entry in entrypoints) or any(
            signal in text or self._matches_signal(dependency_tokens, signal)
            for signal in worker_signals
        ):
            return "worker"
        if framework in {"react", "vue", "angular", "svelte"} and "express" not in text and "fastapi" not in text:
            return "static-site"
        if framework == "nextjs":
            return "webapp"
        if framework in {"laravel", "rails"}:
            return "webapp"
        if framework in {"express", "nestjs", "fastify", "fastapi", "flask", "django", "gin", "echo", "spring-boot"}:
            return "api"
        if any(path.suffix in {".html", ".css"} for path in files) and not entrypoints:
            return "static-site"
        if any("worker" in entry.lower() for entry in entrypoints) or "celery" in text:
            return "worker"
        if self._looks_like_headless_workload(snippets, entrypoints, dependency_tokens):
            return "worker"
        return "service"

    def _detect_package_managers(self, manifests: list[str]) -> list[str]:
        names = {Path(path).name for path in manifests}
        package_managers: list[str] = []
        if "package.json" in names:
            package_managers.append("npm")
        if "pyproject.toml" in names or "requirements.txt" in names:
            package_managers.append("pip")
        if "go.mod" in names:
            package_managers.append("go")
        if "Cargo.toml" in names:
            package_managers.append("cargo")
        if "pom.xml" in names:
            package_managers.append("maven")
        if "composer.json" in names:
            package_managers.append("composer")
        if "Gemfile" in names:
            package_managers.append("bundler")
        return package_managers

    def _detect_ports(self, snippets: dict[str, str], framework: str, service_type: str) -> list[int]:
        text = "\n".join(snippets.values())
        matches = {
            int(match)
            for match in re.findall(r"\b(?:port|ports|PORT|EXPOSE)\b\D{0,20}(\d{2,5})\b", text)
            if _is_valid_port(int(match))
        }
        if matches:
            return sorted(matches)
        if service_type == "worker":
            return []
        if framework in {"fastapi", "flask", "django"}:
            return [8000]
        if framework in {"express", "nestjs", "fastify"}:
            return [3000]
        if framework == "nextjs":
            return [3000]
        return [8080]

    def _detect_database(self, snippets: dict[str, str], dependency_tokens: set[str]) -> tuple[bool, str | None]:
        text = "\n".join(snippets.values()).lower()
        if (
            "postgres" in text
            or "psycopg" in text
            or self._matches_signal(dependency_tokens, "pg")
            or self._matches_signal(dependency_tokens, "psycopg")
            or self._matches_signal(dependency_tokens, "postgres")
        ):
            return True, "postgres"
        if (
            "mysql" in text
            or self._matches_signal(dependency_tokens, "mysql")
            or self._matches_signal(dependency_tokens, "mysql2")
            or self._matches_signal(dependency_tokens, "pymysql")
        ):
            return True, "mysql"
        if (
            "mongodb" in text
            or "pymongo" in text
            or self._matches_signal(dependency_tokens, "mongoose")
            or self._matches_signal(dependency_tokens, "mongodb")
            or self._matches_signal(dependency_tokens, "pymongo")
        ):
            return True, "mongodb"
        return False, None

    def _dependency_tokens(self, files: list[Path]) -> set[str]:
        tokens: set[str] = set()
        for path in files:
            if path.name == "package.json":
                tokens.update(self._package_json_tokens(path))
            elif path.name == "pyproject.toml":
                tokens.update(self._pyproject_tokens(path))
            elif path.name == "requirements.txt":
                tokens.update(self._requirements_tokens(path))
            elif path.name == "go.mod":
                tokens.update(self._go_mod_tokens(path))
            elif path.name == "Gemfile":
                tokens.update(self._gemfile_tokens(path))
            elif path.name == "composer.json":
                tokens.update(self._composer_tokens(path))
        return {token.lower() for token in tokens if token}

    def _package_json_tokens(self, path: Path) -> set[str]:
        data = load_package_json(path)
        tokens: set[str] = set()
        for section in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
            dependencies = data.get(section)
            if isinstance(dependencies, dict):
                tokens.update(str(name).lower() for name in dependencies)
        return tokens

    def _pyproject_tokens(self, path: Path) -> set[str]:
        data = load_pyproject(path)
        tokens: set[str] = set()

        project = data.get("project")
        if isinstance(project, dict):
            tokens.update(self._dependency_names(project.get("dependencies")))
            optional_dependencies = project.get("optional-dependencies")
            if isinstance(optional_dependencies, dict):
                for dependencies in optional_dependencies.values():
                    tokens.update(self._dependency_names(dependencies))

        tool = data.get("tool")
        if isinstance(tool, dict):
            poetry = tool.get("poetry")
            if isinstance(poetry, dict):
                dependencies = poetry.get("dependencies")
                if isinstance(dependencies, dict):
                    tokens.update(str(name).lower() for name in dependencies if str(name).lower() != "python")
        return tokens

    def _requirements_tokens(self, path: Path) -> set[str]:
        content = self._read_text(path)
        tokens: set[str] = set()
        for line in content.splitlines():
            requirement = line.split("#", 1)[0].strip()
            if not requirement or requirement.startswith("-"):
                continue
            tokens.add(re.split(r"[<>=!~\\[]", requirement, maxsplit=1)[0].lower())
        return tokens

    def _go_mod_tokens(self, path: Path) -> set[str]:
        content = self._read_text(path)
        return {
            match.lower()
            for match in re.findall(r"^\s*(?:require\s+)?([A-Za-z0-9._/-]+/[A-Za-z0-9._/-]+)", content, re.MULTILINE)
        }

    def _gemfile_tokens(self, path: Path) -> set[str]:
        content = self._read_text(path)
        return {
            match.lower()
            for match in re.findall(r"gem\s+[\"']([^\"']+)[\"']", content)
        }

    def _composer_tokens(self, path: Path) -> set[str]:
        data = load_package_json(path)
        tokens: set[str] = set()
        for section in ("require", "require-dev"):
            dependencies = data.get(section)
            if isinstance(dependencies, dict):
                tokens.update(str(name).lower() for name in dependencies)
        return tokens

    def _dependency_names(self, dependencies: object) -> set[str]:
        if not isinstance(dependencies, list):
            return set()
        names: set[str] = set()
        for dependency in dependencies:
            if not isinstance(dependency, str):
                continue
            requirement = dependency.split("#", 1)[0].strip()
            if not requirement:
                continue
            names.add(re.split(r"[<>=!~\\[]", requirement, maxsplit=1)[0].lower())
        return names

    def _matches_signal(self, tokens: set[str], signal: str) -> bool:
        normalized = signal.lower()
        return any(
            token == normalized
            or token.startswith(f"{normalized}/")
            or token.endswith(f"/{normalized}")
            or normalized in token
            for token in tokens
        )

    def _looks_like_headless_workload(
        self,
        snippets: dict[str, str],
        entrypoints: list[str],
        dependency_tokens: set[str],
    ) -> bool:
        entrypoint_names = {Path(entry).name.lower() for entry in entrypoints}
        if entrypoint_names & {"__main__.py", "cli.py", "cli.js", "cli.ts"}:
            return True

        text = "\n".join(snippets.values()).lower()
        manifest_signals = (
            "[project.scripts]",
            "[tool.poetry.scripts]",
            "console_scripts",
            '"bin"',
        )
        if any(signal in text for signal in manifest_signals):
            return True

        cli_signals = (
            "argparse",
            "click",
            "typer",
            "python-fire",
            "fire",
            "commander",
            "yargs",
            "oclif",
        )
        return any(
            signal in text or self._matches_signal(dependency_tokens, signal)
            for signal in cli_signals
        )

    def _read_text(self, path: Path) -> str:
        if path.suffix.lower() not in TEXT_EXTENSIONS and path.name not in MANIFEST_NAMES:
            return ""
        try:
            return path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return ""

    def _relative(self, path: Path) -> str:
        return str(path.relative_to(self.root))


def load_package_json(path: Path) -> dict[str, object]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def load_pyproject(path: Path) -> dict[str, object]:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return {}
