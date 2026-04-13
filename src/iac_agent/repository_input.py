from __future__ import annotations

import re
import subprocess
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator
from urllib.parse import ParseResult, urlparse


@dataclass(frozen=True, slots=True)
class RemoteRepository:
    clone_url: str
    ref: str | None = None


class RepositoryInputResolver:
    @contextmanager
    def resolve(self, repository: str | Path) -> Iterator[Path]:
        candidate = Path(repository).expanduser()
        if candidate.exists():
            resolved = candidate.resolve()
            if not resolved.is_dir():
                raise NotADirectoryError(f"Repository path is not a directory: {resolved}")
            yield resolved
            return

        remote = self._normalize_remote(repository)
        if remote is None:
            raise FileNotFoundError(f"Repository path does not exist: {candidate.resolve()}")

        with tempfile.TemporaryDirectory(prefix="iac-agent-repository-") as tmpdir:
            checkout = Path(tmpdir) / self._checkout_name(remote.clone_url)
            self._clone(remote, checkout)
            yield checkout.resolve()

    def _normalize_remote(self, repository: str | Path) -> RemoteRepository | None:
        if isinstance(repository, Path):
            return None

        value = repository.strip()
        if not value:
            return None

        if value.startswith("github.com/"):
            return RemoteRepository(clone_url=f"https://{value.removesuffix('/')}")

        if value.startswith("git@"):
            return RemoteRepository(clone_url=value)

        parsed = urlparse(value)
        if parsed.scheme in {"file", "git", "http", "https", "ssh"}:
            github_remote = self._normalize_github_remote(parsed)
            if github_remote is not None:
                return github_remote
            return RemoteRepository(clone_url=value)

        if re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:\.git)?", value):
            suffix = "" if value.endswith(".git") else ".git"
            return RemoteRepository(clone_url=f"https://github.com/{value}{suffix}")

        return None

    def _normalize_github_remote(self, parsed: ParseResult) -> RemoteRepository | None:
        hostname = parsed.hostname or ""
        if hostname not in {"github.com", "www.github.com"}:
            return None

        parts = [part for part in parsed.path.split("/") if part]
        if len(parts) < 2:
            return None

        owner, repo = parts[0], parts[1].removesuffix(".git")
        clone_url = f"{parsed.scheme}://github.com/{owner}/{repo}.git"
        if len(parts) >= 4 and parts[2] == "tree":
            ref = "/".join(parts[3:]).strip("/")
            return RemoteRepository(clone_url=clone_url, ref=ref or None)
        return RemoteRepository(clone_url=clone_url)

    def _checkout_name(self, repository: str) -> str:
        parsed = urlparse(repository)
        path = parsed.path or repository.rsplit(":", maxsplit=1)[-1]
        name = Path(path).name.removesuffix(".git")
        return name or "repository"

    def _clone(self, repository: RemoteRepository, checkout: Path) -> None:
        command = ["git", "clone", "--depth", "1"]
        if repository.ref:
            command.extend(["--branch", repository.ref])
        command.extend([repository.clone_url, str(checkout)])
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode == 0:
            return

        stderr = result.stderr.strip()
        stdout = result.stdout.strip()
        details = stderr or stdout or "git clone failed."
        raise RuntimeError(f"Failed to clone repository '{repository.clone_url}': {details}")
