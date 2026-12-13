"""Profile the known reconciliation problems in a loaded MIMIC-IV database.

Each function measures one problem and returns plain counts (dicts of ints/floats/strings). Nothing
here changes the data; the rules that resolve these problems come later (step 3).

Problems profiled:
  1. lab and microbiology results with no hadm_id, and where they fall in time
  2. events timed outside the admission (or ICU stay) they are attached to
  3. overlapping or back-to-back admissions, ICU stays and ED visits
  4. transfers within an admission, and how ICU stays relate to ICU transfers
  5. duplicate rows: exact duplicates, and repeated measurement keys with conflicting values
  6. unit inconsistencies for common laboratory tests
  7. checks of documentation claims that disagree with each other
"""

from __future__ import annotations

import duckdb

def is_icu_unit(col: str) -> str:
    """SQL predicate: the care unit is an intensive care unit, judged by its name."""
    return f"regexp_matches({col}, '(ICU|Intensive Care|CCU)')"


def _one(con, sql: str) -> dict:
    cur = con.execute(sql)
    cols = [d[0] for d in cur.description]
    return dict(zip(cols, cur.fetchone()))


def _rows(con, sql: str) -> list[dict]:
    cur = con.execute(sql)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def _ints(d: dict) -> dict:
    return {k: (int(v) if v is not None and not isinstance(v, (str, float)) else v)
            for k, v in d.items()}


# --- 1. results with no hadm_id -------------------------------------------------------------------

def results_without_hadm(con: duckdb.DuckDBPyConnection, table: str = "labevents",
                         time_expr: str = "charttime", id_col: str = "labevent_id") -> dict:
    """Classify rows with no hadm_id by where their time falls, in this order of precedence:
    inside an admission window; in the ED before an admission (edregtime..admittime); inside an
    ED-only visit (transfers eventtype ED with no hadm_id); within 24 h before an admission; other.
    """
    sql = f"""
    WITH r AS (SELECT {id_col} AS rid, subject_id, {time_expr} AS t
               FROM hosp.{table} WHERE hadm_id IS NULL),
    adm AS (
      SELECT r.rid,
        bool_or(r.t BETWEEN a.admittime AND a.dischtime) AS in_adm,
        count(DISTINCT CASE WHEN r.t BETWEEN a.admittime AND a.dischtime THEN a.hadm_id END) AS n_adm,
        bool_or(a.edregtime IS NOT NULL AND r.t >= a.edregtime AND r.t < a.admittime) AS in_ed_pre,
        bool_or(r.t >= a.admittime - INTERVAL 24 HOUR AND r.t < a.admittime) AS pre24
      FROM r LEFT JOIN hosp.admissions a USING (subject_id) GROUP BY r.rid),
    ed AS (
      SELECT r.rid, bool_or(r.t >= t.intime AND r.t <= t.outtime) AS in_ed_only
      FROM r JOIN hosp.transfers t
        ON t.subject_id = r.subject_id AND upper(t.eventtype) = 'ED' AND t.hadm_id IS NULL
      GROUP BY r.rid),
    c AS (
      SELECT CASE
        WHEN adm.in_adm THEN 'inside_an_admission_window'
        WHEN adm.in_ed_pre THEN 'in_ed_before_admission'
        WHEN ed.in_ed_only THEN 'in_ed_only_visit'
        WHEN adm.pre24 THEN 'within_24h_before_admission'
        ELSE 'outside_any_hospital_encounter' END AS cls,
        coalesce(adm.n_adm, 0) AS n_adm
      FROM adm LEFT JOIN ed USING (rid))
    SELECT (SELECT count(*) FROM hosp.{table}) AS rows_total,
           count(*) AS rows_without_hadm,
           count(*) FILTER (cls = 'inside_an_admission_window') AS inside_an_admission_window,
           count(*) FILTER (n_adm > 1) AS inside_two_or_more_admission_windows,
           count(*) FILTER (cls = 'in_ed_before_admission') AS in_ed_before_admission,
           count(*) FILTER (cls = 'in_ed_only_visit') AS in_ed_only_visit,
           count(*) FILTER (cls = 'within_24h_before_admission') AS within_24h_before_admission,
           count(*) FILTER (cls = 'outside_any_hospital_encounter') AS outside_any_hospital_encounter
    FROM c
    """
    return _ints(_one(con, sql))


