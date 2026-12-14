"""Performance measures (docs/05_analysis_plan.md, section 11).

Discrimination: C-statistic. Calibration: observed/expected ratio, calibration intercept (slope fixed at 1)
and slope (Van Calster et al. 2016), integrated calibration index with E50 and E90 from a lowess smoother
of the outcome on the predicted risk (Austin and Steyerberg 2019), the calibration curve, and observed vs
mean predicted risk by decile of predicted risk. Overall: Brier and scaled Brier. Clinical usefulness:
net benefit (Vickers and Elkin 2006).
"""

from __future__ import annotations

import warnings

import numpy as np
import pandas as pd
import statsmodels.api as sm
from sklearn.metrics import roc_auc_score
from statsmodels.nonparametric.smoothers_lowess import lowess

EPS = 1e-8
LOWESS_DELTA = 0.005   # interpolation distance on the risk scale, for speed; no effect at this resolution
MEASURES = ("c_statistic", "oe_ratio", "calibration_intercept", "calibration_slope", "ici", "e50", "e90",
            "brier", "scaled_brier")


def logit(p: np.ndarray) -> np.ndarray:
    p = np.clip(np.asarray(p, dtype=float), EPS, 1 - EPS)
    return np.log(p / (1 - p))


def c_statistic(y, p) -> float:
    y = np.asarray(y)
    if y.min() == y.max():
        return float("nan")
    return float(roc_auc_score(y, p))


def _glm(y, X, offset=None):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return sm.GLM(np.asarray(y, dtype=float), X, family=sm.families.Binomial(), offset=offset).fit()


def calibration_intercept_slope(y, p) -> tuple[float, float]:
    """Calibration intercept: logistic model of y with logit(p) as offset (slope fixed at 1).
    Calibration slope: coefficient of logit(p) in a logistic model of y on logit(p)."""
    y = np.asarray(y, dtype=float)
    if y.min() == y.max():
        return float("nan"), float("nan")
    lp = logit(p)
    try:
        intercept = float(_glm(y, np.ones((len(y), 1)), offset=lp).params[0])
        slope = float(_glm(y, sm.add_constant(lp, has_constant="add")).params[1])
    except Exception:  # noqa: BLE001 - degenerate bootstrap samples
        return float("nan"), float("nan")
    return intercept, slope


def smoothed_observed(y, p, at, frac: float = 0.75, it: int = 0) -> np.ndarray:
    """Lowess estimate of P(y = 1 | predicted risk) at the risks `at`: fitted at the data points, then
    interpolated linearly (statsmodels allows `delta` only without `xvals`)."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        fit = lowess(np.asarray(y, dtype=float), np.asarray(p, dtype=float), frac=frac, it=it,
                     delta=LOWESS_DELTA, return_sorted=True)
    if fit.size == 0:
        return np.full(np.shape(at), np.nan)
    return np.interp(np.asarray(at, dtype=float), fit[:, 0], fit[:, 1])


def ici(y, p, frac: float = 0.75, it: int = 0) -> tuple[float, float, float]:
    """Integrated calibration index, E50 and E90: mean, median and 90th percentile of |smoothed - p|."""
    p = np.asarray(p, dtype=float)
    diff = np.abs(smoothed_observed(y, p, p, frac, it) - p)
    diff = diff[np.isfinite(diff)]
    if diff.size == 0:
        return float("nan"), float("nan"), float("nan")
    return float(diff.mean()), float(np.median(diff)), float(np.quantile(diff, 0.9))


def brier(y, p) -> tuple[float, float]:
    y = np.asarray(y, dtype=float)
    p = np.asarray(p, dtype=float)
    b = float(np.mean((p - y) ** 2))
    prev = y.mean()
    ref = prev * (1 - prev)
    return b, (1 - b / ref) if ref > 0 else float("nan")


def performance(y, p, frac: float = 0.75, it: int = 0) -> dict[str, float]:
    y = np.asarray(y, dtype=float)
    p = np.clip(np.asarray(p, dtype=float), EPS, 1 - EPS)
    intercept, slope = calibration_intercept_slope(y, p)
    i, e50, e90 = ici(y, p, frac, it)
    b, sb = brier(y, p)
    return {"c_statistic": c_statistic(y, p), "oe_ratio": float(y.sum() / p.sum()),
            "calibration_intercept": intercept, "calibration_slope": slope, "ici": i, "e50": e50,
            "e90": e90, "brier": b, "scaled_brier": sb}


def calibration_curve(y, p, frac: float = 0.75, it: int = 0, percentiles=(5, 95),
                      points: int = 50) -> pd.DataFrame:
    """The smoothed calibration curve on a grid between two percentiles of the predicted risk."""
    lo, hi = np.percentile(p, percentiles)
    grid = np.linspace(lo, hi, points)
    return pd.DataFrame({"predicted": grid, "observed_smoothed": smoothed_observed(y, p, grid, frac, it)})


def risk_deciles(y, p) -> pd.DataFrame:
    """Observed and mean predicted risk by decile of predicted risk."""
    df = pd.DataFrame({"y": np.asarray(y, dtype=float), "p": np.asarray(p, dtype=float)})
    df["decile"] = pd.qcut(df["p"].rank(method="first"), 10, labels=range(1, 11)).astype(int)
    g = df.groupby("decile")
    out = pd.DataFrame({"n": g.size(), "events": g["y"].sum().astype(int), "mean_predicted": g["p"].mean(),
                        "observed": g["y"].mean()}).reset_index()
    out["nonevents"] = out["n"] - out["events"]
    return out[["decile", "n", "events", "nonevents", "mean_predicted", "observed"]]


def net_benefit(y, p, thresholds) -> pd.DataFrame:
    """Net benefit of the model, of treating all and of treating none, at each threshold, with the counts
    behind it (patients above and below the threshold, true and false positives), which are used for the
    disclosure check and are not written out."""
    y = np.asarray(y, dtype=float)
    p = np.asarray(p, dtype=float)
    n = len(y)
    prev = y.mean()
    rows = []
    for t in thresholds:
        w = t / (1 - t)
        above = p >= t
        tp = float((above & (y == 1)).sum())
        fp = float((above & (y == 0)).sum())
        rows.append({"threshold": round(float(t), 4), "net_benefit": tp / n - fp / n * w,
                     "treat_all": prev - (1 - prev) * w, "treat_none": 0.0,
                     "n_above": int(above.sum()), "n_below": int((~above).sum()),
                     "true_positives": int(tp), "false_positives": int(fp)})
    return pd.DataFrame(rows)


def thresholds(spec: dict) -> np.ndarray:
    return np.round(np.arange(spec["from"], spec["to"] + spec["step"] / 2, spec["step"]), 4)
