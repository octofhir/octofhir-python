"""Case-sensitive UCUM codes and unit conversion."""

from ._native import Converter
from ._native import ucum_comparable as comparable
from ._native import ucum_validate as validate

__all__ = ["Converter", "comparable", "convert", "validate"]


def convert(value: float, source: str, target: str) -> float:
    """Convert one value. Reuse Converter for multiple values."""
    return Converter(source, target).convert(value)
