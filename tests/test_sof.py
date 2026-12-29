import asyncio
import json
import unittest

from octofhir import ParsedResource, sof

VIEW = {
    "resourceType": "ViewDefinition",
    "resource": "Patient",
    "where": [{"path": "active = true"}],
    "select": [
        {"column": [{"name": "patient_id", "path": "id"}]},
        {"forEachOrNull": "name", "column": [{"name": "family", "path": "family"}]},
    ],
}
PATIENT = {
    "resourceType": "Patient",
    "active": True,
    "id": "p1",
    "name": [{"family": "Åström"}, {"family": "Новикова"}],
}
ROWS = [
    {"patient_id": "p1", "family": "Åström"},
    {"patient_id": "p1", "family": "Новикова"},
]


class PatientModel:
    def model_dump(self, **kwargs):
        return PATIENT


class TestView(unittest.TestCase):
    def test_inputs_filters_and_column_order(self):
        view = sof.ViewDefinition(json.dumps(VIEW))
        self.assertEqual(view.resource_type, "Patient")
        self.assertEqual(view.columns, ["patient_id", "family"])
        self.assertEqual(view.run([]), sof.ViewResult(view.columns, []))
        snapshot = ParsedResource(PATIENT)
        resources = (
            snapshot,
            {"resourceType": "Observation", "active": True},
            {**PATIENT, "active": False},
            json.dumps(PATIENT).encode(),
            PatientModel(),
            {"resourceType": "Patient", "active": True, "id": "p2"},
        )
        result = view.run(iter(resources), batch_size=2)
        self.assertEqual(result.rows, ROWS * 3 + [{"patient_id": "p2", "family": None}])
        self.assertEqual(list(result.rows[0]), result.columns)
        result.rows[0].clear()
        result.columns.clear()
        self.assertEqual(view.run([snapshot]).rows, ROWS)
        self.assertEqual(view.columns, ["patient_id", "family"])

    def test_logical_model_resource_type(self):
        url = "https://sql-on-fhir.org/ig/StructureDefinition/ViewDefinition"
        view = sof.ViewDefinition({**VIEW, "resourceType": url})
        self.assertEqual(view.run([PATIENT]).rows, ROWS)
        with self.assertRaises(ValueError):
            sof.ViewDefinition(
                {**VIEW, "resourceType": url.replace("sql-on-fhir.org", "example.org")}
            )

    def test_validation_and_evaluation_errors(self):
        for invalid in (
            {},
            {**VIEW, "resourceType": "Patient"},
            {**VIEW, "select": VIEW["select"] * 2},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                sof.ViewDefinition(invalid)
        view = sof.ViewDefinition(VIEW)
        for resource in ({}, {"resourceType": 0}, "[]", b"{"):
            with self.subTest(resource=resource), self.assertRaises(ValueError):
                view.run([resource])
        with self.assertRaises(ValueError):
            view.run([], batch_size=0)
        with self.assertRaises(ValueError):
            sof.ViewDefinition(
                {
                    "resource": "Patient",
                    "select": [{"column": [{"name": "family", "path": "name.family"}]}],
                }
            ).run([PATIENT])

    def test_bounded_iterator(self):
        def source():
            yield PATIENT
            raise AssertionError("consumed a second batch")

        rows = sof.ViewDefinition(VIEW).iter_rows(source(), batch_size=1)
        self.assertEqual(next(rows), ROWS[0])
        self.assertEqual(next(rows), ROWS[1])
        rows.close()


class TestAsyncView(unittest.IsolatedAsyncioTestCase):
    async def test_async(self):
        view = sof.ViewDefinition(VIEW)
        expected = view.run([PATIENT])

        async def source():
            yield ParsedResource(PATIENT)
            yield {"resourceType": "Observation"}

        results = await asyncio.gather(
            view.run_async(source(), batch_size=1),
            view.run_async([PatientModel()]),
            view.run_async(iter([PATIENT])),
        )
        self.assertEqual(results, [expected] * 3)
        with self.assertRaises(ValueError):
            await view.run_async([{}])
        with self.assertRaises(ValueError):
            await view.run_async([], batch_size=0)


class TestSql(unittest.TestCase):
    def test_default_source_and_dialects(self):
        view = sof.ViewDefinition(VIEW)
        sql = view.to_sql()
        self.assertIn('FROM "patient"', sql)
        self.assertIn('SELECT "resource" AS resource', sql)
        self.assertNotIn("deleted", sql)
        self.assertIn("jsonb", sql)
        query = view.to_sql(
            "duckdb",
            table="Source",
            schema="demo",
            resource_column="data",
            status_column="state",
        )
        self.assertIn('FROM "demo"."Source"', query)
        self.assertIn('SELECT "data" AS resource', query)
        self.assertIn("\"state\" <> 'deleted'", query)
        self.assertIn("$.resourceType", query)
        self.assertIn('CREATE TABLE "result"', view.to_ddl("result"))
        self.assertIn('"patient_id" JSON', view.to_ddl("result", "duckdb"))
        self.assertIn('"family" JSONB', view.to_ddl("result"))
        typed = sof.ViewDefinition(
            {
                "resource": "Patient",
                "select": [
                    {"column": [{"name": "label", "path": "id", "type": "string"}]}
                ],
            }
        )
        self.assertIn('"label" VARCHAR', typed.to_ddl("typed", "duckdb"))

    def test_invalid_sql_options(self):
        view = sof.ViewDefinition(VIEW)
        for name in ("", "a.b", "a b", "1", "a;", "a'", 'a"', "a\x00b", "a" * 64):
            for field in ("table", "schema", "resource_column", "status_column"):
                with (
                    self.subTest(name=name, field=field),
                    self.assertRaises(ValueError),
                ):
                    view.to_sql(**{field: name})
            with self.assertRaises(ValueError):
                view.to_ddl(name)
        with self.assertRaises(ValueError):
            view.to_sql("ansi")
        with self.assertRaises(ValueError):
            view.to_ddl("result", "mysql")
        with self.assertRaises(ValueError):
            sof.ViewDefinition({**VIEW, "resource": "Patient'"}).to_sql()

    def test_unsupported_expression(self):
        view = sof.ViewDefinition(
            {
                "resource": "Patient",
                "select": [
                    {"column": [{"name": "identifier", "path": "id.replace('', '-')"}]}
                ],
            }
        )
        with self.assertRaises(ValueError):
            view.to_sql()
