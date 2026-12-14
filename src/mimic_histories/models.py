"""Preprocessing, models and validation (docs/05_analysis_plan.md, sections 7, 9, 10 and 12).

Preprocessor      transforms, winsorising at the 1st/99th percentiles, restricted cubic splines (knots at the
                  10th/50th/90th percentiles), median imputation and missing indicators, all estimated on
                  the data it is fitted on
LogisticModel     maximum-likelihood logistic regression; uniform shrinkage with intercept re-estimation
GBMModel          HistGradientBoostingClassifier with the plan's fixed settings and tuning grid
bootstrap_optimism, temporal_validation, odds_ratios, likelihood_ratio_tests, permutation_importance
"""

from __future__ import annotations

import itertools
import warnings
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np
import pandas as pd
import statsmodels.api as sm
from scipy import stats
from scipy.special import expit
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.metrics import log_loss
from sklearn.model_selection import StratifiedKFold

from .metrics import MEASURES, c_statistic, net_benefit, performance

CONTINUOUS = ("rcs3", "log", "log1p", "linear")


class ModelError(RuntimeError):
    """A model could not be fitted (for example on a degenerate bootstrap sample)."""


def rcs_basis(x: np.ndarray, knots: np.ndarray) -> np.ndarray:
    """Restricted cubic spline basis (Harrell): x and k - 2 nonlinear terms, linear beyond the outer knots."""
    t = np.asarray(knots, dtype=float)
    k = len(t)
    pos = lambda z: np.clip(z, 0, None) ** 3  # noqa: E731
    norm = (t[-1] - t[0]) ** 2
    cols = [x]
    for j in range(k - 2):
        cols.append((pos(x - t[j])
                     - pos(x - t[k - 2]) * (t[k - 1] - t[j]) / (t[k - 1] - t[k - 2])
                     + pos(x - t[k - 1]) * (t[k - 2] - t[j]) / (t[k - 1] - t[k - 2])) / norm)
    return np.column_stack(cols)


@dataclass
class _Block:
    name: str
    kind: str                       # cont / bin / cat
    transform: str = ""
    floor: float | None = None      # smallest positive value, for log of non-positive values
    lo: float = 0.0
    hi: float = 0.0
    median: float = 0.0
    knots: np.ndarray | None = None
    indicator: bool = False
    fill: float = 0.0
    levels: list = field(default_factory=list)
    columns: list[str] = field(default_factory=list)


class Preprocessor:
    def __init__(self, predictors: list[dict], use_indicators: bool = True):
        self.predictors = predictors
        self.use_indicators = use_indicators
        self.blocks: list[_Block] = []

    @staticmethod
    def _transform(kind: str, v: np.ndarray, floor: float | None) -> np.ndarray:
        if kind == "log":
            return np.log(np.where(np.isfinite(v), np.maximum(v, floor), np.nan))
        if kind == "log1p":
            return np.log1p(np.clip(v, 0, None))
        return v.astype(float)

    def fit(self, X: pd.DataFrame) -> Preprocessor:
        self.blocks = []
        for p in self.predictors:
            name, tr, miss = p["name"], p["transform"], p["missing"]
            if tr in CONTINUOUS:
                v = X[name].to_numpy(dtype=float)
                floor = None
                if tr == "log":
                    positive = v[np.isfinite(v) & (v > 0)]
                    floor = float(positive.min()) if positive.size else 1.0
                t = self._transform(tr, v, floor)
                obs = t[np.isfinite(t)]
                lo, hi = (np.percentile(obs, [1, 99]) if obs.size else (0.0, 0.0))
                clipped = np.clip(obs, lo, hi)
                median = float(np.median(clipped)) if obs.size else 0.0
                knots = None
                if tr == "rcs3" and obs.size:
                    k = np.percentile(clipped, [10, 50, 90])
                    knots = k if (k[0] < k[1] < k[2]) else None   # degenerate (tiny data): linear
                b = _Block(name, "cont", tr, floor, float(lo), float(hi), median, knots,
                           indicator=(miss == "median_indicator" and self.use_indicators))
                b.columns = ([name] + ([f"{name}__spline"] if knots is not None else [])
                             + ([f"{name}__missing"] if b.indicator else []))
            elif tr == "binary":
                v = X[name].astype(float)
                fill = 0.0 if miss == "absent_is_no" or not v.notna().any() else float(np.nanmedian(v))
                b = _Block(name, "bin", fill=fill, columns=[name])
            elif tr == "categorical":
                b = _Block(name, "cat", levels=list(p["levels"]),
                           columns=[f"{name}={lvl}" for lvl in p["levels"][1:]])
            else:
                raise ValueError(f"unknown transform {tr!r} for {name}")
            self.blocks.append(b)
        return self

    def block_matrix(self, b: _Block, values: pd.Series) -> np.ndarray:
        if b.kind == "cont":
            v = values.to_numpy(dtype=float)
            missing = ~np.isfinite(v)
            t = np.clip(self._transform(b.transform, v, b.floor), b.lo, b.hi)
            t = np.where(missing, b.median, t)
            m = rcs_basis(t, b.knots) if b.knots is not None else t[:, None]
            if b.indicator:
                m = np.column_stack([m, missing.astype(float)])
            return m
        if b.kind == "bin":
            return values.astype(float).fillna(b.fill).to_numpy()[:, None]
        v = values.where(values.isin(b.levels), b.levels[-1])
        return np.column_stack([(v == lvl).to_numpy(dtype=float) for lvl in b.levels[1:]])

    def transform(self, X: pd.DataFrame) -> np.ndarray:
        return np.column_stack([self.block_matrix(b, X[b.name]) for b in self.blocks])

    @property
    def columns(self) -> list[str]:
        return [c for b in self.blocks for c in b.columns]

    def groups(self) -> dict[str, list[int]]:
        out, i = {}, 0
        for b in self.blocks:
            out[b.name] = list(range(i, i + len(b.columns)))
            i += len(b.columns)
        return out