# --- 2. events outside their admission or ICU stay ------------------------------------------------

# (schema.table, time expression, day-resolution only?, extra row filter)
HADM_TIMED_EVENTS = [
    ("hosp.labevents", "charttime", False, None),
    ("hosp.microbiologyevents", "coalesce(charttime, chartdate)", False, None),
    ("hosp.emar", "charttime", False, None),
    ("hosp.prescriptions", "starttime", False, None),
    ("hosp.pharmacy", "starttime", False, None),
    ("hosp.poe", "ordertime", False, None),
    ("hosp.services", "transfertime", False, None),
    # discharge rows mark the discharge itself; see discharge_time_agreement()
    ("hosp.transfers", "intime", False, "x.eventtype <> 'discharge'"),
    ("hosp.procedures_icd", "chartdate", True, None),
    ("hosp.hcpcsevents", "chartdate", True, None),
    ("icu.icustays", "intime", False, None),
    ("icu.chartevents", "charttime", False, None),
    ("icu.datetimeevents", "charttime", False, None),
    ("icu.inputevents", "starttime", False, None),
    ("icu.ingredientevents", "starttime", False, None),
    ("icu.outputevents", "charttime", False, None),
    ("icu.procedureevents", "starttime", False, None),
]

STAY_TIMED_EVENTS = [
    ("icu.chartevents", "charttime"),
    ("icu.datetimeevents", "charttime"),
    ("icu.inputevents", "starttime"),
    ("icu.ingredientevents", "starttime"),
    ("icu.outputevents", "charttime"),
    ("icu.procedureevents", "starttime"),
]


def events_outside_admission(con, table: str, time_expr: str, date_only: bool,
                             where: str | None = None) -> dict:
    """Rows whose hadm_id is set but whose time falls outside admittime..dischtime.

    Before-admission rows are split into: during the ED registration that led to the admission
    (edregtime..admittime), up to 24 h before, and earlier. After-discharge rows into up to 24 h and
    later. Day-resolution columns are compared with the admission's dates.
    """
    if date_only:
        t, adm, dis, edr = (f"CAST({time_expr} AS DATE)", "CAST(a.admittime AS DATE)",
                            "CAST(a.dischtime AS DATE)", "CAST(a.edregtime AS DATE)")
        day = "INTERVAL 1 DAY"
    else:
        t, adm, dis, edr, day = time_expr, "a.admittime", "a.dischtime", "a.edregtime", "INTERVAL 24 HOUR"
    sql = f"""
    WITH e AS (SELECT {t} AS t, {adm} AS adm, {dis} AS dis, {edr} AS edr
               FROM {table} x JOIN hosp.admissions a ON a.hadm_id = x.hadm_id
               WHERE x.hadm_id IS NOT NULL {"AND " + where if where else ""})
    SELECT count(*) AS rows_with_hadm,
      count(*) FILTER (t IS NULL) AS time_missing,
      count(*) FILTER (t < adm) AS before_admission,
      count(*) FILTER (t < adm AND edr IS NOT NULL AND t >= edr) AS before_admission_in_ed,
      count(*) FILTER (t < adm AND NOT (edr IS NOT NULL AND t >= edr) AND t >= adm - {day})
        AS before_admission_within_24h_not_ed,
      count(*) FILTER (t < adm - {day} AND NOT (edr IS NOT NULL AND t >= edr))
        AS before_admission_over_24h,
      count(*) FILTER (t > dis) AS after_discharge,
      count(*) FILTER (t > dis AND t <= dis + {day}) AS after_discharge_within_24h,
      count(*) FILTER (t > dis + {day}) AS after_discharge_over_24h
    FROM e
    """
    out = _ints(_one(con, sql))
    out["time_column"] = time_expr
    out["resolution"] = "day" if date_only else "minute"
    if where:
        out["row_filter"] = where.replace("x.", "")
    return out


