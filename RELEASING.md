# Python release checklist

The SDK and the optional registry backend have separate distributions. Use the
same release number for both. The main package pins the backend exactly.

1. Update both Cargo manifests and lockfiles, the `canonical` extra in
   `pyproject.toml`, and the README examples. Cargo `0.1.0-rc.1` maps to
   Python `0.1.0rc1`. Change the pin before building the final `0.1.0`.
2. Confirm the Python bindings workflow passed for the intended commit.
   Run **Build PyPI candidates** against that commit's branch. It builds
   and tests the native wheels for Linux x86-64, macOS ARM64 and Windows
   x86-64. The Linux job also creates both source archives. The workflow
   has read-only repository permissions and no publishing step.
3. Download all three artifacts into a clean directory. Check there are six
   wheels and two source archives, all from the same commit and version.
   Verify the Linux wheels have manylinux tags. Check the archives include
   both license texts and each package's Cargo.lock.
4. Verify access to both PyPI project names and configure the publishing
   identity for each. For the first release, confirm the project descriptions,
   supported platforms and preview status before uploading.
5. Publish the optional backend first. Verify the exact version is installable
   before publishing the SDK. Then repeat the standalone and extra installation
   tests against the index from fresh virtual environments.

## Local rehearsal

From the checkout root on macOS or Linux, with Rust, Python, maturin and
twine installed, use a new output directory for each rehearsal.

```sh
out=$(mktemp -d)
for manifest in Cargo.toml canonical/Cargo.toml; do
  maturin build --locked --release -i python --manifest-path "$manifest" --out "$out"
  maturin sdist --manifest-path "$manifest" --out "$out"
done
python -m twine check --strict "$out"/*
python scripts/test_wheels.py "$out"
```

The script installs from local wheels only. It tests the base SDK in a clean
environment and repeats in another using the `canonical` extra. The registry
tests use a temporary loopback server. Use the workflow artifacts for distribution.

## Trusted Publishing

Register both projects on PyPI with GitHub owner `octofhir`, repository
`octofhir-python`, workflow `publish.yml` and environment `pypi`. Restrict
the GitHub environment to the `main` branch.

On main, dispatch **Publish verified Python packages** with the candidate
run ID and exact Python version. Leave the dry run enabled first. Review the
eight checksums, then dispatch again with the same inputs and dry run disabled.
Only the publish job can request OIDC tokens. It compares the Linux backend
wheel from PyPI with the candidate before releasing the SDK. If retrying a
partial release, use the original candidate run and verify all PyPI hashes.
