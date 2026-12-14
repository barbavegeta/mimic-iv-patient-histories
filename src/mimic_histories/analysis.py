"""The pre-specified analysis, end to end (docs/05_analysis_plan.md), writing only suppressed aggregates.

run() reads the frozen plan (plan.load_plan), builds the cohort and predictors from the patient histories,
chooses the tier set (section 8) and the reported temporal split (section 5), fits and validates both
models (sections 9 to 11), and runs predictor value, horizons, subgroups and sensitivity analyses
(sections 12 to 14). Every table passes disclosure.protect before it is written (section 15).

On full data nothing is printed except stage names. DEMO_SETTINGS exist only to exercise every code path
on the open demo, where heart-failure admissions are too few to fit a model: they take every admission as
a candidate, use a demo split and few bootstrap replicates. run() refuses them on full data.
"""

from __future__ import annotations

import json
import subprocess
import time
import warnings
from collections import Counter
from dataclasses import asdict, dataclass, field, replace
from importlib import metadata
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.special import expit
from threadpoolctl import threadpool_limits

from . import cohort as C
from .disclosure import MIN_CELL, protect, protect_flow, small_counts
from .features import build_features, race_group
from .metrics import (MEASURES, calibration_curve, logit, net_benefit, performance, risk_deciles,
                      thresholds)
from .models import (GBMModel, LogisticModel, ModelError, bootstrap_indices, bootstrap_optimism,
                     likelihood_ratio_tests, odds_ratios, percentile_ci, permutation_importance,
                     temporal_validation)
from .plan import FROZEN_SUMS, frozen_sums, load_plan, riley_binary, r2_cs_from_c
from .versions import get_profile


@dataclass(frozen=True)
class Settings:
    label: str
    bootstrap_reps: int
    test_reps: int
    gbm_fixed: dict
    gbm_grid: dict
    cv_folds: int
    permutation_repeats: int
    subgroup_min_events: int
    subgroup_min_nonevents: int
    min_test_events: int
    min_test_nonevents: int
    any_admission: bool = False
    splits: dict = field(default_factory=dict)          # name -> {development, test}; empty = the plan's
    coverage: tuple[int, int] | None = None             # None = the version's coverage from the plan


def plan_settings(plan: dict) -> Settings:
    m, v = plan["models"]["gradient_boosting"], plan["validation"]
    return Settings(label="plan", bootstrap_reps=v["internal"]["replicates"],
                    test_reps=v["temporal"]["replicates"], gbm_fixed=m["fixed"], gbm_grid=m["grid"],
                    cv_folds=int(m["tuning"].split("-fold")[0]),
                    permutation_repeats=int(plan["predictor_value"]["gradient_boosting"].split(", ")[-1]
                                            .split(" ")[0]),
                    subgroup_min_events=plan["subgroups"]["min_events"],
                    subgroup_min_nonevents=plan["subgroups"]["min_nonevents"],
                    min_test_events=plan["temporal_validation"]["min_test_events"],
                    min_test_nonevents=plan["temporal_validation"]["min_test_nonevents"])


def demo_settings(plan: dict) -> Settings:
    """Demo shape run only: every admission is a candidate, a demo split, few replicates. The demo's test
    set has fewer than 10 deaths, so test-set measures there could be used to back-calculate a suppressed
    count; that is harmless on open data, and on full data the plan's minimum of 100 events and 100
    non-events in the test set (checked before any model is fitted) rules it out."""
    return replace(plan_settings(plan), label="demo shape run (not the plan)", bootstrap_reps=5, test_reps=20,
                   gbm_fixed={"learning_rate": 0.1, "max_iter": 30, "early_stopping": False},
                   gbm_grid={"max_leaf_nodes": [7, 15], "min_samples_leaf": [5]}, cv_folds=3,
                   permutation_repeats=3, subgroup_min_events=2, subgroup_min_nonevents=2,
                   min_test_events=1, min_test_nonevents=1, any_admission=True,
                   splits={"demo": {"development": [2008, 2013], "test": [2014, 2019]}},
                   coverage=(2008, 2019))


