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


@pytest.fixture(scope="module")
def analysis_out(tmp_path_factory):
    """The whole pre-specified analysis on a copy of the demo, with the demo shape settings."""
    import shutil

    from mimic_histories.analysis import run
    from mimic_histories.histories import build_histories
    from mimic_histories.versions import get_profile

    base = tmp_path_factory.mktemp("analysis")
    db = base / "demo.duckdb"
    shutil.copy(DEMO_DB, db)
    con = connect(db)
    build_histories(con, get_profile("demo-2.2"))
    manifest = run(con, base / "out", "demo-2.2", threads=1)
    con.close()
    return base / "out", manifest


def test_analysis_writes_every_output(analysis_out):
    out, manifest = analysis_out
    expected = {"cohort_flow", "datasets", "baseline", "sample_size", "model_counts", "performance",
                "model_comparison", "calibration_deciles", "calibration_curve", "decision_curve",
                "predictor_value_logistic", "predictor_value_gbm", "horizons", "subgroups", "sensitivity"}
    assert {p.stem for p in out.glob("*.csv")} == expected
    assert (out / "summary.md").exists() and (out / "manifest.json").exists()
    assert manifest["settings"]["label"].startswith("demo shape run")
    assert manifest["reported_model"] in ("logistic", "gradient_boosting")
    assert set(manifest["plan_sha256"]) == {"docs/05_analysis_plan.md",
                                            "src/mimic_histories/resources/analysis_plan.yaml"}


def test_analysis_outputs_have_the_planned_shape(analysis_out):
    import pandas as pd

    from mimic_histories.metrics import MEASURES

    out, _ = analysis_out
    perf = pd.read_csv(out / "performance.csv")
    assert len(perf) == 2 * 3 * len(MEASURES)
    assert set(perf["validation"]) == {"apparent (development)", "optimism-corrected (development)",
                                       "temporal (test)"}
    assert len(pd.read_csv(out / "calibration_deciles.csv")) == 20
    assert len(pd.read_csv(out / "calibration_curve.csv")) == 100
    sens = pd.read_csv(out / "sensitivity.csv")
    assert list(sens["id"]) == [f"S{i}" for i in range(1, 8)]
    hz = pd.read_csv(out / "horizons.csv")
    assert set(hz["interval"]) == {"0-30 days", "31-90 days", "91-365 days"}
    lr = pd.read_csv(out / "predictor_value_logistic.csv")
    assert {"odds_ratio", "ci_low", "ci_high", "chi2", "p_value"} <= set(lr.columns)
    assert "race_group" not in set(lr["predictor"])


def test_analysis_outputs_pass_the_small_count_check(analysis_out):
    import pandas as pd

    from mimic_histories.analysis import COUNT_COLUMNS
    from mimic_histories.disclosure import small_counts

    out, _ = analysis_out
    for name, cols in COUNT_COLUMNS.items():
        t = pd.read_csv(out / f"{name}.csv", dtype=str)
        assert not small_counts(t, cols), name


def test_demo_settings_are_refused_on_full_data(tmp_path):
    from mimic_histories.analysis import GovernanceError, demo_settings, run
    from mimic_histories.plan import load_plan

    with pytest.raises(GovernanceError):
        run(None, tmp_path / "out", "3.1", settings=demo_settings(load_plan()))
    assert not (tmp_path / "out").exists()


def test_results_report_renders_from_the_outputs(analysis_out, tmp_path):
    import xml.etree.ElementTree as ET

    from mimic_histories.results_report import render

    out, _ = analysis_out
    path = render(out, tmp_path / "report")
    text = path.read_text()
    for heading in ("## Cohort", "## Baseline characteristics", "## Model performance", "## Calibration",
                    "## Decision curve", "## Predictors", "## Horizons", "## Subgroups", "## Sensitivity analyses"):
        assert heading in text, heading
    assert "```mermaid" in text and "Demo shape run" in text
    svg = tmp_path / "report" / "figures" / "calibration.svg"
    assert ET.parse(svg).getroot().tag.endswith("svg")


