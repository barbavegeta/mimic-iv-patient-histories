"""Reconciliation-problem profiles on hand-built synthetic edge cases (in-memory DuckDB)."""

from __future__ import annotations

import duckdb
import pytest

from mimic_histories import profile

T0 = "TIMESTAMP '2150-01-10 12:00:00'"  # admission 1: 2150-01-10 12:00 to 2150-01-15 12:00


@pytest.fixture
def con():
    c = duckdb.connect()
    c.execute("CREATE SCHEMA hosp; CREATE SCHEMA icu;")
    c.execute("""
      CREATE TABLE hosp.admissions (subject_id INT, hadm_id INT, admittime TIMESTAMP, dischtime TIMESTAMP,
        deathtime TIMESTAMP, edregtime TIMESTAMP, hospital_expire_flag INT);
      INSERT INTO hosp.admissions VALUES
        (1, 100, '2150-01-10 12:00', '2150-01-15 12:00', NULL, '2150-01-10 08:00', 0),
        -- back-to-back: starts 30 min after the previous discharge
        (1, 101, '2150-01-15 12:30', '2150-01-20 12:00', NULL, NULL, 0),
        -- overlaps admission 101
        (1, 102, '2150-01-19 00:00', '2150-01-22 00:00', NULL, NULL, 0),
        -- negative length of stay (organ-donor style account)
        (2, 200, '2150-03-01 10:00', '2150-03-01 09:00', '2150-03-01 09:00', NULL, 1);
      CREATE TABLE hosp.transfers (subject_id INT, hadm_id INT, transfer_id INT, eventtype VARCHAR,
        careunit VARCHAR, intime TIMESTAMP, outtime TIMESTAMP);
      INSERT INTO hosp.transfers VALUES
        (1, 100, 1, 'ED', 'Emergency Department', '2150-01-10 08:00', '2150-01-10 12:00'),
        (1, 100, 2, 'admit', 'Medicine', '2150-01-10 12:00', '2150-01-15 12:00'),
        (1, 100, 3, 'discharge', NULL, '2150-01-15 12:00', NULL),
        (1, 101, 4, 'admit', 'Medicine', '2150-01-15 12:30', '2150-01-20 12:00'),
        (1, 101, 5, 'discharge', NULL, '2150-01-20 14:30', NULL),
        (1, 102, 6, 'admit', 'Medicine', '2150-01-19 00:00', '2150-01-22 00:00'),
        (1, 102, 7, 'discharge', NULL, '2150-01-24 00:00', NULL),
        -- ED visit with no admission
        (1, NULL, 8, 'ED', 'Emergency Department', '2150-02-01 08:00', '2150-02-01 14:00');
      CREATE TABLE hosp.labevents (labevent_id INT, subject_id INT, hadm_id INT, specimen_id INT,
        itemid INT, charttime TIMESTAMP, storetime TIMESTAMP, value VARCHAR, valuenum DOUBLE,
        valueuom VARCHAR);
      INSERT INTO hosp.labevents VALUES
        -- no hadm_id: inside admission 100 / in its ED registration (08:00-12:00) / in the ED-only
        --             visit / 10 h before admission 100 but before its ED registration / months away
        (1, 1, NULL, 1, 1, '2150-01-12 00:00', NULL, '1', 1, 'mg/dL'),
        (2, 1, NULL, 2, 1, '2150-01-10 09:00', NULL, '1', 1, 'mg/dL'),
        (3, 1, NULL, 3, 1, '2150-02-01 10:00', NULL, '1', 1, 'mg/dL'),
        (4, 1, NULL, 4, 1, '2150-01-10 02:00', NULL, '1', 1, 'mg/dL'),
        (5, 1, NULL, 5, 1, '2149-06-01 00:00', NULL, '1', 1, 'mg/dL'),
        -- with hadm_id 100: in ED before admission / 2 h after discharge / 3 days after / inside
        (6, 1, 100, 6, 2, '2150-01-10 10:00', NULL, '5', 5, 'g/dL'),
        (7, 1, 100, 7, 2, '2150-01-15 14:00', NULL, '5', 5, '%'),
        (8, 1, 100, 8, 2, '2150-01-18 12:00', NULL, '5', 5, 'g/dL'),
        (9, 1, 100, 9, 2, '2150-01-11 00:00', NULL, '5', 5, 'g/dL'),
        -- with hadm_id 101: 3 days before its admission, no ED
        (10, 1, 101, 10, 2, '2150-01-12 12:30', NULL, '5', 5, 'g/dL'),
        -- repeated key (subject, itemid, charttime) with conflicting values, separate specimens
        (11, 1, 100, 11, 3, '2150-01-11 00:00', NULL, '7', 7, 'U'),
        (12, 1, 100, 12, 3, '2150-01-11 00:00', NULL, '8', 8, 'U');
      CREATE TABLE hosp.d_labitems (itemid INT, label VARCHAR, fluid VARCHAR, category VARCHAR);
      INSERT INTO hosp.d_labitems VALUES (1, 'Glucose', 'Blood', 'Chem'), (2, 'MCHC', 'Blood', 'Hem'),
        (3, 'Glucose', 'Blood', 'BG');
      CREATE TABLE hosp.omr (subject_id INT, chartdate DATE, seq_num INT, result_name VARCHAR,
        result_value VARCHAR);
      CREATE TABLE icu.icustays (subject_id INT, hadm_id INT, stay_id INT, first_careunit VARCHAR,
        last_careunit VARCHAR, intime TIMESTAMP, outtime TIMESTAMP);
      INSERT INTO icu.icustays VALUES
        (1, 100, 2, 'Medical Intensive Care Unit (MICU)', 'Medical Intensive Care Unit (MICU)',
         '2150-01-11 00:00', '2150-01-12 00:00'),
        -- ICU re-entry 6 h later in the same admission keeps its own stay_id
        (1, 100, 9, 'Medical Intensive Care Unit (MICU)', 'Neuro Stepdown',
         '2150-01-12 06:00', '2150-01-13 00:00');
    """)
    yield c
    c.close()


