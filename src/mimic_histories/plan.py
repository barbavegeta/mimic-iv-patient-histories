"""The frozen, pre-specified analysis plan (step 5) and the sample-size calculation it relies on.

The plan has two parts, frozen together:
  docs/05_analysis_plan.md                          human-readable plan
  src/mimic_histories/resources/analysis_plan.yaml  machine-readable plan that the analysis code reads
Their SHA-256 sums are in docs/05_analysis_plan.sha256 (sha256sum format, paths relative to the repo
root). load_plan() refuses to return the plan if either file differs from its frozen sum, so no analysis
can run on a plan that was changed after it was frozen. Changes go in a dated amendments file instead.

Sample size: the three criteria of Riley et al. (BMJ 2020;368:m441) for a binary outcome. The anticipated
Cox-Snell R2 comes from an anticipated C-statistic, as in Riley, Van Calster and Collins (Stat Med 2021,
doi:10.1002/sim.8806), who simulate a large data set in which the linear predictor is normal with equal
variance in events and non-events. Under that model the true risk model is exactly logistic, so the
expected log-likelihood is computed here by numerical integration instead of simulation.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from statistics import NormalDist

import yaml

REPO = Path(__file__).resolve().parents[2]
PLAN_DOC = "docs/05_analysis_plan.md"
PLAN_YAML = "src/mimic_histories/resources/analysis_plan.yaml"
FROZEN_SUMS = "docs/05_analysis_plan.sha256"


class PlanChangedError(RuntimeError):
    """A plan file differs from the SHA-256 sum it was frozen with."""


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def frozen_sums(repo: Path = REPO) -> dict[str, str]:
    """Path -> SHA-256, read from the sums file (`<hash>  <path>` per line)."""
    sums = {}
    for line in (repo / FROZEN_SUMS).read_text().splitlines():
        if line.strip():
            digest, path = line.split(maxsplit=1)
            sums[path.lstrip("*")] = digest
    return sums


def verify_frozen(repo: Path = REPO) -> None:
    sums = frozen_sums(repo)
    expected = {PLAN_DOC, PLAN_YAML}
    if set(sums) != expected:
        raise PlanChangedError(f"{FROZEN_SUMS} must list exactly {sorted(expected)}")
    changed = [p for p, digest in sums.items() if sha256(repo / p) != digest]
    if changed:
        raise PlanChangedError(
            f"frozen analysis plan changed: {', '.join(changed)}. Record changes as a dated amendment "
            "(docs/05_analysis_plan_amendments.md) instead of editing the frozen files.")


def load_plan(repo: Path = REPO, verify: bool = True) -> dict:
    """The machine-readable plan, after checking that both plan files are as frozen."""
    if verify:
        verify_frozen(repo)
    text = resources.files("mimic_histories.resources").joinpath("analysis_plan.yaml").read_text()
    return yaml.safe_load(text)


def parameter_count(plan: dict, tiers: tuple[int, ...] = (1, 2)) -> int:
    """Candidate predictor parameters (degrees of freedom) in the given tiers."""
    return sum(p["parameters"] for p in plan["predictors"] if p["tier"] in tiers)


# ---------------------------------------------------------------------------------------------------------
# Sample size (Riley et al. 2020)


def max_r2_cs(prevalence: float) -> float:
    """Largest Cox-Snell R2 attainable for a binary outcome with this prevalence."""
    p = prevalence
    ln_null_per_obs = p * math.log(p) + (1 - p) * math.log(1 - p)
    return 1 - math.exp(2 * ln_null_per_obs)


def _log_sigmoid(z: float) -> float:
    return -math.log1p(math.exp(-z)) if z >= 0 else z - math.log1p(math.exp(z))


def r2_cs_from_c(c_statistic: float, prevalence: float, step: float = 0.002) -> float:
    """Anticipated Cox-Snell R2 of a model with this C-statistic and outcome prevalence.

    Linear predictor ~ N(0, 1) in non-events and N(delta, 1) in events, with delta = sqrt(2) * Phi^-1(C)
    (binormal, equal variances: C = Phi(delta / sqrt(2))). The log odds of the outcome given x is then
    logit(prevalence) + delta * x - delta^2 / 2, and the expected log-likelihood per patient is integrated
    numerically (Simpson's rule)."""
    if not 0.5 <= c_statistic < 1:
        raise ValueError("C-statistic must be in [0.5, 1)")
    delta = math.sqrt(2) * NormalDist().inv_cdf(c_statistic)
    a = math.log(prevalence / (1 - prevalence)) - delta * delta / 2
    dens = NormalDist().pdf
    lo, hi = -12.0, 12.0 + delta
    n = int(math.ceil((hi - lo) / step / 2)) * 2
    h = (hi - lo) / n
    total = 0.0
    for i in range(n + 1):
        x = lo + i * h
        z = a + delta * x
        f = (prevalence * dens(x - delta) * _log_sigmoid(z)
             + (1 - prevalence) * dens(x) * _log_sigmoid(-z))
        total += f * (1 if i in (0, n) else 4 if i % 2 else 2)
    expected_ll = total * h / 3
    null_ll = prevalence * math.log(prevalence) + (1 - prevalence) * math.log(1 - prevalence)
    return 1 - math.exp(-2 * (expected_ll - null_ll))


@dataclass(frozen=True)
class SampleSize:
    parameters: int
    prevalence: float
    r2_cs: float
    shrinkage_target: float
    n_shrinkage: int        # criterion 1: expected uniform shrinkage >= target
    n_optimism: int         # criterion 2: apparent - adjusted Nagelkerke R2 <= delta
    n_overall_risk: int     # criterion 3: overall risk within +/- margin
    n_required: int
    events_required: int


def riley_binary(parameters: int, prevalence: float, r2_cs: float, shrinkage: float = 0.9,
                 r2_delta: float = 0.05, risk_margin: float = 0.05) -> SampleSize:
    """Minimum development sample size for a binary-outcome prediction model (Riley et al. 2020)."""
    def n_for(s: float) -> float:
        return parameters / ((s - 1) * math.log(1 - r2_cs / s))

    n1 = n_for(shrinkage)
    s2 = r2_cs / (r2_cs + r2_delta * max_r2_cs(prevalence))
    n2 = n_for(s2)
    n3 = (NormalDist().inv_cdf(0.975) / risk_margin) ** 2 * prevalence * (1 - prevalence)
    n = max(math.ceil(n1), math.ceil(n2), math.ceil(n3))
    return SampleSize(parameters, prevalence, r2_cs, shrinkage, math.ceil(n1), math.ceil(n2),
                      math.ceil(n3), n, math.ceil(n * prevalence))


def anticipated_sample_sizes(plan: dict) -> list[dict]:
    """The sample-size table of the plan: every anticipated C-statistic and prevalence, for tier 1 alone
    and for tiers 1 and 2."""
    spec = plan["sample_size"]
    rows = []
    for tiers in ((1,), (1, 2)):
        p = parameter_count(plan, tiers)
        for prev in spec["anticipated_prevalence"]:
            for c in spec["anticipated_c_statistic"]:
                r2 = r2_cs_from_c(c, prev)
                s = riley_binary(p, prev, r2, shrinkage=spec["shrinkage_target"])
                rows.append({"tiers": "+".join(map(str, tiers)), "parameters": p, "prevalence": prev,
                             "c_statistic": c, "r2_cs": round(r2, 4), "n_shrinkage": s.n_shrinkage,
                             "n_optimism": s.n_optimism, "n_overall_risk": s.n_overall_risk,
                             "n_required": s.n_required, "events_required": s.events_required})
    return rows