def _glm(y, D, offset=None):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        res = sm.GLM(np.asarray(y, dtype=float), D, family=sm.families.Binomial(), offset=offset).fit()
    if not np.all(np.isfinite(res.params)):
        raise ModelError("logistic fit did not converge")
    return res


class LogisticModel:
    kind = "logistic"

    def __init__(self, predictors: list[dict], use_indicators: bool = True,
                 preprocessor: Preprocessor | None = None):
        self.predictors = predictors
        self.use_indicators = use_indicators
        self.pre = preprocessor
        self.shrinkage = 1.0

    def fit(self, X: pd.DataFrame, y) -> LogisticModel:
        if self.pre is None:
            self.pre = Preprocessor(self.predictors, self.use_indicators).fit(X)
        D = sm.add_constant(self.pre.transform(X), has_constant="add")
        res = _glm(y, D)
        self.params = np.asarray(res.params)
        self.cov = np.asarray(res.cov_params())
        self.llf = float(res.llf)
        self.intercept = self.params[0]
        self.beta = self.params[1:]
        return self

    def linear_predictor(self, X: pd.DataFrame) -> np.ndarray:
        return self.intercept + self.shrinkage * (self.pre.transform(X) @ self.beta)

    def predict(self, X: pd.DataFrame) -> np.ndarray:
        return expit(self.linear_predictor(X))

    def shrink(self, factor: float, X: pd.DataFrame, y) -> LogisticModel:
        """Uniform shrinkage of the coefficients by min(1, factor); the intercept is re-estimated with the
        shrunk linear predictor as an offset (Harrell et al. 1996)."""
        self.shrinkage = float(min(1.0, factor)) if np.isfinite(factor) else 1.0
        offset = self.shrinkage * (self.pre.transform(X) @ self.beta)
        self.intercept = float(_glm(y, np.ones((len(offset), 1)), offset=offset).params[0])
        return self


