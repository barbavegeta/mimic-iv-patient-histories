"""The frozen analysis plan (step 5): freeze check, sample-size maths, and agreement between its two parts."""

from __future__ import annotations

import math
import random
import re
import shutil
from statistics import NormalDist

import pytest

from mimic_histories import plan as P


@pytest.fixture(scope="module")
def spec() -> dict:
    return P.load_plan()


@pytest.fixture(scope="module")
def doc() -> str:
    return (P.REPO / P.PLAN_DOC).read_text()


# --- freeze -------------------------------------------------------------------------------------------------

def test_plan_files_match_their_frozen_sums():
    P.verify_frozen()


def _copy_plan(tmp_path):
    for rel in (P.PLAN_DOC, P.PLAN_YAML, P.FROZEN_SUMS):
        dest = tmp_path / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(P.REPO / rel, dest)
    return tmp_path


@pytest.mark.parametrize("rel", [P.PLAN_DOC, P.PLAN_YAML])
def test_a_changed_plan_file_is_refused(tmp_path, rel):
    repo = _copy_plan(tmp_path)
    P.verify_frozen(repo)
    with open(repo / rel, "a") as f:
        f.write("\n")
    with pytest.raises(P.PlanChangedError, match=re.escape(rel)):
        P.verify_frozen(repo)


def test_a_sums_file_missing_a_plan_file_is_refused(tmp_path):
    repo = _copy_plan(tmp_path)
    sums = repo / P.FROZEN_SUMS
    sums.write_text("".join(line + "\n" for line in sums.read_text().splitlines() if P.PLAN_YAML not in line))
    with pytest.raises(P.PlanChangedError, match="must list exactly"):
        P.verify_frozen(repo)


# --- sample size --------------------------------------------------------------------------------------------

def test_riley_criteria_by_hand():
    # 24 parameters, prevalence 0.174, Cox-Snell R2 0.288. By hand from the formulas of Riley et al. 2020:
    # max R2 = 1 - exp(2 (0.174 ln 0.174 + 0.826 ln 0.826)) = 0.6032
    # (1) 24 / ((0.9 - 1) ln(1 - 0.288 / 0.9)) = 622.3
    # (2) S = 0.288 / (0.288 + 0.05 * 0.6032) = 0.9052; 24 / ((S - 1) ln(1 - 0.288 / S)) = 661.1
    # (3) (1.96 / 0.05)^2 * 0.174 * 0.826 = 220.9
    s = P.riley_binary(24, 0.174, 0.288)
    assert math.isclose(P.max_r2_cs(0.174), 0.6032, abs_tol=1e-4)
    assert (s.n_shrinkage, s.n_optimism, s.n_overall_risk, s.n_required) == (623, 662, 221, 662)
    assert s.events_required == math.ceil(662 * 0.174)


def test_r2_from_c_is_zero_without_discrimination():
    assert P.r2_cs_from_c(0.5, 0.29) == pytest.approx(0.0, abs=1e-9)


def test_r2_from_c_grows_with_c():
    values = [P.r2_cs_from_c(c, 0.29) for c in (0.6, 0.7, 0.8, 0.9)]
    assert values == sorted(values) and values[-1] < P.max_r2_cs(0.29)


def test_r2_from_c_matches_a_simulation():
    """The integral against the simulation of Riley, Van Calster and Collins: draw the outcome, then the
    linear predictor from N(0, 1) or N(delta, 1), and score the true logistic model."""
    c, prev, n = 0.75, 0.29, 200_000
    delta = math.sqrt(2) * NormalDist().inv_cdf(c)
    a = math.log(prev / (1 - prev)) - delta * delta / 2
    rng = random.Random(20261214)
    ll = 0.0
    events = 0
    for _ in range(n):
        y = rng.random() < prev
        events += y
        z = a + delta * rng.gauss(delta if y else 0.0, 1.0)
        ll += -math.log1p(math.exp(-z)) if y else -math.log1p(math.exp(z))
    p = events / n
    null = n * (p * math.log(p) + (1 - p) * math.log(1 - p))
    simulated = 1 - math.exp(-2 * (ll - null) / n)
    assert P.r2_cs_from_c(c, prev) == pytest.approx(simulated, abs=0.006)


# --- the YAML plan ------------------------------------------------------------------------------------------

def test_tiers_and_parameter_counts(spec):
    names = [p["name"] for p in spec["predictors"]]
    assert len(names) == len(set(names))
    assert {p["tier"] for p in spec["predictors"]} == {1, 2}
    assert P.parameter_count(spec, (1,)) == 20
    assert P.parameter_count(spec) == 49


