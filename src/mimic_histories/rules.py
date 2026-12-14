"""Reconciliation rules. Each rule is one function that reads the source tables (schemas hosp, icu),
writes its result to schema ``work`` and returns the number of records it affects.

Rules never change a source value in place. They add derived tables (windows, attachments, flags,
unit maps), and the history build (histories.py) reads source rows through them, recording on every
derived row the source table and the rule that placed it.

R01 admission care window        R07 ICU stays as published       R13 OMR parsing
R02 excluded admissions          R08 exact duplicates             R14 event and available time
R03 admission sequence           R09 repeated measurements kept   R15 day-resolution times
R04 attach rows by time          R10 chartevents lab copies       R16 one death per patient
R05 recorded hadm_id kept        R11 lab unit harmonisation       R17 follow-up end
R06 recorded stay_id kept        R12 lab concept key              R21 lab results beyond a limit
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from importlib import resources

import duckdb
import yaml

from .versions import VersionProfile

WORK = "work"


def ensure_work(con: duckdb.DuckDBPyConnection) -> None:
    con.execute(f"CREATE SCHEMA IF NOT EXISTS {WORK}")


def _one(con, sql: str) -> dict:
    cur = con.execute(sql)
    cols = [d[0] for d in cur.description]
    row = cur.fetchone()
    return {c: (int(v) if isinstance(v, int) else v) for c, v in zip(cols, row)}


# --- admissions -----------------------------------------------------------------------------------

def r01_care_windows(con) -> dict:
    """R01: the care window of an admission runs from the earlier of ED registration and admission
    to the later of the administrative discharge and the transfers 'discharge' event.
    admittime and dischtime themselves are kept unchanged for length of stay and outcomes."""
    ensure_work(con)
    con.execute(f"""
    CREATE OR REPLACE TABLE {WORK}.admission_window AS
    WITH d AS (SELECT hadm_id, max(intime) AS discharge_event_time
               FROM hosp.transfers WHERE eventtype = 'discharge' GROUP BY hadm_id)
    SELECT a.subject_id, a.hadm_id, a.admittime, a.dischtime, a.deathtime, a.edregtime,
           d.discharge_event_time,
           CASE WHEN a.edregtime IS NOT NULL AND a.edregtime < a.admittime THEN a.edregtime
                ELSE a.admittime END AS care_start,
           CASE WHEN d.discharge_event_time > a.dischtime THEN d.discharge_event_time
                ELSE a.dischtime END AS care_end,
           (a.edregtime IS NOT NULL AND a.edregtime < a.admittime) AS start_extended_to_ed,
           coalesce(date_diff('second', a.dischtime, d.discharge_event_time) >= 60, false)
             AS end_extended_by_1_min_or_more
    FROM hosp.admissions a LEFT JOIN d USING (hadm_id)
    """)
    return _one(con, f"""
      SELECT count(*) AS admissions,
             count(*) FILTER (start_extended_to_ed) AS start_extended_to_ed_registration,
             count(*) FILTER (end_extended_by_1_min_or_more) AS end_extended_by_1_min_or_more
      FROM {WORK}.admission_window""")


def r02_excluded_admissions(con) -> dict:
    """R02: exclude administrative accounts that are not hospitalisations of a living patient:
    admissions with discharge before admission, and admissions starting at or after the patient's
    in-hospital death on another admission (organ-donor accounts, [T-admissions])."""
    ensure_work(con)
    con.execute(f"""
    CREATE OR REPLACE TABLE {WORK}.excluded_admission AS
    SELECT a.hadm_id, a.subject_id,
           CASE WHEN a.dischtime < a.admittime THEN 'negative_length_of_stay'
                ELSE 'starts_after_in_hospital_death' END AS reason
    FROM hosp.admissions a
    WHERE a.dischtime < a.admittime
       OR EXISTS (SELECT 1 FROM hosp.admissions b
                  WHERE b.subject_id = a.subject_id AND b.hadm_id <> a.hadm_id
                    AND b.deathtime IS NOT NULL AND a.admittime >= b.deathtime)
    """)
    return _one(con, f"""
      SELECT count(*) AS excluded_admissions,
             count(*) FILTER (reason = 'negative_length_of_stay') AS negative_length_of_stay,
             count(*) FILTER (reason = 'starts_after_in_hospital_death') AS starts_after_in_hospital_death
      FROM {WORK}.excluded_admission""")


def r03_admission_sequence(con) -> dict:
    """R03: admissions are never merged. Each records the gap from the previous admission's
    discharge; back-to-back (< 24 h) and overlapping admissions are flagged."""
    ensure_work(con)
    con.execute(f"""
    CREATE OR REPLACE TABLE {WORK}.admission_sequence AS
    WITH a AS (
      SELECT w.*, lag(w.hadm_id) OVER s AS prev_hadm_id, lag(w.dischtime) OVER s AS prev_dischtime,
             row_number() OVER s AS admission_number
      FROM {WORK}.admission_window w
      WHERE w.hadm_id NOT IN (SELECT hadm_id FROM {WORK}.excluded_admission)
      WINDOW s AS (PARTITION BY w.subject_id ORDER BY w.admittime, w.hadm_id))
    SELECT subject_id, hadm_id, admission_number, prev_hadm_id,
           date_diff('minute', prev_dischtime, admittime) / 60.0 AS hours_since_prev_discharge,
           coalesce(admittime < prev_dischtime, false) AS overlaps_previous,
           coalesce(admittime >= prev_dischtime AND admittime < prev_dischtime + INTERVAL 24 HOUR, false)
             AS back_to_back
    FROM a
    """)
    return _one(con, f"""
      SELECT count(*) AS admissions_kept,
             count(*) FILTER (back_to_back) AS back_to_back_under_24h,
             count(*) FILTER (overlaps_previous) AS overlapping_previous
      FROM {WORK}.admission_sequence""")


# --- attaching events to encounters --------------------------------------------------------------

def r04_attach_by_time(con, table: str, id_col: str, time_expr: str) -> dict:
    """R04: a row with no hadm_id is attached to the admission whose care window (R01) contains its
    time; if several do, to the one that started last. Otherwise, a row inside an ED visit with no
    admission is attached to that ED visit (its transfer_id); every other row is outpatient, flagged
    when it falls within 24 h before an admission (it is not attached to it)."""
    ensure_work(con)
    out = f"{WORK}.attach_{table}"
    con.execute(f"""
    CREATE OR REPLACE TABLE {out} AS
    WITH r AS (SELECT {id_col} AS row_id, subject_id, {time_expr} AS t
               FROM hosp.{table} WHERE hadm_id IS NULL),
    w AS (SELECT * FROM {WORK}.admission_window
          WHERE hadm_id NOT IN (SELECT hadm_id FROM {WORK}.excluded_admission)),
    adm AS (
      SELECT r.row_id, arg_max(w.hadm_id, w.care_start) AS hadm_id, count(*) AS n_windows
      FROM r JOIN w ON w.subject_id = r.subject_id AND r.t BETWEEN w.care_start AND w.care_end
      GROUP BY r.row_id),
    ed AS (
      SELECT r.row_id, arg_max(t.transfer_id, t.intime) AS ed_transfer_id
      FROM r JOIN hosp.transfers t
        ON t.subject_id = r.subject_id AND upper(t.eventtype) = 'ED' AND t.hadm_id IS NULL
       AND r.t BETWEEN t.intime AND t.outtime
      GROUP BY r.row_id)
    SELECT r.row_id, r.subject_id, adm.hadm_id,
           CASE WHEN adm.hadm_id IS NULL THEN ed.ed_transfer_id END AS ed_transfer_id,
           CASE WHEN adm.hadm_id IS NOT NULL THEN 'admission'
                WHEN ed.ed_transfer_id IS NOT NULL THEN 'ed_visit'
                ELSE 'outpatient' END AS encounter_type,
           coalesce(adm.n_windows, 0) AS n_windows,
           (adm.hadm_id IS NULL AND ed.ed_transfer_id IS NULL AND EXISTS (
              SELECT 1 FROM w WHERE w.subject_id = r.subject_id
                AND r.t >= w.care_start - INTERVAL 24 HOUR AND r.t < w.care_start)) AS pre_admission_24h,
           'R04' AS rule
    FROM r LEFT JOIN adm USING (row_id) LEFT JOIN ed USING (row_id)
    """)
    return _one(con, f"""
      SELECT count(*) AS rows_without_hadm,
             count(*) FILTER (encounter_type = 'admission') AS attached_to_admission,
             count(*) FILTER (n_windows > 1) AS inside_several_windows,
             count(*) FILTER (encounter_type = 'ed_visit') AS attached_to_ed_visit,
             count(*) FILTER (encounter_type = 'outpatient') AS outpatient,
             count(*) FILTER (pre_admission_24h) AS outpatient_within_24h_before_admission
      FROM {out}""")


def r05_recorded_hadm_outside_window(con, table: str, time_expr: str, date_only: bool = False,
                                     where: str | None = None) -> dict:
    """R05: a row with a recorded hadm_id keeps it, even when its time falls outside that admission's
    care window; such rows are flagged, and counted separately when they fall inside another
    admission's window (the recorded link and the time disagree). Day-resolution columns (R15) are
    compared with the window's dates."""
    if date_only:
        t, cs, ce = f"CAST({time_expr} AS DATE)", "CAST(care_start AS DATE)", "CAST(care_end AS DATE)"
    else:
        t, cs, ce = time_expr, "care_start", "care_end"
    sql = f"""
    WITH x AS (SELECT x.subject_id, x.hadm_id, {t} AS t FROM {table} x
               WHERE x.hadm_id IS NOT NULL {"AND " + where if where else ""}),
    w AS (SELECT subject_id, hadm_id, {cs} AS care_start, {ce} AS care_end FROM {WORK}.admission_window),
    o AS (SELECT x.*, w.care_start, w.care_end FROM x JOIN w USING (hadm_id, subject_id)
          WHERE x.t < w.care_start OR x.t > w.care_end)
    SELECT (SELECT count(*) FROM x) AS rows_with_hadm,
           count(*) AS outside_care_window,
           count(*) FILTER (t < care_start) AS before_care_start,
           count(*) FILTER (t > care_end) AS after_care_end,
           count(*) FILTER (EXISTS (SELECT 1 FROM w w2
                                    WHERE w2.subject_id = o.subject_id AND w2.hadm_id <> o.hadm_id
                                      AND o.t BETWEEN w2.care_start AND w2.care_end))
             AS inside_another_admission
    FROM o
    """
    return _one(con, sql)


