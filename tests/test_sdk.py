import asyncio
import io
import json
import tarfile
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

from octofhir import AsyncFhir, Fhir, PackageManager, ParsedResource

HAS_MANAGER = find_spec("octofhir_canonical") is not None

IG = Path(__file__).resolve().parents[1] / "examples/ig"
SD = json.loads(next(IG.glob("StructureDefinition*.json")).read_bytes())
URL = SD["url"]
PATIENT = {"resourceType": "Patient", "birthDate": "2000-01-01"}


def package_root(test):
    # Run cleanup after the test frame releases its managers and the registry
    # shuts down. Windows cannot unlink an open SQLite database.
    directory = tempfile.TemporaryDirectory()
    test.addCleanup(directory.cleanup)
    return directory.name


def registry(test):
    files = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path not in files:
                self.send_error(404)
                return
            payload = files[self.path]
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header(
                "Content-Type",
                "application/octet-stream"
                if self.path.endswith("tgz")
                else "application/json",
            )
            self.end_headers()
            self.wfile.write(payload)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    base = f"http://127.0.0.1:{server.server_port}"
    for name in ("demo.child", "demo.parent"):
        manifest = {
            "name": name,
            "version": "1.0.0",
            "type": "fhir.ig",
            "fhirVersions": ["4.0.1"],
            "dependencies": {"demo.parent": "1.0.0"} if name == "demo.child" else {},
        }
        sd = (
            SD
            if name == "demo.parent"
            else {
                **SD,
                "url": URL + "-child",
                "id": "Child",
                "name": "Child",
                "baseDefinition": URL,
            }
        )
        out = io.BytesIO()
        with tarfile.open(fileobj=out, mode="w:gz") as archive:
            for filename, obj in [
                ("package.json", manifest),
                ("StructureDefinition-" + sd["id"] + ".json", sd),
            ]:
                data = json.dumps(obj).encode()
                entry = tarfile.TarInfo("package/" + filename)
                entry.size = len(data)
                archive.addfile(entry, io.BytesIO(data))
        files["/" + name + ".tgz"] = out.getvalue()
        info = {**manifest, "dist": {"tarball": base + "/" + name + ".tgz"}}
        files["/" + name] = json.dumps(
            {
                "name": name,
                "dist-tags": {"latest": "1.0.0"},
                "versions": {"1.0.0": info},
            }
        ).encode()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    test.addCleanup(server.server_close)
    test.addCleanup(server.shutdown)
    return base


class TestPackages(unittest.TestCase):
    @unittest.skipUnless(HAS_MANAGER, "requires canonical extra")
    def test_install(self):
        root = package_root(self)
        manager = PackageManager(root, registry=registry(self))
        with self.assertRaises(FileNotFoundError):
            manager.install("demo.child", "1.0.0", offline=True)
        child = manager.install("demo.child", "1.0.0")
        cached = PackageManager(root, registry="http://127.0.0.1:1")
        self.assertEqual(child, cached.install("demo.child", "1.0.0", offline=True))
        parent = cached.install("demo.parent", "1.0.0", offline=True)
        engine = Fhir(packages=[child, parent])
        self.assertTrue(engine.validate(PATIENT, profile=URL + "-child"))
        self.assertFalse(
            engine.validate({"resourceType": "Patient"}, profile=URL + "-child")
        )

    @unittest.skipUnless(HAS_MANAGER, "requires canonical extra")
    def test_invalid_specs(self):
        with tempfile.TemporaryDirectory() as root:
            manager = PackageManager(root)
            for name, version in [
                ("../demo", "1.0.0"),
                ("demo", "latest"),
                ("demo", "1"),
                ("demo", "^1.0"),
            ]:
                with self.assertRaises(ValueError):
                    manager.install(name, version, offline=True)

    @unittest.skipIf(HAS_MANAGER, "only for the standalone wheel")
    def test_missing_backend(self):
        with self.assertRaisesRegex(ImportError, r"octofhir\[canonical\]"):
            PackageManager()

    def test_snapshot(self):
        engine = Fhir(packages=[IG])
        source = dict(PATIENT)
        snap = engine.parse(source)
        self.assertIsInstance(snap, ParsedResource)
        self.assertIs(engine.parse(snap), snap)
        source.clear()
        self.assertEqual(engine.evaluate("birthDate", snap), ["2000-01-01"])
        self.assertTrue(engine.validate(snap, profile=URL))
        self.assertEqual(Fhir("R5").evaluate("birthDate", snap), ["2000-01-01"])
        self.assertEqual(engine.evaluate("birthDate", snap), ["2000-01-01"])
        self.assertTrue(all(engine.validate_many([snap, snap, PATIENT])))
        with self.assertRaises(ValueError):
            engine.parse("[]")


class TestNativeAsync(unittest.IsolatedAsyncioTestCase):
    async def test_native(self):
        with patch.object(
            asyncio.get_running_loop(), "run_in_executor", side_effect=AssertionError
        ):
            engine = await AsyncFhir.create(packages=[IG])
            snap = await engine.parse(json.dumps(PATIENT).encode())
            results = await asyncio.gather(
                *(engine.evaluate("birthDate", snap) for _ in range(20))
            )
            self.assertEqual(results, [["2000-01-01"]] * 20)
            self.assertTrue(await engine.validate(snap, profile=URL))
            self.assertTrue(
                all(await engine.validate_many([snap, PATIENT], batch_size=1))
            )
            with self.assertRaises(ValueError):
                await engine.evaluate("where(", snap)

    async def test_cancel_stream(self):
        event = asyncio.Event()
        consumed = []

        async def source():
            for i in range(10):
                consumed.append(i)
                yield PATIENT
                if i == 1:
                    event.set()
                    await asyncio.Event().wait()

        engine = await AsyncFhir.create()
        task = asyncio.create_task(engine.validate_many(source(), batch_size=2))
        await asyncio.wait_for(event.wait(), 5)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(consumed, [0, 1])
        self.assertTrue(await engine.validate(PATIENT))

    @unittest.skipUnless(HAS_MANAGER, "requires canonical extra")
    async def test_install_async(self):
        root = package_root(self)
        manager = PackageManager(root, registry=registry(self))
        path = await manager.install_async("demo.parent", "1.0.0")
        engine = await AsyncFhir.create(packages=[path])
        self.assertTrue(await engine.validate(PATIENT, profile=URL))