def discharge_time_agreement(con) -> dict:
    """admissions.dischtime vs the transfers 'discharge' event of the same hospitalisation."""
    sql = """
    WITH d AS (
      SELECT a.hadm_id, date_diff('minute', a.dischtime, t.intime) AS diff_min
      FROM hosp.admissions a JOIN hosp.transfers t
        ON t.hadm_id = a.hadm_id AND t.eventtype = 'discharge')
    SELECT count(*) AS admissions_with_discharge_event,
      count(*) FILTER (diff_min = 0) AS same_minute,
      count(*) FILTER (diff_min < 0) AS transfers_earlier,
      count(*) FILTER (diff_min > 0 AND diff_min <= 60) AS transfers_later_up_to_1h,
      count(*) FILTER (diff_min > 60 AND diff_min <= 1440) AS transfers_later_1h_to_24h,
      count(*) FILTER (diff_min > 1440) AS transfers_later_over_24h,
      quantile_cont(diff_min, 0.5) AS median_difference_minutes,
      max(diff_min) AS max_difference_minutes,
      (SELECT count(*) FROM hosp.admissions a WHERE NOT EXISTS (SELECT 1 FROM hosp.transfers t
         WHERE t.hadm_id = a.hadm_id AND t.eventtype = 'discharge')) AS admissions_without_discharge_event
    FROM d
    """
    return _ints(_one(con, sql))


def events_outside_icu_stay(con, table: str, time_expr: str) -> dict:
    sql = f"""
    SELECT count(*) AS rows_with_stay,
      count(*) FILTER (x.{time_expr} < i.intime) AS before_icu_intime,
      count(*) FILTER (x.{time_expr} < i.intime - INTERVAL 24 HOUR) AS before_icu_intime_over_24h,
      count(*) FILTER (x.{time_expr} > i.outtime) AS after_icu_outtime,
      count(*) FILTER (x.{time_expr} > i.outtime + INTERVAL 24 HOUR) AS after_icu_outtime_over_24h,
      count(*) FILTER (x.hadm_id IS DISTINCT FROM i.hadm_id) AS hadm_id_differs_from_stay
    FROM {table} x JOIN icu.icustays i ON i.stay_id = x.stay_id
    """
    out = _ints(_one(con, sql))
    out["time_column"] = time_expr
    return out


# --- 3. overlapping or back-to-back stays ---------------------------------------------------------

def admission_sequences(con) -> dict:
    sql = """
    WITH a AS (
      SELECT *, lag(dischtime) OVER w AS prev_disch, lag(hadm_id) OVER w AS prev_hadm
      FROM hosp.admissions WINDOW w AS (PARTITION BY subject_id ORDER BY admittime, hadm_id))
    SELECT count(*) AS admissions,
      count(DISTINCT subject_id) AS patients_with_admission,
      count(*) FILTER (prev_disch IS NOT NULL) AS admissions_with_a_previous_one,
      count(*) FILTER (admittime < prev_disch) AS overlaps_previous_admission,
      count(*) FILTER (admittime >= prev_disch AND admittime < prev_disch + INTERVAL 1 HOUR)
        AS starts_within_1h_of_previous_discharge,
      count(*) FILTER (admittime >= prev_disch AND admittime < prev_disch + INTERVAL 24 HOUR)
        AS starts_within_24h_of_previous_discharge,
      count(*) FILTER (admittime >= prev_disch AND admittime < prev_disch + INTERVAL 30 DAY)
        AS starts_within_30d_of_previous_discharge,
      count(*) FILTER (dischtime < admittime) AS negative_length_of_stay,
      count(*) FILTER (dischtime < admittime + INTERVAL 1 HOUR) AS length_of_stay_under_1h
    FROM a
    """
    return _ints(_one(con, sql))


def icu_stay_sequences(con) -> dict:
    sql = """
    WITH i AS (
      SELECT *, lag(outtime) OVER w AS prev_out, lag(hadm_id) OVER w AS prev_hadm
      FROM icu.icustays WINDOW w AS (PARTITION BY subject_id ORDER BY intime, stay_id))
    SELECT count(*) AS icu_stays,
      count(DISTINCT hadm_id) AS admissions_with_icu,
      count(*) FILTER (intime < prev_out) AS overlaps_previous_icu_stay,
      count(*) FILTER (intime >= prev_out AND intime < prev_out + INTERVAL 24 HOUR)
        AS starts_within_24h_of_previous_icu_stay,
      count(*) FILTER (intime >= prev_out AND intime < prev_out + INTERVAL 24 HOUR
                       AND hadm_id = prev_hadm) AS starts_within_24h_same_admission,
      count(*) FILTER (hadm_id = prev_hadm) AS icu_readmissions_same_admission
    FROM i
    """
    return _ints(_one(con, sql))