def r06_recorded_stay_outside_icu(con, table: str, time_expr: str) -> dict:
    """R06: ICU rows keep their recorded stay_id; rows timed outside the stay's intime-outtime are
    flagged with the side and the distance."""
    return _one(con, f"""
      SELECT count(*) AS rows_with_stay,
             count(*) FILTER (x.{time_expr} < i.intime OR x.{time_expr} > i.outtime) AS outside_icu_stay,
             count(*) FILTER (x.{time_expr} < i.intime - INTERVAL 24 HOUR
                              OR x.{time_expr} > i.outtime + INTERVAL 24 HOUR) AS outside_by_over_24h
      FROM {table} x JOIN icu.icustays i USING (stay_id)""")


def r07_icu_stays(con) -> dict:
    """R07: ICU stays are used as published: re-entries within 24 h keep their own stay_id (the
    hours since the previous ICU stay are recorded); stays that start or end in a non-ICU unit are
    flagged; ICU-unit transfers covered by no ICU stay remain ward stays. Stays are never clipped to
    their admission; those reaching outside its care window (R01) are counted."""
    ensure_work(con)
    icu = "regexp_matches({c}, '(ICU|Intensive Care|CCU)')"
    con.execute(f"""
    CREATE OR REPLACE TABLE {WORK}.icu_stay AS
    SELECT i.subject_id, i.hadm_id, i.stay_id, i.intime, i.outtime, i.first_careunit, i.last_careunit,
           date_diff('minute', lag(i.outtime) OVER s, i.intime) / 60.0 AS hours_since_prev_icu_stay,
           coalesce(lag(i.hadm_id) OVER s = i.hadm_id
                    AND i.intime < lag(i.outtime) OVER s + INTERVAL 24 HOUR, false) AS reentry_under_24h,
           NOT ({icu.format(c='i.first_careunit')} AND {icu.format(c='i.last_careunit')}) AS non_icu_unit
    FROM icu.icustays i
    WINDOW s AS (PARTITION BY i.subject_id ORDER BY i.intime, i.stay_id)
    """)
    uncovered = con.execute(f"""
      SELECT count(*) FROM hosp.transfers t
      WHERE {icu.format(c='t.careunit')} AND NOT EXISTS (
        SELECT 1 FROM icu.icustays i WHERE i.subject_id = t.subject_id
          AND t.intime >= i.intime AND t.intime < i.outtime)""").fetchone()[0]
    out = _one(con, f"""
      SELECT count(*) AS icu_stays,
             count(*) FILTER (reentry_under_24h) AS reentry_under_24h_same_admission,
             count(*) FILTER (non_icu_unit) AS starting_or_ending_in_non_icu_unit
      FROM {WORK}.icu_stay""")
    outside = con.execute(f"""
      SELECT count(*) FROM {WORK}.icu_stay i JOIN {WORK}.admission_window w USING (hadm_id)
      WHERE i.intime < w.care_start OR i.outtime > w.care_end""").fetchone()[0]
    out["icu_unit_transfers_without_icu_stay"] = int(uncovered)
    out["stays_outside_admission_care_window"] = int(outside)
    return out


# --- duplicates -----------------------------------------------------------------------------------

