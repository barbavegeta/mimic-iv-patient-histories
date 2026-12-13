"""Load a MIMIC-IV CSV release (demo or full) into a DuckDB database, with version checks.

Checks, in order, before anything is loaded:
  1. the version is supported (v3.0 is refused, see versions.py);
  2. the folder layout matches the version (the demo ships demo_subject_id.csv, the full data does not);
  3. every table's CSV header equals the expected column list for that table.
After loading, each table's row count is compared with the count published by MIT-LCP mimic-code.

Governance: on the full data no message may contain a data value. Header mismatches are reported by
table and column name; DuckDB load errors (which can quote the offending CSV line) are replaced by the
table name and the error class.
"""

from __future__ import annotations

import csv
import gzip
import io
import json
from dataclasses import dataclass, field
from pathlib import Path

import duckdb

from .versions import VersionProfile, expected_row_counts, get_profile, schema


class LoadError(RuntimeError):
    pass


@dataclass
class LoadReport:
    version: str
    tables: dict[str, dict] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


def table_path(data_dir: Path, module: str, table: str) -> Path | None:
    for suffix in (".csv.gz", ".csv"):
        p = data_dir / module / f"{table}{suffix}"
        if p.exists():
            return p
    return None


def read_header(path: Path) -> list[str]:
    """Return the column names on the first line of a (gzipped) CSV file. Reads one line only."""
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", newline="", encoding="utf-8") as f:
        first = f.readline()
    return next(csv.reader(io.StringIO(first)))


def check_layout(data_dir: Path, profile: VersionProfile) -> list[str]:
    problems = []
    if not data_dir.is_dir():
        return [f"data folder does not exist: {data_dir}"]
    has_demo_marker = (data_dir / "demo_subject_id.csv").exists()
    if profile.is_demo and not has_demo_marker:
        problems.append("version is the demo but demo_subject_id.csv is missing")
    if not profile.is_demo and has_demo_marker:
        problems.append(f"version {profile.key} declared but the folder is the demo")
    for table, spec in schema()["tables"].items():
        if table_path(data_dir, spec["module"], table) is None:
            problems.append(f"missing table file: {spec['module']}/{table}.csv.gz")
    return problems


def check_headers(data_dir: Path) -> tuple[list[str], list[str]]:
    """Compare every table header with the expected columns; report names only.

    Returns (problems, notices). A header that differs from the expected one only in letter case is a
    notice: the columns are loaded under their documented lower-case names. Anything else is a problem.
    """
    problems, notices = [], []
    for table, spec in schema()["tables"].items():
        path = table_path(data_dir, spec["module"], table)
        if path is None:
            continue
        expected = [c["name"] for c in spec["columns"]]
        found = read_header(path)
        if found != expected and [c.lower() for c in found] == expected:
            cased = [f for f, e in zip(found, expected) if f != e]
            notices.append(f"{table}: column names differ only in case {cased}; loaded lower-case")
            continue
        if found != expected:
            missing = [c for c in expected if c not in found]
            extra = [c for c in found if c not in expected]
            detail = []
            if missing:
                detail.append(f"missing columns {missing}")
            if extra:
                detail.append(f"unexpected columns {extra}")
            if not missing and not extra:
                detail.append("same columns in a different order")
            problems.append(f"{table}: header differs from expected ({'; '.join(detail)})")
    return problems, notices


def connect(db_path: Path | str, threads: int = 2, memory_limit: str = "1GB",
            read_only: bool = False) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(str(db_path), read_only=read_only)
    con.execute(f"SET threads = {int(threads)}")
    con.execute(f"SET memory_limit = '{memory_limit}'")
    con.execute("SET preserve_insertion_order = false")
    return con


def _sql_str(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def _read_csv_sql(path: Path, columns: list[dict]) -> str:
    cols = ", ".join(f"{_sql_str(c['name'])}: {_sql_str(c['type'])}" for c in columns)
    return (
        f"read_csv({_sql_str(str(path))}, header = true, auto_detect = false, delim = ',', "
        f"quote = '\"', escape = '\"', nullstr = '', columns = {{{cols}}})"
    )


def build_database(data_dir: Path | str, version: str, db_path: Path | str, *, threads: int = 2,
                   memory_limit: str = "1GB", log=print) -> LoadReport:
    data_dir, db_path = Path(data_dir), Path(db_path)
    profile = get_profile(version)
    report = LoadReport(version=version)
    report.problems += check_layout(data_dir, profile)
    if not report.problems:
        header_problems, report.notices = check_headers(data_dir)
        report.problems += header_problems
    if report.problems:
        return report

    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()
    expected = expected_row_counts(version)
    con = connect(db_path, threads, memory_limit)
    try:
        con.execute(f"SET temp_directory = {_sql_str(str(db_path.parent / 'duckdb_tmp'))}")
        for module in ("hosp", "icu"):
            con.execute(f"CREATE SCHEMA IF NOT EXISTS {module}")
        for table, spec in schema()["tables"].items():
            module = spec["module"]
            path = table_path(data_dir, module, table)
            try:
                con.execute(
                    f"CREATE TABLE {module}.{table} AS SELECT * FROM "
                    f"{_read_csv_sql(path, spec['columns'])}"
                )
            except duckdb.Error as e:
                if profile.is_demo:
                    raise LoadError(f"{module}.{table}: {e}") from e
                # never echo the DuckDB message on credentialed data: it can quote a CSV line
                raise LoadError(
                    f"{module}.{table}: {type(e).__name__} while loading (details suppressed)"
                ) from None
            n = con.execute(f"SELECT count(*) FROM {module}.{table}").fetchone()[0]
            exp = expected.get(table)
            status = "no published count" if exp is None else ("ok" if n == exp else "MISMATCH")
            report.tables[table] = {"module": module, "rows": n, "expected_rows": exp,
                                    "status": status}
            if status == "MISMATCH":
                report.problems.append(f"{table}: {n} rows, expected {exp}")
            log(f"  {module}.{table:<20} {n:>12,} rows  {status}")
        con.execute("CREATE SCHEMA IF NOT EXISTS meta")
        con.execute("CREATE TABLE meta.load (key VARCHAR, value VARCHAR)")
        con.executemany(
            "INSERT INTO meta.load VALUES (?, ?)",
            [("mimic_version", version), ("is_demo", str(profile.is_demo)),
             ("schema_source_commit", schema()["source"]["commit"])],
        )
    finally:
        con.close()
    manifest = db_path.with_suffix(".load.json")
    manifest.write_text(json.dumps(
        {"version": version, "ok": report.ok, "problems": report.problems,
         "notices": report.notices, "tables": report.tables},
        indent=2,
    ))
    return report


def db_version(con: duckdb.DuckDBPyConnection) -> str:
    return con.execute("SELECT value FROM meta.load WHERE key = 'mimic_version'").fetchone()[0]
