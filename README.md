# OctoFHIR for Python

Query and validate FHIR resources, run FML transformations and convert UCUM
units locally. The Python SDK uses the OctoFHIR Rust engines.

**Release candidate 0.1.0rc1.** No PyPI release yet. For a source install,
use CPython 3.10+ (standard GIL build), stable Rust and a native linker.

```sh
python -m pip install "git+https://github.com/octofhir/octofhir-python.git"
# Optional registry downloads and package cache
python -m pip install "git+https://github.com/octofhir/octofhir-python.git#subdirectory=canonical"
```

For a local directory of built wheels, use
`python -m pip install --no-index --find-links dist "octofhir[canonical]==0.1.0rc1"`.
The standalone `octofhir` wheel includes all offline engines and local IG
loading. The `canonical` extra adds the registry client and SQLite cache.

## Query and validate a Patient

```python
from octofhir import Fhir

fhir = Fhir("R4")
patient = {"resourceType": "Patient", "name": [{"given": ["Ada", "May"]}]}
assert fhir.evaluate("name.given.first()", patient) == ["Ada"]
assert fhir.validate(patient).valid

report = fhir.validate({**patient, "active": "yes"})
assert not report.valid
for error in report.errors:
    print(error["path"], error.get("message"))
```

## Check a FHIRPath invariant

An Observation cannot have both a value and a reason for its absence.
With the same `fhir` instance, inspect the constraint key to identify this error.

```python
observation = {
    "resourceType": "Observation",
    "status": "final",
    "code": {"text": "Temperature"},
    "valueQuantity": {"value": 37, "unit": "Cel"},
    "dataAbsentReason": {"text": "Unknown"},
}
report = fhir.validate(observation)
assert any(e.get("constraint-key") == "obs-6" for e in report.errors)
```

## Parse once for repeated work

```python
from octofhir import Fhir

engine = Fhir("R4")
patient = {"resourceType": "Patient", "name": [{"given": ["Ada"]}]}
snapshot = engine.parse(patient)
patient["name"].clear()
assert engine.evaluate("name.given", snapshot) == ["Ada"]
assert engine.validate(snapshot).valid
assert all(engine.validate_many([snapshot, snapshot]))
```

`parse` takes an immutable snapshot of a dict, Inkgen model, JSON string or
UTF-8 bytes. You can share a `ParsedResource` across threads and between
`Fhir` and `AsyncFhir`. The first query builds a second, FHIRPath-specific
representation. Subsequent queries for that release reuse it. A different
release rebuilds the query input with its own metadata. Validation shares the
original JSON tree. Keep raw inputs for one-off calls and release snapshots
when done to free both representations.

## Map a Patient with FML