def r08_exact_duplicates(con, tables: list[str]) -> dict:
    """R08: exact duplicate rows (every column equal) are dropped; the history reads
    SELECT DISTINCT from each source table."""
    out = {}
    for t in tables:
        n, d = con.execute(f"SELECT (SELECT count(*) FROM {t}), "
                           f"(SELECT count(*) FROM (SELECT DISTINCT * FROM {t}))").fetchone()
        out[t] = int(n - d)
    return {"exact_duplicate_rows_dropped": sum(out.values()), "by_table": out}


def r09_repeated_measurements(con) -> dict:
    """R09: repeated measurements are distinct events and are all kept: lab results with the same
    patient, test and time but separate specimens, and multi-select chart items charted together."""
    lab = _one(con, """
      SELECT coalesce(sum(n), 0) AS lab_rows_sharing_patient_test_time
      FROM (SELECT count(*) AS n FROM hosp.labevents GROUP BY subject_id, itemid, charttime
            HAVING count(*) > 1)""")
    chart = _one(con, """
      SELECT coalesce(sum(n), 0) AS chart_rows_sharing_stay_item_time
      FROM (SELECT count(*) AS n FROM icu.chartevents GROUP BY stay_id, itemid, charttime
            HAVING count(*) > 1)""")
    return {**lab, **chart}


def r10_chartevents_lab_copies(con) -> dict:
    """R10: chartevents rows in the d_items category 'Labs' that repeat a labevents result (same
    patient, same charttime, same numeric value) are dropped; labevents is the ground truth
    [T-chartevents]. Lab-category rows with no labevents match (e.g. finger-stick glucose) are kept."""
    ensure_work(con)
    con.execute(f"""
    CREATE OR REPLACE TABLE {WORK}.chartevents_lab_copy AS
    SELECT DISTINCT c.stay_id, c.itemid, c.charttime, c.value
    FROM icu.chartevents c JOIN icu.d_items d USING (itemid)
    WHERE d.category = 'Labs' AND c.valuenum IS NOT NULL
      AND EXISTS (SELECT 1 FROM hosp.labevents l WHERE l.subject_id = c.subject_id
                  AND l.charttime = c.charttime AND l.valuenum = c.valuenum)
    """)
    return _one(con, f"""
      SELECT (SELECT count(*) FROM icu.chartevents c JOIN icu.d_items d USING (itemid)
              WHERE d.category = 'Labs') AS lab_category_chart_rows,
             (SELECT count(*) FROM icu.chartevents c JOIN {WORK}.chartevents_lab_copy k
                USING (stay_id, itemid, charttime, value)) AS copies_dropped""")


# --- units and concepts ---------------------------------------------------------------------------

def lab_unit_config() -> dict:
    text = resources.files("mimic_histories.resources").joinpath("lab_units.yaml").read_text()
    return yaml.safe_load(text)["concepts"]


def r11_r12_lab_units(con, config: dict | None = None) -> dict:
    """R12: every lab itemid keeps its identity and gets a concept key "label|fluid" from d_labitems,
    which groups itemids measuring the same thing (e.g. blood-gas and chemistry glucose); whether an
    analysis pools the itemids of a concept is decided in its analysis plan.
    R11: each concept has one canonical unit (lab_units.yaml, else its most frequent unit among
    numeric rows). Numeric rows in another unit are converted when the table gives an alias or a
    factor, and otherwise kept as 'unresolved' with no numeric value used. Rows without a numeric
    value are 'qualitative'. A numeric row with no unit is read in the canonical unit
    ('unit_missing'), unless the concept also has unresolved or incompatible units."""
    ensure_work(con)
    config = lab_unit_config() if config is None else config
    con.execute(f"""
    CREATE OR REPLACE TEMP TABLE _unit_cfg (concept VARCHAR, unit VARCHAR, kind VARCHAR, factor DOUBLE)""")
    rows = []
    for concept, c in config.items():
        rows.append((concept, c["canonical"], "canonical", 1.0))
        rows += [(concept, u, "alias", 1.0) for u in c.get("aliases", [])]
        rows += [(concept, u, "converted", float(f)) for u, f in c.get("conversions", {}).items()]
        rows += [(concept, u, "incompatible", None) for u in c.get("incompatible", [])]
    if rows:
        con.executemany("INSERT INTO _unit_cfg VALUES (?, ?, ?, ?)", rows)
    con.execute(f"""
    CREATE OR REPLACE TABLE {WORK}.lab_unit_map AS
    WITH used AS (
      SELECT l.itemid, coalesce(d.label, '?') || '|' || coalesce(d.fluid, '?') AS concept,
             coalesce(l.valueuom, '') AS unit,
             count(*) AS n_rows, count(l.valuenum) AS n_numeric
      FROM hosp.labevents l JOIN hosp.d_labitems d USING (itemid) GROUP BY ALL),
    freq AS (
      SELECT concept, first(unit ORDER BY unit = '', n DESC, unit) AS frequent_unit FROM (
        SELECT concept, unit, sum(n_numeric) AS n FROM used WHERE n_numeric > 0 GROUP BY concept, unit)
      GROUP BY concept),
    canon AS (
      SELECT f.concept, coalesce(c.unit, f.frequent_unit) AS canonical_unit
      FROM freq f LEFT JOIN _unit_cfg c ON c.concept = f.concept AND c.kind = 'canonical'),
    first_pass AS (
      SELECT u.itemid, u.concept, u.unit, u.n_rows, u.n_numeric, k.canonical_unit,
             CASE WHEN u.n_numeric = 0 THEN 'qualitative'
                  WHEN u.unit = k.canonical_unit THEN 'canonical'
                  WHEN c.kind IN ('alias', 'converted', 'incompatible') THEN c.kind
                  WHEN u.unit = '' THEN 'unit_missing'
                  ELSE 'unresolved' END AS status,
             CASE WHEN u.unit = k.canonical_unit THEN 1.0 WHEN c.kind IN ('alias', 'converted') THEN c.factor
                  WHEN u.unit = '' THEN 1.0 END AS factor
      FROM used u LEFT JOIN canon k USING (concept)
      LEFT JOIN _unit_cfg c ON c.concept = u.concept AND c.unit = u.unit AND c.kind <> 'canonical')
    SELECT itemid, concept, unit, n_rows, n_numeric, canonical_unit,
           CASE WHEN status = 'unit_missing' AND bool_or(status IN ('incompatible', 'unresolved'))
                     OVER (PARTITION BY concept) THEN 'unresolved' ELSE status END AS status,
           CASE WHEN status IN ('qualitative', 'incompatible', 'unresolved') THEN NULL
                WHEN status = 'unit_missing' AND bool_or(status IN ('incompatible', 'unresolved'))
                     OVER (PARTITION BY concept) THEN NULL
                ELSE factor END AS factor
    FROM first_pass
    """)
    counts = _one(con, f"""
      SELECT count(DISTINCT itemid) AS lab_itemids, count(DISTINCT concept) AS concepts,
             count(DISTINCT concept) FILTER (concept IN (
               SELECT concept FROM {WORK}.lab_unit_map GROUP BY concept HAVING count(DISTINCT itemid) > 1))
               AS concepts_with_several_itemids,
             sum(n_numeric) FILTER (status = 'canonical') AS numeric_rows_canonical,
             sum(n_numeric) FILTER (status = 'alias') AS numeric_rows_relabelled,
             sum(n_numeric) FILTER (status = 'converted') AS numeric_rows_converted,
             sum(n_numeric) FILTER (status = 'unit_missing') AS numeric_rows_unit_label_missing,
             sum(n_numeric) FILTER (status IN ('incompatible', 'unresolved')) AS numeric_rows_unresolved,
             sum(n_rows - n_numeric) AS rows_without_numeric_value
      FROM {WORK}.lab_unit_map""")
    return {k: (0 if v is None else int(v)) for k, v in counts.items()}


