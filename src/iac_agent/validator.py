from __future__ import annotations

import json
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .models import ValidationOutcome, ValidationResult


class TerraformValidator:
    def __init__(self, endpoint: str) -> None:
        self.endpoint = endpoint.rstrip("/")

    def validate(self, terraform: str, metadata: dict[str, Any]) -> ValidationResult:
        payload = json.dumps(
            {
                "terraform": terraform,
                "filename": "main.tf",
                "metadata": metadata,
            }
        ).encode("utf-8")
        request = Request(
            url=f"{self.endpoint}/validate",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urlopen(request, timeout=30) as response:
                body = json.loads(response.read().decode("utf-8"))
        except json.JSONDecodeError as exc:
            raise RuntimeError("Validator returned malformed JSON.") from exc
        except HTTPError as exc:
            raise RuntimeError(f"Validator request failed with status {exc.code}.") from exc
        except URLError as exc:
            raise RuntimeError(f"Validator is unreachable at {self.endpoint}.") from exc

        return _parse_validation_result(body)


def _parse_validation_result(body: object) -> ValidationResult:
    if not isinstance(body, dict):
        raise RuntimeError("Validator returned an invalid response payload.")

    missing_fields = [
        field
        for field in ("valid", "summary", "outcomes", "error_count", "warning_count")
        if field not in body
    ]
    if missing_fields:
        raise RuntimeError(
            "Validator response is missing required fields: " + ", ".join(missing_fields) + "."
        )

    outcomes_payload = body["outcomes"]
    if not isinstance(outcomes_payload, list):
        raise RuntimeError("Validator response field 'outcomes' must be a list.")

    outcomes: list[ValidationOutcome] = []
    for index, item in enumerate(outcomes_payload):
        if not isinstance(item, dict):
            raise RuntimeError(f"Validator outcome at index {index} must be an object.")
        missing_outcome_fields = [field for field in ("rule_id", "passed", "message") if field not in item]
        if missing_outcome_fields:
            raise RuntimeError(
                "Validator outcome is missing required fields: "
                + ", ".join(missing_outcome_fields)
                + "."
            )
        details = item.get("details", {})
        if not isinstance(details, dict):
            raise RuntimeError("Validator outcome field 'details' must be an object when present.")
        outcomes.append(
            ValidationOutcome(
                rule_id=str(item["rule_id"]),
                passed=bool(item["passed"]),
                severity=str(item.get("severity", "error")),
                message=str(item["message"]),
                details=details,
            )
        )

    return ValidationResult(
        valid=bool(body["valid"]),
        summary=str(body["summary"]),
        outcomes=outcomes,
        error_count=int(body["error_count"]),
        warning_count=int(body["warning_count"]),
    )
