"""MIMIC-IV versions this code accepts, and the documented differences it must handle.

Sources: release notes on the PhysioNet MIMIC-IV v3.1 page (https://physionet.org/content/mimiciv/3.1/)
and the demo page (https://physionet.org/content/mimic-iv-demo/2.2/); summarised with citations in
docs/01_dataset_assessment.md, section 6.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache
from importlib import resources

import yaml


class VersionError(ValueError):
    """The requested MIMIC-IV version is unknown or must not be used."""


@dataclass(frozen=True)
class VersionProfile:
    key: str
    is_demo: bool
    anchor_year_groups: tuple[str, ...]
    # How far out-of-hospital death is observed: one year after the last hospital discharge (v2.x),
    # or after the last hospital or ED discharge (v3.0 onwards).
    death_followup_from: str
    insurance_categories: str  # "v2" or "v3" category set
    language_coding: str  # "v2" ('?' for non-English) or "v3" (standardised language name)
    citation: str


_GROUPS_2008_2019 = ("2008 - 2010", "2011 - 2013", "2014 - 2016", "2017 - 2019")

VERSIONS: dict[str, VersionProfile] = {
    "demo-2.2": VersionProfile(
        key="demo-2.2",
        is_demo=True,
        # the demo holds only these two groups (demo page, Methods)
        anchor_year_groups=("2011 - 2013", "2014 - 2016"),
        death_followup_from="hospital_discharge",
        insurance_categories="v2",
        language_coding="v2",
        citation="https://doi.org/10.13026/dp1f-ex47",
    ),
    "2.2": VersionProfile(
        key="2.2",
        is_demo=False,
        anchor_year_groups=_GROUPS_2008_2019,
        death_followup_from="hospital_discharge",
        insurance_categories="v2",
        language_coding="v2",
        citation="https://doi.org/10.13026/6mm1-ek67",
    ),
    "3.1": VersionProfile(
        key="3.1",
        is_demo=False,
        anchor_year_groups=_GROUPS_2008_2019 + ("2020 - 2022",),
        death_followup_from="hospital_or_ed_discharge",
        insurance_categories="v3",
        language_coding="v3",
        citation="https://doi.org/10.13026/kpb9-mt58",
    ),
}

REFUSED = {
    "3.0": (
        "MIMIC-IV v3.0 changed laboratory itemid values unintentionally; v3.1 restored them "
        "(PhysioNet MIMIC-IV release notes). Use v3.1."
    ),
}


def get_profile(version: str) -> VersionProfile:
    if version in REFUSED:
        raise VersionError(f"version {version} refused: {REFUSED[version]}")
    try:
        return VERSIONS[version]
    except KeyError:
        known = ", ".join(sorted(VERSIONS))
        raise VersionError(f"unknown MIMIC-IV version {version!r}; supported: {known}") from None


@cache
def schema() -> dict:
    """Tables, columns and expected row counts (generated from MIT-LCP mimic-code)."""
    text = resources.files("mimic_histories.resources").joinpath("schema.yaml").read_text()
    return yaml.safe_load(text)


def expected_row_counts(version: str) -> dict[str, int]:
    return schema()["expected_row_counts"].get(version, {})
