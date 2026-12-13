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
