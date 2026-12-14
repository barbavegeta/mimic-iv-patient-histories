"""Results tables and figures from the suppressed aggregate outputs of `mimic-histories analyse`.

render(in_dir, out_dir) reads only the files the analysis wrote (outputs/aggregate/ after the user's
review, or outputs/demo/), and writes results.md with a cohort flow diagram (Mermaid), the tables, and four
SVG figures: calibration, decision curve, odds ratios by horizon and sensitivity analyses. It refuses
outputs made under a different frozen plan, and checks again that no count from 1 to 9 is shown.

Figures follow one style: logistic regression in blue, gradient boosting in orange (horizons: blue, orange,
aqua), 2 px lines, markers with a white ring, solid hairline grid, reference lines dashed in grey. Each
figure is followed by its table, which carries every plotted value.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import matplotlib
import matplotlib.ticker

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from .analysis import COUNT_COLUMNS  # noqa: E402
from .disclosure import SUPPRESSED, small_counts  # noqa: E402
from .plan import frozen_sums, load_plan  # noqa: E402


class ReportError(RuntimeError):
    """The aggregate outputs cannot be reported (wrong plan, missing file or a small count)."""


# --- labels -----------------------------------------------------------------------------------------------

MODEL = {"logistic": "Logistic regression", "gradient_boosting": "Gradient boosting"}
MEASURE = {"c_statistic": "C-statistic", "oe_ratio": "Observed/expected ratio",
           "calibration_intercept": "Calibration intercept", "calibration_slope": "Calibration slope",
           "ici": "Integrated calibration index", "e50": "E50", "e90": "E90", "brier": "Brier score",
           "scaled_brier": "Scaled Brier score"}
STEP = {"principal_hf": "principal heart-failure diagnosis", "adult": "aged 18 or over",
        "not_administrative": "not an administrative admission", "discharged_alive": "discharged alive",
        "not_hospice": "not discharged to hospice", "not_acute_transfer": "not transferred to an acute hospital",
        "no_death_before_discharge": "no death recorded before discharge",
        "earliest_per_patient": "earliest eligible admission per patient"}
VARIABLE = {
    "patients": "Patients", "death_365": "Death within 365 days", "death_0_30": "Death in days 0-30",
    "death_31_90": "Death in days 31-90", "death_91_365": "Death in days 91-365", "age": "Age, years",
    "sex": "Sex", "length_of_stay": "Length of stay, days", "icu_during_index": "ICU stay during admission",
    "discharge_destination": "Discharge destination", "prior_admissions_365d": "Admissions in prior year",
    "prior_ed_visits_365d": "ED visits in prior year", "outpatient_lab_days_365d": "Outpatient lab days in prior year",
    "prior_hf_admission": "Earlier heart-failure admission", "insurance_group": "Insurance",
    "admission_type_group": "Admission type", "hf_type": "Heart-failure type", "race_group": "Race (subgroups only)",
    "sodium": "Sodium, mEq/L", "urea_nitrogen": "Urea nitrogen, mg/dL", "creatinine": "Creatinine, mg/dL",
    "hemoglobin": "Haemoglobin, g/dL", "rdw": "RDW, %", "albumin": "Albumin, g/dL",
    "ntprobnp": "NT-proBNP, pg/mL", "troponin_t": "Troponin T, ng/mL", "bmi": "BMI, kg/m2",
    "systolic_bp": "Systolic blood pressure, mmHg", "beta_blocker": "Beta blocker at discharge",
    "ras_inhibitor": "RAS inhibitor at discharge", "mra": "MRA at discharge",
    "loop_diuretic": "Loop diuretic at discharge", "metastatic_solid_tumour": "Metastatic solid tumour",
}


def label(name: str) -> str:
    return VARIABLE.get(name, name.replace("_", " ").capitalize())


def plain(text) -> str:
    """Level names as words: 'home_services vs home' -> 'home services vs home'."""
    return "" if _missing(text) else str(text).replace("_", " ")


# --- formatting -------------------------------------------------------------------------------------------

def _missing(v) -> bool:
    return v is None or (isinstance(v, float) and math.isnan(v)) or (isinstance(v, str) and v == "")


def fmt_count(v) -> str:
    if _missing(v):
        return ""
    if v == SUPPRESSED:
        return SUPPRESSED
    return f"{int(float(v)):,}"


def fmt_num(v, digits: int = 2) -> str:
    if _missing(v):
        return ""
    v = float(v)
    if not math.isfinite(v):
        return "not estimable"
    return f"{v:,.{digits}f}"


def fmt_ci(est, lo, hi, digits: int = 2) -> str:
    if _missing(est):
        return ""
    if _missing(lo) or _missing(hi):
        return fmt_num(est, digits)
    return f"{fmt_num(est, digits)} ({fmt_num(lo, digits)} to {fmt_num(hi, digits)})"


def fmt_p(v) -> str:
    if _missing(v):
        return ""
    v = float(v)
    return "<0.001" if v < 0.001 else f"{v:.3f}"


def md_table(df: pd.DataFrame) -> str:
    if df.empty:
        return "_No rows._"
    cols = list(df.columns)
    lines = ["| " + " | ".join(cols) + " |", "|" + "|".join("---" for _ in cols) + "|"]
    for _, r in df.iterrows():
        lines.append("| " + " | ".join("" if _missing(v) else str(v) for v in r) + " |")
    return "\n".join(lines)


def _num(df: pd.DataFrame, cols) -> pd.DataFrame:
    out = df.copy()
    for c in cols:
        if c in out:
            out[c] = pd.to_numeric(out[c].replace(SUPPRESSED, np.nan), errors="coerce")
    return out


# --- loading ----------------------------------------------------------------------------------------------

def load(in_dir: Path) -> tuple[dict[str, pd.DataFrame], dict]:
    manifest_path = in_dir / "manifest.json"
    if not manifest_path.exists():
        raise ReportError(f"no manifest.json in {in_dir}")
    manifest = json.loads(manifest_path.read_text())
    if manifest.get("plan_sha256") != frozen_sums():
        raise ReportError("these outputs were made under a different analysis plan than the frozen one")
    tables = {}
    for name in [*COUNT_COLUMNS, "performance", "model_comparison", "calibration_curve", "decision_curve",
                 "predictor_value_logistic", "predictor_value_gbm"]:
        path = in_dir / f"{name}.csv"
        if not path.exists():
            raise ReportError(f"missing {path.name}")
        t = pd.read_csv(path, dtype=str, keep_default_na=False).replace("", np.nan)
        if small_counts(t, COUNT_COLUMNS.get(name, [])):
            raise ReportError(f"{path.name} shows a count from 1 to 9")
        tables[name] = t
    return tables, manifest


# --- figures ----------------------------------------------------------------------------------------------

INK, INK2, GRID, AXIS, SURFACE = "#191919", "#666666", "#e7e7e7", "#c2c2c2", "#ffffff"
SERIES = {"logistic": "#257de0", "gradient_boosting": "#f47230"}
HORIZON = {"0-30 days": "#257de0", "31-90 days": "#f47230", "91-365 days": "#00b894"}
LINE, HAIR, MARKER, RING = 1.5, 0.75, 6.5, 1.5        # points: 2 px, 1 px, ~9 px, 2 px
DASH = (0, (4.5, 3))                                   # 6 px on, 4 px off


def _style() -> None:
    plt.rcParams.update({
        "svg.fonttype": "none", "font.family": "sans-serif",
        "font.sans-serif": ["Segoe UI", "Helvetica", "Arial", "DejaVu Sans"], "font.size": 9,
        "text.color": INK, "axes.labelcolor": INK2, "axes.edgecolor": AXIS, "axes.linewidth": HAIR,
        "xtick.color": INK2, "ytick.color": INK2, "xtick.major.width": HAIR, "ytick.major.width": HAIR,
        "xtick.major.size": 0, "ytick.major.size": 0, "axes.grid": True, "grid.color": GRID,
        "grid.linewidth": HAIR, "grid.linestyle": "-", "axes.axisbelow": True,
        "figure.facecolor": SURFACE, "axes.facecolor": SURFACE, "savefig.facecolor": SURFACE,
        "legend.frameon": False, "axes.spines.top": False, "axes.spines.right": False,
    })


def _save(fig, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fmt = path.suffix.lstrip(".")
    fig.savefig(path, format=fmt, bbox_inches="tight", dpi=150,
                metadata={"Date": None} if fmt == "svg" else None)
    plt.close(fig)


def _reference(ax, x, y, text: str) -> None:
    ax.plot(x, y, color=INK2, linewidth=1.1, linestyle=DASH, zorder=1)
    ax.annotate(text, (x[-1], y[-1]), xytext=(-4, 4), textcoords="offset points", ha="right",
                color=INK2, fontsize=8)


def calibration_figure(curve: pd.DataFrame, deciles: pd.DataFrame, path: Path) -> None:
    curve = _num(curve, ["predicted", "observed_smoothed"])
    deciles = _num(deciles, ["mean_predicted", "observed"])
    fig, ax = plt.subplots(figsize=(5.2, 4.6))
    top = float(np.nanmax([curve["predicted"].max(), curve["observed_smoothed"].max(),
                           deciles["mean_predicted"].max(), deciles["observed"].max(), 0.05]))
    top = min(1.0, math.ceil(top * 10 + 0.5) / 10)
    _reference(ax, [0, top], [0, top], "perfect calibration")
    for model, color in SERIES.items():
        c = curve[curve["model"] == model]
        ax.plot(c["predicted"], c["observed_smoothed"], color=color, linewidth=LINE, solid_capstyle="round",
                label=f"{MODEL[model]}, smoothed", zorder=3)
        d = deciles[(deciles["model"] == model) & deciles["observed"].notna()]
        ax.plot(d["mean_predicted"], d["observed"], linestyle="none", marker="o", markersize=MARKER,
                markerfacecolor=color, markeredgecolor=SURFACE, markeredgewidth=RING, zorder=4,
                label=f"{MODEL[model]}, deciles")
    ax.set_xlim(0, top)
    ax.set_ylim(0, top)
    ax.set_xlabel("Predicted one-year risk of death")
    ax.set_ylabel("Observed one-year risk of death")
    ax.set_title("Calibration in the temporal test set", loc="left", color=INK, fontsize=10)
    ax.legend(loc="upper left", fontsize=8, labelcolor=INK)
    _save(fig, path)


def decision_figure(dc: pd.DataFrame, path: Path) -> bool:
    dc = _num(dc, ["threshold", "net_benefit", "treat_all", "treat_none"])
    if dc.empty:
        return False
    fig, ax = plt.subplots(figsize=(5.6, 3.8))
    for model, color in SERIES.items():
        d = dc[dc["model"] == model]
        ax.plot(d["threshold"], d["net_benefit"], color=color, linewidth=LINE, solid_capstyle="round",
                label=MODEL[model], zorder=3)
    ref = dc.drop_duplicates("threshold").sort_values("threshold")
    _reference(ax, list(ref["threshold"]), list(ref["treat_all"]), "")
    ax.axhline(0, color=INK2, linewidth=1.1, linestyle=DASH, zorder=1)
    ax.plot([], [], color=INK2, linewidth=1.1, linestyle=DASH, label="Treat all (falling) and treat none (0)")
    lo = min(0.0, float(dc["net_benefit"].min()))
    hi = float(max(dc["net_benefit"].max(), ref["treat_all"].max()))
    ax.set_ylim(lo - 0.01, hi + 0.02)
    ax.set_xlabel("Threshold probability")
    ax.set_ylabel("Net benefit")
    ax.set_title("Decision curve in the temporal test set", loc="left", color=INK, fontsize=10)
    ax.legend(loc="upper right", fontsize=8, labelcolor=INK)
    _save(fig, path)
    return True


def horizons_figure(hz: pd.DataFrame, order: list[str], path: Path) -> bool:
    hz = _num(hz, ["odds_ratio", "ci_low", "ci_high"])
    hz = hz[hz["odds_ratio"].notna() & np.isfinite(hz["odds_ratio"]) & (hz["odds_ratio"] > 0)]
    if hz.empty:
        return False
    keys = [k for k in order if k in set(hz["key"])]
    n = len(keys)
    fig, ax = plt.subplots(figsize=(6.4, 0.32 * n + 1.4), layout="constrained")
    offsets = dict(zip(HORIZON, (-0.22, 0.0, 0.22)))
    for interval, color in HORIZON.items():
        d = hz[hz["interval"] == interval].set_index("key").reindex(keys)
        y = np.arange(n) + offsets[interval]
        ok = d["odds_ratio"].notna().to_numpy()
        lo = d["ci_low"].clip(lower=1e-3).to_numpy()
        hi = d["ci_high"].clip(upper=1e3).to_numpy()
        ax.hlines(y[ok], lo[ok], hi[ok], color=color, linewidth=LINE, zorder=2)
        ax.plot(d["odds_ratio"].to_numpy()[ok], y[ok], linestyle="none", marker="o", markersize=MARKER - 1,
                markerfacecolor=color, markeredgecolor=SURFACE, markeredgewidth=RING, zorder=3,
                label=f"Death in days {interval.replace(' days', '')}")
    ax.axvline(1, color=INK2, linewidth=1.1, linestyle=DASH, zorder=1)
    ax.set_xscale("log")
    lo_x = float(np.nanmin(hz["ci_low"].clip(lower=1e-3)))
    hi_x = float(np.nanmax(hz["ci_high"].clip(upper=1e3)))
    ticks = [t for t in (0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2, 4, 10, 25, 50, 100) if lo_x / 1.5 <= t <= hi_x * 1.5]
    ax.set_xticks(ticks, [f"{t:g}" for t in ticks])
    ax.xaxis.set_minor_locator(matplotlib.ticker.NullLocator())
    ax.set_yticks(range(n), keys)
    ax.invert_yaxis()
    ax.grid(axis="y", visible=False)
    ax.set_xlabel("Odds ratio (95% CI), log scale")
    ax.set_title("Odds ratios by horizon, development set", loc="left", color=INK, fontsize=10)
    fig.legend(loc="outside lower center", ncol=3, fontsize=8, labelcolor=INK)
    _save(fig, path)
    return True


def sensitivity_figure(sens: pd.DataFrame, primary: dict, path: Path) -> bool:
    cols = ["c_statistic", "c_statistic_ci_low", "c_statistic_ci_high", "calibration_slope",
            "calibration_slope_ci_low", "calibration_slope_ci_high"]
    sens = _num(sens, cols)
    rows = [{"id": "Primary", **primary}] + sens.to_dict("records")
    rows = [r for r in rows if not _missing(r.get("c_statistic"))]
    if len(rows) < 2:
        return False
    fig, axes = plt.subplots(1, 2, figsize=(6.4, 0.34 * len(rows) + 1.2), sharey=True)
    y = np.arange(len(rows))
    for ax, m, ref_label in ((axes[0], "c_statistic", "C-statistic"), (axes[1], "calibration_slope",
                                                                       "Calibration slope")):
        est = np.array([float(r[m]) for r in rows])
        lo = np.array([float(r.get(f"{m}_ci_low", np.nan)) for r in rows])
        hi = np.array([float(r.get(f"{m}_ci_high", np.nan)) for r in rows])
        ok = np.isfinite(lo) & np.isfinite(hi)
        ax.hlines(y[ok], lo[ok], hi[ok], color=SERIES["logistic"], linewidth=LINE, zorder=2)
        ax.plot(est, y, linestyle="none", marker="o", markersize=MARKER, markerfacecolor=SERIES["logistic"],
                markeredgecolor=SURFACE, markeredgewidth=RING, zorder=3)
        ax.axvline(est[0], color=INK2, linewidth=1.1, linestyle=DASH, zorder=1)
        ax.set_xlabel(ref_label)
        ax.grid(axis="y", visible=False)
    axes[0].set_yticks(y, [r["id"] for r in rows])
    axes[0].invert_yaxis()
    axes[0].set_title("Sensitivity analyses, temporal test set (dashed: primary)", loc="left", color=INK,
                      fontsize=10)
    _save(fig, path)
    return True


# --- sections ---------------------------------------------------------------------------------------------

def _mermaid_text(*lines: str) -> str:
    """Box text for Mermaid: quotes and '<' escaped, lines joined with <br/>."""
    return "<br/>".join(t.replace('"', "#quot;").replace("<", "#lt;") for t in lines)


def flow_section(flow: pd.DataFrame, datasets: pd.DataFrame, split: str, any_admission: bool) -> str:
    first = ("All admissions (demo shape run)" if any_admission
             else "Admissions with a principal heart-failure diagnosis")
    lines = ["```mermaid", "flowchart TD"]
    rows = flow.to_dict("records")
    for i, r in enumerate(rows):
        counts = (f"{fmt_count(r['admissions'])} admissions, {fmt_count(r['patients'])} patients"
                  if not _missing(r["admissions"]) else "counts not shown (a smaller exclusion would be revealed)")
        if i == 0:
            text = _mermaid_text(first, counts)
        else:
            steps = " + ".join(STEP.get(s.strip(), s.strip()) for s in str(r["steps"]).split("+"))
            text = _mermaid_text(f"Kept: {steps}", counts)
            ex = _mermaid_text("Excluded", f"{fmt_count(r['excluded_admissions'])} admissions, "
                                           f"{fmt_count(r['excluded_patients'])} patients")
            lines.append(f'  x{i}["{ex}"]')
            lines.append(f"  s{i - 1} --> x{i}")
        lines.append(f'  s{i}["{text}"]')
        if i:
            lines.append(f"  s{i - 1} --> s{i}")
    last = len(rows) - 1
    d = datasets[datasets["split"] == split]
    for j, r in enumerate(d.to_dict("records")):
        text = _mermaid_text(r["side"].capitalize(), f"{fmt_count(r['patients'])} patients, "
                                                      f"{fmt_count(r['deaths_365'])} deaths within 365 days")
        lines.append(f'  d{j}["{text}"]')
        lines.append(f"  s{last} --> d{j}")
    lines.append("```")
    return "\n".join(lines)


def datasets_table(d: pd.DataFrame) -> str:
    rows = [{"Split": r["split"], "Set": r["side"], "Patients": fmt_count(r["patients"]),
             "Deaths within 365 days": fmt_count(r["deaths_365"]),
             "Alive at 365 days": fmt_count(r["survivors_365"])} for r in d.to_dict("records")]
    return md_table(pd.DataFrame(rows))


def sample_size_table(s: pd.DataFrame) -> str:
    rows = [{"Tiers": r["tiers"], "Parameters": r["parameters"],
             "Development patients": fmt_count(r["development_patients"]),
             "Development deaths": fmt_count(r["development_deaths"]), "Prevalence": fmt_num(r["prevalence"], 3),
             "Anticipated C": r["anticipated_c"], "Cox-Snell R2": fmt_num(r["r2_cs"], 3),
             "Required patients": fmt_count(r["required_patients"]),
             "Required deaths": fmt_count(r["required_deaths"]),
             "Requirement met": {"True": "yes", "False": "no"}.get(str(r["met"]), str(r["met"])),
             "Fitted": "yes" if str(r["chosen"]) == "True" else ""} for r in s.to_dict("records")]
    return md_table(pd.DataFrame(rows))


def baseline_section(b: pd.DataFrame) -> str:
    out = []
    totals = {r["side"]: r["n"] for r in b[b["variable"] == "patients"].to_dict("records")}
    keyed: dict[tuple, dict] = {}
    for r in b.to_dict("records"):
        if r["variable"] == "patients":
            continue
        k = (r["variable"], r["level"])
        if r["level"] == "median (IQR)":
            v = (f"{fmt_num(r['median'], 1)} ({fmt_num(r['q25'], 1)} to {fmt_num(r['q75'], 1)})"
                 if not _missing(r["median"]) else "")
            if not _missing(r["n_missing"]) and r["n_missing"] not in ("0", 0):
                miss = fmt_count(r["n_missing"])
                pct = "" if _missing(r["pct_missing"]) else f", {fmt_num(r['pct_missing'], 1)}%"
                v += f"; missing {miss}{pct}"
        else:
            v = fmt_count(r["n"]) + ("" if _missing(r["pct"]) else f" ({fmt_num(r['pct'], 1)}%)")
        keyed.setdefault(k, {})[r["side"]] = v
    for (var, level), sides in keyed.items():
        out.append({"Characteristic": label(var), "Level": "" if level == "median (IQR)" else plain(level),
                    f"Development (n = {fmt_count(totals.get('development'))})": sides.get("development", ""),
                    f"Test (n = {fmt_count(totals.get('test'))})": sides.get("test", "")})
    return md_table(pd.DataFrame(out))


def performance_section(perf: pd.DataFrame, comp: pd.DataFrame) -> str:
    p = _num(perf, ["estimate", "ci_low", "ci_high", "optimism"])
    rows = []
    for m in MEASURE:
        row = {"Measure": MEASURE[m]}
        for model in MODEL:
            t = p[(p["model"] == model) & (p["measure"] == m)].set_index("validation")
            temporal = t.loc["temporal (test)"] if "temporal (test)" in t.index else None
            corrected = t.loc["optimism-corrected (development)"] if "optimism-corrected (development)" in t.index else None
            row[f"{MODEL[model]}, temporal test (95% CI)"] = (
                fmt_ci(temporal["estimate"], temporal["ci_low"], temporal["ci_high"], 3) if temporal is not None else "")
            row[f"{MODEL[model]}, development, optimism-corrected"] = (
                fmt_num(corrected["estimate"], 3) if corrected is not None else "")
        rows.append(row)
    c = _num(comp, ["difference_gbm_minus_logistic", "ci_low", "ci_high"])
    comp_rows = [{"Measure": "C-statistic" if r["measure"] == "c_statistic"
                  else f"Net benefit at {r['measure'].split('_')[-1]}",
                  "Gradient boosting minus logistic (95% CI)": fmt_ci(r["difference_gbm_minus_logistic"],
                                                                      r["ci_low"], r["ci_high"], 3)}
                 for r in c.to_dict("records")]
    return md_table(pd.DataFrame(rows)) + "\n\nPaired bootstrap comparison on the temporal test set:\n\n" + \
        md_table(pd.DataFrame(comp_rows))


def deciles_table(dec: pd.DataFrame) -> str:
    rows = []
    for r in dec.to_dict("records"):
        rows.append({"Model": MODEL[r["model"]], "Decile": r["decile"], "Patients": fmt_count(r["n"]),
                     "Deaths": fmt_count(r["events"]), "Mean predicted": fmt_num(r["mean_predicted"], 3),
                     "Observed": fmt_num(r["observed"], 3)})
    return md_table(pd.DataFrame(rows))


def decision_table(dc: pd.DataFrame, key_thresholds) -> str:
    d = _num(dc, ["threshold", "net_benefit", "treat_all"])
    rows = []
    for t in key_thresholds:
        at = d[np.isclose(d["threshold"], t)]
        if at.empty:
            rows.append({"Threshold": f"{t:.2f}", "Logistic regression": "not shown",
                         "Gradient boosting": "not shown", "Treat all": ""})
            continue
        by = at.set_index("model")["net_benefit"]
        rows.append({"Threshold": f"{t:.2f}", "Logistic regression": fmt_num(by.get("logistic"), 4),
                     "Gradient boosting": fmt_num(by.get("gradient_boosting"), 4),
                     "Treat all": fmt_num(at["treat_all"].iloc[0], 4)})
    return md_table(pd.DataFrame(rows))


def predictors_section(lr: pd.DataFrame, gbm: pd.DataFrame) -> tuple[str, list[str]]:
    lr = _num(lr, ["odds_ratio", "ci_low", "ci_high", "chi2", "p_value", "df"])
    rank = lr.groupby("predictor")["chi2"].max().sort_values(ascending=False)
    rows, order = [], []
    for name in rank.index:
        for r in lr[lr["predictor"] == name].to_dict("records"):
            key = f"{label(name)}: {plain(r['contrast'])}"
            order.append(key)
            rows.append({"Predictor": label(name), "Contrast": plain(r["contrast"]),
                         "Odds ratio (95% CI)": fmt_ci(r["odds_ratio"], r["ci_low"], r["ci_high"]),
                         "LR chi-square (df)": f"{fmt_num(r['chi2'], 1)} ({int(r['df'])})" if not _missing(r["df"]) else "",
                         "P": fmt_p(r["p_value"])})
    g = _num(gbm, ["importance", "sd"])
    g_rows = [{"Predictor": label(r["predictor"]), "Fall in C-statistic when permuted (SD)":
               f"{fmt_num(r['importance'], 4)} ({fmt_num(r['sd'], 4)})"} for r in g.to_dict("records")]
    text = ("Logistic regression on the development set, unshrunk, ordered by likelihood-ratio chi-square:\n\n"
            + md_table(pd.DataFrame(rows))
            + "\n\nGradient boosting, permutation importance on the temporal test set:\n\n" + md_table(pd.DataFrame(g_rows)))
    return text, order


def horizons_tables(hz: pd.DataFrame, order: list[str]) -> tuple[str, pd.DataFrame]:
    hz = hz.copy()
    hz["key"] = [f"{label(p)}: {plain(c)}" if not _missing(p) else "" for p, c in zip(hz["predictor"], hz["contrast"])]
    counts = hz.drop_duplicates("interval")[["interval", "at_risk", "events", "nonevents"]]
    c_rows = [{"Interval": r["interval"], "Alive at start": fmt_count(r["at_risk"]), "Deaths": fmt_count(r["events"]),
               "Survivors": fmt_count(r["nonevents"])} for r in counts.to_dict("records")]
    n = _num(hz, ["odds_ratio", "ci_low", "ci_high"])
    wide = {}
    for r in n.to_dict("records"):
        if not r["key"]:
            continue
        wide.setdefault(r["key"], {})[r["interval"]] = fmt_ci(r["odds_ratio"], r["ci_low"], r["ci_high"])
    or_rows = [{"Predictor and contrast": k, **{f"{i} OR (95% CI)": wide[k].get(i, "") for i in HORIZON}}
               for k in order if k in wide]
    return (md_table(pd.DataFrame(c_rows)) + "\n\n" + md_table(pd.DataFrame(or_rows))), hz


def subgroups_table(sg: pd.DataFrame) -> str:
    rows = [{"Grouping": label(r["grouping"]), "Group": r["group"], "Patients": fmt_count(r["patients"]),
             "Deaths": fmt_count(r["events"]), "C-statistic": fmt_num(r["c_statistic"], 3),
             "O/E ratio": fmt_num(r["oe_ratio"], 2), "Calibration slope": fmt_num(r["calibration_slope"], 2),
             "Status": r["status"]} for r in sg.to_dict("records")]
    return md_table(pd.DataFrame(rows))


def sensitivity_table(s: pd.DataFrame) -> str:
    rows = []
    for r in s.to_dict("records"):
        rows.append({"Analysis": r["id"], "Description": r["description"],
                     "Test patients": fmt_count(r.get("test_patients")), "Test deaths": fmt_count(r.get("test_deaths")),
                     "C-statistic (95% CI)": fmt_ci(r.get("c_statistic"), r.get("c_statistic_ci_low"),
                                                    r.get("c_statistic_ci_high"), 3),
                     "O/E ratio (95% CI)": fmt_ci(r.get("oe_ratio"), r.get("oe_ratio_ci_low"), r.get("oe_ratio_ci_high")),
                     "Calibration slope (95% CI)": fmt_ci(r.get("calibration_slope"), r.get("calibration_slope_ci_low"),
                                                          r.get("calibration_slope_ci_high")),
                     "Note": "" if _missing(r.get("note")) else r["note"]})
    return md_table(pd.DataFrame(rows))


# --- the document -----------------------------------------------------------------------------------------

def render(in_dir: Path, out_dir: Path) -> Path:
    tables, manifest = load(in_dir)
    plan = load_plan()
    fig_dir = out_dir / "figures"
    reported, split = manifest["reported_model"], manifest["reported_split"]
    demo = manifest["mimic_iv_version"] == "demo-2.2"

    calibration_figure(tables["calibration_curve"], tables["calibration_deciles"], fig_dir / "calibration.svg")
    has_dc = decision_figure(tables["decision_curve"], fig_dir / "decision_curve.svg")
    pred_text, order = predictors_section(tables["predictor_value_logistic"], tables["predictor_value_gbm"])
    hz_text, hz = horizons_tables(tables["horizons"], order)
    has_hz = horizons_figure(hz, order, fig_dir / "horizons.svg")
    perf = _num(tables["performance"], ["estimate", "ci_low", "ci_high"])
    t = perf[(perf["model"] == reported) & (perf["validation"] == "temporal (test)")].set_index("measure")
    primary = {k: t.loc[m, c] for m in ("c_statistic", "calibration_slope")
               for k, c in ((m, "estimate"), (f"{m}_ci_low", "ci_low"), (f"{m}_ci_high", "ci_high"))}
    has_sens = sensitivity_figure(tables["sensitivity"], primary, fig_dir / "sensitivity.svg")

    md = [f"# Results: one-year mortality after a heart-failure hospitalisation (MIMIC-IV {manifest['mimic_iv_version']})", ""]
    if demo:
        md += ["**Demo shape run.** These tables come from the 100-patient open demo with demo settings (every "
               "admission as a candidate, a demo split, few bootstrap replicates). The numbers carry no meaning; "
               "they show only that every table and figure is produced.", ""]
    md += [f"Analysis plan version {manifest['plan_version']}, frozen with SHA-256 (checked). Code commit "
           f"`{manifest['code_commit'][:7]}`. Reported model: {MODEL[reported].lower()}; temporal split: "
           f"{split}; predictor tiers {manifest['tiers']}. Counts from 1 to 9 are shown as <10.", ""]
    for note in manifest.get("notes", []):
        md += [f"Note: {note}.", ""]
    details = manifest.get("model_details", {})
    if details:
        md += [f"Logistic shrinkage factor {fmt_num(details.get('logistic shrinkage factor'), 3)}; gradient boosting "
               f"settings chosen by cross-validation: `{details.get('gradient boosting tuned settings')}`.", ""]
    md += ["## Cohort", "", flow_section(tables["cohort_flow"], tables["datasets"], split,
                                         manifest["settings"].get("any_admission", False)), "",
           datasets_table(tables["datasets"]), "",
           "### Sample size", "", sample_size_table(tables["sample_size"]), "",
           "## Baseline characteristics", "", baseline_section(tables["baseline"]), "",
           "## Model performance", "", performance_section(tables["performance"], tables["model_comparison"]), "",
           "## Calibration", "", "![Calibration curves and deciles](figures/calibration.svg)", "",
           deciles_table(tables["calibration_deciles"]), "",
           "## Decision curve", ""]
    if has_dc:
        md += ["![Decision curve](figures/decision_curve.svg)", ""]
    else:
        md += ["No threshold had at least 10 patients above and below it and at least 10 true and false "
               "positives, so no net benefit is shown.", ""]
    md += [decision_table(tables["decision_curve"], plan["metrics"]["decision_curve"]["key_thresholds"]), "",
           "## Predictors", "", pred_text, "",
           "## Horizons", ""]
    if has_hz:
        md += ["![Odds ratios by horizon](figures/horizons.svg)", ""]
    md += [hz_text, "", "## Subgroups (temporal test set, reported model)", "",
           subgroups_table(tables["subgroups"]), "", "## Sensitivity analyses", ""]
    if has_sens:
        md += ["![Sensitivity analyses](figures/sensitivity.svg)", ""]
    md += [sensitivity_table(tables["sensitivity"]), ""]
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "results.md"
    path.write_text("\n".join(md))
    return path
