"""Offline FHIR queries and validation."""

import json
from dataclasses import dataclass
from typing import Any, Literal

from ._native import Engine as _Engine

__all__ = ["Fhir", "ValidationResult"]

Resource = dict[str, Any] | str | bytes


def _encode(resource: Resource) -> bytes:
    if isinstance(resource, bytes):
        return resource
    if isinstance(resource, str):
        return resource.encode()
    if isinstance(resource, dict):
        return json.dumps(resource, ensure_ascii=False, allow_nan=False).encode()
    raise TypeError("Expected a dict, JSON string or UTF-8 JSON bytes")


@dataclass(frozen=True)
class ValidationResult:
    """Truthiness reflects valid. Diagnostics may contain input values."""

    valid: bool
    errors: list[dict[str, Any]]
    warnings: list[dict[str, Any]]

    def __bool__(self) -> bool:
        return self.valid


class Fhir:
    """Reuse one instance per FHIR release across resources."""

    def __init__(self, version: Literal["R4", "R4B", "R5", "R6"] = "R4"):
        self._engine = _Engine(version)

    def evaluate(self, expression: str, resource: Resource) -> list[Any]:
        """Evaluate FHIRPath and return the result collection as a list."""
        return self._engine.evaluate(expression, _encode(resource))

    def validate(self, resource: Resource) -> ValidationResult:
        """Check the base resource schema and its supported FHIRPath invariants."""
        report = self._engine.validate(_encode(resource))
        return ValidationResult(report["valid"], report["errors"], report.get("warnings", []))
