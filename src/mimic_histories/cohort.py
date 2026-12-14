"""Cohort, time zero, outcome and temporal period, as pre-specified in docs/05_analysis_plan.md
(sections 3 to 5). Everything is read from the patient histories (history.periods, history.events);
hosp.admissions and hosp.patients are read only for race, which is used for subgroup checks.

candidates()      one row per candidate admission (principal heart-failure diagnosis) with every selection
                  step as a boolean column, the outcome, the R19 period and the follow-up end
select_index()    applies the steps of a cohort variant and keeps the earliest admission per patient
cohort_flow()     admissions and patients remaining after each step
assign_splits()   development / test membership for each temporal split
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

ANALYSIS = "analysis"

# The plan's selection steps, in order (analysis_plan.yaml, cohort.steps). in_a_split_period is applied
# per split by assign_splits().
STEPS = ("principal_hf", "adult", "not_administrative", "discharged_alive", "not_hospice",
         "not_acute_transfer", "no_death_before_discharge")
BASE_STEPS = ("principal_hf", "adult", "not_administrative", "discharged_alive", "not_acute_transfer",
              "no_death_before_discharge")   # every variant applies these; S2 drops not_hospice


class FollowUpError(RuntimeError):
    """Some index patients are not observed for the whole outcome window (plan, section 4)."""


def code_condition(spec: dict, code_col: str = "code", system_col: str = "code_system") -> str:
    """SQL condition for a code list {code_system: {prefixes: [...], ranges: [[lo, hi], ...]}}.
    Codes are validated as [A-Z0-9]+ (tests/test_plan.py), so they are safe to inline."""
    parts = []
    for system, s in spec.items():
        alts = [f"starts_with(trim({code_col}), '{p}')" for p in s.get("prefixes", [])]
        alts += [f"substr(trim({code_col}), 1, {len(lo)}) BETWEEN '{lo}' AND '{hi}'"
                 for lo, hi in s.get("ranges", [])]
        if alts:
            parts.append(f"({system_col} = '{system}' AND ({' OR '.join(alts)}))")
    return "(" + (" OR ".join(parts) if parts else "FALSE") + ")"


def merge_code_specs(*specs: dict) -> dict:
    out: dict = {}
    for spec in specs:
        for system, s in spec.items():
            o = out.setdefault(system, {"prefixes": [], "ranges": []})
            o["prefixes"] += s.get("prefixes", [])
            o["ranges"] += s.get("ranges", [])
    return out


def candidates(con, plan: dict, any_admission: bool = False) -> pd.DataFrame:
    """Candidate index admissions with their selection steps, outcome, period and follow-up end.

    any_admission=True takes every admission as a candidate instead of principal heart-failure ones. It
    exists only for the demo shape run (analysis.DEMO_SETTINGS), where heart-failure admissions are too
    few to fit a model; analysis.run() refuses it on full data."""
    hf = code_condition(plan["cohort"]["heart_failure_codes"])
    seq = plan["cohort"]["principal_seq_num"]
    principal = f"""
      SELECT hadm_id, min(CASE code_system WHEN 'ICD-9-CM' THEN 9 ELSE 10 END) AS icd_version,
             bool_or({hf}) AS principal_hf
      FROM history.events
      WHERE event_type = 'diagnosis' AND value_num = {int(seq)}
      GROUP BY hadm_id"""
    join = "LEFT JOIN" if any_admission else "JOIN"
    where = "" if any_admission else "WHERE pr.principal_hf"
    df = con.execute(f"""
    WITH pr AS ({principal}),
    death AS (
      SELECT subject_id, event_time AS death_time, time_resolution AS death_resolution
      FROM history.events WHERE event_type = 'death'),
    fu AS (
      SELECT subject_id, end_time AS followup_end, detail AS gender
      FROM history.periods WHERE period_type = 'follow_up')
    SELECT p.subject_id, p.hadm_id, p.start_time AS admittime, p.end_time AS dischtime, p.care_start,
           p.detail AS admission_type, p.age, coalesce(p.age_over_89, FALSE) AS age_over_89,
           p.real_year_from, p.real_year_to, p.insurance_group, p.language_group, p.discharge_location,
           coalesce(p.in_hospital_death, FALSE) AS in_hospital_death,
           coalesce(p.flags, '') LIKE '%excluded_admission%' AS excluded_admission,
           coalesce(pr.principal_hf, FALSE) AS principal_hf, pr.icd_version,
           d.death_time, d.death_resolution, fu.followup_end, fu.gender, a.race
    FROM history.periods p
    {join} pr USING (hadm_id)
    LEFT JOIN death d USING (subject_id)
    LEFT JOIN fu USING (subject_id)
    LEFT JOIN hosp.admissions a USING (hadm_id)
    {where}
    {"WHERE" if any_admission else "AND"} p.period_type = 'admission'
    ORDER BY p.subject_id, p.start_time, p.hadm_id
    """).df()
    if any_admission:
        df["principal_hf"] = True
    return _add_steps_and_outcome(df, plan)


def _add_steps_and_outcome(df: pd.DataFrame, plan: dict) -> pd.DataFrame:
    df = df.copy()
    df["adult"] = df["age_over_89"] | (df["age"].fillna(-1) >= 18)
    df["not_administrative"] = ~df["excluded_admission"]
    loc = df["discharge_location"].fillna("")
    df["discharged_alive"] = ~df["in_hospital_death"] & (loc != "DIED")
    df["not_hospice"] = loc != "HOSPICE"
    df["not_acute_transfer"] = loc != "ACUTE HOSPITAL"
    death_date = pd.to_datetime(df["death_time"]).dt.normalize()
    disch_date = pd.to_datetime(df["dischtime"]).dt.normalize()
    df["no_death_before_discharge"] = df["death_time"].isna() | (death_date >= disch_date)
    df["stay_hours"] = (pd.to_datetime(df["dischtime"]) - pd.to_datetime(df["admittime"])
                        ).dt.total_seconds() / 3600

    # outcome (plan section 4): minute-resolution deaths by time, day-resolution deaths by date
    exact = (pd.to_datetime(df["death_time"]) - pd.to_datetime(df["dischtime"])).dt.total_seconds() / 86400
    by_date = (death_date - disch_date).dt.days.astype("float")
    df["days_to_death"] = np.where(df["death_resolution"] == "day", by_date, exact)
    horizon = plan["outcome"]["horizon_days"]
    d = df["days_to_death"]
    df["death_365"] = (d <= horizon).fillna(False).astype(int)
    (lo1, hi1), (lo2, hi2), (lo3, hi3) = plan["outcome"]["intervals_days"]
    df["death_0_30"] = (d <= hi1).fillna(False).astype(int)
    df["death_31_90"] = ((d > hi1) & (d <= hi2)).fillna(False).astype(int)
    df["death_91_365"] = ((d > hi2) & (d <= hi3)).fillna(False).astype(int)
    df["followup_complete"] = (
        (pd.to_datetime(df["followup_end"]) >= pd.to_datetime(df["dischtime"]) + pd.Timedelta(days=horizon))
        | (df["death_365"] == 1))
    return df


@dataclass(frozen=True)
class Variant:
    """A cohort variant: the primary cohort, or one changed by a sensitivity analysis."""
    name: str = "primary"
    keep_hospice: bool = False          # S2
    min_stay_hours: float | None = None  # S3
    extra_steps: tuple[str, ...] = field(default=())

    def steps(self) -> tuple[str, ...]:
        steps = tuple(s for s in STEPS if not (self.keep_hospice and s == "not_hospice"))
        return steps + (("min_stay",) if self.min_stay_hours is not None else ())


def _step_mask(df: pd.DataFrame, step: str, variant: Variant) -> pd.Series:
    if step == "min_stay":
        return df["stay_hours"] >= variant.min_stay_hours
    return df[step].astype(bool)


def select_index(df: pd.DataFrame, variant: Variant = Variant()) -> pd.DataFrame:
    """The earliest admission per patient (by admittime, then hadm_id) that passes every step."""
    keep = pd.Series(True, index=df.index)
    for step in variant.steps():
        keep &= _step_mask(df, step, variant)
    out = df[keep].sort_values(["subject_id", "admittime", "hadm_id"])
    return out.groupby("subject_id", sort=False).head(1).reset_index(drop=True)


def cohort_flow(df: pd.DataFrame, variant: Variant = Variant()) -> pd.DataFrame:
    """Admissions and patients remaining after each step, in the plan's order."""
    rows = [{"step": "candidates", "admissions": len(df), "patients": df["subject_id"].nunique()}]
    keep = pd.Series(True, index=df.index)
    for step in variant.steps():
        keep &= _step_mask(df, step, variant)
        rows.append({"step": step, "admissions": int(keep.sum()),
                     "patients": df.loc[keep, "subject_id"].nunique()})
    index = select_index(df, variant)
    rows.append({"step": "earliest_per_patient", "admissions": len(index), "patients": len(index)})
    return pd.DataFrame(rows)