# --- helpers ----------------------------------------------------------------------------------------------

def _log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def _version_coverage(plan: dict, version: str) -> tuple[int, int]:
    key = "2.2" if version == "demo-2.2" else version
    lo, hi = plan["data"]["versions"][key]["coverage_years"]
    return int(lo), int(hi)


def _splits(plan: dict, version: str, settings: Settings) -> dict:
    if settings.splits:
        return settings.splits
    out = {}
    for name, s in plan["temporal_validation"]["splits"].items():
        if s.get("requires_version") in (None, version):
            out[name] = {"development": s["development"], "test": s["test"]}
    return out


def _predictors(plan: dict, tiers: tuple[int, ...]) -> list[dict]:
    return [p for p in plan["predictors"] if p["tier"] in tiers]


def _round(df: pd.DataFrame, digits: int = 4) -> pd.DataFrame:
    out = df.copy()
    for c in out.columns:
        if out[c].dtype.kind == "f":
            out[c] = out[c].round(digits)
    return out


@dataclass
class Data:
    """One analysis data set: index admissions with features and outcomes, and their split sides."""
    frame: pd.DataFrame     # index rows joined with features, indexed by hadm_id

    def side(self, split: str, side: str) -> pd.DataFrame:
        return self.frame[self.frame[f"split_{split}"] == side]


def _make_model(kind: str, predictors: list[dict], settings: Settings, use_indicators: bool = True):
    if kind == "logistic":
        return lambda seed: LogisticModel(predictors, use_indicators)
    return lambda seed: GBMModel(predictors, settings.gbm_fixed, settings.gbm_grid, settings.cv_folds, seed)


