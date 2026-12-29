"""Exercise generated SQL on local DuckDB and an isolated, socket-only PostgreSQL."""

import json
import os
import subprocess
import tempfile
from pathlib import Path

from octofhir.sof import ViewDefinition

VIEW = ViewDefinition(
    {
        "resource": "Patient",
        "where": [{"path": "active = true"}],
        "select": [
            {
                "column": [
                    {"name": "patient_id", "path": "id"},
                    {"name": "birth_date", "path": "birthDate", "type": "date"},
                    {"name": "deceased_at", "path": "deceasedDateTime", "type": "dateTime"},
                    {"name": "is_active", "path": "active", "type": "boolean"},
                    {"name": "all_names", "path": "name.family", "collection": True},
                ]
            },
            {"forEachOrNull": "name", "column": [{"name": "family", "path": "family"}]},
        ],
    }
)
DATA = [
    {
        "resourceType": "Patient",
        "active": True,
        "id": "p1",
        "birthDate": "1980-02",
        "deceasedDateTime": "2024-01-02T11:12:13.250+03:00",
        "name": [{"family": "O'Neil"}, {"family": "Иванов"}],
    },
    {"resourceType": "Patient", "active": True, "id": "p2"},
    {"resourceType": "Patient", "active": False, "id": "p3"},
    {"resourceType": "Observation", "active": True, "id": "o1"},
]
DELETED = {"resourceType": "Patient", "active": True, "id": "p4"}


def script(dialect):
    resource_type = "JSONB" if dialect == "postgres" else "JSON"
    query = VIEW.to_sql(
        dialect,
        schema="test",
        table="Source",
        resource_column="body",
        status_column="state",
    )
    values = []
    for item in [*DATA, DELETED]:
        data = json.dumps(item, ensure_ascii=False).replace("'", "''")
        state = "deleted" if item is DELETED else "current"
        values.append(f"('{data}', '{state}')")
    return f"""
        CREATE SCHEMA test;
        CREATE TABLE test."Source" (body {resource_type}, state VARCHAR);
        INSERT INTO test."Source" VALUES {", ".join(values)};
        {VIEW.to_ddl("projection", dialect)}
        INSERT INTO projection {query};
    """


def run(*args, sql=None):
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("PG") and k != "CODEX_CI"
    }
    return subprocess.run(
        args, input=sql, text=True, stdout=subprocess.PIPE, env=env, check=True
    ).stdout


def postgres():
    # Use a private temporary socket directory even if PGHOST is configured.
    with tempfile.TemporaryDirectory(dir="/tmp") as root:
        db = Path(root) / "data"
        run(
            "initdb",
            "-D",
            db,
            "-U",
            "tester",
            "-E",
            "UTF8",
            "--no-locale",
            "--auth-local=trust",
            "--auth-host=reject",
        )
        run(
            "pg_ctl",
            "-D",
            db,
            "-l",
            Path(root) / "server.log",
            "-o",
            f"-k {root} -h ''",
            "-w",
            "start",
        )
        try:
            return run(
                "psql",
                "-XqAt",
                "-v",
                "ON_ERROR_STOP=1",
                "-h",
                root,
                "-U",
                "tester",
                "-d",
                "postgres",
                sql=script("postgres") + "SELECT json_agg(p) FROM projection p;",
            )
        finally:
            run("pg_ctl", "-D", db, "-m", "fast", "-w", "stop")


def duckdb():
    return run(
        "duckdb",
        "-init",
        os.devnull,
        "-batch",
        "-json",
        "-bail",
        ":memory:",
        sql=script("duckdb") + "SELECT * FROM projection;",
    )


if __name__ == "__main__":

    def ordered(rows):
        return sorted(json.dumps(row, sort_keys=True) for row in rows)

    expected = ordered(VIEW.run(DATA).rows)
    for check in (duckdb, postgres):
        rows = json.loads(check())
        if ordered(rows) != expected:
            raise AssertionError((check.__name__, rows, expected))
        print(check.__name__, len(rows), "rows match the in-memory view")
