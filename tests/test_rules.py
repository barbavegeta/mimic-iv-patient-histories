"""Reconciliation rules on hand-built synthetic edge cases (in-memory DuckDB, no MIMIC data)."""

from __future__ import annotations

import duckdb
import pytest

from mimic_histories import rules
from mimic_histories.versions import get_profile


@pytest.fixture
def con():
    c = duckdb.connect()
    c.execute("CREATE SCHEMA hosp; CREATE SCHEMA icu;")
    c.execute("""
      CREATE TABLE hosp.patients (subject_id INT, gender VARCHAR, anchor_age INT, anchor_year INT,
        anchor_year_group VARCHAR, dod DATE);
      INSERT INTO hosp.patients VALUES
        (1, 'F', 60, 2150, '2011 - 2013', NULL),
        (2, 'M', 91, 2150, '2014 - 2016', '2150-03-01'),   -- top-coded age; died in hospital
        (3, 'F', 88, 2150, '2011 - 2013', '2151-01-01');   -- turns 90 by 2152; dies out of hospital

      CREATE TABLE hosp.admissions (subject_id INT, hadm_id INT, admittime TIMESTAMP, dischtime TIMESTAMP,
        deathtime TIMESTAMP, edregtime TIMESTAMP, insurance VARCHAR, language VARCHAR);
      INSERT INTO hosp.admissions VALUES
        -- ED registration 4 h before admission; the transfers discharge comes 2 h after dischtime
        (1, 100, '2150-01-10 12:00', '2150-01-15 12:00', NULL, '2150-01-10 08:00', 'Medicare', 'ENGLISH'),
        -- back-to-back: 30 min after the previous discharge; transfers discharge only seconds later
        (1, 101, '2150-01-15 12:30', '2150-01-20 12:00', NULL, NULL, 'Medicaid', '?'),
        (2, 200, '2150-03-01 00:00', '2150-03-01 09:00', '2150-03-01 09:00', NULL, 'Other', 'ENGLISH'),
        -- organ-donor account opened after the death on admission 200
        (2, 201, '2150-03-01 10:00', '2150-03-01 11:00', NULL, NULL, 'Other', 'ENGLISH'),
        -- negative length of stay
        (3, 300, '2150-05-01 10:00', '2150-05-01 09:00', NULL, NULL, 'Medicare', 'ENGLISH'),
        (3, 301, '2152-06-01 10:00', '2152-06-05 10:00', NULL, NULL, 'Medicare', 'ENGLISH');

      CREATE TABLE hosp.transfers (subject_id INT, hadm_id INT, transfer_id INT, eventtype VARCHAR,
        careunit VARCHAR, intime TIMESTAMP, outtime TIMESTAMP);
      INSERT INTO hosp.transfers VALUES
        (1, 100, 1, 'ED', 'Emergency Department', '2150-01-10 08:00', '2150-01-10 12:00'),
        (1, 100, 2, 'admit', 'Medical Intensive Care Unit (MICU)', '2150-01-10 12:00', '2150-01-15 12:00'),
        (1, 100, 3, 'discharge', NULL, '2150-01-15 14:00', NULL),
        (1, 101, 4, 'admit', 'Medicine', '2150-01-15 12:30', '2150-01-20 12:00'),
        (1, 101, 5, 'discharge', NULL, '2150-01-20 12:00:30', NULL),
        -- an ICU-unit transfer that no ICU stay covers
        (1, 101, 6, 'transfer', 'Coronary Care Unit (CCU)', '2150-01-18 00:00', '2150-01-19 00:00'),
        -- ED visit with no admission
        (1, NULL, 7, 'ED', 'Emergency Department', '2150-02-01 08:00', '2150-02-01 14:00');

      CREATE TABLE hosp.d_labitems (itemid INT, label VARCHAR, fluid VARCHAR, category VARCHAR);
      INSERT INTO hosp.d_labitems VALUES
        (1, 'MCHC', 'Blood', 'Hematology'), (2, 'Lymphs', 'Blood', 'Hematology'),
        (3, 'Lymphs', 'Blood', 'Hematology'), (4, 'D-Dimer', 'Blood', 'Chemistry'),
        (5, 'Index', 'Blood', 'Chemistry'), (6, 'Odd', 'Blood', 'Chemistry'),
        (7, 'Potassium', 'Blood', 'Chemistry');

      CREATE TABLE hosp.labevents (labevent_id INT, subject_id INT, hadm_id INT, itemid INT,
        charttime TIMESTAMP, storetime TIMESTAMP, value VARCHAR, valuenum DOUBLE, valueuom VARCHAR);
      INSERT INTO hosp.labevents VALUES
        -- no hadm_id: in admission 100's ED registration / after its dischtime but before the
        -- transfers discharge (and before admission 101 starts) / in the ED-only visit / 10 h before admission 100's care window /
        -- months away
        (1, 1, NULL, 7, '2150-01-10 09:00', NULL, '4', 4, 'mEq/L'),
        (2, 1, NULL, 7, '2150-01-15 12:15', NULL, '4', 4, 'mEq/L'),
        (3, 1, NULL, 7, '2150-02-01 10:00', NULL, '4', 4, 'mEq/L'),
        (4, 1, NULL, 7, '2150-01-09 22:00', NULL, '4', 4, 'mEq/L'),
        (5, 1, NULL, 7, '2149-06-01 00:00', NULL, '4', 4, 'mEq/L'),
        -- with hadm_id 100: 2 h after dischtime (inside the care window) / 3 days after (outside,
        -- and inside admission 101)
        (6, 1, 100, 7, '2150-01-15 13:30', '2150-01-15 14:00', '4.1', 4.1, 'mEq/L'),
        (7, 1, 100, 7, '2150-01-18 12:00', '2150-01-18 11:00', '4.2', 4.2, 'mEq/L'),
        -- units: MCHC in g/dL (canonical) and % (alias); Lymphs in K/uL and #/uL (converted, the
        -- canonical unit comes from lab_units.yaml); D-dimer in ng/mL FEU and ng/mL (incompatible);
        -- Index with no unit label on most rows; Odd in two units with no rule (unresolved), plus an
        -- unlabelled row that therefore cannot be read in the canonical unit
        (10, 1, 100, 1, '2150-01-11 00:00', NULL, '33', 33, 'g/dL'),
        (11, 1, 100, 1, '2150-01-12 00:00', NULL, '33', 33, '%'),
        (12, 1, 100, 1, '2150-01-12 01:00', NULL, '33', 33, '%'),
        (13, 1, 100, 2, '2150-01-11 00:00', NULL, '1.5', 1.5, 'K/uL'),
        (14, 1, 100, 3, '2150-01-12 00:00', NULL, '1500', 1500, '#/uL'),
        (15, 1, 100, 3, '2150-01-13 00:00', NULL, '1400', 1400, '#/uL'),
        (16, 1, 100, 4, '2150-01-11 00:00', NULL, '500', 500, 'ng/mL FEU'),
        (17, 1, 100, 4, '2150-01-12 00:00', NULL, '250', 250, 'ng/mL'),
        (18, 1, 100, 5, '2150-01-11 00:00', NULL, '10', 10, NULL),
        (19, 1, 100, 5, '2150-01-11 01:00', NULL, '12', 12, NULL),
        (20, 1, 100, 5, '2150-01-11 02:00', NULL, '11', 11, 'U'),
        (21, 1, 100, 6, '2150-01-11 00:00', NULL, '1', 1, 'a'),
        (22, 1, 100, 6, '2150-01-11 01:00', NULL, '1', 1, 'a'),
        (23, 1, 100, 6, '2150-01-11 02:00', NULL, '1', 1, 'b'),
        (24, 1, 100, 6, '2150-01-11 03:00', NULL, '1', 1, NULL),
        (25, 1, 100, 6, '2150-01-11 04:00', NULL, 'POS', NULL, NULL);

      CREATE TABLE icu.icustays (subject_id INT, hadm_id INT, stay_id INT, first_careunit VARCHAR,
        last_careunit VARCHAR, intime TIMESTAMP, outtime TIMESTAMP);
      INSERT INTO icu.icustays VALUES
        (1, 100, 1000, 'Medical Intensive Care Unit (MICU)', 'Medical Intensive Care Unit (MICU)',
         '2150-01-10 12:00', '2150-01-11 12:00'),
        -- re-entry 6 h later in the same admission, ending in a step-down unit
        (1, 100, 1001, 'Medical Intensive Care Unit (MICU)', 'Neuro Stepdown',
         '2150-01-11 18:00', '2150-01-15 16:00');

      CREATE TABLE icu.d_items (itemid INT, label VARCHAR, category VARCHAR);
      INSERT INTO icu.d_items VALUES (900, 'Potassium (serum)', 'Labs'), (901, 'Glucose finger stick', 'Labs'),
                                     (902, 'Heart Rate', 'Routine Vital Signs');
      CREATE TABLE icu.chartevents (subject_id INT, hadm_id INT, stay_id INT, itemid INT,
        charttime TIMESTAMP, storetime TIMESTAMP, value VARCHAR, valuenum DOUBLE);
      INSERT INTO icu.chartevents VALUES
        (1, 100, 1001, 900, '2150-01-15 13:30', NULL, '4.1', 4.1),  -- copy of labevent 6
        (1, 100, 1001, 900, '2150-01-15 13:45', NULL, '4.1', 4.1),  -- different time: kept
        (1, 100, 1001, 901, '2150-01-12 00:00', NULL, '140', 140),  -- finger stick: kept
        (1, 100, 1001, 902, '2150-01-12 00:00', NULL, '80', 80),
        -- 2 h before the stay; 2 days after it
        (1, 100, 1000, 902, '2150-01-10 10:00', NULL, '80', 80),
        (1, 100, 1000, 902, '2150-01-13 12:00', NULL, '80', 80);

      CREATE TABLE hosp.omr (subject_id INT, chartdate DATE, seq_num INT, result_name VARCHAR,
        result_value VARCHAR);
      INSERT INTO hosp.omr VALUES
        (1, '2150-01-01', 1, 'Weight (Lbs)', '154'),
        (1, '2150-01-01', 1, 'Height (Inches)', '5'),            -- implausible once converted
        (1, '2150-01-01', 1, 'Blood Pressure Sitting', '120/80'),
        (1, '2150-01-01', 2, 'Blood Pressure', 'refused'),       -- unparsed
        (1, '2150-01-01', 1, 'Something new', '7');              -- unknown name: kept as text
    """)
    return c