# A detection limit at the start of a lab comment: '<0.01.', '>182*.', 'LESS THAN 10.', 'GREATER THAN 20 NG/ML.'
LIMIT_PATTERN = r"(?i)^\s*(<|>|LESS THAN|GREATER THAN)\s*([0-9]*\.?[0-9]+)"


def r21_censored_lab_results(con) -> dict:
    """R21: a result beyond a detection limit has no valuenum; the limit is written only in the comments.
    When valuenum is empty and the comment starts with '<' or 'LESS THAN' and a number x, the value is
    x / 2; '>' or 'GREATER THAN' and x gives x. The value is in the row's unit and is converted to the
    canonical unit through the R11 unit map; a row whose unit R11 cannot use keeps no value.
    Pre-specified in the analysis plan (docs/05_analysis_plan.md, section 6.3). Runs after R11."""
    ensure_work(con)
    con.execute(f"""
    CREATE OR REPLACE TABLE {WORK}.lab_censored AS
    WITH c AS (
      SELECT l.labevent_id, l.itemid, coalesce(l.valueuom, '') AS unit,
             upper(regexp_extract(l.comments, '{LIMIT_PATTERN}', 1)) AS sign,
             TRY_CAST(regexp_extract(l.comments, '{LIMIT_PATTERN}', 2) AS DOUBLE) AS limit_value
      FROM hosp.labevents l
      WHERE l.valuenum IS NULL AND regexp_matches(l.comments, '{LIMIT_PATTERN}'))
    SELECT c.labevent_id, c.itemid, c.unit, c.limit_value,
           CASE WHEN c.sign IN ('<', 'LESS THAN') THEN 'below' ELSE 'above' END AS direction,
           CASE WHEN c.sign IN ('<', 'LESS THAN') THEN c.limit_value / 2 ELSE c.limit_value END
             * coalesce(m.factor, CASE WHEN c.unit = m.canonical_unit THEN 1.0 END) AS value_canonical,
           m.canonical_unit
    FROM c LEFT JOIN {WORK}.lab_unit_map m ON m.itemid = c.itemid AND m.unit = c.unit
    """)
    counts = _one(con, f"""
      SELECT (SELECT count(*) FROM hosp.labevents WHERE valuenum IS NULL) AS rows_without_numeric_value,
             count(*) AS limit_in_comment,
             count(*) FILTER (direction = 'below') AS below_limit,
             count(*) FILTER (direction = 'above') AS above_limit,
             count(value_canonical) AS values_set,
             count(*) - count(value_canonical) AS unit_not_usable
      FROM {WORK}.lab_censored""")
    return {k: (0 if v is None else int(v)) for k, v in counts.items()}


# --- OMR ------------------------------------------------------------------------------------------

# Plausible ranges after conversion; values outside are kept but marked 'implausible' (R13).
OMR_PLAUSIBLE = {"weight": (20, 350), "height": (100, 230), "bmi": (10, 80), "egfr": (0, 200),
                 "sbp": (50, 300), "dbp": (20, 200)}

OMR_PATTERNS = [
    # (regex on result_name, concept, unit, factor); blood pressure is split into two concepts
    (r"^Weight \(Lbs\)$", "weight", "kg", 0.45359237),
    (r"^Height \(Inches\)$", "height", "cm", 2.54),
    (r"^BMI \(kg/m2\)$", "bmi", "kg/m2", 1.0),
    (r"^eGFR", "egfr", "mL/min/1.73m2", 1.0),
]


def r13_omr(con) -> dict:
    """R13: OMR results are parsed: weight in pounds to kg, height in inches to cm, BMI and eGFR as
    numbers, and blood pressure strings 'sys/dia' into systolic and diastolic values in mmHg, with the
    position (sitting, lying, standing) kept as a qualifier. Results that do not parse are kept as text;
    parsed values outside a plausible range (OMR_PLAUSIBLE) are kept and marked 'implausible'."""
    ensure_work(con)
    cases = "\n".join(
        f"WHEN regexp_matches(result_name, '{p}') THEN '{c}'" for p, c, _, _ in OMR_PATTERNS)
    units = "\n".join(f"WHEN '{c}' THEN '{u}'" for _, c, u, _ in OMR_PATTERNS)
    factors = "\n".join(f"WHEN '{c}' THEN {f}" for _, c, _, f in OMR_PATTERNS)
    plausible = " ".join(f"WHEN '{c}' THEN value_num BETWEEN {lo} AND {hi}"
                         for c, (lo, hi) in OMR_PLAUSIBLE.items())
    con.execute(f"""
    CREATE OR REPLACE TABLE {WORK}.omr_value AS
    WITH parsed AS (
    WITH o AS (
      SELECT subject_id, chartdate, seq_num, result_name, result_value,
             CASE {cases}
                  WHEN regexp_matches(result_name, '^Blood Pressure') THEN 'blood_pressure'
                  ELSE NULL END AS concept,
             nullif(trim(lower(regexp_replace(result_name, '^Blood Pressure ?', ''))), '') AS bp_position
      FROM hosp.omr),
    num AS (
      SELECT o.*, 'single' AS part, TRY_CAST(result_value AS DOUBLE) AS raw
      FROM o WHERE concept IS NOT NULL AND concept <> 'blood_pressure'),
    bp AS (
      SELECT o.*, p.part,
             TRY_CAST(CASE p.part WHEN 'systolic' THEN split_part(result_value, '/', 1)
                                  ELSE split_part(result_value, '/', 2) END AS DOUBLE) AS raw
      FROM o, (VALUES ('systolic'), ('diastolic')) p(part)
      WHERE concept = 'blood_pressure' AND regexp_matches(result_value, '^\\d+(\\.\\d+)?/\\d+(\\.\\d+)?$'))
    SELECT subject_id, chartdate, seq_num, result_name, result_value,
           concept, NULL AS position, raw * CASE concept {factors} END AS value_num,
           CASE concept {units} END AS unit,
           CASE WHEN raw IS NULL THEN 'unparsed' ELSE 'parsed' END AS status
    FROM num
    UNION ALL
    SELECT subject_id, chartdate, seq_num, result_name, result_value,
           CASE part WHEN 'systolic' THEN 'sbp' ELSE 'dbp' END, bp_position, raw, 'mmHg',
           CASE WHEN raw IS NULL THEN 'unparsed' ELSE 'parsed' END
    FROM bp
    UNION ALL
    SELECT subject_id, chartdate, seq_num, result_name, result_value, NULL, NULL, NULL, NULL, 'unparsed'
    FROM o WHERE concept IS NULL
       OR (concept = 'blood_pressure'
           AND NOT regexp_matches(result_value, '^\\d+(\\.\\d+)?/\\d+(\\.\\d+)?$')))
    SELECT * REPLACE (CASE WHEN status = 'parsed' AND NOT (CASE concept {plausible} ELSE true END)
                           THEN 'implausible' ELSE status END AS status)
    FROM parsed
    """)
    return _one(con, f"""
      SELECT (SELECT count(*) FROM hosp.omr) AS omr_rows,
             count(*) FILTER (status = 'parsed' AND concept IN ('weight', 'height')) AS converted_to_metric,
             count(*) FILTER (status = 'parsed' AND concept IN ('sbp', 'dbp')) AS blood_pressure_values,
             count(*) FILTER (status = 'parsed' AND concept IN ('bmi', 'egfr')) AS other_numeric,
             count(*) FILTER (status = 'unparsed') AS unparsed_kept_as_text,
             count(*) FILTER (status = 'implausible') AS implausible_marked
      FROM {WORK}.omr_value""")