class GBMModel:
    kind = "gradient_boosting"

    def __init__(self, predictors: list[dict], fixed: dict, grid: dict, folds: int, seed: int):
        self.predictors = predictors
        self.fixed = dict(fixed)
        self.grid = grid
        self.folds = folds
        self.seed = int(seed)

    def encode(self, X: pd.DataFrame) -> np.ndarray:
        """Raw values with missing values kept (native handling); categories one-hot over every level."""
        cols = []
        for p in self.predictors:
            v = X[p["name"]]
            if p["transform"] == "categorical":
                levels = p["levels"]
                v = v.where(v.isin(levels), levels[-1])
                cols += [(v == lvl).to_numpy(dtype=float) for lvl in levels]
            else:
                cols.append(v.to_numpy(dtype=float))
        return np.column_stack(cols)

    def groups(self) -> dict[str, list[int]]:
        out, i = {}, 0
        for p in self.predictors:
            width = len(p["levels"]) if p["transform"] == "categorical" else 1
            out[p["name"]] = list(range(i, i + width))
            i += width
        return out

    def _estimator(self, params: dict) -> HistGradientBoostingClassifier:
        return HistGradientBoostingClassifier(**self.fixed, **params, random_state=self.seed)

    def fit(self, X: pd.DataFrame, y) -> GBMModel:
        E = self.encode(X)
        y = np.asarray(y, dtype=int)
        keys = list(self.grid)
        configs = [dict(zip(keys, values)) for values in itertools.product(*(self.grid[k] for k in keys))]
        best = configs[0]
        if len(configs) > 1:
            cv = StratifiedKFold(n_splits=self.folds, shuffle=True, random_state=self.seed)
            losses = []
            for params in configs:
                fold_losses = []
                for train, val in cv.split(E, y):
                    est = self._estimator(params).fit(E[train], y[train])
                    fold_losses.append(log_loss(y[val], est.predict_proba(E[val])[:, 1], labels=[0, 1]))
                losses.append(np.mean(fold_losses))
            best = configs[int(np.argmin(losses))]
        self.params = best
        self.est = self._estimator(best).fit(E, y)
        return self

    def predict(self, X: pd.DataFrame) -> np.ndarray:
        return self.est.predict_proba(self.encode(X))[:, 1]


# --- validation -------------------------------------------------------------------------------------------

@dataclass
class Optimism:
    apparent: dict
    optimism: dict
    corrected: dict
    shrinkage: float          # mean calibration slope of the bootstrap models on the original data
    replicates: int
    failed: int


def bootstrap_optimism(make_model: Callable[[int], object], X: pd.DataFrame, y: np.ndarray, reps: int,
                       seed: int, frac: float, it: int,
                       progress: Callable[[int], None] | None = None) -> tuple[object, Optimism]:
    """Harrell's bootstrap optimism correction: the whole pipeline is refitted in every replicate."""
    y = np.asarray(y, dtype=float)
    model = make_model(seed).fit(X, y)
    apparent = performance(y, model.predict(X), frac, it)
    rng = np.random.default_rng(seed)
    diffs, slopes, failed = [], [], 0
    n = len(y)
    for b in range(reps):
        if progress is not None:
            progress(b)
        idx = rng.integers(0, n, n)
        yb = y[idx]
        if yb.min() == yb.max():
            failed += 1
            continue
        Xb = X.iloc[idx]
        try:
            mb = make_model(seed + 1 + b).fit(Xb, yb)
        except (ModelError, ValueError, np.linalg.LinAlgError):
            failed += 1
            continue
        pb = performance(yb, mb.predict(Xb), frac, it)
        po = performance(y, mb.predict(X), frac, it)
        diffs.append({k: pb[k] - po[k] for k in MEASURES})
        slopes.append(po["calibration_slope"])
    d = pd.DataFrame(diffs, columns=list(MEASURES))
    optimism = {k: float(d[k].mean()) if len(d) else float("nan") for k in MEASURES}
    corrected = {k: apparent[k] - optimism[k] for k in MEASURES}
    shrinkage = float(np.nanmean(slopes)) if slopes else float("nan")
    return model, Optimism(apparent, optimism, corrected, shrinkage, reps - failed, failed)


def bootstrap_indices(n: int, reps: int, seed: int) -> list[np.ndarray]:
    rng = np.random.default_rng(seed)
    return [rng.integers(0, n, n) for _ in range(reps)]


def temporal_validation(p: np.ndarray, y: np.ndarray, indices: list[np.ndarray], frac: float, it: int,
                        key_thresholds) -> tuple[dict, pd.DataFrame]:
    """Point estimates on the test set and one row of measures per bootstrap sample of it."""
    y = np.asarray(y, dtype=float)
    point = performance(y, p, frac, it)
    rows = []
    for idx in indices:
        yb, pb = y[idx], p[idx]
        if yb.min() == yb.max():
            continue
        r = performance(yb, pb, frac, it)
        nb = net_benefit(yb, pb, key_thresholds)
        for t, v in zip(nb["threshold"], nb["net_benefit"]):
            r[f"net_benefit_{t:.2f}"] = v
        rows.append(r)
    return point, pd.DataFrame(rows)