def ed_visits_vs_admissions(con) -> dict:
    """ED rows in transfers: with and without hadm_id; ED-only visits that overlap an admission."""
    sql = """
    WITH ed AS (SELECT * FROM hosp.transfers WHERE upper(eventtype) = 'ED')
    SELECT count(*) AS ed_transfer_rows,
      count(*) FILTER (hadm_id IS NULL) AS ed_rows_without_hadm,
      count(*) FILTER (hadm_id IS NULL AND EXISTS (
        SELECT 1 FROM hosp.admissions a WHERE a.subject_id = ed.subject_id
          AND ed.intime < a.dischtime AND ed.outtime > a.admittime)) AS ed_only_rows_overlapping_an_admission,
      count(*) FILTER (hadm_id IS NOT NULL AND EXISTS (
        SELECT 1 FROM hosp.admissions a WHERE a.hadm_id = ed.hadm_id
          AND a.edregtime IS NULL)) AS ed_rows_whose_admission_has_no_edregtime
    FROM ed
    """
    return _ints(_one(con, sql))


def transfer_overlaps(con) -> dict:
    sql = """
    WITH t AS (
      SELECT *, lag(outtime) OVER w AS prev_out, lag(hadm_id) OVER w AS prev_hadm
      FROM hosp.transfers WHERE outtime IS NOT NULL
      WINDOW w AS (PARTITION BY subject_id ORDER BY intime, transfer_id))
    SELECT count(*) AS located_transfer_rows,
      count(*) FILTER (intime < prev_out) AS overlaps_previous_location,
      count(*) FILTER (intime > prev_out AND hadm_id = prev_hadm) AS gap_before_next_location_same_admission
    FROM t
    """
    return _ints(_one(con, sql))


# --- 4. transfers within an admission -------------------------------------------------------------

def transfers_within_admission(con) -> dict:
    sql = f"""
    WITH t AS (SELECT * FROM hosp.transfers WHERE hadm_id IS NOT NULL),
    per AS (
      SELECT hadm_id,
        count(*) FILTER (eventtype IN ('admit', 'transfer')) AS ward_locations,
        count(*) FILTER ({is_icu_unit("careunit")}) AS icu_locations,
        count(DISTINCT careunit) FILTER (eventtype IN ('admit', 'transfer')) AS distinct_units
      FROM t GROUP BY hadm_id)
    SELECT count(*) AS admissions_in_transfers,
      min(ward_locations) AS min_locations_per_admission,
      quantile_disc(ward_locations, 0.5) AS median_locations_per_admission,
      max(ward_locations) AS max_locations_per_admission,
      count(*) FILTER (ward_locations >= 3) AS admissions_with_3plus_locations,
      count(*) FILTER (icu_locations > 0) AS admissions_with_an_icu_location,
      (SELECT count(*) FROM hosp.transfers WHERE eventtype = 'discharge' AND outtime IS NOT NULL)
        AS discharge_rows_with_outtime,
      (SELECT count(*) FROM hosp.admissions a WHERE NOT EXISTS (
         SELECT 1 FROM hosp.transfers x WHERE x.hadm_id = a.hadm_id)) AS admissions_missing_from_transfers
    FROM per
    """
    return _ints(_one(con, sql))


def icu_stays_vs_transfers(con) -> dict:
    """How icustays relates to ICU rows in transfers (icustays is derived from transfers)."""
    sql = f"""
    WITH icu_t AS (SELECT * FROM hosp.transfers WHERE {is_icu_unit("careunit")})
    SELECT
      (SELECT count(*) FROM icu.icustays) AS icu_stays,
      (SELECT count(*) FROM icu.icustays i WHERE EXISTS (
         SELECT 1 FROM hosp.transfers t WHERE t.transfer_id = i.stay_id)) AS stay_id_equals_a_transfer_id,
      (SELECT count(*) FROM icu_t) AS icu_transfer_rows,
      (SELECT count(*) FROM icu_t WHERE NOT EXISTS (
         SELECT 1 FROM icu.icustays i WHERE i.subject_id = icu_t.subject_id
           AND icu_t.intime >= i.intime AND icu_t.intime < i.outtime)) AS icu_transfer_rows_not_in_icustays,
      (SELECT count(*) FROM icu.icustays WHERE NOT {is_icu_unit("first_careunit")}
         OR NOT {is_icu_unit("last_careunit")}) AS icu_stays_starting_or_ending_in_a_non_icu_unit,
      (SELECT count(*) FROM icu.icustays i JOIN hosp.admissions a USING (hadm_id)
         WHERE i.intime < a.admittime OR i.outtime > a.dischtime) AS icu_stays_extending_outside_admission
    """
    return _ints(_one(con, sql))


