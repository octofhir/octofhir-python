"""Offline FHIR queries and validation."""

from collections.abc import AsyncIterable, AsyncIterator, Iterable, Iterator
from contextvars import copy_context
from dataclasses import dataclass
from functools import partial
from itertools import islice
from pathlib import Path
from typing import Any, Literal, Protocol

from ._native import Engine as _Engine
from ._native import ParsedResource, blocking, parse_async
from ._packages import definition, load_package

__all__ = ["AsyncFhir", "Fhir", "PackageManager", "ParsedResource", "ValidationResult"]

Version = Literal["R4", "R4B", "R5", "R6"]
Wire = dict[str, Any] | str | bytes


class FhirModel(Protocol):
    """Structural interface for Inkgen and Pydantic v2 models."""

    def model_dump(self, **kwargs: Any) -> dict[str, Any]: ...


Resource = Wire | FhirModel | ParsedResource


def _wire(resource: Resource) -> Wire | ParsedResource:
    if isinstance(resource, (bytes, str, dict, ParsedResource)):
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


class PackageManager:
    """Install exact package versions with Canonical Manager in a dedicated cache."""

    def __init__(
        self, cache_dir: str | Path | None = None, *, registry: str | None = None
    ):
        try:
            from octofhir_canonical import Manager as _Manager
        except ModuleNotFoundError as exc:
            if exc.name != "octofhir_canonical":
                raise
            raise ImportError(
                'PackageManager requires the optional backend. Install "octofhir[canonical]".'
            ) from exc
        root = (
            Path(cache_dir)
            if cache_dir is not None
            else Path.home() / ".cache" / "octofhir"
        )
        self._manager = _Manager(root.expanduser().resolve(), registry)

    def install(self, name: str, version: str, *, offline: bool = False) -> Path:
        """Return a local package directory suitable for Fhir(packages=[path])."""
        return Path(self._manager.install(name, version, offline))

    async def install_async(
        self, name: str, version: str, *, offline: bool = False
    ) -> Path:
        return Path(await self._manager.install_async(name, version, offline))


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

    def parse(self, resource: Resource) -> ParsedResource:
        """Take an immutable snapshot for repeated queries and validation."""
        if isinstance(resource, ParsedResource):
            return resource
        return ParsedResource(_wire(resource))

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


async def _worker(fn, *args, **kwargs):
    return await blocking(partial(copy_context().run, partial(fn, *args, **kwargs)))


async def _async_wire(resource: Resource) -> Wire | ParsedResource:
    if isinstance(resource, (dict, str, bytes, ParsedResource)):
        return resource
    return await _worker(_wire, resource)


async def _chunks(resources, size):
    if type(resources) in (list, tuple):
        for i in range(0, len(resources), size):
            yield (
                resources[i : i + size]
                if type(resources) is list
                else list(resources[i : i + size])
            )
        return
    if isinstance(resources, AsyncIterable):
        chunk = []
        async for item in resources:
            chunk.append(item)
            if len(chunk) == size:
                yield chunk
                chunk = []
        if chunk:
            yield chunk
    else:
        source = await _worker(iter, resources)
        while chunk := await _worker(list, islice(source, size)):
            yield chunk


async def _wire_chunks(resources, size):
    async for chunk in _chunks(resources, size):
        # The chunk is private. Avoid a second list for native inputs.
        if not all(
            isinstance(item, (bytes, str, dict, ParsedResource)) for item in chunk
        ):
            chunk = await _worker(lambda batch: list(map(_wire, batch)), chunk)
        yield chunk


class AsyncFhir:
    """Asyncio facade over native Tokio futures."""

    def __init__(self, engine: Fhir):
        self._engine = engine._engine

    @classmethod
    async def create(
        cls,
        version: Version = "R4",
        *,
        profiles: Iterable[Resource] = (),
        packages: Iterable[str | Path] = (),
    ) -> "AsyncFhir":
        return cls(await _worker(Fhir, version, profiles=profiles, packages=packages))

    async def parse(self, resource: Resource) -> ParsedResource:
        if isinstance(resource, ParsedResource):
            return resource
        return await parse_async(await _async_wire(resource))

    async def evaluate(self, expression: str, resource: Resource) -> list[Any]:
        return await self._engine.evaluate_async(
            expression, await _async_wire(resource)
        )

    async def validate(
        self, resource: Resource, *, profile: str | None = None
    ) -> ValidationResult:
        return _report(
            await self._engine.validate_async(await _async_wire(resource), profile)
        )

    async def iter_validate(
        self,
        resources: Iterable[Resource] | AsyncIterable[Resource],
        *,
        profile: str | None = None,
        batch_size: int = 128,
    ) -> AsyncIterator[ValidationResult]:
        """Pull another chunk only after consuming the current one."""
        if batch_size < 1:
            raise ValueError("batch_size must be positive")
        async for chunk in _wire_chunks(resources, batch_size):
            raw = await self._engine.validate_many_async(chunk, profile)
            for report in raw:
                yield _report(report)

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