# --- time -----------------------------------------------------------------------------------------

def r14_available_time(con) -> dict:
    """R14: every event has an event time (when it happened) and an available time (when it was
    known): storetime where the source has one, never earlier than the event time; billing codes
    become available at the admission's discharge ("billed on hospital discharge", [T-diagnoses_icd])."""
    out = _per_table({t: _one(con, f"""
          SELECT count(*) FILTER (storetime IS NULL) AS storetime_missing_use_event_time,
                 count(*) FILTER (storetime < charttime) AS storetime_before_charttime_use_charttime
          FROM {t}""") for t in ("hosp.labevents", "hosp.emar", "icu.chartevents",
                                  "hosp.microbiologyevents")})
    out["billing_rows_available_at_discharge"] = int(con.execute(
        "SELECT (SELECT count(*) FROM hosp.diagnoses_icd) + (SELECT count(*) FROM hosp.procedures_icd) "
        "+ (SELECT count(*) FROM hosp.drgcodes) + (SELECT count(*) FROM hosp.hcpcsevents)").fetchone()[0])
    return out


def r15_day_resolution(con) -> dict:
    """R15: date-only values are placed at 00:00 with time resolution 'day' and become available at
    the end of that day, so that no same-day information is used before the day is over."""
    return _one(con, """
      SELECT (SELECT count(*) FROM hosp.microbiologyevents WHERE charttime IS NULL) AS microbiology_date_only,
             (SELECT count(*) FROM hosp.procedures_icd) AS procedures_icd_chartdate,
             (SELECT count(*) FROM hosp.hcpcsevents) AS hcpcsevents_chartdate,
             (SELECT count(*) FROM hosp.omr) AS omr_chartdate,
             (SELECT count(*) FROM hosp.patients WHERE dod IS NOT NULL) AS patients_dod""")


def r16_death(con) -> dict:
    """R16: one death per patient: the in-hospital deathtime (minute resolution) when there is one,
    otherwise patients.dod (day resolution, out of hospital). Disagreeing dates are flagged."""
    ensure_work(con)
    con.execute(f"""
    CREATE OR REPLACE TABLE {WORK}.death AS
    WITH h AS (SELECT subject_id, min(deathtime) AS deathtime FROM hosp.admissions
               WHERE deathtime IS NOT NULL
                 AND hadm_id NOT IN (SELECT hadm_id FROM {WORK}.excluded_admission)
               GROUP BY subject_id)
    SELECT p.subject_id,
           coalesce(h.deathtime, CAST(p.dod AS TIMESTAMP)) AS death_time,
           CASE WHEN h.deathtime IS NOT NULL THEN 'minute' ELSE 'day' END AS resolution,
           CASE WHEN h.deathtime IS NOT NULL THEN 'admissions.deathtime' ELSE 'patients.dod' END AS source,
           coalesce(h.deathtime IS NOT NULL AND p.dod IS NOT NULL
                    AND CAST(h.deathtime AS DATE) <> p.dod, false) AS dates_disagree
    FROM hosp.patients p LEFT JOIN h USING (subject_id)
    WHERE h.deathtime IS NOT NULL OR p.dod IS NOT NULL
    """)
    return _one(con, f"""
      SELECT count(*) AS deaths,
             count(*) FILTER (source = 'admissions.deathtime') AS in_hospital,
             count(*) FILTER (source = 'patients.dod') AS out_of_hospital,
             count(*) FILTER (dates_disagree) AS dates_disagree
      FROM {WORK}.death""")


def r17_followup(con, profile: VersionProfile) -> dict:
    """R17: follow-up for death ends at death or exactly one year after the last discharge, whichever
    is first [MIV]. The last discharge is the last hospital discharge in v2.x, and the last hospital
    or ED discharge from v3.0 (the version profile decides)."""
    ensure_work(con)
    ed = ""
    if profile.death_followup_from == "hospital_or_ed_discharge":
        ed = """UNION ALL SELECT subject_id, outtime FROM hosp.transfers
                WHERE upper(eventtype) = 'ED' AND hadm_id IS NULL AND outtime IS NOT NULL"""
    con.execute(f"""
    CREATE OR REPLACE TABLE {WORK}.followup AS
    WITH d AS (
      SELECT subject_id, dischtime AS t FROM hosp.admissions
      WHERE hadm_id NOT IN (SELECT hadm_id FROM {WORK}.excluded_admission)
      {ed}),
    last AS (SELECT subject_id, max(t) AS last_discharge FROM d GROUP BY subject_id)
    SELECT p.subject_id, l.last_discharge, l.last_discharge + INTERVAL 1 YEAR AS censor_time,
           dt.death_time,
           CASE WHEN dt.death_time IS NOT NULL
                     AND (l.last_discharge IS NULL OR dt.death_time <= l.last_discharge + INTERVAL 1 YEAR)
                THEN dt.death_time ELSE l.last_discharge + INTERVAL 1 YEAR END AS followup_end,
           CASE WHEN dt.death_time IS NOT NULL
                     AND (l.last_discharge IS NULL OR dt.death_time <= l.last_discharge + INTERVAL 1 YEAR)
                THEN 'death' WHEN l.last_discharge IS NULL THEN 'no_discharge'
                ELSE 'censored_one_year_after_last_discharge' END AS end_reason,
           '{profile.death_followup_from}' AS followup_from
    FROM hosp.patients p LEFT JOIN last l USING (subject_id) LEFT JOIN {WORK}.death dt USING (subject_id)
    """)
    return _one(con, f"""
      SELECT count(*) AS patients,
             count(*) FILTER (end_reason = 'death') AS ends_at_death,
             count(*) FILTER (end_reason = 'censored_one_year_after_last_discharge') AS censored,
             count(*) FILTER (end_reason = 'no_discharge') AS no_discharge,
             count(*) FILTER (death_time > censor_time) AS death_after_censoring
      FROM {WORK}.followup""")