def _progress(label: str, reps: int):
    """Stage progress every 10% of the replicates (no values)."""
    step = max(1, reps // 10)
    return lambda b: _log(f"  {label}: replicate {b}/{reps}") if b and b % step == 0 else None


def _fit_reported(kind, predictors, settings, dev, seed, frac, it, use_indicators=True, reps=None,
                  show_progress=False):
    """Fit one model type on a development set as the plan specifies (logistic: with bootstrap shrinkage)."""
    y = dev["death_365"].to_numpy(float)
    make = _make_model(kind, predictors, settings, use_indicators)
    reps = settings.bootstrap_reps if reps is None else reps
    if kind == "logistic":
        model, opt = bootstrap_optimism(make, dev, y, reps, seed, frac, it,
                                        _progress("logistic", reps) if show_progress else None)
        model.shrink(opt.shrinkage, dev, y)
        return model, opt
    return make(seed).fit(dev, y), None


def _measure_rows(model: str, validation: str, point: dict, boot: pd.DataFrame | None = None,
                  optimism: dict | None = None) -> list[dict]:
    rows = []
    for k in MEASURES:
        lo, hi = percentile_ci(boot[k]) if boot is not None and k in boot else (np.nan, np.nan)
        rows.append({"model": model, "validation": validation, "measure": k, "estimate": point.get(k),
                     "ci_low": lo, "ci_high": hi,
                     "optimism": optimism.get(k) if optimism else np.nan})
    return rows


# --- descriptive tables -----------------------------------------------------------------------------------

def baseline_table(frame: pd.DataFrame, split: str, plan: dict) -> pd.DataFrame:
    """Baseline characteristics and missingness by side of the split (development / test)."""
    rows = []
    sides = ["development", "test"]
    for side in sides:
        d = frame[frame[f"split_{split}"] == side]
        n = len(d)
        rows.append({"variable": "patients", "level": "", "side": side, "n": n})
        for out in ("death_365", "death_0_30", "death_31_90", "death_91_365"):
            yes = int(d[out].sum())
            rows += [{"variable": out, "level": "yes", "side": side, "n": yes},
                     {"variable": out, "level": "no", "side": side, "n": n - yes}]
        for p in plan["predictors"]:
            name, tr = p["name"], p["transform"]
            v = d[name]
            if tr == "categorical":
                for lvl in p["levels"]:
                    rows.append({"variable": name, "level": lvl, "side": side, "n": int((v == lvl).sum())})
            elif tr == "binary":
                yes = int((v == 1).sum())
                rows += [{"variable": name, "level": "male" if name == "sex" else "yes", "side": side, "n": yes},
                         {"variable": name, "level": "female" if name == "sex" else "no", "side": side,
                          "n": int((v == 0).sum())}]
                if v.isna().any():
                    rows.append({"variable": name, "level": "missing", "side": side, "n": int(v.isna().sum())})
            else:
                obs = v.dropna()
                q = obs.quantile([0.25, 0.5, 0.75]) if len(obs) else pd.Series([np.nan] * 3)
                rows.append({"variable": name, "level": "median (IQR)", "side": side, "n_measured": len(obs),
                             "n_missing": int(v.isna().sum()), "median": q.iloc[1], "q25": q.iloc[0],
                             "q75": q.iloc[2]})
        for lvl in list(plan["categories"]["race_group"]):
            rows.append({"variable": "race_group", "level": lvl, "side": side,
                         "n": int((d["race_group"] == lvl).sum())})
    t = pd.DataFrame(rows)
    for c in ("n", "n_measured", "n_missing", "median", "q25", "q75"):
        if c not in t:
            t[c] = np.nan
    totals = t[t["variable"] == "patients"].set_index("side")["n"]
    t["pct"] = np.where(t["n"].notna(), 100 * t["n"] / t["side"].map(totals).replace(0, np.nan), np.nan)
    t["pct_missing"] = np.where(t["n_missing"].notna(),
                                100 * t["n_missing"] / t["side"].map(totals).replace(0, np.nan), np.nan)
    t = t[["variable", "level", "side", "n", "pct", "n_measured", "n_missing", "pct_missing", "median",
           "q25", "q75"]]
    return protect(_round(t, 2), counts=["n", "n_measured", "n_missing"],
                   derived={"pct": ["n"], "pct_missing": ["n_missing"],
                            "median": ["n_measured"], "q25": ["n_measured"], "q75": ["n_measured"]},
                   group_partitions=[(["variable", "side"], "n")],
                   row_partitions=[["n_measured", "n_missing"]])


def datasets_table(frame: pd.DataFrame, splits: dict) -> pd.DataFrame:
    rows = []
    for name in splits:
        for side in ("development", "test", None):
            d = frame[frame[f"split_{name}"].isna()] if side is None else frame[frame[f"split_{name}"] == side]
            rows.append({"split": name, "side": side or "outside the split years", "patients": len(d),
                         "deaths_365": int(d["death_365"].sum()),
                         "survivors_365": int(len(d) - d["death_365"].sum())})
    t = pd.DataFrame(rows)
    return protect(t, counts=["patients", "deaths_365", "survivors_365"],
                   group_partitions=[(["split"], "patients")],
                   row_partitions=[["deaths_365", "survivors_365"]])


# --- the run ----------------------------------------------------------------------------------------------

class GovernanceError(RuntimeError):
    """Settings that may only be used on the demo were requested on full data."""


class AnalysisStopped(RuntimeError):
    """A pre-specified stopping rule fired. Messages name rules and tables only, never values."""


def run(con, out_dir: Path, version: str, settings: Settings | None = None, threads: int = 2) -> dict:
    t0 = time.time()
    plan = load_plan()
    profile = get_profile(version)
    settings = settings or (demo_settings(plan) if profile.is_demo else plan_settings(plan))
    if not profile.is_demo and (settings.label != "plan" or settings.any_admission or settings.splits
                                or min(settings.min_test_events, settings.min_test_nonevents) < 100):
        raise GovernanceError("demo shape settings refused on full data: full runs use the frozen plan")
    seed = int(plan["seed"])
    frac = plan["metrics"]["calibration_curve"]["frac"]
    it = plan["metrics"]["calibration_curve"]["iterations"]
    key_t = plan["metrics"]["decision_curve"]["key_thresholds"]
    out_dir.mkdir(parents=True, exist_ok=True)
    tables: dict[str, pd.DataFrame] = {}
    notes: list[str] = []

    with threadpool_limits(limits=threads), warnings.catch_warnings(record=True) as caught:
        # warnings are counted by kind and source file for the manifest, never printed: library messages
        # can echo values
        warnings.simplefilter("always")
        _log("cohort")
        cand = C.candidates(con, plan, any_admission=settings.any_admission)
        variants = {"primary": C.Variant(), "S2": C.Variant("S2", keep_hospice=True),
                    "S3": C.Variant("S3", min_stay_hours=24.0)}
        coverage = settings.coverage or _version_coverage(plan, version)
        splits = _splits(plan, version, settings)
        index = {}
        for name, v in variants.items():
            ix = C.select_index(cand, v)
            C.check_followup(ix)
            index[name] = C.assign_splits(ix, splits, coverage)
        tables["cohort_flow"] = protect_flow(C.cohort_flow(cand, variants["primary"]))

        _log("predictors")
        all_index = pd.concat(index.values()).drop_duplicates("hadm_id")
        feats = build_features(con, all_index, plan)
        rg = race_group(cand.set_index("hadm_id")["race"], plan["categories"]["race_group"])

        def data(name: str) -> Data:
            ix = index[name].set_index("hadm_id")
            f = ix.drop(columns=[c for c in feats.columns if c in ix.columns]).join(feats, how="left")
            f["race_group"] = rg.reindex(f.index).fillna("Unknown")
            f["hospice"] = (f["discharge_location"] == "HOSPICE").astype(float)
            return Data(f)

        primary = data("primary")
        tables["datasets"] = datasets_table(primary.frame, splits)

        # reported temporal split (section 5): the first split whose test set has enough events
        reported_split = None
        for name in splits:
            test = primary.side(name, "test")
            if (test["death_365"].sum() >= settings.min_test_events
                    and (len(test) - test["death_365"].sum()) >= settings.min_test_nonevents):
                reported_split = name
                break
        if reported_split is None:
            raise AnalysisStopped("no temporal split has enough events and non-events in its test period "
                                  "(plan section 5)")
        if reported_split != next(iter(splits)):
            notes.append(f"the {next(iter(splits))} split's test period has too few events or non-events; "
                         f"the {reported_split} split is the reported temporal validation")
        dev = primary.side(reported_split, "development")
        test = primary.side(reported_split, "test")
        y_dev, y_test = dev["death_365"].to_numpy(float), test["death_365"].to_numpy(float)
        tables["baseline"] = baseline_table(primary.frame, reported_split, plan)

        _log("sample size")
        ss = plan["sample_size"]
        prev = float(y_dev.mean())
        r2 = r2_cs_from_c(ss["decision_c_statistic"], prev) if 0 < prev < 1 else float("nan")
        rows, chosen = [], (1,)
        for tiers in ((1, 2), (1,)):
            preds = _predictors(plan, tiers)
            P = sum(p["parameters"] for p in preds)
            req = riley_binary(P, prev, r2, ss["shrinkage_target"]) if np.isfinite(r2) else None
            met = req is not None and len(dev) >= req.n_required
            rows.append({"tiers": "+".join(map(str, tiers)), "parameters": P, "development_patients": len(dev),
                         "development_deaths": int(y_dev.sum()), "prevalence": prev,
                         "anticipated_c": ss["decision_c_statistic"], "r2_cs": r2,
                         "required_patients": req.n_required if req else None,
                         "required_deaths": req.events_required if req else None, "met": met})
        if rows[0]["met"]:
            chosen = (1, 2)
        elif not rows[1]["met"]:
            notes.append("the development set is below the tier-1 minimum sample size; tier 1 is fitted "
                         "and the shortfall is reported (plan section 8)")
        for r in rows:
            r["chosen"] = r["tiers"] == "+".join(map(str, chosen))
        tables["sample_size"] = protect(_round(pd.DataFrame(rows)),
                                        counts=["development_patients", "development_deaths"],
                                        derived={c: ["development_deaths"] for c in
                                                 ("prevalence", "r2_cs", "required_patients", "required_deaths")})
        preds = _predictors(plan, chosen)

        _log("logistic regression: bootstrap optimism and shrinkage")
        lr, lr_opt = _fit_reported("logistic", preds, settings, dev, seed, frac, it, show_progress=True)
        _log("gradient boosting: tuning and bootstrap optimism")
        gbm, gbm_opt = bootstrap_optimism(_make_model("gradient_boosting", preds, settings), dev, y_dev,
                                          settings.bootstrap_reps, seed, frac, it,
                                          _progress("gradient boosting", settings.bootstrap_reps))

        _log("temporal validation")
        idx = bootstrap_indices(len(test), settings.test_reps, seed + 7)
        p_test = {"logistic": lr.predict(test), "gradient_boosting": gbm.predict(test)}
        perf_rows, boots = [], {}
        for kind, opt in (("logistic", lr_opt), ("gradient_boosting", gbm_opt)):
            perf_rows += _measure_rows(kind, "apparent (development)", opt.apparent)
            perf_rows += _measure_rows(kind, "optimism-corrected (development)", opt.corrected,
                                       optimism=opt.optimism)
            point, boot = temporal_validation(p_test[kind], y_test, idx, frac, it, key_t)
            boots[kind] = boot
            perf_rows += _measure_rows(kind, "temporal (test)", point, boot)
        tables["performance"] = _round(pd.DataFrame(perf_rows))
        tables["model_counts"] = protect(pd.DataFrame([
            {"set": "development", "patients": len(dev), "deaths_365": int(y_dev.sum()),
             "survivors_365": int(len(dev) - y_dev.sum())},
            {"set": "test", "patients": len(test), "deaths_365": int(y_test.sum()),
             "survivors_365": int(len(test) - y_test.sum())}]),
            counts=["patients", "deaths_365", "survivors_365"], row_partitions=[["deaths_365", "survivors_365"]])
        extra = {"logistic shrinkage factor": lr.shrinkage,
                 "logistic bootstrap replicates used": lr_opt.replicates,
                 "gradient boosting bootstrap replicates used": gbm_opt.replicates,
                 "gradient boosting tuned settings": json.dumps(gbm.params, sort_keys=True)}

        # paired comparison and the reported-model rule (section 9)
        diff = pd.DataFrame({"c_statistic": boots["gradient_boosting"]["c_statistic"]
                             - boots["logistic"]["c_statistic"]})
        for t in key_t:
            col = f"net_benefit_{t:.2f}"
            diff[col] = boots["gradient_boosting"][col] - boots["logistic"][col]
        comp_rows = []
        pt_lr = performance(y_test, p_test["logistic"], frac, it)
        pt_gb = performance(y_test, p_test["gradient_boosting"], frac, it)
        nb_lr = net_benefit(y_test, p_test["logistic"], key_t).set_index("threshold")["net_benefit"]
        nb_gb = net_benefit(y_test, p_test["gradient_boosting"], key_t).set_index("threshold")["net_benefit"]
        comp_rows.append({"measure": "c_statistic", "difference_gbm_minus_logistic":
                          pt_gb["c_statistic"] - pt_lr["c_statistic"], **dict(zip(
                              ("ci_low", "ci_high"), percentile_ci(diff["c_statistic"])))})
        for t in key_t:
            col = f"net_benefit_{t:.2f}"
            comp_rows.append({"measure": col, "difference_gbm_minus_logistic": nb_gb[round(t, 4)] - nb_lr[round(t, 4)],
                              **dict(zip(("ci_low", "ci_high"), percentile_ci(diff[col])))})
        tables["model_comparison"] = _round(pd.DataFrame(comp_rows))
        c_gain, c_lo = comp_rows[0]["difference_gbm_minus_logistic"], comp_rows[0]["ci_low"]
        gbm_slope = pt_gb["calibration_slope"]
        reported = ("gradient_boosting" if (c_gain >= 0.02 and c_lo > 0 and 0.8 <= gbm_slope <= 1.2)
                    else "logistic")

        _log("calibration and decision curves")
        decile_rows, curve_rows, dc_rows = [], [], []
        grid = thresholds(plan["metrics"]["decision_curve"])
        pct = tuple(plan["metrics"]["calibration_curve"]["reported_between_percentiles"])
        for kind in p_test:
            t = risk_deciles(y_test, p_test[kind])
            t.insert(0, "model", kind)
            decile_rows.append(t)
            cc = calibration_curve(y_test, p_test[kind], frac, it, pct)
            cc.insert(0, "model", kind)
            curve_rows.append(cc)
            nb = net_benefit(y_test, p_test[kind], grid)
            behind = ["n_above", "n_below", "true_positives", "false_positives"]
            nb = nb[(nb[behind] >= MIN_CELL).all(axis=1)].drop(columns=behind)
            nb.insert(0, "model", kind)
            dc_rows.append(nb)
        tables["calibration_deciles"] = protect(
            _round(pd.concat(decile_rows, ignore_index=True)), counts=["n", "events", "nonevents"],
            derived={"observed": ["events", "nonevents"], "mean_predicted": ["n"]},
            row_partitions=[["events", "nonevents"]])
        tables["calibration_curve"] = _round(pd.concat(curve_rows, ignore_index=True))
        tables["decision_curve"] = _round(pd.concat(dc_rows, ignore_index=True))

        _log("predictor value")
        lr_raw = LogisticModel(preds).fit(dev, y_dev)
        ors = odds_ratios(lr_raw, dev)
        lrt = likelihood_ratio_tests(lr_raw, dev, y_dev)
        tables["predictor_value_logistic"] = _round(ors.merge(lrt, on="predictor", how="left"))
        tables["predictor_value_gbm"] = _round(
            permutation_importance(gbm, test, y_test, settings.permutation_repeats, seed + 11)
            .sort_values("importance", ascending=False))

        _log("horizons")
        hz = []
        d = dev["days_to_death"]
        intervals = [("0-30 days", pd.Series(True, index=dev.index), "death_0_30"),
                     ("31-90 days", ~(d <= 30).fillna(False), "death_31_90"),
                     ("91-365 days", ~(d <= 90).fillna(False), "death_91_365")]
        for label, at_risk, outcome in intervals:
            sub = dev[at_risk]
            yy = sub[outcome].to_numpy(float)
            row = {"interval": label, "at_risk": len(sub), "events": int(yy.sum()),
                   "nonevents": int(len(sub) - yy.sum())}
            try:
                if yy.min() == yy.max():
                    raise ModelError("one outcome class")
                m = LogisticModel(preds, preprocessor=lr_raw.pre).fit(sub, yy)
                o = odds_ratios(m, sub)
                for _, r in o.iterrows():
                    hz.append({**row, **r.to_dict()})
            except (ModelError, ValueError, np.linalg.LinAlgError):
                hz.append({**row, "predictor": None, "contrast": "model could not be fitted"})
        hz = pd.DataFrame(hz)
        tables["horizons"] = protect(_round(hz), counts=["at_risk", "events", "nonevents"],
                                     derived={c: ["events", "nonevents"] for c in
                                              ("odds_ratio", "ci_low", "ci_high")},
                                     row_partitions=[["events", "nonevents"]])

        _log("subgroups")
        p_rep = p_test[reported]
        sg = []
        age = test["age"]
        groupings = {
            "sex": test["sex"].map({1.0: "male", 0.0: "female"}),
            "age_band": pd.cut(age, [17, 64, 79, 200], labels=["18-64", "65-79", "80 and over"]).astype(str),
            "race_group": test["race_group"],
            "insurance_group": test["insurance_group"],
            "icd_version": test["icd_version"].map({9: "ICD-9-CM", 10: "ICD-10-CM"}),
            "icu_during_index": test["icu_during_index"].map({1.0: "yes", 0.0: "no"}),
            "hf_type": test["hf_type"],
        }
        for gname, g in groupings.items():
            for lvl in sorted(g.dropna().unique()):
                mask = (g == lvl).to_numpy()
                yy, pp = y_test[mask], p_rep[mask]
                ev, ne = int(yy.sum()), int(len(yy) - yy.sum())
                row = {"grouping": gname, "group": lvl, "patients": len(yy), "events": ev, "nonevents": ne}
                if ev >= settings.subgroup_min_events and ne >= settings.subgroup_min_nonevents:
                    perf = performance(yy, pp, frac, it)
                    row.update({k: perf[k] for k in ("c_statistic", "oe_ratio", "calibration_slope")},
                               status="reported")
                else:
                    row["status"] = (f"not reported: fewer than {settings.subgroup_min_events} events or "
                                     f"{settings.subgroup_min_nonevents} non-events")
                sg.append(row)
        tables["subgroups"] = protect(_round(pd.DataFrame(sg)), counts=["patients", "events", "nonevents"],
                                      derived={c: ["events", "nonevents"] for c in
                                               ("c_statistic", "oe_ratio", "calibration_slope")},
                                      group_partitions=[(["grouping"], "patients")],
                                      row_partitions=[["events", "nonevents"]])

        _log("sensitivity analyses")
        sens = []

        def evaluate(sid: str, description: str, dev_s, test_s, kind=reported, preds_s=preds,
                     use_indicators=True, p_override=None):
            dd, td = int(dev_s["death_365"].sum()), int(test_s["death_365"].sum())
            row = {"id": sid, "description": description, "model": kind,
                   "development_patients": len(dev_s), "development_deaths": dd,
                   "development_survivors": len(dev_s) - dd, "test_patients": len(test_s), "test_deaths": td,
                   "test_survivors": len(test_s) - td}
            try:
                yt = test_s["death_365"].to_numpy(float)
                if p_override is not None:
                    pt = p_override
                else:
                    m, _ = _fit_reported(kind, preds_s, settings, dev_s, seed, frac, it, use_indicators)
                    pt = m.predict(test_s)
                point, boot = temporal_validation(pt, yt, bootstrap_indices(len(test_s), settings.test_reps,
                                                                             seed + 13), frac, it, key_t)
                for k in ("c_statistic", "oe_ratio", "calibration_slope", "calibration_intercept", "brier"):
                    lo, hi = percentile_ci(boot[k]) if k in boot else (np.nan, np.nan)
                    row.update({k: point[k], f"{k}_ci_low": lo, f"{k}_ci_high": hi})
            except (ModelError, ValueError, np.linalg.LinAlgError) as e:
                row["note"] = f"could not be fitted ({type(e).__name__})"
            sens.append(row)

        s = plan["sensitivity"]
        prior_only = {p["name"]: f"prior_only__{p['name']}" for p in preds
                      if f"prior_only__{p['name']}" in feats.columns}

        def strict(df):
            df = df.copy()
            for a, b in prior_only.items():
                df[a] = df[b]
            return df

        evaluate("S1", s["S1"], strict(dev), strict(test), preds_s=[p for p in preds if p["name"] != "hf_type"])
        s2 = data("S2")
        hospice = {"name": "hospice", "tier": 0, "parameters": 1, "transform": "binary", "missing": "absent_is_no"}
        evaluate("S2", s["S2"], s2.side(reported_split, "development"), s2.side(reported_split, "test"),
                 preds_s=preds + [hospice])
        s3 = data("S3")
        evaluate("S3", s["S3"], s3.side(reported_split, "development"), s3.side(reported_split, "test"))
        others = [n for n in splits if n != reported_split]
        if others:
            o = others[0]
            evaluate("S4", s["S4"], primary.side(o, "development"), primary.side(o, "test"))
        else:
            sens.append({"id": "S4", "description": s["S4"],
                         "note": "the reported validation already uses this split" if reported_split == "secondary"
                         else "no second split for this version"})
        evaluate("S5", s["S5"], dev, test, kind="logistic", use_indicators=False)
        evaluate("S6", s["S6"], dev, test[~test[f"straddles_{reported_split}"].astype(bool)])
        a = performance(y_test, p_rep, frac, it)["calibration_intercept"]
        evaluate("S7", s["S7"], dev, test, p_override=expit(logit(p_rep) + (a if np.isfinite(a) else 0.0)))
        sens = pd.DataFrame(sens)
        metric_cols = [c for c in sens.columns if c.split("_ci_")[0] in
                       ("c_statistic", "oe_ratio", "calibration_slope", "calibration_intercept", "brier")]
        sens_counts = ["development_patients", "development_deaths", "development_survivors", "test_patients",
                       "test_deaths", "test_survivors"]
        tables["sensitivity"] = protect(
            _round(sens), counts=sens_counts,
            derived={c: [k for k in sens_counts if not k.endswith("patients")] for c in metric_cols},
            row_partitions=[["development_deaths", "development_survivors"], ["test_deaths", "test_survivors"]])

    kinds = Counter(f"{w.category.__name__} in {Path(w.filename).name}" for w in caught)
    extra["warnings"] = dict(sorted(kinds.items()))
    manifest = _manifest(plan, version, settings, chosen, reported, reported_split, extra, notes, t0)
    _write(out_dir, tables, manifest)
    return manifest


# --- output -----------------------------------------------------------------------------------------------

COUNT_COLUMNS = {
    "cohort_flow": ["admissions", "patients", "excluded_admissions", "excluded_patients"],
    "datasets": ["patients", "deaths_365", "survivors_365"],
    "baseline": ["n", "n_measured", "n_missing"],
    "sample_size": ["development_patients", "development_deaths"],
    "model_counts": ["patients", "deaths_365", "survivors_365"],
    "calibration_deciles": ["n", "events", "nonevents"],
    "horizons": ["at_risk", "events", "nonevents"],
    "subgroups": ["patients", "events", "nonevents"],
    "sensitivity": ["development_patients", "development_deaths", "development_survivors", "test_patients",
                    "test_deaths", "test_survivors"],
}


def _git_commit() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True,
                              cwd=Path(__file__).parent).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def _manifest(plan, version, settings, tiers, reported, split, extra, notes, t0) -> dict:
    pkgs = ["duckdb", "numpy", "pandas", "scipy", "statsmodels", "scikit-learn", "pyyaml"]
    return {"mimic_iv_version": version, "plan_version": plan["plan_version"],
            "plan_sha256": frozen_sums(), "plan_sums_file": FROZEN_SUMS, "code_commit": _git_commit(),
            "packages": {p: metadata.version(p) for p in pkgs}, "seed": plan["seed"],
            "settings": {k: v for k, v in asdict(settings).items()},
            "tiers": "+".join(map(str, tiers)), "reported_model": reported, "reported_split": split,
            "model_details": extra, "notes": notes, "runtime_minutes": round((time.time() - t0) / 60, 1),
            "created": time.strftime("%Y-%m-%d %H:%M:%S")}


