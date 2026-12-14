"""Patient histories on hand-built synthetic records (in-memory DuckDB, every MIMIC-IV table present)."""

from __future__ import annotations

import duckdb
import pytest
from conftest import create_empty_mimic

from mimic_histories.histories import (ENTITY_LEVELS, EVENT_COLUMNS, EVENT_TYPES, PERIOD_COLUMNS,
                                       build_histories)
from mimic_histories.versions import get_profile


def insert(con, table: str, cols: str, *rows: str) -> None:
    con.execute(f"INSERT INTO {table} ({cols}) VALUES " + ", ".join(rows))


@pytest.fixture
def con():
    c = duckdb.connect()
    create_empty_mimic(c)
    insert(c, "hosp.patients", "subject_id, gender, anchor_age, anchor_year, anchor_year_group, dod",
           "(1, 'F', 60, 2150, '2011 - 2013', NULL)",
           "(2, 'M', 70, 2150, '2014 - 2016', '2150-03-01')")
    insert(c, "hosp.admissions",
           "subject_id, hadm_id, admittime, dischtime, deathtime, edregtime, admission_type, "
           "discharge_location, insurance, language",
           "(1, 100, '2150-01-10 12:00', '2150-01-15 12:00', NULL, '2150-01-10 08:00', 'EW EMER.', 'HOME', "
           "'Medicare', 'ENGLISH')",
           "(1, 101, '2150-01-15 12:30', '2150-01-20 12:00', NULL, NULL, 'URGENT', 'HOME', 'Medicare', 'ENGLISH')",
           "(2, 200, '2150-03-01 00:00', '2150-03-01 09:00', '2150-03-01 09:00', NULL, 'EW EMER.', 'DIED', "
           "'Other', '?')",
           # organ-donor account after the death on admission 200 (excluded by R02)
           "(2, 201, '2150-03-01 10:00', '2150-03-01 11:00', NULL, NULL, 'EW EMER.', NULL, 'Other', '?')")
    insert(c, "hosp.transfers", "subject_id, hadm_id, transfer_id, eventtype, careunit, intime, outtime",
           "(1, 100, 1, 'ED', 'Emergency Department', '2150-01-10 08:00', '2150-01-10 12:00')",
           "(1, 100, 2, 'admit', 'Medical Intensive Care Unit (MICU)', '2150-01-10 12:00', '2150-01-15 12:00')",
           "(1, 100, 3, 'discharge', NULL, '2150-01-15 14:00', NULL)",
           "(1, 101, 4, 'admit', 'Medicine', '2150-01-15 12:30', '2150-01-20 12:00')",
           "(1, NULL, 7, 'ED', 'Emergency Department', '2150-02-01 08:00', '2150-02-01 14:00')")
    insert(c, "icu.icustays", "subject_id, hadm_id, stay_id, first_careunit, last_careunit, intime, outtime",
           "(1, 100, 1000, 'Medical Intensive Care Unit (MICU)', 'Medical Intensive Care Unit (MICU)', "
           "'2150-01-10 12:00', '2150-01-12 12:00')")
    insert(c, "hosp.d_labitems", "itemid, label, fluid, category",
           "(1, 'MCHC', 'Blood', 'Hematology')", "(2, 'Absolute Lymphocyte Count', 'Blood', 'Hematology')",
           "(3, 'D-Dimer', 'Blood', 'Chemistry')", "(7, 'Potassium', 'Blood', 'Chemistry')",
           "(8, 'Troponin T', 'Blood', 'Chemistry')")
    insert(c, "hosp.labevents",
           "labevent_id, subject_id, hadm_id, itemid, charttime, storetime, value, valuenum, valueuom",
           # no hadm_id: in admission 100's ED registration / in the ED-only visit / 10 h before admission
           "(1, 1, NULL, 7, '2150-01-10 09:00', '2150-01-10 10:00', '4', 4, 'mEq/L')",
           "(2, 1, NULL, 7, '2150-02-01 10:00', NULL, '4', 4, 'mEq/L')",
           "(3, 1, NULL, 7, '2150-01-09 22:00', NULL, '4', 4, 'mEq/L')",
           # recorded hadm 100 but three days after its care window
           "(4, 1, 100, 7, '2150-01-18 12:00', NULL, '4.2', 4.2, 'mEq/L')",
           # units: relabelled, converted, refused
           "(5, 1, 100, 1, '2150-01-11 00:00', NULL, '33', 33, 'g/dL')",
           "(6, 1, 100, 1, '2150-01-11 06:00', NULL, '34', 34, '%')",
           "(7, 1, 100, 2, '2150-01-11 00:00', NULL, '1500', 1500, '#/uL')",
           "(8, 1, 100, 3, '2150-01-11 00:00', NULL, '500', 500, 'ng/mL FEU')",
           "(9, 1, 100, 3, '2150-01-11 06:00', NULL, '250', 250, 'ng/mL')",
           # lab result also charted in the ICU (R10)
           "(10, 1, 100, 7, '2150-01-11 08:00', NULL, '3.9', 3.9, 'mEq/L')",
           # troponin T: a numeric result, and one below the detection limit written only in the comments (R21)
           "(11, 1, 100, 8, '2150-01-11 09:00', NULL, '0.05', 0.05, 'ng/mL')")
    c.execute("""INSERT INTO hosp.labevents (labevent_id, subject_id, hadm_id, itemid, charttime, valueuom, comments)
                 VALUES (12, 1, 100, 8, '2150-01-11 10:00', 'ng/mL', '<0.01.  cTropnT > 0.10 ng/mL suggests MI.')""")
    insert(c, "icu.d_items", "itemid, label, category",
           "(900, 'Potassium (serum)', 'Labs')", "(901, 'Glucose finger stick', 'Labs')",
           "(902, 'Heart Rate', 'Routine Vital Signs')")
    insert(c, "icu.chartevents", "subject_id, hadm_id, stay_id, itemid, charttime, storetime, value, valuenum, valueuom",
           "(1, 100, 1000, 900, '2150-01-11 08:00', NULL, '3.9', 3.9, 'mEq/L')",          # copy: dropped
           "(1, 100, 1000, 901, '2150-01-11 08:00', NULL, '140', 140, 'mg/dL')",          # kept
           "(1, 100, 1000, 902, '2150-01-11 09:00', '2150-01-11 08:55', '80', 80, 'bpm')")  # stored early
    insert(c, "hosp.diagnoses_icd", "subject_id, hadm_id, seq_num, icd_code, icd_version",
           "(1, 100, 1, 'I10', 10)", "(2, 201, 1, 'Z52.4', 10)")
    insert(c, "hosp.d_icd_diagnoses", "icd_code, icd_version, long_title",
           "('I10', 10, 'Essential (primary) hypertension')")
    insert(c, "hosp.procedures_icd", "subject_id, hadm_id, seq_num, chartdate, icd_code, icd_version",
           "(1, 100, 1, '2150-01-11', '0BH17EZ', 10)")
    insert(c, "hosp.omr", "subject_id, chartdate, seq_num, result_name, result_value",
           "(1, '2149-12-01', 1, 'Weight (Lbs)', '154')",
           "(1, '2149-12-01', 1, 'Blood Pressure', '120/80')",
           "(1, '2149-12-01', 1, 'Height (Inches)', '5')")
    return c