# --- patient attributes and version differences ---------------------------------------------------

def r18_age(con) -> dict:
    """R18: age at each admission = anchor_age + (year of admittime - anchor_year) [T-patients].
    Patients older than 89 in their anchor year have anchor_age 91. Every age above 89, given or
    computed, is reported only as 'over 89', never as a number."""
    ensure_work(con)
    con.execute(f"""
    CREATE OR REPLACE TABLE {WORK}.admission_age AS
    SELECT a.hadm_id, a.subject_id,
           CASE WHEN p.anchor_age + year(a.admittime) - p.anchor_year > 89 THEN NULL
                ELSE p.anchor_age + year(a.admittime) - p.anchor_year END AS age,
           p.anchor_age + year(a.admittime) - p.anchor_year > 89 AS age_top_coded,
           p.anchor_age >= 91 AS anchor_age_top_coded
    FROM hosp.admissions a JOIN hosp.patients p USING (subject_id)
    """)
    return _one(con, f"""
      SELECT count(*) AS admissions, count(*) FILTER (age_top_coded) AS age_over_89,
             count(*) FILTER (age_top_coded AND NOT anchor_age_top_coded) AS over_89_by_computation
      FROM {WORK}.admission_age""")


def r19_calendar_period(con) -> dict:
    """R19: dates are shifted per patient, so the real calendar period of an admission is known only
    approximately: the patient's anchor_year_group, moved by the years between anchor_year and the
    admission [T-patients]. Temporal splits use this range, never the shifted year."""
    ensure_work(con)
    con.execute(f"""
    CREATE OR REPLACE TABLE {WORK}.admission_period AS
    SELECT a.hadm_id, a.subject_id, p.anchor_year_group,
           year(a.admittime) - p.anchor_year AS years_from_anchor,
           CAST(split_part(p.anchor_year_group, ' - ', 1) AS INTEGER) + year(a.admittime) - p.anchor_year
             AS real_year_from,
           CAST(split_part(p.anchor_year_group, ' - ', 2) AS INTEGER) + year(a.admittime) - p.anchor_year
             AS real_year_to
    FROM hosp.admissions a JOIN hosp.patients p USING (subject_id)
    """)
    return _one(con, f"""
      SELECT count(*) AS admissions,
             count(*) FILTER (years_from_anchor = 0) AS in_anchor_year,
             count(*) FILTER (years_from_anchor <> 0) AS period_moved_from_anchor_group,
             count(*) FILTER (abs(years_from_anchor) >= 3) AS moved_by_3_years_or_more
      FROM {WORK}.admission_period""")


# v2.x categories are the coarsest common coding; v3 categories collapse onto them.
INSURANCE_V2 = {"Medicare": "Medicare", "Medicaid": "Medicaid", "Other": "Other"}
INSURANCE_V3 = {"Medicare": "Medicare", "Medicaid": "Medicaid", "Private": "Other",
                "Self-pay": "Other", "No charge": "Other", "Other": "Other"}


def r20_insurance_language(con, profile: VersionProfile) -> dict:
    """R20: insurance and language are mapped to the categories every version can express, chosen by
    the version profile: insurance Medicare / Medicaid / Other (v3 Private, Self-pay and No charge
    become Other), language English / not English or unknown (v2.x records non-English as '?').
    Values outside the documented categories become 'Unexpected' and are counted, never listed."""
    ensure_work(con)
    mapping = INSURANCE_V3 if profile.insurance_categories == "v3" else INSURANCE_V2
    cases = " ".join(f"WHEN '{k}' THEN '{v}'" for k, v in mapping.items())
    con.execute(f"""
    CREATE OR REPLACE TABLE {WORK}.admission_payer_language AS
    SELECT hadm_id, subject_id,
           CASE WHEN insurance IS NULL OR insurance = '' THEN 'Unknown'
                ELSE CASE insurance {cases} ELSE 'Unexpected' END END AS insurance_group,
           CASE WHEN upper(language) = 'ENGLISH' THEN 'English'
                ELSE 'Not English or unknown' END AS language_group
    FROM hosp.admissions
    """)
    return _one(con, f"""
      SELECT count(*) AS admissions,
             count(*) FILTER (insurance_group = 'Medicare') AS medicare,
             count(*) FILTER (insurance_group = 'Medicaid') AS medicaid,
             count(*) FILTER (insurance_group = 'Other') AS other,
             count(*) FILTER (insurance_group = 'Unknown') AS insurance_unknown,
             count(*) FILTER (insurance_group = 'Unexpected') AS insurance_unexpected,
             count(*) FILTER (language_group = 'English') AS english,
             count(*) FILTER (language_group <> 'English') AS not_english_or_unknown
      FROM {WORK}.admission_payer_language""")


# --- the rules table ------------------------------------------------------------------------------

HADM_NULL_TABLES = [  # (table, id column, time expression): the tables with rows lacking hadm_id
    ("labevents", "labevent_id", "charttime"),
    ("microbiologyevents", "microevent_id", "coalesce(charttime, chartdate)"),
    ("emar", "emar_id", "charttime"),
]


def _per_table(results: dict[str, dict]) -> dict:
    """Totals over tables, plus the per-table counts of the tables the rule touches."""
    totals: dict[str, int] = {}
    for r in results.values():
        for k, v in r.items():
            totals[k] = totals.get(k, 0) + v
    return {**totals, "by_table": {t: r for t, r in results.items() if any(r.values())}}


def _attach_all(con, profile):
    return _per_table({t: r04_attach_by_time(con, t, i, e) for t, i, e in HADM_NULL_TABLES})


def _recorded_hadm_all(con, profile):
    from .profile import HADM_TIMED_EVENTS
    return _per_table({t: r05_recorded_hadm_outside_window(con, t, e, d, w)
                       for t, e, d, w in HADM_TIMED_EVENTS})


def _recorded_stay_all(con, profile):
    from .profile import STAY_TIMED_EVENTS
    return _per_table({t: r06_recorded_stay_outside_icu(con, t, e) for t, e in STAY_TIMED_EVENTS})


def _exact_all(con, profile):
    from .versions import schema
    return r08_exact_duplicates(con, [f"{spec['module']}.{name}"
                                      for name, spec in sorted(schema()["tables"].items())])


@dataclass(frozen=True)
class Rule:
    id: str
    name: str
    problem: str        # what goes wrong in the source, as found on the demo
    rule: str           # what the pipeline does
    why: str            # the reason, with its source
    choice: bool        # a judgement call the user should confirm (others follow the documentation)
    run: Callable | None  # (con, profile) -> counts; None when another rule's run reports it


