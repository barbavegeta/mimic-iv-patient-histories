"""Shape tests on the open MIMIC-IV demo v2.2. Skipped when the demo database has not been built.

Build it with:  uv run mimic-histories fetch-demo && uv run mimic-histories build-db \
                  --mimic-version demo-2.2 --data-dir data/demo/mimic-iv-demo-2.2 \
                  --db data/demo/mimic_iv_demo_2.2.duckdb
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mimic_histories.inventory import InventoryError, build_inventory
from mimic_histories.load import connect
from mimic_histories.render import render

DEMO_DB = Path(__file__).parents[1] / "data" / "demo" / "mimic_iv_demo_2.2.duckdb"
pytestmark = pytest.mark.skipif(not DEMO_DB.exists(), reason="demo database not built")


@pytest.fixture(scope="module")
def inventory():
    con = connect(DEMO_DB, read_only=True)
    manifest = json.loads(DEMO_DB.with_suffix(".load.json").read_text())
    inv = build_inventory(con, manifest)
    con.close()
    return inv


def test_load_matched_every_published_count():
    manifest = json.loads(DEMO_DB.with_suffix(".load.json").read_text())
    assert manifest["ok"] and manifest["version"] == "demo-2.2"
    statuses = {t["status"] for t in manifest["tables"].values()}
    assert statuses <= {"ok", "no published count"}


def test_inventory_covers_every_table_with_entity_level(inventory):
    assert len(inventory["tables"]) == 31
    for name, t in inventory["tables"].items():
        assert t["entity_level"] in inventory["entity_levels"], name
        assert t["key_unique"], name


def test_profile_partitions_add_up(inventory):
    p = inventory["reconciliation_profile"]
    for name, r in p["results_without_hadm"].items():
        parts = [r[k] for k in ("inside_an_admission_window", "in_ed_before_admission", "in_ed_only_visit",
                                "within_24h_before_admission", "outside_any_hospital_encounter")]
        assert sum(parts) == r["rows_without_hadm"], name
    for name, r in p["events_outside_admission"].items():
        before = (r["before_admission_in_ed"] + r["before_admission_within_24h_not_ed"]
                  + r["before_admission_over_24h"])
        after = r["after_discharge_within_24h"] + r["after_discharge_over_24h"]
        assert (before, after) == (r["before_admission"], r["after_discharge"]), name
    d = p["discharge_time_agreement"]
    assert d["same_minute"] + d["transfers_earlier"] + d["transfers_later_up_to_1h"] + \
        d["transfers_later_1h_to_24h"] + d["transfers_later_over_24h"] == d["admissions_with_discharge_event"]


def test_rendered_page_has_diagram_and_sections(inventory):
    page = render(inventory)
    assert "```mermaid\nerDiagram" in page
    for heading in ("## 1. Entity levels", "## 2. Time columns", "## 3. Coding systems",
                    "## 4. Date shifting", "## 5. Date of death", "## 6. Reconciliation problems",
                    "## 7. Documentation claims"):
        assert heading in page


def test_inventory_refuses_non_demo_database(tmp_path):
    import duckdb

    db = tmp_path / "x.duckdb"
    con = duckdb.connect(str(db))
    con.execute("CREATE SCHEMA meta; CREATE TABLE meta.load (key VARCHAR, value VARCHAR); "
                "INSERT INTO meta.load VALUES ('mimic_version', '3.1')")
    with pytest.raises(InventoryError, match="demo only"):
        build_inventory(con)
    con.close()


@pytest.fixture(scope="module")
def rules_table(tmp_path_factory):
    """The rules applied to a copy of the demo database (the rules write a `work` schema)."""
    import shutil

    from mimic_histories.rules import run_rules
    from mimic_histories.versions import get_profile

    db = tmp_path_factory.mktemp("rules") / "demo.duckdb"
    shutil.copy(DEMO_DB, db)
    con = connect(db)
    table = {r["id"]: r for r in run_rules(con, get_profile("demo-2.2"))}
    numeric = con.execute("SELECT count(valuenum), count(*) FROM hosp.labevents").fetchone()
    con.close()
    return table, numeric


def test_rules_partitions_add_up(rules_table):
    table, (numeric_lab_rows, lab_rows) = rules_table
    assert list(table) == [f"R{i:02d}" for i in range(1, 22)]
    r04 = table["R04"]["counts"]
    for name, c in r04["by_table"].items():
        assert c["attached_to_admission"] + c["attached_to_ed_visit"] + c["outpatient"] == \
            c["rows_without_hadm"], name
    r11 = table["R11"]["counts"]
    assert sum(r11[k] for k in ("numeric_rows_canonical", "numeric_rows_relabelled",
                                "numeric_rows_converted", "numeric_rows_unit_label_missing",
                                "numeric_rows_unresolved")) == numeric_lab_rows
    assert numeric_lab_rows + r11["rows_without_numeric_value"] == lab_rows
    r17 = table["R17"]["counts"]
    assert r17["ends_at_death"] + r17["censored"] + r17["no_discharge"] == r17["patients"]
    r21 = table["R21"]["counts"]
    assert r21["below_limit"] + r21["above_limit"] == r21["limit_in_comment"]
    assert r21["values_set"] + r21["unit_not_usable"] == r21["limit_in_comment"]
    assert r21["rows_without_numeric_value"] == r11["rows_without_numeric_value"]


def test_rules_page_lists_every_rule(rules_table):
    from mimic_histories.rules_report import render as render_rules

    table, _ = rules_table
    page = render_rules(list(table.values()), "demo-2.2")
    for rid, r in table.items():
        assert f"### {rid}. {r['name']}" in page
    assert page.count("| **choice** |") == sum(r["choice"] for r in table.values())


def test_rules_command_refuses_non_demo_database(tmp_path, capsys):
    import duckdb

    from mimic_histories.cli import main

    db = tmp_path / "x.duckdb"
    con = duckdb.connect(str(db))
    con.execute("CREATE SCHEMA meta; CREATE TABLE meta.load (key VARCHAR, value VARCHAR); "
                "INSERT INTO meta.load VALUES ('mimic_version', '3.1')")
    con.close()
    assert main(["rules", "--db", str(db), "--out", str(tmp_path / "out")]) == 2
    assert not (tmp_path / "out").exists()
    assert "demo only" in capsys.readouterr().err


@pytest.fixture(scope="module")
def histories_summary(tmp_path_factory):
    """The histories built on a copy of the demo database."""
    import shutil

    from mimic_histories.histories import build_histories
    from mimic_histories.histories_report import summarise
    from mimic_histories.versions import get_profile

    db = tmp_path_factory.mktemp("histories") / "demo.duckdb"
    shutil.copy(DEMO_DB, db)
    con = connect(db)
    build_histories(con, get_profile("demo-2.2"))
    summary = summarise(con)
    con.close()
    return summary


def test_histories_account_for_every_source_row(histories_summary):
    for r in histories_summary["reconciliation"]:
        if r["source_table"] == "hosp.omr":
            continue  # one OMR row can give two events (blood pressure)
        assert r["source_rows"] - r["exact_duplicates_dropped"] - r["lab_copies_dropped"] == r["events"], r
    c = histories_summary["checks"]
    assert c["without_provenance"] == c["available_before_event"] == c["without_event_time"] == 0
    assert c["attached_without_admission"] == 0


def test_histories_cover_every_patient(histories_summary):
    periods = {r["period_type"]: r for r in histories_summary["periods"]}
    assert periods["follow_up"]["periods"] == periods["follow_up"]["patients"] == 100
    assert periods["admission"]["periods"] == 275

