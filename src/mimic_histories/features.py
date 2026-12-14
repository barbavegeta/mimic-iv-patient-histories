"""Candidate predictors (docs/05_analysis_plan.md, section 6), derived from the patient histories.

build_features(con, index, plan) returns one row per index admission with every predictor of the plan
as a raw value (before transforms, imputation and splines, which models.Preprocessor applies), plus the
S1 variants of the code-based predictors (prefix `prior_only__`).

Every event is used only when its available_time is at or before time zero (R14, R15). Windows:
  index                  care start of the index admission (R01) .. time zero
  prior_year             care start - 365 days .. care start
  all_history            the patient's first record .. care start
  all_history_and_index  the patient's first record .. time zero
  last_24h               time zero - 24 hours .. time zero
"""

from __future__ import annotations

import re

import pandas as pd

from .cohort import code_condition, merge_code_specs

INDEX = "_index"   # temp table: subject_id, hadm_id, admittime, care_start, time_zero


def _register_index(con, index: pd.DataFrame) -> None:
    frame = index[["subject_id", "hadm_id", "admittime", "care_start", "dischtime"]].rename(
        columns={"dischtime": "time_zero"})
    con.register("_index_frame", frame)
    con.execute(f"""CREATE OR REPLACE TEMP TABLE {INDEX} AS
      SELECT CAST(subject_id AS INTEGER) AS subject_id, CAST(hadm_id AS INTEGER) AS hadm_id,
             CAST(admittime AS TIMESTAMP) AS admittime, CAST(care_start AS TIMESTAMP) AS care_start,
             CAST(time_zero AS TIMESTAMP) AS time_zero
      FROM _index_frame""")
    con.unregister("_index_frame")


def _df(con, sql: str) -> pd.DataFrame:
    return con.execute(sql).df().set_index("hadm_id")


def _encounter(con) -> pd.DataFrame:
    return _df(con, f"""
    SELECT i.hadm_id,
      EXISTS (SELECT 1 FROM history.periods p WHERE p.period_type = 'icu_stay' AND p.hadm_id = i.hadm_id)
        AS icu_during_index,
      (SELECT least(count(*), 5) FROM history.periods p
       WHERE p.period_type = 'admission' AND p.subject_id = i.subject_id AND p.hadm_id <> i.hadm_id
         AND coalesce(p.flags, '') NOT LIKE '%excluded_admission%'
         AND p.start_time >= i.care_start - INTERVAL 365 DAY AND p.start_time < i.care_start)
        AS prior_admissions_365d,
      (SELECT least(count(*), 5) FROM history.periods p
       WHERE p.period_type = 'ed_visit' AND p.subject_id = i.subject_id
         AND p.start_time >= i.care_start - INTERVAL 365 DAY AND p.start_time < i.care_start)
        AS prior_ed_visits_365d,
      (SELECT count(DISTINCT CAST(e.event_time AS DATE)) FROM history.events e
       WHERE e.event_type = 'lab' AND e.encounter_type = 'outpatient' AND e.subject_id = i.subject_id
         AND e.event_time >= i.care_start - INTERVAL 365 DAY AND e.event_time < i.care_start
         AND e.available_time <= i.time_zero)
        AS outpatient_lab_days_365d
    FROM {INDEX} i""")


