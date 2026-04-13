from __future__ import annotations

import asyncio
import json
import re
import threading
from textwrap import dedent
from typing import TYPE_CHECKING

from .analysis import HeuristicAnalyzer, merge_metadata
from .models import ApplicationMetadata, RepositoryFacts

if TYPE_CHECKING:
    from copilot import CopilotClient


class CopilotRepositoryAnalyzer:
    def __init__(self, model: str = "gpt-5.4", timeout_seconds: int = 120) -> None:
        self.model = model
        self.timeout_seconds = timeout_seconds

    def analyze(self, facts: RepositoryFacts) -> ApplicationMetadata:
        base = HeuristicAnalyzer().analyze(facts)
        overrides = self._run_analysis(facts)
        return merge_metadata(base, overrides)

    def _run_analysis(self, facts: RepositoryFacts) -> dict[str, object]:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            try:
                return asyncio.run(self._analyze_async(facts))
            except asyncio.TimeoutError as exc:
                raise RuntimeError(
                    f"Copilot analysis timed out after {self.timeout_seconds} seconds."
                ) from exc

        result: dict[str, object] | None = None
        error: Exception | None = None

        def runner() -> None:
            nonlocal result, error
            try:
                result = asyncio.run(self._analyze_async(facts))
            except Exception as exc:
                error = exc

        thread = threading.Thread(target=runner, name="copilot-analysis-runner")
        thread.start()
        thread.join()

        if error is not None:
            if isinstance(error, asyncio.TimeoutError):
                raise RuntimeError(
                    f"Copilot analysis timed out after {self.timeout_seconds} seconds."
                ) from error
            raise error
        if result is None:
            raise RuntimeError("Copilot analysis did not return a result.")
        return result

    async def _analyze_async(self, facts: RepositoryFacts) -> dict[str, object]:
        from copilot import CopilotClient, SubprocessConfig
        from copilot.session import PermissionHandler

        context = {
            "repository": {
                "name": facts.repository_name,
                "path": facts.root_path,
                "languages": facts.languages,
                "primary_language": facts.primary_language,
                "manifests": facts.manifests,
                "entrypoints": facts.entrypoints,
                "containerized": facts.containerized,
            },
            "local_scan": {
                "runtime": facts.runtime,
                "framework": facts.framework,
                "service_type": facts.service_type,
                "ports": facts.ports,
                "needs_database": facts.needs_database,
                "database_engine": facts.database_engine,
                "package_managers": facts.package_managers,
            },
            "snippets": facts.snippets,
        }

        prompt = dedent(
            f"""
            Analyze the repository context below and produce JSON only.

            Requirements:
            - Infer the best-fit runtime, framework, service_type, compute_platform, and whether a database is required.
            - Prefer AWS ECS Fargate for services, web apps, and workers. Prefer AWS S3 for static sites.
            - Return a single JSON object with exactly these keys:
              summary, runtime, framework, service_type, compute_platform, ports, needs_database, database_engine, analysis_notes
            - ports must be an array of integers.
            - analysis_notes must be an array of short strings.
            - Do not wrap the JSON in Markdown fences.

            Repository context:
            {json.dumps(context, indent=2)}
            """
        ).strip()

        config = SubprocessConfig(cwd=facts.root_path)
        async with CopilotClient(config=config) as client:
            model = await self._resolve_model(client)
            session = await client.create_session(
                model=model,
                on_permission_request=PermissionHandler.approve_all,
            )
            done = asyncio.Event()
            messages: list[str] = []

            def on_event(event: object) -> None:
                event_type = getattr(getattr(event, "type", None), "value", None) or str(
                    getattr(event, "type", "")
                )
                data = getattr(event, "data", None)
                if event_type == "assistant.message":
                    content = getattr(data, "content", None)
                    if content:
                        messages.append(str(content))
                if event_type == "session.idle":
                    done.set()

            session.on(on_event)
            try:
                await session.send(prompt)
                try:
                    await asyncio.wait_for(done.wait(), timeout=self.timeout_seconds)
                except asyncio.TimeoutError as exc:
                    raise RuntimeError(
                        f"Copilot analysis timed out after {self.timeout_seconds} seconds."
                    ) from exc
            finally:
                await session.disconnect()

        response = "\n".join(messages).strip()
        return _extract_json(response)

    async def _resolve_model(self, client: CopilotClient) -> str:
        models = await client.list_models()
        available = {model.id for model in models}
        if self.model in available:
            return self.model
        for candidate in ("gpt-5.4", "gpt-5.2", "gpt-4.1", "claude-sonnet-4.6"):
            if candidate in available:
                return candidate
        raise RuntimeError(
            f"Requested model '{self.model}' is unavailable and no supported fallback model was found."
        )


def _extract_json(response: str) -> dict[str, object]:
    if not response:
        raise ValueError("Copilot analysis returned an empty response.")
    candidate = response.strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", candidate, re.DOTALL)
    if fenced:
        candidate = fenced.group(1)
    start = candidate.find("{")
    end = candidate.rfind("}")
    if start == -1 or end == -1:
        raise ValueError(f"Copilot analysis did not return JSON: {response}")
    return json.loads(candidate[start : end + 1])
