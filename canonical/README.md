# OctoFHIR Canonical Manager

Optional native backend for the [OctoFHIR Python SDK](https://github.com/octofhir/octofhir-python).
Install both packages with `python -m pip install "octofhir[canonical]"` and
use `from octofhir import PackageManager`. This backend adds a registry client
and a local SQLite cache. Offline resource validation does not require it.

Dual licensed under MIT or Apache-2.0.
