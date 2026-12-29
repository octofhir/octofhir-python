import json
import unittest
from concurrent.futures import ThreadPoolExecutor

from octofhir import Fhir

PATIENT = {"resourceType": "Patient", "name": [{"given": ["Ada", "May"]}]}


class TestFhir(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fhir = Fhir()

    def test_collections(self):
        for data in (PATIENT, json.dumps(PATIENT), json.dumps(PATIENT).encode()):
            self.assertEqual(self.fhir.evaluate("name.given", data), ["Ada", "May"])
            self.assertEqual(self.fhir.evaluate("name.given.first()", data), ["Ada"])
            self.assertEqual(self.fhir.evaluate("birthDate", data), [])
            self.assertTrue(self.fhir.validate(data).valid)

    def test_embedded_releases(self):
        for version in ("R4", "R4B", "R5", "R6"):
            with self.subTest(version=version):
                fhir = Fhir(version)
                self.assertTrue(fhir.validate(PATIENT).valid)
                self.assertEqual(fhir.evaluate("name.given.count()", PATIENT), [2])

    def test_invalid_field(self):
        result = self.fhir.validate({**PATIENT, "active": "yes"})
        self.assertFalse(result.valid)
        self.assertFalse(result)
        self.assertTrue(any("active" in e["path"] for e in result.errors))
        self.assertTrue(self.fhir.validate({**PATIENT, "active": False}).valid)

    def test_invariant_and_reuse(self):
        measured = {"resourceType": "Observation", "status": "final",
                    "code": {"text": "Temperature"}, "valueQuantity": {"value": 37}}
        self.assertTrue(self.fhir.validate(measured).valid)
        result = self.fhir.validate({**measured, "dataAbsentReason": {"text": "Unknown"}})
        self.assertFalse(result.valid)
        self.assertFalse(result)
        self.assertIn("obs-6", [e.get("constraint-key") for e in result.errors])
        self.assertTrue(self.fhir.validate(measured).valid)

    def test_reject_invalid_inputs(self):
        with self.assertRaises(ValueError):
            Fhir("R42")
        with self.assertRaises(ValueError):
            self.fhir.evaluate("name.where(", PATIENT)
        for data in (b"{", "[]", {}, {"active": float("nan")}):
            with self.subTest(data=data), self.assertRaises(ValueError):
                self.fhir.validate(data)
        for kind in ("Unknown", "HumanName", "Resource", "DomainResource", "boolean"):
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                self.fhir.validate({"resourceType": kind})

    def test_concurrent_calls(self):
        def run(i):
            resource = {"resourceType": "Patient", "id": str(i)}
            return self.fhir.validate(resource).valid, self.fhir.evaluate("id", resource)
        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(list(pool.map(run, range(20))), [(True, [str(i)]) for i in range(20)])