# --- 5. duplicates --------------------------------------------------------------------------------

def exact_duplicates(con, tables: list[tuple[str, str]]) -> dict:
    out = {}
    for module, table in tables:
        n, distinct = con.execute(
            f"SELECT (SELECT count(*) FROM {module}.{table}), "
            f"(SELECT count(*) FROM (SELECT DISTINCT * FROM {module}.{table}))").fetchone()
        out[f"{module}.{table}"] = int(n - distinct)
    return out


def measurement_key_conflicts(con) -> dict:
    """Same patient/stay, concept and time recorded more than once."""
    lab = _one(con, """
      SELECT count(*) AS repeated_keys, coalesce(sum(n), 0) AS rows_involved,
             count(*) FILTER (n_values > 1) AS keys_with_conflicting_values
      FROM (SELECT subject_id, itemid, charttime, count(*) AS n,
                   count(DISTINCT coalesce(value, '') || '|' || coalesce(CAST(valuenum AS VARCHAR), ''))
                     AS n_values
            FROM hosp.labevents GROUP BY ALL HAVING count(*) > 1)""")
    lab_same_spec = _one(con, """
      SELECT count(*) AS repeated_keys_same_specimen
      FROM (SELECT specimen_id, itemid FROM hosp.labevents GROUP BY ALL HAVING count(*) > 1)""")
    chart = _rows(con, """
      SELECT d.param_type, count(*) AS repeated_keys, sum(n) AS rows_involved,
             count(*) FILTER (n_values > 1) AS keys_with_conflicting_values
      FROM (SELECT stay_id, itemid, charttime, count(*) AS n, count(DISTINCT value) AS n_values
            FROM icu.chartevents GROUP BY ALL HAVING count(*) > 1) c
      JOIN icu.d_items d USING (itemid) GROUP BY d.param_type ORDER BY d.param_type""")
    dx = _one(con, """
      SELECT count(*) AS repeated_codes_in_one_admission FROM (
        SELECT hadm_id, icd_code, icd_version FROM hosp.diagnoses_icd GROUP BY ALL HAVING count(*) > 1)""")
    return {
        "labevents_subject_itemid_charttime": _ints({**lab, **lab_same_spec}),
        "chartevents_stay_itemid_charttime_by_param_type": [_ints(r) for r in chart],
        "diagnoses_icd_hadm_code": _ints(dx),
    }


# --- 6. units -------------------------------------------------------------------------------------

def lab_units(con, top_n: int = 30) -> dict:
    common = _rows(con, f"""
      WITH top AS (SELECT itemid, count(*) AS n FROM hosp.labevents GROUP BY itemid
                   ORDER BY n DESC, itemid LIMIT {int(top_n)})
      SELECT top.itemid, d.label, d.fluid, top.n AS rows,
             count(DISTINCT l.valueuom) AS distinct_units,
             string_agg(DISTINCT coalesce(l.valueuom, '<empty>'), ' | ' ORDER BY coalesce(l.valueuom, '<empty>')) AS units,
             count(*) FILTER (l.valuenum IS NOT NULL AND l.valueuom IS NULL) AS numeric_rows_without_unit,
             count(*) FILTER (l.valuenum IS NULL AND l.value IS NOT NULL) AS non_numeric_rows
      FROM top JOIN hosp.labevents l USING (itemid) JOIN hosp.d_labitems d USING (itemid)
      GROUP BY ALL ORDER BY top.n DESC, top.itemid""")
    multi_itemid = _rows(con, """
      SELECT d.label, d.fluid, count(DISTINCT l.itemid) AS itemids,
             string_agg(DISTINCT coalesce(l.valueuom, '<empty>'), ' | ' ORDER BY coalesce(l.valueuom, '<empty>'))
               AS units, count(*) AS rows
      FROM hosp.labevents l JOIN hosp.d_labitems d USING (itemid)
      GROUP BY d.label, d.fluid HAVING count(DISTINCT l.itemid) > 1
      ORDER BY rows DESC, d.label, d.fluid""")
    summary = _one(con, """
      SELECT count(*) AS itemids_used,
             count(*) FILTER (n_units > 1) AS itemids_with_more_than_one_unit
      FROM (SELECT itemid, count(DISTINCT valueuom) AS n_units FROM hosp.labevents GROUP BY itemid)""")
    omr = _rows(con, "SELECT result_name, count(*) AS rows FROM hosp.omr GROUP BY ALL "
                     "ORDER BY rows DESC, result_name")
    return {
        "summary": _ints(summary),
        "common_labs": [_ints(r) for r in common],
        "same_label_and_fluid_on_several_itemids": [_ints(r) for r in multi_itemid],
        "omr_result_names": [_ints(r) for r in omr],
    }


