"""Cohort selection, outcome, temporal periods and predictors on synthetic patient histories."""

from __future__ import annotations

import duckdb
import pandas as pd
import pytest

from mimic_histories import cohort as C
from mimic_histories.features import build_features, race_group
from mimic_histories.plan import load_plan

EVENT_COLS = ["subject_id", "hadm_id", "encounter_type", "event_time", "end_time", "time_resolution",
              "available_time", "event_type", "code_system", "code", "label", "concept", "value_num",
              "source_key", "flags"]
PERIOD_COLS = ["subject_id", "period_type", "hadm_id", "start_time", "end_time", "care_start", "detail",
               "age", "age_over_89", "real_year_from", "real_year_to", "insurance_group", "language_group",
               "discharge_location", "in_hospital_death", "flags"]


@pytest.fixture(scope="module")
def plan():
    return load_plan()


def adm(subject, hadm, start, end, *, loc="HOME", age=70, years=(2012, 2014), died=False, flags=None):
    return dict(subject_id=subject, period_type="admission", hadm_id=hadm, start_time=start, end_time=end,
                care_start=start, detail="EW EMER.", age=age, age_over_89=False, real_year_from=years[0],
                real_year_to=years[1], insurance_group="Medicare", language_group="English",
                discharge_location=loc, in_hospital_death=died, flags=flags)


def fu(subject, end, gender="F"):
    return dict(subject_id=subject, period_type="follow_up", start_time="2100-01-01", end_time=end,
                detail=gender)


def dx(subject, hadm, code, seq, available, system="ICD-10-CM"):
    return dict(subject_id=subject, hadm_id=hadm, event_type="diagnosis", code_system=system, code=code,
                value_num=seq, event_time=available, available_time=available, source_key=f"{hadm}-{seq}")


def lab(subject, hadm, itemid, value, time, available=None, encounter="inpatient"):
    return dict(subject_id=subject, hadm_id=hadm, event_type="lab", code=str(itemid), value_num=value,
                event_time=time, available_time=available or time, encounter_type=encounter,
                source_key=f"lab-{subject}-{time}-{itemid}")


def rx(subject, hadm, drug, route, start, stop):
    return dict(subject_id=subject, hadm_id=hadm, event_type="prescription", code=drug,
                label=f"{drug} {route}", event_time=start, end_time=stop, available_time=start,
                source_key=f"rx-{subject}-{drug}-{route}")


def death(subject, time, resolution="day"):
    return dict(subject_id=subject, event_type="death", event_time=time, available_time=time,
                time_resolution=resolution, source_key=f"death-{subject}")