def table(con, sql):
    cur = con.execute(sql)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def test_r01_care_window_spans_ed_registration_and_transfers_discharge(con):
    counts = rules.r01_care_windows(con)
    w = {r["hadm_id"]: r for r in table(con, "SELECT * FROM work.admission_window")}
    assert str(w[100]["care_start"]) == "2150-01-10 08:00:00"
    assert str(w[100]["care_end"]) == "2150-01-15 14:00:00"
    # admittime and dischtime themselves are untouched
    assert str(w[100]["admittime"]) == "2150-01-10 12:00:00" and str(w[100]["dischtime"]) == "2150-01-15 12:00:00"
    # a transfers discharge 30 s after dischtime moves the window end but is not counted as an extension
    assert str(w[101]["care_end"]) == "2150-01-20 12:00:30"
    assert counts["end_extended_by_1_min_or_more"] == 1
    assert counts["start_extended_to_ed_registration"] == 1


def test_r02_excludes_negative_stays_and_accounts_after_death(con):
    counts = rules.r02_excluded_admissions(con)
    reasons = {r["hadm_id"]: r["reason"] for r in table(con, "SELECT * FROM work.excluded_admission")}
    assert reasons == {201: "starts_after_in_hospital_death", 300: "negative_length_of_stay"}
    assert counts["excluded_admissions"] == 2