def percentile_ci(values: pd.Series) -> tuple[float, float]:
    v = pd.Series(values).dropna()
    if v.empty:
        return float("nan"), float("nan")
    return float(v.quantile(0.025)), float(v.quantile(0.975))


# --- predictor value --------------------------------------------------------------------------------------

def likelihood_ratio_tests(model: LogisticModel, X: pd.DataFrame, y) -> pd.DataFrame:
    """Chi-square for dropping all of a predictor's parameters (unshrunk model)."""
    D = model.pre.transform(X)
    rows = []
    for name, cols in model.pre.groups().items():
        keep = [i for i in range(D.shape[1]) if i not in cols]
        try:
            llf_r = float(_glm(y, sm.add_constant(D[:, keep], has_constant="add")).llf)
            chi2 = max(0.0, 2 * (model.llf - llf_r))
        except ModelError:
            chi2 = float("nan")
        rows.append({"predictor": name, "df": len(cols), "chi2": chi2,
                     "p_value": float(stats.chi2.sf(chi2, len(cols))) if np.isfinite(chi2) else float("nan")})
    return pd.DataFrame(rows)


def odds_ratios(model: LogisticModel, X: pd.DataFrame) -> pd.DataFrame:
    """Odds ratios with 95% CI from the unshrunk model: per interquartile range (75th vs 25th percentile of
    the observed values, through the spline when there is one), not measured vs measured at the median,
    yes vs no, and each level vs the reference."""
    beta = model.params[1:]
    cov = model.cov[1:, 1:]
    groups = model.pre.groups()
    rows = []

    def add(b, contrast, a_vals, b_vals):
        cols = groups[b.name]
        d = (model.pre.block_matrix(b, pd.Series(a_vals, dtype=object if b.kind == "cat" else float))
             - model.pre.block_matrix(b, pd.Series(b_vals, dtype=object if b.kind == "cat" else float)))[0]
        est = float(d @ beta[cols])
        se = float(np.sqrt(max(0.0, d @ cov[np.ix_(cols, cols)] @ d)))
        with np.errstate(over="ignore"):
            rows.append({"predictor": b.name, "contrast": contrast, "odds_ratio": np.exp(est),
                         "ci_low": np.exp(est - 1.96 * se), "ci_high": np.exp(est + 1.96 * se)})

    for b in model.pre.blocks:
        if b.kind == "cont":
            obs = X[b.name].to_numpy(dtype=float)
            obs = obs[np.isfinite(obs)]
            if obs.size:
                q25, q75 = np.percentile(obs, [25, 75])
                if q75 > q25:
                    add(b, f"75th vs 25th percentile ({q75:.4g} vs {q25:.4g})", [q75], [q25])
                if b.indicator:
                    add(b, "not measured vs measured at the median", [np.nan], [float(np.median(obs))])
        elif b.kind == "bin":
            add(b, "yes vs no" if b.name != "sex" else "male vs female", [1.0], [0.0])
        else:
            for lvl in b.levels[1:]:
                add(b, f"{lvl} vs {b.levels[0]}", [lvl], [b.levels[0]])
    return pd.DataFrame(rows)


def permutation_importance(model: GBMModel, X: pd.DataFrame, y, repeats: int, seed: int) -> pd.DataFrame:
    """Fall in C-statistic when a predictor's columns are shuffled together, over `repeats` shuffles."""
    E = model.encode(X)
    y = np.asarray(y)
    base = c_statistic(y, model.est.predict_proba(E)[:, 1])
    rng = np.random.default_rng(seed)
    rows = []
    for name, cols in model.groups().items():
        drops = []
        for _ in range(repeats):
            perm = rng.permutation(len(y))
            Ep = E.copy()
            Ep[:, cols] = E[perm][:, cols]
            drops.append(base - c_statistic(y, model.est.predict_proba(Ep)[:, 1]))
        rows.append({"predictor": name, "importance": float(np.mean(drops)), "sd": float(np.std(drops))})
    return pd.DataFrame(rows)
