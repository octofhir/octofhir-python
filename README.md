# OctoFHIR for Python

Query FHIR JSON with [FHIRPath](https://github.com/octofhir/fhirpath-rs) and
validate resources with [FHIRSchema](https://github.com/octofhir/fhirschema-rs).
Both run locally. The validator uses the same FHIRPath engine to check invariants.

**Development preview.** Build from source with CPython 3.10+ (standard GIL build),
stable Rust and a native linker. This project has no PyPI release yet.

```sh
python -m pip install "git+https://github.com/octofhir/octofhir-python.git"
```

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

## API and scope

- Reuse `Fhir()` for R4 or select `"R4B"`, `"R5"` or `"R6"` (preview).
  Calls are synchronous. Native evaluation and validation release the GIL.
- Pass a dictionary, JSON string or UTF-8 JSON bytes. Bytes avoid encoding a
  dictionary in Python. Use JSON-compatible values and string keys.
- `evaluate(expression, resource)` returns a list, including `[]` for an empty collection.
- `validate(resource)` returns a `ValidationResult` with `valid`, `errors` and
  `warnings`. A report is truthy when valid. Diagnostics may include input data.
- Malformed JSON, unknown resource types in validation and invalid expression
  syntax raise `ValueError`. A known resource with invalid fields returns a report.

Validation covers the embedded base schemas and supported invariants.
Custom implementation guides, remote reference resolution and terminology
services are outside this preview. See the [validation coverage and limitations](https://github.com/octofhir/fhirschema-rs/blob/main/docs/OFFICIAL_VALIDATION.md).

## Development

This repository builds one PyO3 extension with maturin. Cargo pins the released
Rust libraries. Neither Rust repository needs Python to build or test.

```sh
python -m venv .venv
source .venv/bin/activate
python -m pip install 'maturin>=1.10,<2'
maturin develop
python -m unittest discover -s tests -v
```

Use `maturin build --release` for an optimized wheel.
The bindings are dual licensed under [MIT](LICENSE-MIT) or [Apache 2.0](LICENSE-APACHE).