@pytest.fixture(scope="module")
def con():
    periods = [
        # patient 1: earlier non-HF admission, HF index (reduced), later HF admission; dies 200 days later
        adm(1, 10, "2150-03-01 08:00", "2150-03-04 12:00"),
        adm(1, 11, "2151-01-01 08:00", "2151-01-06 12:00"),
        adm(1, 12, "2152-01-01 08:00", "2152-01-03 12:00", years=(2015, 2017)),
        dict(subject_id=1, period_type="icu_stay", hadm_id=11, start_time="2151-01-02 00:00",
             end_time="2151-01-03 00:00"),
        dict(subject_id=1, period_type="ed_visit", start_time="2150-06-01 10:00", end_time="2150-06-01 15:00"),
        fu(1, "2151-07-20"),
        # patient 2: HF admission discharged to hospice
        adm(2, 20, "2160-01-01", "2160-01-05", loc="HOSPICE"), fu(2, "2161-06-01", "M"),
        # patient 3: died in hospital
        adm(3, 30, "2170-01-01", "2170-01-02", loc="DIED", died=True), fu(3, "2170-01-02"),
        # patient 4: 17 years old
        adm(4, 40, "2180-01-01", "2180-01-03", age=17), fu(4, "2182-01-01"),
        # patient 5: short stay, dies on day 365 by date
        adm(5, 50, "2190-01-01 10:00", "2190-01-01 20:00", years=(2008, 2010)), fu(5, "2190-12-31"),
        # patient 6: dies on day 366, followed long enough
        adm(6, 60, "2140-05-01", "2140-05-03", years=(2016, 2018)), fu(6, "2141-05-04"),
        # patient 7: administrative admission (excluded by R07-style flag)
        adm(7, 70, "2130-01-01", "2130-01-02", flags="excluded_admission"), fu(7, "2132-01-01"),
    ]
    events = [
        dx(1, 10, "I480", 1, "2150-03-04 12:00"),        # AF on the earlier admission
        dx(1, 11, "I5022", 1, "2151-01-06 12:00"),       # index principal: HF, reduced
        dx(1, 11, "E119", 2, "2151-01-06 12:00"),        # diabetes coded on the index admission
        dx(1, 12, "I5032", 1, "2152-01-03 12:00"),       # later admission
        dx(1, 12, "C779", 2, "2152-01-03 12:00"),        # metastatic code after time zero: not used
        dx(2, 20, "I509", 1, "2160-01-05"), dx(3, 30, "I509", 1, "2170-01-02"),
        dx(4, 40, "I509", 1, "2180-01-03"), dx(5, 50, "42833", 1, "2190-01-01 20:00", system="ICD-9-CM"),
        dx(6, 60, "I110", 1, "2140-05-03"), dx(7, 70, "I509", 1, "2130-01-02"),
        lab(1, 11, 50983, 131.0, "2151-01-02 06:00"),
        lab(1, 11, 50983, 136.0, "2151-01-05 06:00"),     # last sodium in the window
        lab(1, 11, 50983, 150.0, "2151-01-06 11:00", available="2151-01-06 14:00"),  # reported after time zero
        lab(1, None, 50983, 140.0, "2150-08-01 09:00", encounter="outpatient"),
        lab(1, None, 50912, 1.1, "2150-08-01 09:05", encounter="outpatient"),
        lab(1, None, 50912, 1.0, "2150-09-01 09:00", encounter="outpatient"),
        rx(1, 11, "Furosemide", "PO", "2151-01-02 08:00", "2151-01-07 08:00"),
        rx(1, 11, "Metoprolol Tartrate", "IV", "2151-01-02 08:00", "2151-01-07 08:00"),
        rx(1, 11, "Lisinopril", "PO", "2151-01-02 08:00", "2151-01-04 08:00"),   # stopped > 24 h before
        dict(subject_id=1, event_type="outpatient_measurement", concept="bmi", value_num=31.5,
             event_time="2150-12-01", available_time="2150-12-01", source_key="omr-1"),
        death(1, "2151-07-25"), death(3, "2170-01-02"), death(5, "2190-12-31"), death(6, "2141-05-04"),
    ]
    c = duckdb.connect()
    c.execute("CREATE SCHEMA history; CREATE SCHEMA hosp;")
    ev_types = {"value_num": "DOUBLE", "subject_id": "INTEGER", "hadm_id": "INTEGER"}
    c.execute("CREATE TABLE history.events (" + ", ".join(
        f"{k} {ev_types.get(k, 'TIMESTAMP' if k.endswith('time') else 'VARCHAR')}" for k in EVENT_COLS) + ")")
    pe_types = {"subject_id": "INTEGER", "hadm_id": "INTEGER", "age": "INTEGER", "age_over_89": "BOOLEAN",
                "real_year_from": "INTEGER", "real_year_to": "INTEGER", "in_hospital_death": "BOOLEAN"}
    c.execute("CREATE TABLE history.periods (" + ", ".join(
        f"{k} {pe_types.get(k, 'TIMESTAMP' if k.endswith(('time', 'start')) else 'VARCHAR')}"
        for k in PERIOD_COLS) + ")")
    for table, rows, cols in (("history.events", events, EVENT_COLS), ("history.periods", periods, PERIOD_COLS)):
        frame = pd.DataFrame([{k: r.get(k) for k in cols} for r in rows])
        c.register("f", frame)
        c.execute(f"INSERT INTO {table} SELECT * FROM f")
        c.unregister("f")
    c.execute("CREATE TABLE hosp.admissions (hadm_id INTEGER, race VARCHAR)")
    c.execute("INSERT INTO hosp.admissions VALUES (11, 'WHITE - OTHER EUROPEAN'), (50, 'BLACK/AFRICAN')")
    c.execute("CREATE TABLE hosp.d_labitems (itemid INTEGER, label VARCHAR, fluid VARCHAR, category VARCHAR)")
    c.execute("INSERT INTO hosp.d_labitems VALUES (50983, 'Sodium', 'Blood', 'Chemistry'), "
              "(50912, 'Creatinine', 'Blood', 'Chemistry')")
    yield c
    c.close()


@pytest.fixture(scope="module")
def cand(con, plan):
    return C.candidates(con, plan)


def test_candidates_are_principal_hf_admissions(cand):
    assert sorted(cand["hadm_id"]) == [11, 12, 20, 30, 40, 50, 60, 70]
    assert dict(zip(cand["hadm_id"], cand["icd_version"]))[50] == 9


def test_selection_steps_and_index(cand):
    ix = C.select_index(cand)
    assert sorted(ix["hadm_id"]) == [11, 50, 60]           # earliest per patient; 2, 3, 4, 7 excluded
    s2 = C.select_index(cand, C.Variant("S2", keep_hospice=True))
    assert 20 in set(s2["hadm_id"])
    s3 = C.select_index(cand, C.Variant("S3", min_stay_hours=24.0))
    assert 50 not in set(s3["hadm_id"])                     # a 10-hour stay
    flow = C.cohort_flow(cand)
    assert flow["step"].iloc[0] == "candidates" and flow["admissions"].iloc[0] == 8
    assert flow["step"].iloc[-1] == "earliest_per_patient" and flow["patients"].iloc[-1] == 3


