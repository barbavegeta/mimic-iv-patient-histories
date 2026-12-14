"""Small-cell suppression (docs/05_analysis_plan.md, section 15) on synthetic tables."""

from __future__ import annotations

import numpy as np
import pandas as pd

from mimic_histories.disclosure import SUPPRESSED, protect, protect_flow, show_count, small_counts


def test_counts_from_1_to_9_are_suppressed_and_0_or_10_are_not():
    df = pd.DataFrame({"n": [0, 1, 9, 10, 275.0]})
    out = protect(df, counts=["n"])
    assert list(out["n"]) == [0, SUPPRESSED, SUPPRESSED, 10, 275]
    assert isinstance(out["n"].iloc[4], int)     # written as 275, not 275.0
    assert show_count(3) == SUPPRESSED and show_count(12) == 12


def test_values_derived_from_a_suppressed_count_are_removed():
    df = pd.DataFrame({"events": [4, 40], "n": [50, 50], "observed": [0.08, 0.8]})
    out = protect(df, counts=["events", "n"], derived={"observed": ["events"]})
    assert out["observed"].iloc[0] is None and out["observed"].iloc[1] == 0.8


def test_one_suppressed_level_suppresses_the_next_smallest_of_its_group():
    df = pd.DataFrame({"variable": ["x"] * 3 + ["y"] * 2, "level": list("abcde"), "n": [5, 30, 12, 40, 60]})
    out = protect(df, counts=["n"], group_partitions=[(["variable"], "n")])
    assert list(out["n"]) == [SUPPRESSED, 30, SUPPRESSED, 40, 60]
    assert list(out["n"].iloc[2:3]) == [SUPPRESSED]     # 12 hidden so 5 = total - 30 - 12 cannot be solved


def test_row_partitions_protect_events_and_non_events_together():
    df = pd.DataFrame({"n": [100, 100], "events": [3, 50], "nonevents": [97, 50], "observed": [0.03, 0.5]})
    out = protect(df, counts=["n", "events", "nonevents"], derived={"observed": ["events", "nonevents"]},
                  row_partitions=[["events", "nonevents"]])
    assert out.loc[0, "events"] == out.loc[0, "nonevents"] == SUPPRESSED
    assert out.loc[0, "observed"] is None
    assert out.loc[1, "events"] == 50 and out.loc[1, "observed"] == 0.5


def test_complementary_suppression_cascades_across_partitions():
    # the second suppression (row 1, a) leaves one hidden cell in row 1's partition, so b is hidden too
    df = pd.DataFrame({"g": ["x", "x", "x"], "a": [5, 20, 300], "b": [300, 40, 30]})
    out = protect(df, counts=["a", "b"], group_partitions=[(["g"], "a")], row_partitions=[["a", "b"]])
    assert out.loc[0, "a"] == SUPPRESSED and out.loc[1, "a"] == SUPPRESSED
    assert out.loc[0, "b"] == SUPPRESSED and out.loc[1, "b"] == SUPPRESSED
    assert not small_counts(out, ["a", "b"])


def test_cohort_flow_merges_steps_with_small_exclusions():
    flow = pd.DataFrame({"step": ["candidates", "s1", "s2", "s3", "s4"],
                         "admissions": [1000, 997, 950, 900, 895],
                         "patients": [800, 797, 760, 720, 716]})
    out = protect_flow(flow)
    assert list(out["steps"]) == ["candidates", "s1 + s2", "s3 + s4"]
    assert list(out["excluded_admissions"].iloc[1:]) == [50, 55]
    assert list(out["admissions"]) == [1000, 950, 895]
    assert not small_counts(out, ["admissions", "patients", "excluded_admissions", "excluded_patients"])


def test_cohort_flow_hides_totals_when_only_a_small_exclusion_remains():
    flow = pd.DataFrame({"step": ["candidates", "s1"], "admissions": [100, 95], "patients": [80, 75]})
    out = protect_flow(flow)
    assert out.loc[1, "admissions"] is None and out.loc[1, "patients"] is None
    assert out.loc[1, "excluded_admissions"] == SUPPRESSED


def test_zero_exclusions_are_shown():
    flow = pd.DataFrame({"step": ["candidates", "s1", "s2"], "admissions": [100, 100, 80],
                         "patients": [90, 90, 70]})
    out = protect_flow(flow)
    assert list(out["steps"]) == ["candidates", "s1", "s2"]
    assert out.loc[1, "excluded_admissions"] == 0


def test_small_counts_ignores_missing_and_text():
    df = pd.DataFrame({"n": [np.nan, SUPPRESSED, 12, 0]})
    assert small_counts(df, ["n", "absent"]) == []
