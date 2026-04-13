from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from iac_agent.repository_input import RemoteRepository, RepositoryInputResolver


class RepositoryInputResolverTests(unittest.TestCase):
    def test_normalize_remote_supports_github_tree_urls(self) -> None:
        resolver = RepositoryInputResolver()

        remote = resolver._normalize_remote("https://github.com/octo/demo/tree/feature/add-api")

        self.assertEqual(
            remote,
            RemoteRepository(
                clone_url="https://github.com/octo/demo.git",
                ref="feature/add-api",
            ),
        )

    def test_normalize_remote_supports_git_transport_urls(self) -> None:
        resolver = RepositoryInputResolver()

        remote = resolver._normalize_remote("git://github.com/octo/demo.git")

        self.assertEqual(
            remote,
            RemoteRepository(clone_url="git://github.com/octo/demo.git"),
        )

    def test_resolve_passes_branch_from_github_tree_url_to_clone(self) -> None:
        resolver = RepositoryInputResolver()

        with patch.object(resolver, "_clone") as clone:
            with resolver.resolve("https://github.com/octo/demo/tree/main"):
                pass

        clone.assert_called_once()
        remote, checkout = clone.call_args.args
        self.assertEqual(
            remote,
            RemoteRepository(clone_url="https://github.com/octo/demo.git", ref="main"),
        )
        self.assertEqual(checkout.name, "demo")

    def test_clone_uses_branch_flag_when_ref_is_present(self) -> None:
        resolver = RepositoryInputResolver()
        completed = MagicMock(returncode=0, stdout="", stderr="")

        with tempfile.TemporaryDirectory() as tmpdir:
            checkout = Path(tmpdir) / "demo"
            with patch("iac_agent.repository_input.subprocess.run", return_value=completed) as run:
                resolver._clone(
                    RemoteRepository(
                        clone_url="https://github.com/octo/demo.git",
                        ref="release/2026-04",
                    ),
                    checkout,
                )

        run.assert_called_once_with(
            [
                "git",
                "clone",
                "--depth",
                "1",
                "--branch",
                "release/2026-04",
                "https://github.com/octo/demo.git",
                str(checkout),
            ],
            capture_output=True,
            text=True,
            check=False,
        )


if __name__ == "__main__":
    unittest.main()