def test_outcome_counts_day_resolution_deaths_by_date(cand):
    ix = C.select_index(cand).set_index("hadm_id")
    assert ix.loc[11, "death_365"] == 1 and ix.loc[11, "death_91_365"] == 1 and ix.loc[11, "death_0_30"] == 0
    assert ix.loc[50, "days_to_death"] == 364 and ix.loc[50, "death_365"] == 1
    assert ix.loc[60, "days_to_death"] == 366 and ix.loc[60, "death_365"] == 0
    assert ix["followup_complete"].all()
    C.check_followup(ix)


def test_incomplete_follow_up_stops_the_run_without_values(cand):
    ix = C.select_index(cand).copy()
    ix.loc[ix["hadm_id"] == 60, "followup_complete"] = False
    with pytest.raises(C.FollowUpError) as e:
        C.check_followup(ix)
    assert not any(ch.isdigit() for ch in str(e.value).replace("365", "").replace("R17", ""))


def test_period_is_the_floor_of_the_clipped_midpoint():
    df = pd.DataFrame({"real_year_from": [2008, 2011, 2020, 2003, 2024],
                       "real_year_to": [2010, 2013, 2022, 2005, 2026]})
    assert list(C.index_period(df, (2008, 2022))) == [2009, 2012, 2021, 2008, 2022]
    assert list(C.index_period(df, (2008, 2019))) == [2009, 2012, 2019, 2008, 2019]
    out = C.assign_splits(df, {"s": {"development": [2008, 2011], "test": [2012, 2019]}}, (2008, 2019))
    assert list(out["split_s"]) == ["development", "test", "test", "development", "test"]
    df2 = pd.DataFrame({"real_year_from": [2010], "real_year_to": [2013]})
    out2 = C.assign_splits(df2, {"s": {"development": [2008, 2011], "test": [2012, 2019]}}, (2008, 2019))
    assert bool(out2["straddles_s"].iloc[0])


def test_code_condition_matches_prefixes_and_ranges():
    c = duckdb.connect()
    c.execute("CREATE TABLE t (code VARCHAR, code_system VARCHAR)")
    c.execute("INSERT INTO t VALUES ('I5022', 'ICD-10-CM'), ('4280', 'ICD-9-CM'), ('I10', 'ICD-10-CM'), "
              "('2504', 'ICD-9-CM'), ('I5022', 'ICD-9-CM')")
    spec = {"ICD-10-CM": {"prefixes": ["I50"]}, "ICD-9-CM": {"prefixes": ["428"], "ranges": [["2500", "2503"]]}}
    hits = c.execute(f"SELECT code, code_system FROM t WHERE {C.code_condition(spec)} ORDER BY 1").fetchall()
    assert hits == [("4280", "ICD-9-CM"), ("I5022", "ICD-10-CM")]


@pytest.fixture(scope="module")
def feats(con, cand, plan):
    return build_features(con, C.select_index(cand), plan)


def test_features_have_every_predictor(feats, plan):
    names = [p["name"] for p in plan["predictors"]]
    assert list(feats.columns[:len(names)]) == names
    assert sorted(feats.index) == [11, 50, 60]


def test_features_respect_windows_and_availability(feats):
    f = feats.loc[11]
    assert f["sodium"] == 136.0                     # last in the window; the later result arrived too late
    assert f["prior_admissions_365d"] == 1 and f["prior_ed_visits_365d"] == 1
    assert f["outpatient_lab_days_365d"] == 2       # two distinct days
    assert f["icu_during_index"] == 1
    assert f["atrial_fibrillation"] == 1 and f["prior_only__atrial_fibrillation"] == 1
    assert f["diabetes"] == 1 and f["prior_only__diabetes"] == 0
    assert f["metastatic_solid_tumour"] == 0        # coded on a later admission
    assert f["hf_type"] == "reduced" and f["prior_hf_admission"] == 0
    assert f["loop_diuretic"] == 1 and f["beta_blocker"] == 0 and f["ras_inhibitor"] == 0
    assert f["bmi"] == 31.5 and pd.isna(f["systolic_bp"])
    assert f["discharge_destination"] == "home" and f["admission_type_group"] == "emergency"
    assert f["length_of_stay"] == pytest.approx(5 + 4 / 24)
    assert feats.loc[50, "hf_type"] == "preserved" and pd.isna(feats.loc[50, "sodium"])


def test_race_group_is_mapped_for_subgroups_only(plan):
    g = race_group(pd.Series(["WHITE - OTHER EUROPEAN", None, "SOMETHING ELSE"]), plan["categories"]["race_group"])
    assert g.iloc[0] == "White" and g.iloc[1] == "Unknown" and g.iloc[2] == "Other"
    assert "race_group" not in [p["name"] for p in plan["predictors"]]