def test_r03_numbers_admissions_and_flags_back_to_back(con):
    rules.r01_care_windows(con), rules.r02_excluded_admissions(con)
    counts = rules.r03_admission_sequence(con)
    seq = {r["hadm_id"]: r for r in table(con, "SELECT * FROM work.admission_sequence")}
    assert 201 not in seq and 300 not in seq          # excluded by R02
    assert seq[101]["admission_number"] == 2 and seq[101]["back_to_back"]
    assert seq[101]["hours_since_prev_discharge"] == pytest.approx(0.5)
    assert counts == {"admissions_kept": 4, "back_to_back_under_24h": 1, "overlapping_previous": 0}


def test_r04_attaches_rows_without_hadm_by_time(con):
    rules.r01_care_windows(con), rules.r02_excluded_admissions(con)
    counts = rules.r04_attach_by_time(con, "labevents", "labevent_id", "charttime")
    a = {r["row_id"]: r for r in table(con, "SELECT * FROM work.attach_labevents")}
    assert (a[1]["encounter_type"], a[1]["hadm_id"]) == ("admission", 100)   # ED registration
    assert (a[2]["encounter_type"], a[2]["hadm_id"]) == ("admission", 100)   # before transfers discharge
    assert (a[3]["encounter_type"], a[3]["ed_transfer_id"]) == ("ed_visit", 7)
    assert a[4]["encounter_type"] == "outpatient" and a[4]["pre_admission_24h"]
    assert a[5]["encounter_type"] == "outpatient" and not a[5]["pre_admission_24h"]
    assert counts["rows_without_hadm"] == 5 and counts["outpatient_within_24h_before_admission"] == 1