RULES: list[Rule] = [
    Rule("R01", "Admission care window",
         "admissions.dischtime and the transfers 'discharge' event disagree in 203 of 275 admissions "
         "(transfers later by a median of 3 min, at most 27.6 h); care in the ED precedes admittime.",
         "An admission's care window runs from the earlier of edregtime and admittime to the later of "
         "dischtime and the transfers discharge event (later by seconds only in 72 admissions). admittime and dischtime stay unchanged for "
         "length of stay and outcomes.",
         "4,524 of the 4,567 chart events after dischtime precede the transfers discharge event; "
         "edregtime is the ED registration recorded on the admission itself [T-admissions].",
         True, lambda con, p: r01_care_windows(con)),
    Rule("R02", "Excluded admissions",
         "Some admissions are administrative accounts, not hospitalisations: negative length of stay, "
         "or organ-donor accounts opened after the patient's death.",
         "Exclude admissions with dischtime before admittime, and admissions starting at or after an "
         "in-hospital death on another admission.",
         "Documented for organ donors [T-admissions]; none in the demo.",
         False, lambda con, p: r02_excluded_admissions(con)),
    Rule("R03", "Admission sequence",
         "Admissions can follow each other within hours.",
         "Never merge admissions. Number them per patient and record the hours since the previous "
         "discharge; flag gaps under 24 h and overlaps.",
         "A merge would change the readmission outcome itself; the flag lets each analysis decide.",
         True, lambda con, p: r03_admission_sequence(con)),
    Rule("R04", "Rows without hadm_id attached by time",
         "Lab, microbiology and eMAR rows with no hadm_id: 26% of lab rows.",
         "Attach to the admission whose care window (R01) contains the row's time (the later-starting "
         "one if two do); else to the ED-only visit (transfer_id) that contains it; else the row is "
         "outpatient. Outpatient rows up to 24 h before an admission are flagged, not attached.",
         "hadm_id is assigned from the transfers table and misses some labs close to a stay; the "
         "documentation recommends joining on time [T-labevents]. Attaching pre-admission tests "
         "would put outpatient results into the admission.",
         True, _attach_all),
    Rule("R05", "Recorded hadm_id kept",
         "Rows with an hadm_id whose time falls outside that admission.",
         "Keep the recorded hadm_id; flag rows outside the care window, and count those that fall "
         "inside another admission.",
         "The recorded link comes from the source system; a time-based override would guess.",
         False, _recorded_hadm_all),
    Rule("R06", "Recorded stay_id kept",
         "ICU rows timed before intime or after outtime (2,808 and 204 chart events).",
         "Keep the recorded stay_id; flag rows outside the stay and those more than 24 h outside.",
         "The recorded stay_id is the source system's link; on the demo 3,159 of the 3,276 rows "
         "are within 24 h of the stay.",
         False, _recorded_stay_all),
    Rule("R07", "ICU stays as published",
         "The documentation says ICU re-entries within 24 h share a stay_id; in the demo 4 re-entries "
         "under 24 h have their own. 3 stays begin or end in a non-ICU unit.",
         "Use icustays as published, never re-grouped or clipped. Record the hours since the previous "
         "ICU stay and flag re-entries under 24 h, non-ICU units, and stays reaching outside the "
         "admission's care window.",
         "The 24 h rule is contradicted by the data (inventory section 7); stay_id is the key of every "
         "ICU table.",
         False, lambda con, p: r07_icu_stays(con)),
    Rule("R08", "Exact duplicates dropped",
         "Identical rows (every column equal).",
         "Read each source table with SELECT DISTINCT.",
         "An identical row carries no new information; none in the demo.",
         False, _exact_all),
    Rule("R09", "Repeated measurements kept",
         "Several rows share patient, test and time: 455 lab keys, 21,896 multi-select chart keys.",
         "Keep all of them as separate events.",
         "Lab repeats are separate specimens (different specimen_id); chart repeats are several "
         "options ticked for one item.",
         False, lambda con, p: r09_repeated_measurements(con)),
    Rule("R10", "Chartevents lab copies dropped",
         "ICU chartevents repeats lab results under its own itemids (category 'Labs').",
         "Drop a 'Labs' chart row when labevents has a result for the same patient, time and numeric "
         "value; keep the others (finger-stick glucose).",
         "labevents is the source [T-chartevents]. On the demo 188 of 231,520 non-lab numeric chart "
         "rows match a lab result by chance (0.08%).",
         True, lambda con, p: r10_chartevents_lab_copies(con)),
    Rule("R11", "Lab unit harmonisation",
         "6 of 498 lab itemids report more than one unit (MCHC in g/dL and %, Absolute Lymphocyte "
         "Count in K/uL and #/uL).",
         "One canonical unit per test (lab_units.yaml, else the most frequent labelled unit). Other "
         "units are relabelled or converted when lab_units.yaml gives a factor; otherwise the value is "
         "kept and marked unresolved, and no numeric value is used. A numeric result with no unit "
         "label is read in the canonical unit.",
         "Each entry in lab_units.yaml was checked against the value ranges on the demo; D-dimer "
         "ng/mL and ng/mL FEU are not converted because the factor depends on the assay. Unlabelled "
         "results (1,298 rows each of the H, I and L serum indices, 3 urine pH) lie on the scale of the "
         "labelled ones.",
         True, lambda con, p: r11_r12_lab_units(con)),
    Rule("R12", "Lab concept key",
         "8 tests are split over more than one itemid (e.g. glucose from blood gas and chemistry).",
         "Keep every itemid and add a concept key 'label|fluid' from d_labitems. Pooling the itemids "
         "of a concept is a choice for the analysis plan.",
         "Blood-gas and chemistry results use different methods; the key makes the choice explicit.",
         False, None),
    Rule("R13", "OMR parsing",
         "OMR puts units into result_name (Weight (Lbs), Height (Inches)) and blood pressure into one "
         "'sys/dia' string.",
         "Convert weight to kg and height to cm; split blood pressure into systolic and diastolic, "
         "keeping the position; keep unparsed results as text; mark values outside plausible ranges "
         "(e.g. height 100-230 cm) as implausible, without removing them.",
         "Demo values include a BMI of 4,649 and a height of 5 in.",
         True, lambda con, p: r13_omr(con)),
    Rule("R14", "Event time and available time",
         "Results are stored after they happen (lab median 65 min); chart storetime sometimes precedes "
         "charttime.",
         "Every event gets an event time and an available time: storetime where the table has one, "
         "never before the event time; billing codes become available at discharge.",
         "Prediction must use only what was known at the prediction time; diagnoses are billed on "
         "hospital discharge [T-diagnoses_icd].",
         True, lambda con, p: r14_available_time(con)),
    Rule("R15", "Day-resolution times",
         "Some times are dates only (procedures_icd, hcpcsevents, omr, patients.dod, part of "
         "microbiology).",
         "Place them at 00:00 with resolution 'day'; they become available at the end of that day.",
         "Prevents same-day information from being used before the day is over.",
         False, lambda con, p: r15_day_resolution(con)),
    Rule("R16", "One death per patient",
         "Death is recorded as admissions.deathtime (in hospital) and patients.dod.",
         "Use deathtime when there is one, else dod (day resolution); flag disagreeing dates.",
         "dod combines hospital and Massachusetts state records, hospital records taking precedence "
         "[MIV][T-patients].",
         False, lambda con, p: r16_death(con)),
    Rule("R17", "Follow-up end",
         "Out-of-hospital death is observed only for one year after the last discharge.",
         "Follow-up ends at death or one year after the last discharge: hospital discharge in v2.x, "
         "hospital or ED discharge in v3.x (from the version profile).",
         "Release notes [MIV]; a death after that point is unobserved, not absent.",
         False, lambda con, p: r17_followup(con, p)),
    Rule("R18", "Age at admission",
         "Only anchor_age is given, and ages over 89 are top-coded as 91.",
         "Age at admission = anchor_age + year of admission - anchor_year. Any age above 89, given or "
         "computed, becomes 'over 89', with no number.",
         "[T-patients]",
         False, lambda con, p: r18_age(con)),
    Rule("R19", "Approximate calendar period",
         "Dates are shifted per patient; only the 3-year anchor_year_group is real.",
         "Give each admission an approximate real-year range: the anchor group moved by the years "
         "since anchor_year. Temporal splits use this range.",
         "[T-patients]; the demo has 2 of the 5 groups.",
         False, lambda con, p: r19_calendar_period(con)),
    Rule("R20", "Insurance and language across versions",
         "v3 expanded insurance (Private, Self-pay, No charge) and replaced '?' with language names.",
         "Map to categories every version can express: Medicare / Medicaid / Other; English / not "
         "English or unknown. Unexpected values are counted, never listed.",
         "Release notes [MIV]; keeps a model trained on one version usable on another.",
         False, lambda con, p: r20_insurance_language(con, p)),
    Rule("R21", "Lab results beyond a detection limit",
         "A result beyond a detection limit has no valuenum; the limit is written only in "
         "labevents.comments ('<0.01', 'GREATER THAN 70000'), e.g. for 145 of the 278 troponin T results.",
         "When valuenum is empty and the comment starts with '<' or 'LESS THAN' and a number x, the value "
         "is x/2; '>' or 'GREATER THAN' and x gives x. The value is in the row's unit and is converted "
         "through R11; a row whose unit R11 cannot use keeps no value. Events carry a below_ or "
         "above_detection_limit flag.",
         "Read as missing, a result below the limit would look like a test never done. Pre-specified in the "
         "analysis plan (docs/05_analysis_plan.md, section 6.3).",
         True, lambda con, p: r21_censored_lab_results(con)),
]