def test_parameters_agree_with_transform_and_missing(spec):
    for p in spec["predictors"]:
        base = {"rcs3": 2, "log": 1, "log1p": 1, "linear": 1, "binary": 1}.get(p["transform"])
        if p["transform"] == "categorical":
            base = len(p["levels"]) - 1
        extra = 1 if p["missing"] == "median_indicator" else 0
        assert p["parameters"] == base + extra, p["name"]


def test_every_predictor_source_is_defined(spec):
    windows = set(spec["windows"]) - {"availability"}
    for p in spec["predictors"]:
        assert p["window"] in windows, p["name"]
        src = p["source"]
        if src == "comorbidities" or src.startswith("comorbidities "):
            assert p["name"] in spec["comorbidities"]["conditions"], p["name"]
        for section in ("labs.concepts", "omr.concepts", "medications.classes"):
            if src.startswith(section + "."):
                node = spec
                for key in src.split("."):
                    node = node[key]


def test_comorbidities_refer_to_listed_code_lists(spec):
    lists = spec["comorbidities"]["charlson_code_lists"]
    for name, cond in spec["comorbidities"]["conditions"].items():
        for ref in cond.get("charlson", []) + cond.get("unless", []):
            assert ref in lists, (name, ref)


def _code_specs(node):
    if isinstance(node, dict):
        if set(node) <= {"prefixes", "ranges"} and node:
            yield node
        else:
            for v in node.values():
                yield from _code_specs(v)


def test_codes_are_dotless_strings_and_ranges_are_ordered(spec):
    specs = list(_code_specs({k: spec[k] for k in ("cohort", "comorbidities", "hf_type")}))
    assert len(specs) > 20
    for s in specs:
        for code in s.get("prefixes", []):
            assert isinstance(code, str) and re.fullmatch(r"[A-Z0-9]+", code), code
        for lo, hi in s.get("ranges", []):
            assert isinstance(lo, str) and isinstance(hi, str) and len(lo) == len(hi) and lo <= hi


def test_cohort_codes_match_the_step4_definition(spec):
    codes = spec["cohort"]["heart_failure_codes"]
    assert codes["ICD-10-CM"]["prefixes"] == ["I50", "I110", "I130", "I132", "I0981"]
    assert set(codes["ICD-9-CM"]["prefixes"]) == {
        "428", "39891", "40201", "40211", "40291", "40401", "40403", "40411", "40413", "40491", "40493"}


def test_race_is_never_a_predictor(spec):
    assert not any("race" in p["name"] or "race" in p["source"] for p in spec["predictors"])


def test_splits_lie_inside_coverage(spec):
    cover = spec["data"]["versions"]
    for name, split in spec["temporal_validation"]["splits"].items():
        dev, test = split["development"], split["test"]
        assert dev[1] < test[0], name
        version = split.get("requires_version", "2.2")
        lo, hi = cover[version]["coverage_years"]
        assert lo <= dev[0] and test[1] <= hi, name


# --- the document agrees with the YAML ----------------------------------------------------------------------

def _table_rows(doc: str, header_start: str) -> list[list[str]]:
    lines = doc.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith(header_start))
    rows = []
    for line in lines[start + 2:]:
        if not line.startswith("|"):
            break
        rows.append([c.strip() for c in line.strip("|").split("|")])
    return rows


def test_document_predictor_table_matches_yaml(spec, doc):
    rows = _table_rows(doc, "| Predictor | Tier | Parameters |")
    from_doc = {r[0]: (int(r[1]), int(r[2]), r[4]) for r in rows}
    from_yaml = {p["name"]: (p["tier"], p["parameters"], p["window"]) for p in spec["predictors"]}
    assert from_doc == from_yaml


def test_document_sample_size_table_comes_from_the_code(spec, doc):
    rows = _table_rows(doc, "| Tiers | Parameters | Prevalence |")
    expected = []
    for r in P.anticipated_sample_sizes(spec):
        expected.append([r["tiers"].replace("+", " + "), str(r["parameters"]), f"{r['prevalence']:.2f}",
                         f"{r['c_statistic']:.2f}", f"{r['r2_cs']:.4f}", f"{r['n_shrinkage']:,}",
                         f"{r['n_optimism']:,}", f"{r['n_overall_risk']:,}", f"{r['n_required']:,}",
                         f"{r['events_required']:,}"])
    assert rows == expected


def test_document_states_the_seed_and_counts(spec, doc):
    assert str(spec["seed"]) in doc
    assert f"Tier 1 has {P.parameter_count(spec, (1,))} parameters" in doc
    assert f"tiers 1 and 2 together have {P.parameter_count(spec)}" in doc
    for s_id in spec["sensitivity"]:
        assert f"| {s_id} |" in doc
