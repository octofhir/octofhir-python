"""Offline FHIR queries and validation."""

import asyncio
from collections.abc import AsyncIterable, AsyncIterator, Iterable, Iterator
from dataclasses import dataclass
from itertools import islice
from pathlib import Path
from typing import Any, Literal, Protocol

from ._native import Engine as _Engine
from ._packages import definition, load_package

__all__ = ["AsyncFhir", "Fhir", "ValidationResult"]

Version = Literal["R4", "R4B", "R5", "R6"]
Wire = dict[str, Any] | str | bytes


class FhirModel(Protocol):
    """Structural interface for Inkgen and Pydantic v2 models."""

    def model_dump(self, **kwargs: Any) -> dict[str, Any]: ...


Resource = Wire | FhirModel


def _wire(resource: Resource) -> Wire:
    if isinstance(resource, (bytes, str, dict)):
        return resource
    if callable(getattr(resource, "model_dump", None)):
        return resource.model_dump(mode="json", by_alias=True, exclude_none=True)
    raise TypeError("Expected a dict, JSON, or an Inkgen/Pydantic v2 model")


@dataclass(frozen=True, slots=True)
class ValidationResult:
    """Truthiness reflects valid. Diagnostics may contain input values."""

    valid: bool
    errors: list[dict[str, Any]]
    warnings: list[dict[str, Any]]

    def __bool__(self) -> bool:
        return self.valid


def _report(raw: dict[str, Any]) -> ValidationResult:
    return ValidationResult(raw["valid"], raw["errors"], raw.get("warnings", []))


class Fhir:
    """Reuse one immutable set of schemas per release."""

    def __init__(
        self,
        version: Version = "R4",
        *,
        profiles: Iterable[Resource] = (),
        packages: Iterable[str | Path] = (),
    ):
        definitions = [definition(_wire(item), version) for item in profiles]
        for path in packages:
            definitions.extend(load_package(Path(path), version))
        self._engine = _Engine(version, definitions)

    def evaluate(self, expression: str, resource: Resource) -> list[Any]:
        """Return a FHIRPath collection."""
        return self._engine.evaluate(expression, _wire(resource))

    def validate(
        self, resource: Resource, *, profile: str | None = None
    ) -> ValidationResult:
        """Validate against the base schema or an explicitly selected profile."""
        return _report(self._engine.validate(_wire(resource), profile))

    def iter_validate(
        self,
        resources: Iterable[Resource],
        *,
        profile: str | None = None,
        batch_size: int = 128,
    ) -> Iterator[ValidationResult]:
        """Consume at most one batch of inputs at a time in input order."""
        if batch_size < 1:
            raise ValueError("batch_size must be positive")
        inputs = map(_wire, resources)
        while chunk := list(islice(inputs, batch_size)):
            for report in self._engine.validate_many(chunk, profile):
                yield _report(report)

    def validate_many(
        self,
        resources: Iterable[Resource],
        *,
        profile: str | None = None,
        batch_size: int = 128,
    ) -> list[ValidationResult]:
        return list(
            self.iter_validate(resources, profile=profile, batch_size=batch_size)
        )


class AsyncFhir:
    """Run complete calls in the asyncio executor, including input conversion."""

    def __init__(self, engine: Fhir):
        self._engine = engine

    @classmethod
    async def create(
        cls,
        version: Version = "R4",
        *,
        profiles: Iterable[Resource] = (),
        packages: Iterable[str | Path] = (),
    ) -> "AsyncFhir":
        return cls(
            await asyncio.to_thread(Fhir, version, profiles=profiles, packages=packages)
        )

    async def evaluate(self, expression: str, resource: Resource) -> list[Any]:
        return await asyncio.to_thread(self._engine.evaluate, expression, resource)

    async def validate(
        self, resource: Resource, *, profile: str | None = None
    ) -> ValidationResult:
        return await asyncio.to_thread(self._engine.validate, resource, profile=profile)

    async def iter_validate(
        self,
        resources: Iterable[Resource] | AsyncIterable[Resource],
        *,
        profile: str | None = None,
        batch_size: int = 128,
    ) -> AsyncIterator[ValidationResult]:
        """Pull a chunk only after the previous results have been consumed."""
        if batch_size < 1:
            raise ValueError("batch_size must be positive")
        if isinstance(resources, AsyncIterable):
            chunk: list[Resource] = []
            async for item in resources:
                chunk.append(item)
                if len(chunk) == batch_size:
                    for report in await asyncio.to_thread(
                        self._engine.validate_many,
                        chunk,
                        profile=profile,
                        batch_size=batch_size,
                    ):
                        yield report
                    chunk.clear()
            if chunk:
                for report in await asyncio.to_thread(
                    self._engine.validate_many,
                    chunk,
                    profile=profile,
                    batch_size=batch_size,
                ):
                    yield report
        else:
            # Pull synchronous generators on a worker, never on the event loop.
            results = self._engine.iter_validate(
                resources, profile=profile, batch_size=batch_size
            )
            while reports := await asyncio.to_thread(list, islice(results, batch_size)):
                for report in reports:
                    yield report

    async def validate_many(
        self,
        resources: Iterable[Resource] | AsyncIterable[Resource],
        *,
        profile: str | None = None,
        batch_size: int = 128,
    ) -> list[ValidationResult]:
        return [
            report
            async for report in self.iter_validate(
                resources, profile=profile, batch_size=batch_size
            )
        ]