def rows(con, sql):
    cur = con.execute(sql)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


@pytest.fixture
def built(con):
    build_histories(con, get_profile("demo-2.2"))
    ev = {r["source_key"]: r for r in rows(con, "SELECT * FROM history.events WHERE source_table = 'hosp.labevents'")}
    return con, ev


def test_columns_and_vocabularies(built):
    con, _ = built
    assert [r[0] for r in con.execute("DESCRIBE history.events").fetchall()] == list(EVENT_COLUMNS)
    assert [r[0] for r in con.execute("DESCRIBE history.periods").fetchall()] == list(PERIOD_COLUMNS)
    for r in rows(con, "SELECT DISTINCT event_type, entity_level, source_table FROM history.events"):
        assert r["event_type"] in EVENT_TYPES and r["entity_level"] in ENTITY_LEVELS and r["source_table"]


def test_rows_without_hadm_are_attached_with_provenance(built):
    _, ev = built
    assert (ev["1"]["hadm_id"], ev["1"]["hadm_source"], ev["1"]["encounter_type"]) == (100, "attached_by_time", "admission")
    assert ev["1"]["entity_level"] == "patient" and "R04" in ev["1"]["rules"].split()
    assert (ev["2"]["hadm_id"], ev["2"]["encounter_type"], ev["2"]["ed_transfer_id"]) == (None, "ed_visit", 7)
    assert ev["3"]["encounter_type"] == "outpatient" and ev["3"]["flags"] == "pre_admission_24h"


def test_recorded_hadm_outside_the_window_is_kept_and_flagged(built):
    _, ev = built
    assert (ev["4"]["hadm_id"], ev["4"]["hadm_source"]) == (100, "recorded")
    assert ev["4"]["flags"] == "outside_care_window" and "R05" in ev["4"]["rules"].split()


def test_lab_units_are_harmonised(built):
    _, ev = built
    assert (ev["6"]["value_num"], ev["6"]["unit"], ev["6"]["flags"]) == (34, "g/dL", "unit_relabelled")
    assert (ev["7"]["value_num"], ev["7"]["unit"], ev["7"]["flags"]) == (pytest.approx(1.5), "K/uL", "unit_converted")
    assert ev["7"]["concept"] == "Absolute Lymphocyte Count|Blood"
    # D-dimer in ng/mL: kept as recorded, no numeric value
    assert (ev["9"]["value_num"], ev["9"]["value_text"], ev["9"]["unit"]) == (None, "250", "ng/mL")
    assert ev["9"]["flags"] == "unit_unresolved"