def test_results_without_hadm_classified_in_order(con):
    r = profile.results_without_hadm(con)
    assert r["rows_without_hadm"] == 5
    assert r["inside_an_admission_window"] == 1
    assert r["in_ed_before_admission"] == 1
    assert r["in_ed_only_visit"] == 1
    assert r["within_24h_before_admission"] == 1
    assert r["outside_any_hospital_encounter"] == 1
    parts = ("inside_an_admission_window", "in_ed_before_admission", "in_ed_only_visit",
             "within_24h_before_admission", "outside_any_hospital_encounter")
    assert sum(r[p] for p in parts) == r["rows_without_hadm"]


def test_events_outside_admission_buckets(con):
    r = profile.events_outside_admission(con, "hosp.labevents", "charttime", False)
    assert r["rows_with_hadm"] == 7
    assert r["before_admission"] == 2
    assert r["before_admission_in_ed"] == 1
    assert r["before_admission_over_24h"] == 1
    assert r["after_discharge"] == 2
    assert (r["after_discharge_within_24h"], r["after_discharge_over_24h"]) == (1, 1)


def test_events_outside_admission_day_resolution(con):
    con.execute("CREATE TABLE hosp.procedures_icd (hadm_id INT, chartdate DATE)")
    con.execute("INSERT INTO hosp.procedures_icd VALUES (100, '2150-01-10'), (100, '2150-01-16'), "
                "(100, '2150-01-09')")
    r = profile.events_outside_admission(con, "hosp.procedures_icd", "chartdate", True)
    # the admission date is inside; the day after discharge is 'after, within 1 day'; the day before
    # admission precedes the ED registration date, so it is 'before, within 1 day, not ED'
    assert (r["before_admission"], r["after_discharge"]) == (1, 1)
    assert r["before_admission_within_24h_not_ed"] == 1
    assert r["after_discharge_within_24h"] == 1
    assert r["resolution"] == "day"


def test_row_filter_excludes_discharge_rows(con):
    r = profile.events_outside_admission(con, "hosp.transfers", "intime", False,
                                         "x.eventtype <> 'discharge'")
    assert r["after_discharge"] == 0 and r["row_filter"] == "eventtype <> 'discharge'"


def test_admission_sequences(con):
    r = profile.admission_sequences(con)
    assert r["overlaps_previous_admission"] == 1
    assert r["starts_within_1h_of_previous_discharge"] == 1
    assert r["negative_length_of_stay"] == 1


def test_icu_reentry_within_24h_same_admission(con):
    r = profile.icu_stay_sequences(con)
    assert r["starts_within_24h_same_admission"] == 1
    assert r["icu_readmissions_same_admission"] == 1


def test_discharge_time_agreement(con):
    r = profile.discharge_time_agreement(con)
    assert r["admissions_with_discharge_event"] == 3
    assert r["same_minute"] == 1
    assert r["transfers_later_1h_to_24h"] == 1
    assert r["transfers_later_over_24h"] == 1
    assert r["admissions_without_discharge_event"] == 1


def test_icu_unit_predicate(con):
    rows = con.execute(f"SELECT careunit, {profile.is_icu_unit('careunit')} FROM (VALUES "
                       "('Medical Intensive Care Unit (MICU)'), ('Coronary Care Unit (CCU)'), "
                       "('Trauma SICU (TSICU)'), ('Neuro Stepdown'), ('Medicine')) v(careunit)").fetchall()
    assert dict(rows) == {"Medical Intensive Care Unit (MICU)": True, "Coronary Care Unit (CCU)": True,
                          "Trauma SICU (TSICU)": True, "Neuro Stepdown": False, "Medicine": False}


def test_lab_units_flags_mixed_units_and_split_itemids(con):
    r = profile.lab_units(con, top_n=5)
    assert r["summary"] == {"itemids_used": 3, "itemids_with_more_than_one_unit": 1}
    mchc = next(x for x in r["common_labs"] if x["label"] == "MCHC")
    assert mchc["units"] == "% | g/dL" and mchc["distinct_units"] == 2
    glucose = r["same_label_and_fluid_on_several_itemids"]
    assert [(g["label"], g["itemids"]) for g in glucose] == [("Glucose", 2)]
