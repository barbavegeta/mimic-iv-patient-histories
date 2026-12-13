"""Version handling and the checked DuckDB load, on synthetic releases."""

from __future__ import annotations

import pytest
from conftest import write_release

from mimic_histories.load import (
    LoadError,
    build_database,
    check_headers,
    check_layout,
    connect,
    db_version,
    read_header,
)
from mimic_histories.versions import VersionError, get_profile, schema


def test_v30_is_refused_with_reason():
    with pytest.raises(VersionError, match="itemid"):
        get_profile("3.0")


def test_unknown_version_refused():
    with pytest.raises(VersionError, match="unknown"):
        get_profile("4.0")


def test_version_differences_recorded():
    v22, v31, demo = get_profile("2.2"), get_profile("3.1"), get_profile("demo-2.2")
    assert "2020 - 2022" in v31.anchor_year_groups and "2020 - 2022" not in v22.anchor_year_groups
    assert v22.death_followup_from == "hospital_discharge"
    assert v31.death_followup_from == "hospital_or_ed_discharge"
    assert demo.anchor_year_groups == ("2011 - 2013", "2014 - 2016")
    assert (v22.insurance_categories, v31.insurance_categories) == ("v2", "v3")


def test_schema_covers_31_tables_with_published_counts():
    s = schema()
    assert len(s["tables"]) == 31
    assert s["expected_row_counts"]["3.1"]["patients"] == 364627
    assert s["expected_row_counts"]["demo-2.2"]["patients"] == 100


def test_layout_demo_marker_must_match_version(synthetic_demo, synthetic_full):
    assert check_layout(synthetic_demo, get_profile("demo-2.2")) == []
    assert any("is the demo" in p for p in check_layout(synthetic_demo, get_profile("3.1")))
    assert any("demo_subject_id" in p for p in check_layout(synthetic_full, get_profile("demo-2.2")))


def test_layout_reports_missing_table(synthetic_full):
    (synthetic_full / "hosp" / "labevents.csv.gz").unlink()
    problems = check_layout(synthetic_full, get_profile("3.1"))
    assert problems == ["missing table file: hosp/labevents.csv.gz"]


def test_header_mismatch_reported_by_column_name(tmp_path):
    cols = [c["name"] for c in schema()["tables"]["admissions"]["columns"]]
    renamed = ["ethnicity" if c == "race" else c for c in cols]
    reordered = [cols[1], cols[0]] + cols[2:]
    root = write_release(tmp_path / "r", demo=False, overrides={
        "admissions": {"header": renamed},
        "patients": {"header": [c["name"] for c in schema()["tables"]["patients"]["columns"]][::-1]},
    })
    problems, notices = check_headers(root)
    assert notices == []
    assert any("admissions" in p and "missing columns ['race']" in p
               and "unexpected columns ['ethnicity']" in p for p in problems)
    assert any(p.startswith("patients") and "different order" in p for p in problems)
    assert reordered  # header-only comparison never needs row values


def test_read_header_reads_names_only(synthetic_demo):
    assert read_header(synthetic_demo / "hosp" / "patients.csv.gz")[0] == "subject_id"


def test_build_database_loads_and_flags_count_mismatch(synthetic_demo, tmp_path):
    db = tmp_path / "demo.duckdb"
    report = build_database(synthetic_demo, "demo-2.2", db, log=lambda *_: None)
    # synthetic rows (2 per table) differ from the published demo counts
    assert report.tables["patients"] == {"module": "hosp", "rows": 2, "expected_rows": 100,
                                         "status": "MISMATCH"}
    assert report.tables["caregiver"]["status"] == "no published count"
    con = connect(db, read_only=True)
    assert db_version(con) == "demo-2.2"
    assert con.execute("SELECT typeof(admittime) FROM hosp.admissions LIMIT 1").fetchone()[0] \
        == "TIMESTAMP"
    con.close()


def test_full_data_load_error_never_echoes_values(tmp_path):
    secret = "SENTINEL-VALUE-123"
    root = write_release(tmp_path / "full", demo=False,
                         overrides={"patients": {"cell": ("anchor_age", secret)}})
    with pytest.raises(LoadError) as exc:
        build_database(root, "3.1", tmp_path / "f.duckdb", log=lambda *_: None)
    msg = str(exc.value)
    assert "hosp.patients" in msg and "details suppressed" in msg
    assert secret not in msg
    assert exc.value.__cause__ is None and exc.value.__suppress_context__


def test_demo_load_error_keeps_details(tmp_path):
    root = write_release(tmp_path / "demo", demo=True,
                         overrides={"patients": {"cell": ("anchor_age", "not-a-number")}})
    with pytest.raises(LoadError, match="not-a-number"):
        build_database(root, "demo-2.2", tmp_path / "d.duckdb", log=lambda *_: None)


def test_case_only_header_difference_is_a_notice_and_loads_lower_case(tmp_path):
    cols = [c["name"] for c in schema()["tables"]["procedureevents"]["columns"]]
    upper = [c.upper() if c in ("originalamount", "originalrate") else c for c in cols]
    root = write_release(tmp_path / "r", demo=True, overrides={"procedureevents": {"header": upper}})
    problems, notices = check_headers(root)
    assert problems == []
    assert notices == ["procedureevents: column names differ only in case "
                       "['ORIGINALAMOUNT', 'ORIGINALRATE']; loaded lower-case"]
    db = tmp_path / "d.duckdb"
    build_database(root, "demo-2.2", db, log=lambda *_: None)
    con = connect(db, read_only=True)
    names = [r[0] for r in con.execute("DESCRIBE icu.procedureevents").fetchall()]
    con.close()
    assert "originalamount" in names and "ORIGINALAMOUNT" not in names