def test_results_beyond_a_detection_limit_get_a_value(built):
    _, ev = built
    assert (ev["12"]["value_num"], ev["12"]["unit"]) == (pytest.approx(0.005), "ng/mL")
    assert "R21" in ev["12"]["rules"].split() and ev["12"]["flags"] == "below_detection_limit"
    assert ev["12"]["value_text"] is None
    assert "R21" not in ev["11"]["rules"].split() and ev["11"]["value_num"] == pytest.approx(0.05)


def test_available_time(built):
    con, ev = built
    assert str(ev["1"]["available_time"]) == "2150-01-10 10:00:00"       # storetime
    chart = {r["code"]: r for r in rows(con, "SELECT * FROM history.events WHERE event_type = 'chart'")}
    assert str(chart["902"]["available_time"]) == "2150-01-11 09:00:00"  # stored before charted: charttime
    dx = rows(con, "SELECT * FROM history.events WHERE event_type = 'diagnosis' AND hadm_id = 100")[0]
    assert dx["time_resolution"] == "admission" and str(dx["available_time"]) == "2150-01-15 12:00:00"
    px = rows(con, "SELECT * FROM history.events WHERE source_table = 'hosp.procedures_icd'")[0]
    # day resolution, billed at discharge: the later of the end of the day and discharge
    assert px["time_resolution"] == "day" and str(px["available_time"]) == "2150-01-15 12:00:00"
    assert con.execute("SELECT count(*) FROM history.events WHERE available_time < event_time").fetchone()[0] == 0


def test_chartevents_lab_copies_are_dropped(built):
    con, _ = built
    chart = {r["code"]: r for r in rows(con, "SELECT * FROM history.events WHERE event_type = 'chart'")}
    assert set(chart) == {"901", "902"}
    assert "R10" in chart["901"]["rules"].split() and "R10" not in chart["902"]["rules"].split()


def test_omr_values_are_parsed(built):
    con, _ = built
    o = {(r["code"]): r for r in rows(con, "SELECT * FROM history.events WHERE event_type = 'outpatient_measurement'")}
    assert o["weight"]["value_num"] == pytest.approx(69.853, abs=1e-3) and o["weight"]["unit"] == "kg"
    assert (o["sbp"]["value_num"], o["dbp"]["value_num"]) == (120, 80)
    assert o["height"]["value_num"] is None and o["height"]["flags"] == "implausible"
    assert str(o["weight"]["available_time"]) == "2149-12-02 00:00:00"   # end of the day


def test_excluded_admission_events_are_flagged(built):
    con, _ = built
    dx = rows(con, "SELECT * FROM history.events WHERE event_type = 'diagnosis' AND hadm_id = 201")[0]
    assert "excluded_admission" in dx["flags"].split() and "R02" in dx["rules"].split()


def test_death_event(built):
    con, _ = built
    d = rows(con, "SELECT * FROM history.events WHERE event_type = 'death'")
    assert len(d) == 1 and d[0]["subject_id"] == 2 and d[0]["time_resolution"] == "minute"
    assert d[0]["code"] == "admissions.deathtime" and d[0]["rules"] == "R16"


def test_periods(built):
    con, _ = built
    p = {(r["period_type"], r["period_id"]): r for r in rows(con, "SELECT * FROM history.periods")}
    a100 = p["admission", 100]
    assert (str(a100["care_start"]), str(a100["care_end"])) == ("2150-01-10 08:00:00", "2150-01-15 14:00:00")
    assert a100["age"] == 60 and a100["insurance_group"] == "Medicare"
    assert p["admission", 101]["flags"] == "back_to_back" and p["admission", 101]["sequence_number"] == 2
    assert p["admission", 201]["flags"] == "excluded_admission"
    assert p["ed_visit", 7]["hadm_id"] is None and p["ed_visit", 7]["rules"] == "R04"
    assert p["icu_stay", 1000]["stay_id"] == 1000
    f1, f2 = p["follow_up", 1], p["follow_up", 2]
    assert str(f1["start_time"]) == "2149-12-01 00:00:00"                 # the OMR record comes first
    assert f1["end_reason"] == "censored_one_year_after_last_discharge"
    assert f2["end_reason"] == "death"


def test_exact_duplicates_are_read_once(con):
    con.execute("INSERT INTO hosp.labevents SELECT * FROM hosp.labevents WHERE labevent_id = 5")
    build_histories(con, get_profile("demo-2.2"))
    lab5 = rows(con, "SELECT * FROM history.events WHERE source_key = '5'")
    assert len(lab5) == 1 and "R08" in lab5[0]["rules"].split()


def test_full_data_histories_print_no_counts(tmp_path, capsys):
    from mimic_histories.cli import main

    db = tmp_path / "full.duckdb"
    c = duckdb.connect(str(db))
    create_empty_mimic(c)
    c.execute("CREATE SCHEMA meta; CREATE TABLE meta.load (key VARCHAR, value VARCHAR); "
              "INSERT INTO meta.load VALUES ('mimic_version', '3.1')")
    c.close()
    assert main(["histories", "--db", str(db), "--out", str(tmp_path / "out")]) == 0
    out = capsys.readouterr().out
    assert out.strip() == f"built history.events and history.periods in {db}"
    assert not (tmp_path / "out").exists()
