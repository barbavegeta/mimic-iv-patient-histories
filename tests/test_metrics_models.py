"""Performance measures and models on synthetic data with known properties."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from scipy.special import expit

from mimic_histories.metrics import (MEASURES, brier, c_statistic, calibration_curve,
                                     calibration_intercept_slope, ici, net_benefit, performance,
                                     risk_deciles, thresholds)
from mimic_histories.models import (GBMModel, LogisticModel, Preprocessor, bootstrap_optimism,
                                    likelihood_ratio_tests, odds_ratios, permutation_importance, rcs_basis,
                                    temporal_validation, bootstrap_indices)

PREDICTORS = [
    {"name": "age", "tier": 1, "parameters": 2, "transform": "rcs3", "missing": "none"},
    {"name": "creatinine", "tier": 1, "parameters": 2, "transform": "log", "missing": "median_indicator"},
    {"name": "diabetes", "tier": 1, "parameters": 1, "transform": "binary", "missing": "absent_is_no"},
    {"name": "admissions", "tier": 1, "parameters": 1, "transform": "log1p", "missing": "none"},
    {"name": "destination", "tier": 1, "parameters": 2, "transform": "categorical",
     "levels": ["home", "facility", "other"], "missing": "level"},
]


def synthetic(n: int, seed: int = 1) -> tuple[pd.DataFrame, np.ndarray, np.ndarray]:
    rng = np.random.default_rng(seed)
    age = rng.normal(70, 12, n)
    creat = np.exp(rng.normal(0.2, 0.5, n))
    creat[rng.random(n) < 0.2] = np.nan
    diabetes = (rng.random(n) < 0.3).astype(float)
    admissions = rng.poisson(0.8, n).astype(float)
    dest = rng.choice(["home", "facility", "other"], n, p=[0.6, 0.3, 0.1])
    lp = (-1.2 + 0.04 * (age - 70) + 0.6 * np.log(np.nan_to_num(creat, nan=1.2)) + 0.4 * diabetes
          + 0.3 * np.log1p(admissions) + 0.7 * (dest == "facility"))
    p = expit(lp)
    y = (rng.random(n) < p).astype(float)
    X = pd.DataFrame({"age": age, "creatinine": creat, "diabetes": diabetes, "admissions": admissions,
                      "destination": pd.Series(dest, dtype=object)})
    return X, y, p


# --- metrics ----------------------------------------------------------------------------------------------

def test_perfectly_calibrated_risks_give_intercept_0_slope_1():
    rng = np.random.default_rng(3)
    p = rng.uniform(0.02, 0.9, 40_000)
    y = (rng.random(p.size) < p).astype(float)
    a, b = calibration_intercept_slope(y, p)
    assert abs(a) < 0.05 and abs(b - 1) < 0.05
    i, e50, e90 = ici(y, p)
    assert i < 0.02 and e50 <= e90
    assert performance(y, p)["oe_ratio"] == pytest.approx(1, abs=0.02)


def test_overconfident_risks_give_slope_below_1():
    rng = np.random.default_rng(4)
    lp = rng.normal(-1, 1, 40_000)
    y = (rng.random(lp.size) < expit(lp)).astype(float)
    _, slope = calibration_intercept_slope(y, expit(2 * lp))
    assert slope == pytest.approx(0.5, abs=0.05)


def test_c_statistic_and_brier_on_hand_values():
    y = np.array([0, 0, 1, 1])
    p = np.array([0.1, 0.4, 0.35, 0.8])
    assert c_statistic(y, p) == 0.75
    b, scaled = brier(y, p)
    assert b == pytest.approx((0.01 + 0.16 + 0.4225 + 0.04) / 4)
    assert scaled == pytest.approx(1 - b / 0.25)
    assert np.isnan(c_statistic(np.zeros(4), p))


def test_net_benefit_by_hand():
    y = np.array([1, 1, 0, 0, 0, 1, 0, 0, 0, 0])
    p = np.array([.9, .6, .7, .1, .2, .1, .05, .3, .2, .1])
    nb = net_benefit(y, p, [0.25]).iloc[0]
    # above 0.25: patients 1, 2, 3, 8 -> TP 2, FP 2; w = 1/3
    assert nb["true_positives"] == 2 and nb["false_positives"] == 2 and nb["n_above"] == 4
    assert nb["net_benefit"] == pytest.approx(2 / 10 - 2 / 10 / 3)
    assert nb["treat_all"] == pytest.approx(0.3 - 0.7 / 3)
    t = thresholds({"from": 0.05, "to": 0.5, "step": 0.01})
    assert t[0] == 0.05 and t[-1] == 0.5 and len(t) == 46


def test_deciles_and_curve_shapes():
    rng = np.random.default_rng(5)
    p = rng.uniform(0, 1, 1000)
    y = (rng.random(1000) < p).astype(float)
    d = risk_deciles(y, p)
    assert list(d["decile"]) == list(range(1, 11)) and d["n"].sum() == 1000
    assert (d["events"] + d["nonevents"] == d["n"]).all()
    c = calibration_curve(y, p)
    assert len(c) == 50 and c["predicted"].min() == pytest.approx(np.percentile(p, 5))
    assert set(performance(y, p)) == set(MEASURES)


# --- preprocessing and models -----------------------------------------------------------------------------

def test_rcs_basis_is_linear_beyond_the_outer_knots():
    knots = np.array([1.0, 2.0, 4.0])
    x = np.array([5.0, 6.0, 7.0, 8.0])
    spline = rcs_basis(x, knots)[:, 1]
    assert np.allclose(np.diff(spline, 2), 0)
    assert np.allclose(rcs_basis(np.array([0.0, 0.5, 1.0]), knots)[:, 1], 0)


def test_preprocessor_columns_and_missing_handling():
    X, _, _ = synthetic(2000)
    pre = Preprocessor(PREDICTORS).fit(X)
    assert pre.columns == ["age", "age__spline", "creatinine", "creatinine__missing", "diabetes", "admissions",
                           "destination=facility", "destination=other"]
    M = pre.transform(X)
    assert M.shape == (2000, 8) and np.isfinite(M).all()
    missing = X["creatinine"].isna().to_numpy()
    assert (M[missing, 3] == 1).all() and (M[~missing, 3] == 0).all()
    assert np.allclose(M[missing, 2], pre.blocks[1].median)
    # an unseen level is mapped to the last (other) level; parameters match the plan's count
    assert sum(p["parameters"] for p in PREDICTORS) == len(pre.columns)
    assert len(Preprocessor(PREDICTORS, use_indicators=False).fit(X).columns) == 7


def test_logistic_recovers_effects_and_shrinkage_keeps_mean_risk():
    X, y, _ = synthetic(6000)
    m = LogisticModel(PREDICTORS).fit(X, y)
    ors = odds_ratios(m, X).set_index("contrast")
    assert ors.loc["yes vs no", "odds_ratio"] == pytest.approx(np.exp(0.4), rel=0.2)
    assert ors.loc["facility vs home", "odds_ratio"] == pytest.approx(np.exp(0.7), rel=0.2)
    before = m.predict(X).mean()
    m.shrink(0.8, X, y)
    assert m.shrinkage == 0.8 and m.predict(X).mean() == pytest.approx(before, abs=0.005)
    m.shrink(1.3, X, y)
    assert m.shrinkage == 1.0
    lrt = likelihood_ratio_tests(LogisticModel(PREDICTORS).fit(X, y), X, y).set_index("predictor")
    assert lrt.loc["age", "df"] == 2 and lrt.loc["age", "p_value"] < 1e-6


def test_bootstrap_optimism_is_positive_for_c_and_slope_below_1():
    X, y, _ = synthetic(400, seed=7)
    model, opt = bootstrap_optimism(lambda s: LogisticModel(PREDICTORS), X, y, reps=20, seed=1, frac=0.75, it=0)
    assert opt.replicates + opt.failed == 20
    assert opt.optimism["c_statistic"] > 0
    assert opt.corrected["c_statistic"] < opt.apparent["c_statistic"]
    assert 0 < opt.shrinkage < 1


def test_gbm_tunes_on_the_grid_and_predicts():
    X, y, _ = synthetic(1500, seed=8)
    g = GBMModel(PREDICTORS, {"learning_rate": 0.1, "max_iter": 40, "early_stopping": False},
                 {"max_leaf_nodes": [3, 7], "min_samples_leaf": [20]}, folds=3, seed=1).fit(X, y)
    assert g.params["max_leaf_nodes"] in (3, 7)
    p = g.predict(X)
    assert p.shape == (1500,) and ((p > 0) & (p < 1)).all()
    imp = permutation_importance(g, X, y, repeats=2, seed=1).set_index("predictor")
    assert set(imp.index) == {p["name"] for p in PREDICTORS}
    assert imp["importance"].idxmax() in ("age", "destination", "creatinine")


def test_temporal_validation_gives_intervals_around_the_point_estimate():
    X, y, p_true = synthetic(3000, seed=9)
    point, boot = temporal_validation(p_true, y, bootstrap_indices(3000, 200, 2), 0.75, 0, [0.1, 0.2])
    lo, hi = boot["c_statistic"].quantile([0.025, 0.975])
    assert lo < point["c_statistic"] < hi
    assert {"net_benefit_0.10", "net_benefit_0.20"} <= set(boot.columns)
