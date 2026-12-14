"""Synthetic MIMIC-IV-shaped releases, generated per test from the packaged schema (no data files)."""

from __future__ import annotations

import csv
import gzip
from pathlib import Path

import pytest

from mimic_histories.versions import schema

_SAMPLE = {
    "INTEGER": "1",
    "SMALLINT": "1",
    "BIGINT": "1",
    "DOUBLE": "1.5",
    "FLOAT": "1.5",
    "VARCHAR": "x",
    "TIMESTAMP": "2150-01-01 00:00:00",
    "DATE": "2150-01-01",
}


def create_empty_mimic(con) -> None:
    """Create every MIMIC-IV table (schemas hosp and icu) with its full column list and no rows."""
    con.execute("CREATE SCHEMA IF NOT EXISTS hosp; CREATE SCHEMA IF NOT EXISTS icu;")
    for table, spec in schema()["tables"].items():
        cols = ", ".join(f"{c['name']} {c['type']}" for c in spec["columns"])
        con.execute(f"CREATE TABLE {spec['module']}.{table} ({cols})")


def write_release(root: Path, *, demo: bool, rows: int = 2, overrides: dict | None = None) -> Path:
    """Write every table as .csv.gz with ``rows`` rows of type-valid synthetic values.

    ``overrides`` maps table -> {"header": [...]} or {"cell": (column, value)} for edge cases.
    """
    overrides = overrides or {}
    for table, spec in schema()["tables"].items():
        cols = spec["columns"]
        header = [c["name"] for c in cols]
        body = [[_SAMPLE[c["type"]] for c in cols] for _ in range(rows)]
        ov = overrides.get(table, {})
        if "header" in ov:
            header = ov["header"]
        if "cell" in ov:
            col, value = ov["cell"]
            body[0][header.index(col)] = value
        path = root / spec["module"] / f"{table}.csv.gz"
        path.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(path, "wt", newline="") as f:
            w = csv.writer(f)
            w.writerow(header)
            w.writerows(body)
    if demo:
        (root / "demo_subject_id.csv").write_text("subject_id\n1\n")
    return root


@pytest.fixture
def synthetic_demo(tmp_path):
    return write_release(tmp_path / "demo", demo=True)


@pytest.fixture
def synthetic_full(tmp_path):
    return write_release(tmp_path / "full", demo=False)
