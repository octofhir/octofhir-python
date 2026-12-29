import asyncio
import io
import json
import tarfile
import tempfile
import threading
import unittest
from pathlib import Path

from octofhir import AsyncFhir, Fhir

IG = Path(__file__).resolve().parents[1] / "examples/ig"
SD = json.loads(next(IG.glob("StructureDefinition*.json")).read_bytes())
URL = SD["url"]
PATIENT = {"resourceType": "Patient"}
DATED = {**PATIENT, "birthDate": "2000-01-01"}


class TestProfiles(unittest.TestCase):
    def test_isolation_and_versions(self):
        f = Fhir(profiles=[SD])
        self.assertTrue(f.validate(PATIENT))
        self.assertFalse(f.validate(PATIENT, profile=URL))
        self.assertTrue(f.validate(DATED, profile=URL + "|1.0.0"))
        self.assertFalse(f.validate({**DATED, "active": "wrong"}, profile=URL))
        with self.assertRaises(ValueError):
            Fhir().validate(DATED, profile=URL)
        with self.assertRaises(ValueError):
            f.validate(DATED, profile=URL + "|2.0.0")
        with self.assertRaises(ValueError):
            f.validate({"resourceType": "Observation"}, profile=URL)

    def test_derived_inherits_all_constraints(self):
        child = {
            **SD,
            "url": URL + "-active",
            "baseDefinition": URL + "|1.0.0",
            "differential": {
                "element": [
                    {"id": "Patient", "path": "Patient"},
                    {"id": "Patient.active", "path": "Patient.active", "min": 1},
                ]
            },
        }
        f = Fhir(profiles=[child, SD])
        self.assertEqual(
            [
                r.valid
                for r in f.validate_many(
                    [DATED, {**PATIENT, "active": False}, {**DATED, "active": False}],
                    profile=child["url"],
                )
            ],
            [False, False, True],
        )

    def test_invariants_stay_enabled_with_ig(self):
        f = Fhir(packages=[IG])
        report = f.validate_many(
            [
                {
                    "resourceType": "Observation",
                    "status": "final",
                    "code": {"text": "Temperature"},
                    "valueQuantity": {"value": 37},
                    "dataAbsentReason": {"text": "Unknown"},
                }
            ]
        )[0]
        self.assertIn("obs-6", [issue.get("constraint-key") for issue in report.errors])

    def test_fail_closed(self):
        for definitions in (
            [SD, SD],
            [{**SD, "baseDefinition": URL}],
            [{**SD, "fhirVersion": "5.0.0"}],
        ):
            with self.assertRaises(ValueError):
                Fhir(profiles=definitions)
        with self.assertRaises(ValueError):
            Fhir("R5", packages=[IG])

    def test_missing_dependency_only_blocks_derived_profile(self):
        dependent = {**SD, "url": URL + "-child", "baseDefinition": URL + "-missing"}
        f = Fhir(profiles=[dependent, SD])
        self.assertTrue(f.validate(DATED, profile=URL))
        with self.assertRaisesRegex(ValueError, "Missing base"):
            f.validate(DATED, profile=dependent["url"])

    def test_directory_and_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "ig.tgz"
            with tarfile.open(archive, "w:gz") as tar:
                tar.add(IG, arcname="package")
            for p in [IG, archive]:
                f = Fhir(packages=[p])
                reports = f.validate_many([PATIENT, DATED], profile=URL)
                self.assertEqual([r.valid for r in reports], [False, True])
            with tarfile.open(archive, "w:gz") as tar:
                tar.add(IG, arcname="package")
                tar.addfile(tarfile.TarInfo("../escape"), io.BytesIO())
            with self.assertRaises(ValueError):
                Fhir(packages=[archive])

    def test_mixed_stream(self):
        f = Fhir()
        items = [
            PATIENT,
            {"resourceType": "Observation"},
            b'{"resourceType":"Patient"}',
            {**PATIENT, "active": 12},
            DATED,
        ]
        self.assertEqual(
            f.validate_many(iter(items), batch_size=3),
            [f.validate(item) for item in items],
        )
        self.assertEqual(f.validate_many([]), [])
        with self.assertRaises(ValueError):
            f.validate_many(items, batch_size=0)
        source = iter(items)
        stream = f.iter_validate(source, batch_size=2)
        self.assertTrue(next(stream))
        self.assertEqual(next(source), items[2])

    def test_direct_conversion(self):
        f = Fhir()
        name = {"given": ["Zoë", "李"]}
        self.assertEqual(
            f.evaluate("name.given", {**PATIENT, "name": [name, name]}),
            ["Zoë", "李"] * 2,
        )
        circular = {}
        circular["self"] = circular
        with self.assertRaises(ValueError):
            f.validate(circular)
        with self.assertRaises(TypeError):
            f.validate({**PATIENT, "active": object()})
        with self.assertRaises(ValueError):
            f.validate({**PATIENT, "a": float("inf")})


class TestAsync(unittest.IsolatedAsyncioTestCase):
    async def test_worker(self):
        f = await AsyncFhir.create(packages=[IG])
        main = threading.get_ident()

        def records():
            self.assertNotEqual(threading.get_ident(), main)
            yield from [DATED, PATIENT]

        reports, names, single = await asyncio.gather(
            f.validate_many(records(), profile=URL),
            f.evaluate("birthDate", DATED),
            f.validate(PATIENT, profile=URL),
        )
        self.assertEqual([r.valid for r in reports], [True, False])
        self.assertFalse(single)
        self.assertEqual(names, ["2000-01-01"])

    async def test_async_input_backpressure(self):
        consumed = []

        async def source():
            for item in [PATIENT, DATED, PATIENT]:
                consumed.append(item)
                await asyncio.sleep(0)
                yield item

        engine = AsyncFhir(Fhir(profiles=[SD]))
        results = engine.iter_validate(source(), batch_size=2, profile=URL)
        self.assertFalse(await anext(results))
        self.assertEqual(len(consumed), 2)
        self.assertEqual([r.valid async for r in results], [True, False])
        with self.assertRaises(ValueError):
            await engine.validate_many([PATIENT], profile="missing")


class TestModels(unittest.TestCase):
    def test_model_wire_keys(self):
        class Patient:
            def model_dump(self, *, mode, by_alias, exclude_none):
                if (mode, by_alias, exclude_none) != ("json", True, True):
                    raise AssertionError("Expected FHIR wire names and omitted nulls")
                return DATED

        f = Fhir(profiles=[SD])
        self.assertTrue(f.validate(Patient(), profile=URL))
        self.assertEqual(f.evaluate("birthDate", Patient()), ["2000-01-01"])