def test_r04_overlapping_windows_go_to_the_later_admission(con):
    con.execute("""INSERT INTO hosp.labevents VALUES
                   (30, 1, NULL, 7, '2150-01-15 13:00', NULL, '4', 4, 'mEq/L')""")
    rules.r01_care_windows(con), rules.r02_excluded_admissions(con)
    rules.r04_attach_by_time(con, "labevents", "labevent_id", "charttime")
    row = table(con, "SELECT * FROM work.attach_labevents WHERE row_id = 30")[0]
    # 13:00 is inside admission 100's window (to 14:00) and admission 101 (from 12:30)
    assert row["hadm_id"] == 101 and row["n_windows"] == 2


def test_r05_keeps_recorded_hadm_and_counts_disagreements(con):
    rules.r01_care_windows(con)
    counts = rules.r05_recorded_hadm_outside_window(con, "hosp.labevents", "x.charttime")
    # labevent 6 (after dischtime, inside the care window) is not flagged; labevent 7 is, and it
    # falls inside admission 101
    assert counts["outside_care_window"] == 1 and counts["inside_another_admission"] == 1
    assert counts["after_care_end"] == 1


def test_r05_day_resolution_compares_dates(con):
    rules.r01_care_windows(con)
    con.execute("""CREATE TABLE hosp.procedures_icd (subject_id INT, hadm_id INT, chartdate DATE);
                   INSERT INTO hosp.procedures_icd VALUES (1, 100, '2150-01-10'), (1, 100, '2150-01-16')""")
    counts = rules.r05_recorded_hadm_outside_window(con, "hosp.procedures_icd", "x.chartdate", True)
    assert counts["outside_care_window"] == 1 and counts["after_care_end"] == 1


def test_r06_flags_icu_rows_outside_the_stay(con):
    counts = rules.r06_recorded_stay_outside_icu(con, "icu.chartevents", "charttime")
    assert counts == {"rows_with_stay": 6, "outside_icu_stay": 2, "outside_by_over_24h": 1}


def test_r07_keeps_reentries_and_flags_units(con):
    rules.r01_care_windows(con)
    counts = rules.r07_icu_stays(con)
    s = {r["stay_id"]: r for r in table(con, "SELECT * FROM work.icu_stay")}
    assert s[1001]["reentry_under_24h"] and s[1001]["hours_since_prev_icu_stay"] == pytest.approx(6)
    assert s[1001]["non_icu_unit"] and not s[1000]["non_icu_unit"]
    assert counts["icu_stays"] == 2                       # never re-grouped
    assert counts["icu_unit_transfers_without_icu_stay"] == 1
    # stay 1001 ends at 16:00, after the care window's end at 14:00
    assert counts["stays_outside_admission_care_window"] == 1


def test_r08_counts_exact_duplicates(con):
    con.execute("INSERT INTO hosp.labevents SELECT * FROM hosp.labevents WHERE labevent_id = 1")
    out = rules.r08_exact_duplicates(con, ["hosp.labevents", "hosp.transfers"])
    assert out["exact_duplicate_rows_dropped"] == 1 and out["by_table"]["hosp.labevents"] == 1


def test_r10_drops_only_chart_copies_of_lab_results(con):
    counts = rules.r10_chartevents_lab_copies(con)
    assert counts == {"lab_category_chart_rows": 3, "copies_dropped": 1}


@pytest.fixture
def unit_map(con):
    cfg = {"MCHC|Blood": {"canonical": "g/dL", "aliases": ["%"]},
           "Lymphs|Blood": {"canonical": "K/uL", "conversions": {"#/uL": 0.001}},
           "D-Dimer|Blood": {"canonical": "ng/mL FEU", "incompatible": ["ng/mL"]}}
    counts = rules.r11_r12_lab_units(con, cfg)
    m = {(r["concept"], r["unit"]): r for r in table(con, "SELECT * FROM work.lab_unit_map")}
    return counts, m


