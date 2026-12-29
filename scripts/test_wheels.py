"""Install a local release candidate and exercise both dependency sets."""

import os
import subprocess
import sys
import tempfile
import venv
from pathlib import Path


def check(folder: Path, extra: bool) -> None:
    spec = "octofhir[canonical]" if extra else "octofhir"
    print(f"Testing {spec} on {sys.version}", flush=True)
    with tempfile.TemporaryDirectory() as tmp:
        venv.create(tmp, with_pip=True, symlinks=os.name != "nt")
        python = Path(tmp) / ("Scripts/python.exe" if os.name == "nt" else "bin/python")

        def run(*args: str):
            subprocess.run([str(python), "-I", *args], check=True)

        run(
            "-m",
            "pip",
            "install",
            "--no-index",
            "--find-links",
            str(folder),
            "--only-binary=:all:",
            "--pre",
            spec,
        )
        run("-m", "pip", "check")
        run(
            "-c",
            "from importlib.util import find_spec; import octofhir; "
            f"assert (find_spec('octofhir_canonical') is not None) == {extra}",
        )
        run("-m", "unittest", "discover", "-s", "tests", "-v")


if __name__ == "__main__":
    for enabled in (False, True):
        check(Path(sys.argv[1]).resolve(), enabled)