Compile one [FHIR Mapping Language](https://github.com/octofhir/fml-rs) map and reuse it.
The expression in `where` runs through FHIRPath. The map keeps work email addresses.

```python
from octofhir import Fhir, fml

source = """
map "https://example.org/StructureMap/Contact" = "Contact"
uses "http://hl7.org/fhir/StructureDefinition/Patient" alias Patient as source
uses "http://hl7.org/fhir/StructureDefinition/Patient" alias Patient as target

group Main(source src : Patient, target tgt : Patient) {
  src.id as v -> tgt.id = v;
  src.telecom as t where (t.system = 'email' and t.use = 'work') -> tgt.telecom = t;
}
"""
assert not [d for d in fml.check(source) if d["severity"] == "error"]
mapping = fml.Mapping(source, version="R4")
engine = Fhir()
contact = engine.parse({
    "resourceType": "Patient", "id": "p1",
    "telecom": [{"system": "email", "use": "work", "value": "ada@example.org"}],
})
result = mapping.transform(contact)
assert result.target["telecom"][0]["value"] == "ada@example.org"
assert engine.validate(result.target).valid
```

Call `await mapping.transform_async(contact)` in asyncio. Results include
`target`, `warnings`, `log` and separately created resources in `produced`.
Validation is explicit. `mapping.structure_map()` exports a StructureMap.
Checking uses the embedded definitions for the chosen release. This API
executes standalone maps without external imports or terminology services.

## Convert UCUM units

```python
from octofhir import ucum

assert ucum.validate("mg/dL")
assert ucum.comparable("mg", "g")
assert ucum.convert(500, "mg", "g") == 0.5
converter = ucum.Converter("mg", "g")
assert converter.convert_many([250, 500, 1000]) == [0.25, 0.5, 1.0]
```

Unit codes are case-sensitive. Conversion uses floating-point numbers.
Invalid codes, incompatible dimensions and non-finite inputs raise `ValueError`
during conversion. A converter can be reused after a failed call.

## Install an implementation guide

This section requires the optional `octofhir-canonical` backend. Installation is the explicit network step. [Canonical Manager](https://github.com/octofhir/canonical-manager-rs)
resolves dependencies and stores packages locally. Use a trusted registry
and an exact version. The default cache is `~/.cache/octofhir`.

```py
from octofhir import Fhir, PackageManager

manager = PackageManager(cache_dir=".my-fhir-cache")
guide = manager.install("hl7.fhir.us.core", "6.1.0")
engine = Fhir("R4", packages=[guide])
url = "http://hl7.org/fhir/us/core/StructureDefinition/us-core-patient"
assert not engine.validate({"resourceType": "Patient"}, profile=url).valid
```

`install` returns the requested package directory. Use
`await manager.install_async(name, version)` in asyncio. Both support
`offline=True` to materialize a cached package without contacting a registry.
A cache miss raises `FileNotFoundError`. To activate a parent profile from
a dependency, retrieve its directory with `offline=True` and pass both paths
to `Fhir(packages=[guide, parent])`. Only explicitly supplied directories
are loaded into the validator. Reuse one manager per cache and separate
caches for different registry sources. Pass `registry="https://..."` for a
custom npm-compatible registry.

## Validate against a local profile

The [example IG](examples/ig) requires a birth date. Run this example from
the repository root. Pass the package directory, its parent containing
`package/`, or a FHIR npm `.tgz` with `package/package.json`.

```python
from octofhir import Fhir

profile = "https://example.org/StructureDefinition/PatientWithBirthDate"
fhir = Fhir("R4", packages=["examples/ig"])
records = [
    {"resourceType": "Patient"},
    {"resourceType": "Patient", "birthDate": "2000-01-01"},
]
assert fhir.validate(records[0]).valid
reports = fhir.validate_many(records, profile=profile)
assert [r.valid for r in reports] == [False, True]
```

Use `Fhir(profiles=[definition])` for individual constraint StructureDefinitions.
Select a profile by its canonical URL or `url|version`. Omit `profile` for base
validation, even if the resource declares `meta.profile`. Each engine accepts
one definition per canonical URL. Use separate engines to compare IG versions.

Pass dependencies as additional local packages. The loader reads constraint
StructureDefinitions from top-level JSON files. It does not install dependencies,
load terminology, or infer a complete IG validation environment. Missing parents
in the selected profile's inheritance chain raise `ValueError`. Unrelated
profiles in the same package can still be used. Use trusted local packages.
Limits are 32 MiB per JSON entry and 256 MiB per package (uncompressed archive
or total JSON size for directories).

## Streams and asyncio

`validate_many` returns a list in input order. `iter_validate` bounds the input
and result buffers to roughly one chunk. The default chunk size is 128.
Each chunk reuses a prepared plan for each distinct root. Invalid FHIR resources
produce reports. Malformed inputs raise and interrupt the current chunk.

```python
import asyncio
from octofhir import AsyncFhir

async def main():
    engine = await AsyncFhir.create("R4", packages=["examples/ig"])
    async for report in engine.iter_validate(records, profile=profile, batch_size=2):
        print(report.valid)

asyncio.run(main())
```

You can also wrap an existing instance with `AsyncFhir(fhir)`. Await
`evaluate`, `validate` or `validate_many`. Both batch APIs accept synchronous
and asynchronous iterables. Use `await engine.parse(record)` for repeated
work. Native Tokio futures drive package installation, parsing, evaluation
and validation. File reads, synchronous Python iterators and model serialization
run on blocking workers. Cancelling a caller stops scheduling further chunks.
A running CPU-bound operation or a blocking callback may finish before
cancellation takes effect. Avoid mutating inputs while work is in flight.

## Inkgen models

[Inkgen](https://github.com/octofhir/inkgen) generates a separate typed Python
package using Pydantic v2. After generating R4 models with `inkgen generate python`
and adding the generated directory to your Python path, pass a model directly.

```py
from fhir import Patient
from octofhir import Fhir

patient = Patient(active=False, birth_date="2000-01-01")
assert Fhir().evaluate("birthDate", patient) == ["2000-01-01"]
```

The adapter calls `model_dump(mode="json", by_alias=True, exclude_none=True)`.
Only users of generated models need Pydantic. Plain dictionaries go directly
into Rust without an intermediate JSON string. The binding still owns a Rust
value tree and copies its strings.

## API and scope

- Reuse `Fhir()` for R4 or select `"R4B"`, `"R5"` or `"R6"` (preview).
  Native evaluation and validation release the GIL after input conversion.
- Pass a dictionary, JSON string or UTF-8 JSON bytes. Bytes avoid encoding a
  dictionary if JSON is already available. Use JSON-compatible values and string keys.
- `evaluate(expression, resource)` returns a list, including `[]` for an empty collection.
- `validate(resource)` returns a `ValidationResult` with `valid`, `errors` and
  `warnings`. A report is truthy when valid. Diagnostics may include input data.
- Malformed JSON, unknown resource types in validation and invalid expression
  syntax raise `ValueError`. A known resource with invalid fields returns a report.

Validation covers embedded schemas, local constraints and supported invariants.
Remote reference resolution and terminology services are outside this preview. See the [validation coverage and limitations](https://github.com/octofhir/fhirschema-rs/blob/main/docs/OFFICIAL_VALIDATION.md).

## Development

This repository builds one PyO3 extension with maturin. Cargo pins the released
Rust libraries. Neither Rust repository needs Python to build or test.

```sh
python -m venv .venv
source .venv/bin/activate
python -m pip install 'maturin>=1.10,<2'
maturin develop
# Optional backend
maturin develop --manifest-path canonical/Cargo.toml
python -m unittest discover -s tests -v
```

Use `maturin build --release` for an optimized wheel.
The bindings are dual licensed under [MIT](LICENSE-MIT) or [Apache 2.0](LICENSE-APACHE).
