"""Small-cell suppression for every file a full run writes (docs/05_analysis_plan.md, section 15).

protect() applies the plan's rules to one table:
  1. any count from 1 to 9 is shown as '<10';
  2. a value derived from a suppressed count (percentage, rate, mean, observed risk) is suppressed;
  3. when one part of a partition with a shown total is suppressed, the next smallest part is suppressed
     too, so the first cannot be recovered by subtraction. Partitions are given as groups of rows of one
     column (levels of a variable) or as columns of one row (events and non-events of a decile).
protect_flow() handles the cohort flow, where every remaining count is the total of the next step: a step
that excludes 1 to 9 admissions or patients is merged with the following steps until every shown
exclusion is 0 or at least 10, so no small exclusion can be recovered from consecutive totals.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

MIN_CELL = 10
SUPPRESSED = "<10"


def is_small(value) -> bool:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return False
    return not np.isnan(v) and 1 <= v < MIN_CELL


def show_count(value) -> object:
    """A count as it may be shown: '<10' for 1 to 9 (also in messages on full data)."""
    return SUPPRESSED if is_small(value) else value


def protect(df: pd.DataFrame, counts: list[str], derived: dict[str, list[str]] | None = None,
            group_partitions: list[tuple[list[str], str]] | None = None,
            row_partitions: list[list[str]] | None = None) -> pd.DataFrame:
    """Return a copy of df with the suppression rules applied.

    counts            count columns
    derived           {column: [count columns it is computed from]} (same row)
    group_partitions  [(grouping columns, count column)]: within each group the rows of the count column
                      are parts of a shown total
    row_partitions    [[count columns]]: in each row these columns are parts of a shown total
    """
    out = df.copy().reset_index(drop=True)
    mark = pd.DataFrame(False, index=out.index, columns=counts)
    for c in counts:
        mark[c] = out[c].map(is_small)

    def complete(cells: list[tuple[int, str]]) -> bool:
        """Suppress the next smallest cell when exactly one cell of a partition is suppressed."""
        marked = [cell for cell in cells if mark.at[cell]]
        if len(marked) != 1:
            return False
        rest = [cell for cell in cells if not mark.at[cell] and pd.notna(out.at[cell]) and out.at[cell] != 0]
        if not rest:
            return False
        smallest = min(rest, key=lambda cell: float(out.at[cell]))
        mark.at[smallest] = True
        return True

    changed = True
    while changed:
        changed = False
        for cols, c in group_partitions or []:
            groups = ([idx for _, idx in out.groupby(cols, dropna=False, sort=False).indices.items()]
                      if cols else [out.index])
            for rows in groups:
                changed |= complete([(r, c) for r in rows])
        for parts in row_partitions or []:
            for r in out.index:
                changed |= complete([(r, c) for c in parts])

    result = out.astype(object)
    for c in counts:   # whole numbers as integers ('275', not '275.0')
        result[c] = pd.Series([None if pd.isna(v) else int(v) if float(v).is_integer() else v
                               for v in out[c]], index=out.index, dtype=object)
    for col, deps in (derived or {}).items():
        hit = mark[[d for d in deps if d in mark.columns]].any(axis=1)
        result.loc[hit, col] = None
    for c in counts:
        result.loc[mark[c], c] = SUPPRESSED
    return result


def protect_flow(flow: pd.DataFrame) -> pd.DataFrame:
    """flow: rows of (step, admissions, patients) remaining after each step, starting with the candidates.
    Returns rows of (steps, admissions, patients, excluded_admissions, excluded_patients)."""
    rows = flow.to_dict("records")
    out = [{"steps": rows[0]["step"], "admissions": rows[0]["admissions"], "patients": rows[0]["patients"],
            "excluded_admissions": None, "excluded_patients": None}]
    prev = rows[0]
    pending: list[str] = []
    for i, r in enumerate(rows[1:], start=1):
        pending.append(r["step"])
        ex_a, ex_p = prev["admissions"] - r["admissions"], prev["patients"] - r["patients"]
        last = i == len(rows) - 1
        if (is_small(ex_a) or is_small(ex_p)) and not last:
            continue
        out.append({"steps": " + ".join(pending), "admissions": r["admissions"], "patients": r["patients"],
                    "excluded_admissions": ex_a, "excluded_patients": ex_p})
        prev, pending = r, []
    # a small exclusion left at the end is merged backwards into the previous shown step
    while len(out) > 2 and (is_small(out[-1]["excluded_admissions"]) or is_small(out[-1]["excluded_patients"])):
        last = out.pop()
        before = out[-1]
        out[-1] = {"steps": before["steps"] + " + " + last["steps"], "admissions": last["admissions"],
                   "patients": last["patients"],
                   "excluded_admissions": before["excluded_admissions"] + last["excluded_admissions"],
                   "excluded_patients": before["excluded_patients"] + last["excluded_patients"]}
    if len(out) == 2 and (is_small(out[1]["excluded_admissions"]) or is_small(out[1]["excluded_patients"])):
        # nothing left to merge with: hide the remaining counts, which would reveal the exclusion
        out[1]["admissions"] = out[1]["patients"] = None
    table = pd.DataFrame(out)
    return protect(table, counts=["admissions", "patients", "excluded_admissions", "excluded_patients"])


def small_counts(df: pd.DataFrame, counts: list[str]) -> list[tuple[int, str]]:
    """Cells of the count columns that would disclose a count from 1 to 9 (used by the output check)."""
    return [(r, c) for c in counts if c in df.columns for r in df.index if is_small(df.at[r, c])]