def test_r11_relabels_converts_and_refuses(unit_map):
    counts, m = unit_map
    assert (m["MCHC|Blood", "%"]["status"], m["MCHC|Blood", "%"]["factor"]) == ("alias", 1.0)
    # the configured canonical unit wins over the more frequent one
    assert m["Lymphs|Blood", "K/uL"]["status"] == "canonical"
    assert (m["Lymphs|Blood", "#/uL"]["status"], m["Lymphs|Blood", "#/uL"]["factor"]) == ("converted", 0.001)
    assert m["D-Dimer|Blood", "ng/mL"]["status"] == "incompatible"
    assert m["D-Dimer|Blood", "ng/mL"]["factor"] is None
    assert counts["numeric_rows_relabelled"] == 2 and counts["numeric_rows_converted"] == 2


def test_r11_unlabelled_rows_read_in_the_labelled_unit(unit_map):
    counts, m = unit_map
    # 'U' is canonical although most Index rows have no label
    assert m["Index|Blood", "U"]["status"] == "canonical"
    assert (m["Index|Blood", ""]["status"], m["Index|Blood", ""]["factor"]) == ("unit_missing", 1.0)
    assert counts["numeric_rows_unit_label_missing"] == 2


def test_r11_unconfigured_units_stay_unresolved(unit_map):
    counts, m = unit_map
    assert m["Odd|Blood", "a"]["status"] == "canonical"         # most frequent labelled unit
    assert m["Odd|Blood", "b"]["status"] == "unresolved"
    # an unlabelled row cannot be read in the canonical unit when the concept is ambiguous
    assert m["Odd|Blood", ""]["status"] == "unresolved" and m["Odd|Blood", ""]["factor"] is None
    # D-dimer ng/mL (1 row), Odd b (1) and Odd unlabelled (1)
    assert counts["numeric_rows_unresolved"] == 3
    assert counts["rows_without_numeric_value"] == 1


def test_r12_concepts_group_itemids_without_merging(unit_map):
    counts, m = unit_map
    assert counts["lab_itemids"] == 7 and counts["concepts"] == 6
    assert counts["concepts_with_several_itemids"] == 1


def test_r21_reads_detection_limits_from_comments(con):
    con.execute("ALTER TABLE hosp.labevents ADD COLUMN comments VARCHAR")
    con.execute("""INSERT INTO hosp.d_labitems VALUES (8, 'Troponin T', 'Blood', 'Chemistry')""")
    con.execute("""INSERT INTO hosp.labevents
      (labevent_id, subject_id, hadm_id, itemid, charttime, value, valuenum, valueuom, comments) VALUES
      (80, 1, 100, 8, '2150-01-11 00:00', '0.05', 0.05, 'ng/mL', NULL),              -- numeric: untouched
      (81, 1, 100, 8, '2150-01-11 01:00', NULL, NULL, 'ng/mL', '<0.01.  cTropnT > 0.10 ng/mL suggests MI.'),
      (82, 1, 100, 8, '2150-01-11 02:00', NULL, NULL, 'ng/mL', 'GREATER THAN 20 NG/ML.'),
      (83, 1, 100, 8, '2150-01-11 03:00', NULL, NULL, 'ng/mL', 'less than 1.0.'),
      (84, 1, 100, 8, '2150-01-11 04:00', NULL, NULL, 'ng/mL', '>182*.'),
      (85, 1, 100, 8, '2150-01-11 05:00', NULL, NULL, 'ng/mL', 'Value < 0.01'),     -- limit not at the start
      (86, 1, 100, 8, '2150-01-11 06:00', NULL, NULL, 'ng/mL', '___'),
      (87, 1, 100, 8, '2150-01-11 07:00', NULL, NULL, 'mg/dL', '<0.5.'),            -- unit R11 cannot use
      (88, 1, 100, 8, '2150-01-11 08:00', '<0.01', 0.01, 'ng/mL', '<0.01.')         -- has valuenum: untouched
    """)
    rules.r11_r12_lab_units(con, {})
    counts = rules.r21_censored_lab_results(con)
    z = {r["labevent_id"]: r for r in table(con, "SELECT * FROM work.lab_censored")}
    assert set(z) == {81, 82, 83, 84, 87}
    assert (z[81]["direction"], z[81]["value_canonical"]) == ("below", pytest.approx(0.005))
    assert (z[82]["direction"], z[82]["value_canonical"]) == ("above", 20)
    assert z[83]["value_canonical"] == pytest.approx(0.5)
    assert z[84]["value_canonical"] == 182
    assert z[87]["value_canonical"] is None
    assert counts["limit_in_comment"] == 5 and counts["below_limit"] == 3 and counts["above_limit"] == 2
    assert counts["values_set"] == 4 and counts["unit_not_usable"] == 1