def _codes(con, plan: dict) -> pd.DataFrame:
    """Comorbidities (index and earlier admissions, and the S1 variant from earlier admissions only),
    prior heart-failure admission and heart-failure type."""
    com = plan["comorbidities"]
    lists = com["charlson_code_lists"]
    cols_all, cols_prior = [], []
    for name, cond in com["conditions"].items():
        spec = cond["codes"] if "codes" in cond else merge_code_specs(*(lists[c] for c in cond["charlson"]))
        expr = code_condition(spec, "e.code", "e.code_system")
        if cond.get("unless"):
            unless = code_condition(merge_code_specs(*(lists[c] for c in cond["unless"])),
                                    "e.code", "e.code_system")
            all_ = f"bool_or({expr}) AND NOT bool_or({unless})"
            prior = (f"coalesce(bool_or({expr}) FILTER (prior), FALSE) "
                     f"AND NOT coalesce(bool_or({unless}) FILTER (prior), FALSE)")
        else:
            all_ = f"bool_or({expr})"
            prior = f"coalesce(bool_or({expr}) FILTER (prior), FALSE)"
        cols_all.append(f"{all_} AS {name}")
        cols_prior.append(f"{prior} AS prior_only__{name}")
    hf = code_condition(plan["cohort"]["heart_failure_codes"], "e.code", "e.code_system")
    t = plan["hf_type"]
    reduced = code_condition(t["reduced"], "e.code", "e.code_system")
    preserved = code_condition(t["preserved"], "e.code", "e.code_system")
    codes = _df(con, f"""
    WITH e AS (
      SELECT i.hadm_id AS index_hadm, e.*, e.available_time <= i.care_start AS prior,
             e.hadm_id = i.hadm_id AS on_index
      FROM {INDEX} i JOIN history.events e ON e.subject_id = i.subject_id
      WHERE e.event_type = 'diagnosis' AND e.available_time <= i.time_zero
        AND coalesce(e.flags, '') NOT LIKE '%excluded_admission%')
    SELECT index_hadm AS hadm_id, {", ".join(cols_all)}, {", ".join(cols_prior)},
      coalesce(bool_or({hf}) FILTER (prior AND NOT on_index), FALSE) AS prior_hf_admission,
      CASE WHEN coalesce(bool_or({reduced}) FILTER (on_index), FALSE) THEN 'reduced'
           WHEN coalesce(bool_or({preserved}) FILTER (on_index), FALSE) THEN 'preserved'
           ELSE 'unspecified' END AS hf_type
    FROM e GROUP BY index_hadm""")
    return codes


def _labs(con, plan: dict) -> pd.DataFrame:
    """The last result in the index window, in the canonical unit (R11, R21)."""
    concepts = plan["labs"]["concepts"]
    con.execute("CREATE OR REPLACE TEMP TABLE _lab_concepts (predictor VARCHAR, label VARCHAR, "
                "fluid VARCHAR, category VARCHAR)")
    con.executemany("INSERT INTO _lab_concepts VALUES (?, ?, ?, ?)",
                    [(k, c["label"], c["fluid"], c["category"]) for k, c in concepts.items()])
    long = con.execute(f"""
    WITH items AS (
      SELECT k.predictor, CAST(d.itemid AS VARCHAR) AS code
      FROM _lab_concepts k JOIN hosp.d_labitems d
        ON d.label = k.label AND d.fluid = k.fluid AND d.category = k.category),
    r AS (
      SELECT i.hadm_id, it.predictor, e.value_num,
             row_number() OVER (PARTITION BY i.hadm_id, it.predictor
                                ORDER BY e.event_time DESC, e.available_time DESC, e.source_key DESC) AS rn
      FROM {INDEX} i
      JOIN history.events e ON e.subject_id = i.subject_id AND e.event_type = 'lab'
      JOIN items it ON it.code = e.code
      WHERE e.event_time >= i.care_start AND e.event_time <= i.time_zero
        AND e.available_time <= i.time_zero AND e.value_num IS NOT NULL)
    SELECT hadm_id, predictor, value_num FROM r WHERE rn = 1""").df()
    wide = long.pivot(index="hadm_id", columns="predictor", values="value_num")
    return wide.reindex(columns=list(concepts))


def _omr(con, plan: dict) -> pd.DataFrame:
    """The latest parsed OMR value (R13) in the prior-year window; implausible values have none."""
    concepts = plan["omr"]["concepts"]
    sql_concepts = ", ".join(f"'{c}'" for c in concepts.values())
    long = con.execute(f"""
    WITH r AS (
      SELECT i.hadm_id, e.concept, e.value_num,
             row_number() OVER (PARTITION BY i.hadm_id, e.concept
                                ORDER BY e.event_time DESC, e.source_key DESC) AS rn
      FROM {INDEX} i
      JOIN history.events e ON e.subject_id = i.subject_id AND e.event_type = 'outpatient_measurement'
      WHERE e.concept IN ({sql_concepts}) AND e.value_num IS NOT NULL
        AND e.event_time >= i.care_start - INTERVAL 365 DAY AND e.event_time < i.care_start
        AND e.available_time <= i.time_zero)
    SELECT hadm_id, concept, value_num FROM r WHERE rn = 1""").df()
    wide = long.pivot(index="hadm_id", columns="concept", values="value_num")
    wide = wide.reindex(columns=list(concepts.values()))
    return wide.rename(columns={v: k for k, v in concepts.items()})


