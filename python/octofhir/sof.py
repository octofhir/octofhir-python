"""SQL on FHIR projections in memory and SQL generation."""

from collections.abc import AsyncIterable, AsyncIterator, Iterable, Iterator
from dataclasses import dataclass
from itertools import islice
from typing import Any, Literal

from . import Resource, _wire, _wire_chunks
from ._native import CompiledViewDefinition

Dialect = Literal["postgres", "duckdb"]


@dataclass(frozen=True, slots=True)
class ViewResult:
    columns: list[str]
    rows: list[dict[str, Any]]


class ViewDefinition:
    """Compile a reusable SQL on FHIR view. No database is required."""

    def __init__(self, definition: Resource):
        self._view = CompiledViewDefinition(_wire(definition))

    @property
    def columns(self) -> list[str]:
        return self._view.columns

    @property
    def resource_type(self) -> str:
        return self._view.resource_type

    def to_sql(
        self,
        dialect: Dialect = "postgres",
        *,
        table: str | None = None,
        schema: str | None = None,
        resource_column: str = "resource",
        status_column: str | None = None,
    ) -> str:
        """Generate a SELECT over JSONB (PostgreSQL) or JSON (DuckDB).

        The default source is the lowercased resource type. Pass separate
        identifiers, never SQL fragments. A status column filters rows with
        the predicate status <> 'deleted', excluding NULL statuses too.
        """
        return self._view.to_sql(dialect, table, schema, resource_column, status_column)

    def to_ddl(self, table: str, dialect: Dialect = "postgres") -> str:
        """Generate CREATE TABLE for the projected columns in the current schema."""
        return self._view.to_ddl(table, dialect)

    def iter_rows(
        self, resources: Iterable[Resource], *, batch_size: int = 256
    ) -> Iterator[dict[str, Any]]:
        """Read up to batch_size resources before yielding the resulting rows."""
        if batch_size < 1:
            raise ValueError("batch_size must be positive")
        inputs = map(_wire, resources)
        while chunk := list(islice(inputs, batch_size)):
            yield from self._view.run(chunk)

    def run(
        self, resources: Iterable[Resource], *, batch_size: int = 256
    ) -> ViewResult:
        """Collect all rows in input order. Other resource types are skipped."""
        return ViewResult(
            self.columns, list(self.iter_rows(resources, batch_size=batch_size))
        )

    async def iter_rows_async(
        self,
        resources: Iterable[Resource] | AsyncIterable[Resource],
        *,
        batch_size: int = 256,
    ) -> AsyncIterator[dict[str, Any]]:
        """Fetch a new input batch only after consuming the previous rows."""
        if batch_size < 1:
            raise ValueError("batch_size must be positive")
        async for chunk in _wire_chunks(resources, batch_size):
            for row in await self._view.run_async(chunk):
                yield row

    async def run_async(
        self,
        resources: Iterable[Resource] | AsyncIterable[Resource],
        *,
        batch_size: int = 256,
    ) -> ViewResult:
        rows = [
            row async for row in self.iter_rows_async(resources, batch_size=batch_size)
        ]
        return ViewResult(self.columns, rows)