def test_results_report_refuses_another_plan_or_a_small_count(analysis_out, tmp_path):
    import json
    import shutil

    from mimic_histories.results_report import ReportError, render

    out, _ = analysis_out
    other = tmp_path / "other"
    shutil.copytree(out, other)
    m = json.loads((other / "manifest.json").read_text())
    m["plan_sha256"]["docs/05_analysis_plan.md"] = "0" * 64
    (other / "manifest.json").write_text(json.dumps(m))
    with pytest.raises(ReportError, match="different analysis plan"):
        render(other, tmp_path / "r1")

    small = tmp_path / "small"
    shutil.copytree(out, small)
    lines = (small / "datasets.csv").read_text().splitlines()
    head = lines[0].split(",")
    row = lines[1].split(",")
    row[head.index("patients")] = "7"
    (small / "datasets.csv").write_text("\n".join([lines[0], ",".join(row), *lines[2:]]) + "\n")
    with pytest.raises(ReportError, match="count from 1 to 9"):
        render(small, tmp_path / "r2")
    assert not (tmp_path / "r1").exists() and not (tmp_path / "r2").exists()


OMOP_DIR = DEMO_DB.parent / "mimic-iv-demo-omop-0.9"
DEMO_V1_DIR = DEMO_DB.parent / "mimic-iv-demo-1.0"
needs_omop = pytest.mark.skipif(not (OMOP_DIR / "1_omop_data_csv").exists() or not (DEMO_V1_DIR / "core").exists(),
                                reason="OMOP demo or demo v1.0 not fetched")


@pytest.fixture(scope="module")
def omop_result(analysis_out):
    from mimic_histories.omop_compare import compare, open_inputs

    db = analysis_out[0].parent / "demo.duckdb"  # the copy the analysis built its histories in
    con = open_inputs(db, OMOP_DIR, DEMO_V1_DIR, threads=1)
    result = compare(con)
    con.close()
    return result


@needs_omop
def test_omop_comparison_counts_add_up(omop_result):
    r = omop_result
    p, v = r["patients_and_deaths"], r["admissions_and_visits"]
    assert p["persons"] == p["persons_matched_to_subject_id"] == 100
    d = p["deaths"]
    assert d["histories"] == sum(d["histories_by_source"].values())
    assert d["omop_same_date_as_histories"] <= d["omop"] <= d["histories"]
    hf = p["heart_failure_cohort"]
    assert hf["of_which_in_omop_death"] <= hf["deaths_within_365_days"] <= hf["index_admissions"]
    assert sum(c["admissions"] for c in v["by_visit_concept"]) == v["omop_visits_from_admissions"]
    assert sum(c["heart_failure_index_admissions"] for c in v["by_visit_concept"]) == hf["index_admissions"]
    for name, x in r["sources"].items():
        if "v1_rows_in_omop" in x:
            assert 0 <= x["v1_rows_in_omop"] <= x["v1_rows"], name
        if "histories_rows_in_omop" in x:
            assert 0 <= x["histories_rows_in_omop"] <= x["histories_rows"], name
    lv = r["time_values"]["lab_values_one_to_one"]
    assert lv["rows"] == (lv["same_number"] + lv["both_without_number"] + lv["number_in_omop_only"]
                          + lv["number_in_mimic_only"] + lv["different_number"])
    assert lv["different_number_is_another_itemid_at_that_time"] <= lv["different_number"]
    s = r["transfers_and_icu_stays"]
    lost = sum(x["rows"] for x in s["v1_transfers_not_in_omop"])
    assert s["omop_transfer_rows"] + lost == s["v1_transfers_excluding_discharge"]


@needs_omop
def test_omop_comparison_page_and_yaml(omop_result, tmp_path):
    import yaml

    from mimic_histories.omop_compare import render, write_yaml

    page = render(omop_result)
    for heading in ("## Patients, calendar period and deaths", "## Admissions and visits",
                    "## Transfers and ICU stays", "## Event sources", "## Times and values", "## Provenance"):
        assert heading in page, heading
    write_yaml(omop_result, tmp_path / "c.yaml")
    assert yaml.safe_load((tmp_path / "c.yaml").read_text())["patients_and_deaths"]["persons"] == 100


def test_omop_comparison_needs_its_inputs(tmp_path):
    from mimic_histories.omop_compare import OmopCompareError, open_inputs

    with pytest.raises(OmopCompareError, match="fetch-omop-demo"):
        open_inputs(DEMO_DB, tmp_path / "none", tmp_path / "none")


@needs_omop
def test_omop_comparison_refuses_non_demo_database(tmp_path):
    import duckdb

    from mimic_histories.omop_compare import OmopCompareError, open_inputs

    db = tmp_path / "x.duckdb"
    con = duckdb.connect(str(db))
    con.execute("CREATE SCHEMA meta; CREATE TABLE meta.load (key VARCHAR, value VARCHAR); "
                "INSERT INTO meta.load VALUES ('mimic_version', '3.1')")
    con.close()
    with pytest.raises(OmopCompareError, match="demo v2.2 only"):
        open_inputs(db, OMOP_DIR, DEMO_V1_DIR)