def _markdown_table(df: pd.DataFrame) -> str:
    cols = list(df.columns)
    lines = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for _, r in df.iterrows():
        lines.append("| " + " | ".join("" if (v is None or (isinstance(v, float) and np.isnan(v))) else str(v)
                                       for v in r) + " |")
    return "\n".join(lines)


def _write(out_dir: Path, tables: dict[str, pd.DataFrame], manifest: dict) -> None:
    problems = [(name, cell) for name, t in tables.items() for cell in small_counts(t, COUNT_COLUMNS.get(name, []))]
    if problems:
        raise AnalysisStopped(f"disclosure check failed in {sorted({p[0] for p in problems})}; nothing written")
    for name, t in tables.items():
        t.to_csv(out_dir / f"{name}.csv", index=False)
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2, default=str) + "\n")
    md = [f"# Aggregate outputs: MIMIC-IV {manifest['mimic_iv_version']}", "",
          f"Settings: {manifest['settings']['label']}. Reported model: {manifest['reported_model']}; "
          f"reported split: {manifest['reported_split']}; tiers {manifest['tiers']}.", "",
          "Every count from 1 to 9 is shown as <10 (docs/05_analysis_plan.md, section 15). Review every file "
          "before sharing it.", ""]
    for note in manifest["notes"]:
        md += [f"Note: {note}", ""]
    for name, t in tables.items():
        md += [f"## {name}", "", _markdown_table(t), ""]
    (out_dir / "summary.md").write_text("\n".join(md))