HEADLINES = {
    "R01": "{end_extended_by_1_min_or_more:,} of {admissions:,} windows end after dischtime; "
           "{start_extended_to_ed_registration:,} start at ED registration",
    "R02": "{excluded_admissions:,} admissions excluded",
    "R03": "{back_to_back_under_24h:,} admissions start < 24 h after the previous discharge; "
           "{overlapping_previous:,} overlap",
    "R04": "{rows_without_hadm:,} rows: {attached_to_admission:,} to an admission, "
           "{attached_to_ed_visit:,} to an ED visit, {outpatient:,} outpatient "
           "({outpatient_within_24h_before_admission:,} of them < 24 h before an admission)",
    "R05": "{outside_care_window:,} of {rows_with_hadm:,} rows outside their admission's care window; "
           "{inside_another_admission:,} inside another admission",
    "R06": "{outside_icu_stay:,} of {rows_with_stay:,} rows outside their ICU stay "
           "({outside_by_over_24h:,} by more than 24 h)",
    "R07": "{reentry_under_24h_same_admission:,} re-entries < 24 h; "
           "{starting_or_ending_in_non_icu_unit:,} stays in non-ICU units; "
           "{stays_outside_admission_care_window:,} reach outside the care window",
    "R08": "{exact_duplicate_rows_dropped:,} rows dropped",
    "R09": "{lab_rows_sharing_patient_test_time:,} lab rows and {chart_rows_sharing_stay_item_time:,} "
           "chart rows kept",
    "R10": "{copies_dropped:,} of {lab_category_chart_rows:,} lab-category chart rows dropped",
    "R11": "{numeric_rows_relabelled:,} relabelled, {numeric_rows_converted:,} converted, "
           "{numeric_rows_unit_label_missing:,} unlabelled read in the canonical unit, "
           "{numeric_rows_unresolved:,} unresolved",
    "R12": "{concepts:,} concepts for {lab_itemids:,} itemids; {concepts_with_several_itemids:,} "
           "concepts with several itemids",
    "R13": "{converted_to_metric:,} weights and heights converted, {blood_pressure_values:,} blood "
           "pressure values, {implausible_marked:,} implausible, {unparsed_kept_as_text:,} unparsed",
    "R14": "{storetime_before_charttime_use_charttime:,} rows stored before their event time; "
           "{storetime_missing_use_event_time:,} without storetime; "
           "{billing_rows_available_at_discharge:,} billing rows available at discharge",
    "R15": "{microbiology_date_only:,} microbiology, {procedures_icd_chartdate:,} procedure, "
           "{hcpcsevents_chartdate:,} HCPCS and {omr_chartdate:,} OMR rows; {patients_dod:,} dates of "
           "death",
    "R16": "{deaths:,} deaths: {in_hospital:,} in hospital, {out_of_hospital:,} after discharge; "
           "{dates_disagree:,} disagree",
    "R17": "{ends_at_death:,} of {patients:,} patients followed to death, {censored:,} censored",
    "R18": "{age_over_89:,} of {admissions:,} admissions aged over 89",
    "R19": "{period_moved_from_anchor_group:,} of {admissions:,} admissions outside the anchor year "
           "({moved_by_3_years_or_more:,} by 3 years or more)",
    "R20": "insurance Medicare {medicare:,}, Medicaid {medicaid:,}, Other {other:,}; English "
           "{english:,}, not English or unknown {not_english_or_unknown:,}; "
           "{insurance_unexpected:,} unexpected",
    "R21": "{values_set:,} results set from a limit in the comments ({below_limit:,} below, "
           "{above_limit:,} above); {unit_not_usable:,} left without a value",
}


def run_rules(con, profile: VersionProfile) -> list[dict]:
    """Run the rules in order (later rules read the work tables of earlier ones) and return the
    rules table: one record per rule, with the counts it produced."""
    ensure_work(con)
    table, counts = [], {}
    for r in RULES:
        if r.run is not None:
            counts[r.id] = r.run(con, profile)
        c = counts[r.id] if r.run is not None else {
            k: v for k, v in counts["R11"].items() if k in ("lab_itemids", "concepts",
                                                            "concepts_with_several_itemids")}
        table.append({"id": r.id, "name": r.name, "problem": r.problem, "rule": r.rule,
                      "why": r.why, "choice": r.choice, "headline": HEADLINES[r.id].format(**c),
                      "counts": c})
    return table
