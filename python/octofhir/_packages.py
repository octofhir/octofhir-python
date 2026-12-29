"""Local FHIR npm packages. Never extract archives or fetch dependencies."""

import gzip
import json
import tarfile
from collections.abc import Iterator
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO

_MAX_FILE = 32 << 20
_MAX_TOTAL = 256 << 20
_RELEASES = {"R4": "4.0.", "R4B": "4.3.", "R5": "5.0.", "R6": "6.0."}


def _release(version: str, values: list[str], source: str) -> None:
    if (
        not isinstance(values, list)
        or not all(isinstance(v, str) for v in values)
        or version not in _RELEASES
        or not any(v == version or v.startswith(_RELEASES[version]) for v in values)
    ):
        raise ValueError(f"{source} does not target {version}")


def definition(value: Any, version: str) -> dict[str, Any]:
    if isinstance(value, (str, bytes)):
        value = json.loads(value)
    if (
        not isinstance(value, dict)
        or value.get("resourceType") != "StructureDefinition"
    ):
        raise ValueError("Expected a StructureDefinition")
    if "fhirVersion" in value:
        _release(version, [value["fhirVersion"]], value.get("url", "Profile"))
    return value


def _read(file: BinaryIO, size: int) -> bytes:
    if not 0 <= size <= _MAX_FILE:
        raise ValueError("FHIR package entry exceeds 32 MiB")
    data = file.read(size + 1)
    if len(data) != size:
        raise ValueError("Unexpected FHIR package entry size")
    return data


class _LimitedReader:
    def __init__(self, stream: BinaryIO):
        self.stream = stream
        self.left = _MAX_TOTAL

    def read(self, size: int = -1) -> bytes:
        data = self.stream.read(
            min(self.left + 1, size if size >= 0 else self.left + 1)
        )
        self.left -= len(data)
        if self.left < 0:
            raise ValueError("FHIR archive exceeds 256 MiB uncompressed")
        return data


def _entries(path: Path) -> Iterator[tuple[str, bytes]]:
    if path.is_dir():
        folder = path if (path / "package.json").is_file() else path / "package"
        if folder.is_symlink() or not (folder / "package.json").is_file():
            raise ValueError(f"Missing package.json in {path}")
        total = 0
        for item in sorted(folder.glob("*.json")):
            if item.name.startswith("."):
                continue
            if item.is_symlink() or not item.is_file():
                raise ValueError(f"Expected regular file at {item}")
            size = item.stat().st_size
            total += size
            if total > _MAX_TOTAL:
                raise ValueError("FHIR package exceeds 256 MiB")
            with item.open("rb") as file:
                yield item.name, _read(file, size)
        return
    with (
        gzip.open(path, "rb") as raw,
        tarfile.open(fileobj=_LimitedReader(raw), mode="r|") as archive,
    ):
        for entry in archive:
            name = PurePosixPath(entry.name)
            if (
                name.is_absolute()
                or ".." in name.parts
                or entry.issym()
                or entry.islnk()
            ):
                raise ValueError("Unsafe FHIR archive entry")
            if (
                name.parent != PurePosixPath("package")
                or name.suffix != ".json"
                or name.name.startswith(".")
            ):
                continue
            if not entry.isfile():
                raise ValueError("Expected a regular FHIR archive entry")
            with archive.extractfile(entry) as file:
                yield name.name, _read(file, entry.size)


def load_package(path: Path, version: str) -> list[dict[str, Any]]:
    definitions = []
    seen = set()
    for name, data in _entries(path):
        if name in seen:
            raise ValueError(f"Duplicate entry {name} in {path}")
        seen.add(name)
        obj = json.loads(data)
        if name == "package.json":
            if (
                not isinstance(obj, dict)
                or not obj.get("name")
                or not obj.get("version")
            ):
                raise ValueError(f"Expected a package name and version in {path}")
            versions = obj.get("fhirVersions", obj.get("fhirVersion", []))
            if versions:
                _release(
                    version,
                    [versions] if isinstance(versions, str) else versions,
                    str(path),
                )
        elif (
            isinstance(obj, dict)
            and obj.get("resourceType") == "StructureDefinition"
            and obj.get("derivation") == "constraint"
        ):
            definitions.append(definition(obj, version))
    if "package.json" not in seen or not definitions:
        raise ValueError(
            f"Expected package.json and constraint StructureDefinitions in {path}"
        )
    return definitions