# --- 7. documentation claims ----------------------------------------------------------------------

def documentation_checks(con) -> dict:
    return _ints(_one(con, """
    SELECT
      (SELECT string_agg(DISTINCT eventtype, ', ' ORDER BY eventtype) FROM hosp.transfers) AS transfers_eventtype_values,
      (SELECT max(anchor_age) FROM hosp.patients) AS max_anchor_age,
      (SELECT count(*) FROM hosp.patients WHERE anchor_age > 89) AS patients_anchor_age_over_89,
      (SELECT count(*) FROM hosp.admissions WHERE deathtime IS NOT NULL) AS admissions_with_deathtime,
      (SELECT count(*) FROM hosp.admissions WHERE deathtime IS NOT NULL AND deathtime <> dischtime)
        AS deathtime_differs_from_dischtime,
      (SELECT count(*) FROM hosp.admissions WHERE hospital_expire_flag = 1) AS hospital_expire_flag_1,
      (SELECT count(*) FROM hosp.admissions WHERE (hospital_expire_flag = 1) <> (deathtime IS NOT NULL))
        AS expire_flag_disagrees_with_deathtime,
      (SELECT count(*) FROM hosp.patients WHERE dod IS NOT NULL) AS patients_with_dod,
      (SELECT count(*) FROM hosp.patients p JOIN (SELECT subject_id, max(dischtime) AS last_disch
         FROM hosp.admissions GROUP BY 1) a USING (subject_id)
         WHERE p.dod < CAST(a.last_disch AS DATE)) AS dod_before_last_discharge_date,
      (SELECT count(*) FROM hosp.patients p JOIN (SELECT subject_id, max(dischtime) AS last_disch
         FROM hosp.admissions GROUP BY 1) a USING (subject_id)
         WHERE p.dod > CAST(a.last_disch AS DATE) + INTERVAL 366 DAY) AS dod_over_1y_after_last_discharge,
      (SELECT count(*) FROM hosp.patients WHERE subject_id NOT IN (SELECT subject_id FROM hosp.admissions))
        AS patients_without_admission,
      (SELECT count(*) FROM information_schema.tables WHERE table_name = 'd_micro') AS d_micro_tables
    """))


def run_all(con) -> dict:
    tables = [tuple(r) for r in con.execute(
        "SELECT table_schema, table_name FROM information_schema.tables "
        "WHERE table_schema IN ('hosp', 'icu') ORDER BY 1, 2").fetchall()]
    return {
        "results_without_hadm": {
            "labevents": results_without_hadm(con, "labevents", "charttime", "labevent_id"),
            "microbiologyevents": results_without_hadm(
                con, "microbiologyevents", "coalesce(charttime, chartdate)", "microevent_id"),
        },
        "events_outside_admission": {
            t: events_outside_admission(con, t, expr, d, w) for t, expr, d, w in HADM_TIMED_EVENTS},
        "discharge_time_agreement": discharge_time_agreement(con),
        "events_outside_icu_stay": {t: events_outside_icu_stay(con, t, e) for t, e in STAY_TIMED_EVENTS},
        "stay_sequences": {
            "admissions": admission_sequences(con),
            "icu_stays": icu_stay_sequences(con),
            "ed_visits": ed_visits_vs_admissions(con),
            "transfers": transfer_overlaps(con),
        },
        "transfers_within_admission": transfers_within_admission(con),
        "icu_stays_vs_transfers": icu_stays_vs_transfers(con),
        "duplicates": {
            "exact_duplicate_rows": exact_duplicates(con, tables),
            "measurement_keys": measurement_key_conflicts(con),
        },
        "units": lab_units(con),
        "documentation_checks": documentation_checks(con),
    }