def check_followup(index: pd.DataFrame) -> None:
    """Plan section 4: the run stops if any index patient is not observed for the whole window. The
    message names no patient and no count (governance: errors on full data carry no values)."""
    if not index["followup_complete"].all():
        raise FollowUpError("some index patients are not observed for the whole 365-day outcome window "
                            "(R17); the run stops before any model is fitted")


def index_period(index: pd.DataFrame, coverage: tuple[int, int]) -> pd.Series:
    """Plan section 5: floor of the midpoint of the R19 range clipped to the coverage years. A range
    wholly outside the coverage is moved to the nearest coverage year."""
    lo, hi = coverage

    def one(a, b):
        if a is None or b is None or (isinstance(a, float) and math.isnan(a)):
            return None
        a, b = int(a), int(b)
        ca, cb = max(a, lo), min(b, hi)
        if ca > cb:
            return lo if b < lo else hi
        return math.floor((ca + cb) / 2)

    return pd.Series([one(a, b) for a, b in zip(index["real_year_from"], index["real_year_to"])],
                     index=index.index, dtype="Int64")


def straddles(index: pd.DataFrame, coverage: tuple[int, int], split: dict) -> pd.Series:
    """S6: the clipped R19 range has years on both sides of the split."""
    lo, hi = coverage
    a = index["real_year_from"].clip(lower=lo, upper=hi)
    b = index["real_year_to"].clip(lower=lo, upper=hi)
    return (a <= split["development"][1]) & (b >= split["test"][0])


def assign_splits(index: pd.DataFrame, splits: dict[str, dict], coverage: tuple[int, int]) -> pd.DataFrame:
    """Adds `period` and one column per split: 'development', 'test' or missing (outside its years)."""
    out = index.copy()
    out["period"] = index_period(out, coverage)
    for name, split in splits.items():
        dev, test = split["development"], split["test"]
        p = out["period"]
        out[f"split_{name}"] = np.select(
            [p.between(dev[0], dev[1]).fillna(False), p.between(test[0], test[1]).fillna(False)],
            ["development", "test"], default=None)
        out[f"straddles_{name}"] = straddles(out, coverage, split)
    return out