def _medicines(con, plan: dict) -> pd.DataFrame:
    """Oral orders active in the last 24 hours before discharge. The route is the part of the event label
    after the drug name (histories.py builds label as drug || ' ' || route)."""
    m = plan["medications"]
    route_re = m["oral_route_regex"].replace("'", "''")
    cols = []
    for cls, names in m["classes"].items():
        for n in names:
            if not re.fullmatch(r"[a-z]+", n):
                raise ValueError(f"medicine name must be lower-case letters: {n!r}")
        cols.append(f"bool_or(regexp_matches(lower(e.code), '{'|'.join(names)}')) AS {cls}")
    return _df(con, f"""
    WITH e AS (
      SELECT i.hadm_id, e.code, upper(trim(substr(e.label, length(e.code) + 2))) AS route
      FROM {INDEX} i JOIN history.events e ON e.subject_id = i.subject_id AND e.event_type = 'prescription'
      WHERE e.event_time <= i.time_zero AND e.available_time <= i.time_zero
        AND coalesce(e.end_time, i.time_zero) >= i.time_zero - INTERVAL 24 HOUR)
    SELECT hadm_id, {", ".join(cols)} FROM e
    WHERE regexp_matches(route, '{route_re}')
    GROUP BY hadm_id""")


def _map_category(values: pd.Series, mapping: dict[str, list]) -> pd.Series:
    """Map raw values to the plan's levels; null and unlisted values go to the last level."""
    lookup = {v: level for level, vs in mapping.items() for v in vs if v is not None}
    last = list(mapping)[-1]
    return values.map(lambda v: lookup.get(v, last) if isinstance(v, str) else last)


def race_group(values: pd.Series, mapping: dict[str, list]) -> pd.Series:
    """Subgroup checks only (never a predictor): the first level whose prefixes match upper(race)."""
    levels = [(lvl, [p.upper() for p in prefixes]) for lvl, prefixes in mapping.items() if prefixes]

    def one(v):
        if not isinstance(v, str):
            return "Unknown"
        u = v.upper()
        for lvl, prefixes in levels:
            if any(u.startswith(p) for p in prefixes):
                return lvl
        return "Other"

    return values.map(one)


def build_features(con, index: pd.DataFrame, plan: dict) -> pd.DataFrame:
    """One row per index admission (indexed by hadm_id) with the raw value of every predictor."""
    _register_index(con, index)
    base = index.set_index("hadm_id")
    cats = plan["categories"]
    out = pd.DataFrame(index=base.index)
    out["age"] = base["age"].where(~base["age_over_89"], 90).astype(float)
    out["sex"] = base["gender"].map({"M": 1.0, "F": 0.0})
    out["length_of_stay"] = ((pd.to_datetime(base["dischtime"]) - pd.to_datetime(base["admittime"]))
                             .dt.total_seconds() / 86400).clip(lower=0)
    out["discharge_destination"] = _map_category(base["discharge_location"], cats["discharge_destination"])
    out["admission_type_group"] = _map_category(base["admission_type"], cats["admission_type_group"])
    out["insurance_group"] = base["insurance_group"].where(
        base["insurance_group"].isin(["Medicare", "Medicaid", "Other"]), "Other")

    parts = [_encounter(con), _codes(con, plan), _labs(con, plan), _omr(con, plan), _medicines(con, plan)]
    for p in parts:
        out = out.join(p, how="left")
    binary = ([c for c in out.columns if c in plan["comorbidities"]["conditions"]
               or c.startswith("prior_only__")]
              + ["icu_during_index", "prior_hf_admission"] + list(plan["medications"]["classes"]))
    for c in binary:
        out[c] = out[c].fillna(False).astype(float)
    for c in ("prior_admissions_365d", "prior_ed_visits_365d", "outpatient_lab_days_365d"):
        out[c] = out[c].fillna(0).astype(float)
    out["hf_type"] = out["hf_type"].fillna("unspecified")
    con.execute(f"DROP TABLE IF EXISTS {INDEX}")
    names = [p["name"] for p in plan["predictors"]]
    extra = [c for c in out.columns if c.startswith("prior_only__")]
    return out[names + extra]