def test_lab_units_yaml_entries_are_well_formed():
    for concept, c in rules.lab_unit_config().items():
        assert "|" in concept and c["canonical"] and c["rationale"]
        assert set(c) <= {"canonical", "aliases", "conversions", "incompatible", "rationale"}
        assert c["canonical"] not in c.get("aliases", []) + list(c.get("conversions", {}))


def test_r13_parses_converts_and_marks(con):
    counts = rules.r13_omr(con)
    rows = table(con, "SELECT * FROM work.omr_value ORDER BY result_name, concept")
    by = {(r["result_name"], r["concept"]): r for r in rows}
    assert by["Weight (Lbs)", "weight"]["value_num"] == pytest.approx(69.85322, rel=1e-6)
    assert by["Height (Inches)", "height"]["status"] == "implausible"     # 12.7 cm, kept
    assert by["Blood Pressure Sitting", "sbp"]["value_num"] == 120
    assert by["Blood Pressure Sitting", "dbp"]["position"] == "sitting"
    assert by["Blood Pressure", None]["status"] == "unparsed"
    assert by["Something new", None]["result_value"] == "7"
    assert counts == {"omr_rows": 5, "converted_to_metric": 1, "blood_pressure_values": 2,
                      "other_numeric": 0, "unparsed_kept_as_text": 2, "implausible_marked": 1}


def test_r16_r17_death_and_followup_by_version(con):
    rules.r02_excluded_admissions(con)
    deaths = rules.r16_death(con)
    d = {r["subject_id"]: r for r in table(con, "SELECT * FROM work.death")}
    assert d[2]["source"] == "admissions.deathtime" and d[2]["resolution"] == "minute"
    assert d[3]["source"] == "patients.dod" and d[3]["resolution"] == "day"
    assert deaths["dates_disagree"] == 0

    rules.r17_followup(con, get_profile("demo-2.2"))
    f = {r["subject_id"]: r for r in table(con, "SELECT * FROM work.followup")}
    assert str(f[1]["last_discharge"]) == "2150-01-20 12:00:00"
    assert f[1]["end_reason"] == "censored_one_year_after_last_discharge"
    # patient 3's death on 2151-01-01 precedes the last discharge (2152): it is a death, not censoring
    assert f[3]["end_reason"] == "death"

    # v3.x: an ED discharge without admission also starts the one-year window
    rules.r17_followup(con, get_profile("3.1"))
    f = {r["subject_id"]: r for r in table(con, "SELECT * FROM work.followup")}
    assert str(f[1]["last_discharge"]) == "2150-02-01 14:00:00"


def test_r18_top_codes_given_and_computed_ages(con):
    counts = rules.r18_age(con)
    a = {r["hadm_id"]: r for r in table(con, "SELECT * FROM work.admission_age")}
    assert a[100]["age"] == 60 and not a[100]["age_top_coded"]
    assert a[200]["age"] is None and a[200]["age_top_coded"]         # anchor_age 91
    assert a[301]["age"] is None and a[301]["age_top_coded"]         # 88 + 2 years = 90
    assert counts["over_89_by_computation"] == 1


def test_r19_moves_the_anchor_group_with_the_admission(con):
    rules.r19_calendar_period(con)
    p = {r["hadm_id"]: r for r in table(con, "SELECT * FROM work.admission_period")}
    assert (p[100]["real_year_from"], p[100]["real_year_to"]) == (2011, 2013)
    assert (p[301]["real_year_from"], p[301]["real_year_to"]) == (2013, 2015)


def test_r20_maps_categories_by_version_and_counts_unexpected(con):
    v2 = rules.r20_insurance_language(con, get_profile("demo-2.2"))
    assert (v2["medicare"], v2["medicaid"], v2["other"], v2["insurance_unexpected"]) == (3, 1, 2, 0)
    assert v2["not_english_or_unknown"] == 1
    con.execute("UPDATE hosp.admissions SET insurance = 'Private' WHERE hadm_id = 301")
    assert rules.r20_insurance_language(con, get_profile("demo-2.2"))["insurance_unexpected"] == 1
    v3 = rules.r20_insurance_language(con, get_profile("3.1"))
    assert v3["insurance_unexpected"] == 0 and v3["other"] == 3


def test_rules_table_lists_every_rule_once_with_a_headline():
    ids = [r.id for r in rules.RULES]
    assert ids == [f"R{i:02d}" for i in range(1, 22)]
    assert set(rules.HEADLINES) == set(ids)
    for r in rules.RULES:
        assert r.problem and r.rule and r.why
