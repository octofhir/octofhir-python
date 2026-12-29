import unittest

from octofhir import Fhir, fml, ucum

MAP = """
map "https://example.org/StructureMap/Contact" = "Contact"
uses "http://hl7.org/fhir/StructureDefinition/Patient" alias Patient as source
uses "http://hl7.org/fhir/StructureDefinition/Patient" alias Patient as target

group Main(source src : Patient, target tgt : Patient) {
  src.id as v -> tgt.id = v;
  src.telecom as t where (t.system = 'email' and t.use = 'work') -> tgt.telecom = t;
}
"""
PATIENT = {
    "resourceType": "Patient",
    "id": "p1",
    "telecom": [
        {"system": "phone", "use": "work", "value": "555-0100"},
        {"system": "email", "use": "work", "value": "ada@example.org"},
    ],
}


class TestMapping(unittest.TestCase):
    def test_mapping(self):
        self.assertEqual([d for d in fml.check(MAP) if d["severity"] == "error"], [])
        mapper = fml.Mapping(MAP)
        self.assertEqual(mapper.structure_map()["resourceType"], "StructureMap")
        engine = Fhir()
        result = mapper.transform(engine.parse(PATIENT))
        self.assertEqual(result.target, {**PATIENT, "telecom": [PATIENT["telecom"][1]]})
        self.assertTrue(engine.validate(result.target))
        self.assertFalse(result.warnings)
        self.assertFalse(result.produced)
        other = {"resourceType": "Patient", "id": "p2"}
        self.assertEqual(mapper.transform(other).target, other)
        self.assertEqual(len(PATIENT["telecom"]), 2)

    def test_errors(self):
        broken = "group Broken("
        self.assertTrue(fml.check(broken))
        with self.assertRaises(ValueError):
            fml.Mapping(broken)
        with self.assertRaises(ValueError):
            fml.Mapping(MAP, "invalid")
        self.assertTrue(fml.check(MAP.replace("src.id", "src.nonexistent")))

    def test_releases(self):
        for release in ("R4", "R4B", "R5", "R6"):
            with self.subTest(release=release):
                m = fml.Mapping(MAP, release)
                self.assertEqual(m.structure_map()["resourceType"], "StructureMap")
                self.assertEqual(m.transform(PATIENT).target["id"], "p1")


class TestAsyncMapping(unittest.IsolatedAsyncioTestCase):
    async def test_async_transform(self):
        m = fml.Mapping(MAP)
        self.assertEqual(await m.transform_async(PATIENT), m.transform(PATIENT))


class TestUnits(unittest.TestCase):
    def test_units(self):
        self.assertTrue(ucum.validate("mg/dL"))
        self.assertFalse(ucum.validate("not-a-unit"))
        self.assertTrue(ucum.comparable("mg", "g"))
        self.assertFalse(ucum.comparable("g", "m"))
        self.assertAlmostEqual(ucum.convert(0, "Cel", "K"), 273.15)
        converter = ucum.Converter("mg", "g")
        values = [0, 250, 1000]
        self.assertEqual(converter.convert_many(values), [0, 0.25, 1])
        self.assertEqual(values, [0, 250, 1000])
        self.assertEqual(converter.convert_many([]), [])
        with self.assertRaises(ValueError):
            ucum.Converter("s", "g")
        with self.assertRaises(ValueError):
            converter.convert_many([1, float("nan")])
        self.assertEqual(converter.convert(500), 0.5)
