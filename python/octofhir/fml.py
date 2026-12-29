"""Compile and reuse FHIR Mapping Language rules with embedded FHIRPath."""

from dataclasses import dataclass
from typing import Any

from . import Resource, Version, _wire, _worker
from ._native import CompiledMap, fml_check


@dataclass(frozen=True, slots=True)
class TransformResult:
    target: dict[str, Any]
    warnings: list[str]
    log: list[str]
    produced: list[dict[str, Any]]


def check(source: str, version: Version = "R4") -> list[dict[str, Any]]:
    """Return syntax and type diagnostics. Offsets count UTF-8 bytes."""
    return fml_check(source, version)


class Mapping:
    """Compile FML once. Each call produces an independent result."""

    def __init__(self, source: str, version: Version = "R4"):
        self._map = CompiledMap(source, version)

    def structure_map(self) -> dict[str, Any]:
        """Export a StructureMap in R4 form for R4/R4B, R5 form otherwise."""
        return self._map.structure_map()

    def transform(self, resource: Resource) -> TransformResult:
        """Execute the map without validating its output."""
        return TransformResult(**self._map.transform(_wire(resource)))

    async def transform_async(self, resource: Resource) -> TransformResult:
        """Run the mapping on a Tokio blocking worker."""
        return await _worker(self.transform, resource)
