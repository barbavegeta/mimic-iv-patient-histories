"""Machine-readable inventory of a loaded MIMIC-IV database, and its rendered Markdown page.

The inventory joins hand-written meaning (resources/inventory_annotations.yaml: entity level, grain,
keys, links, time columns, coding) with facts computed from the database (row counts, key
uniqueness, link orphans, null counts, coding and date-of-death summaries) and with the
reconciliation profile (profile.py).

Demo only: outputs carry exact small counts, which is fine for the open demo but not for credentialed
data. Full-data aggregates are produced later with small-cell suppression.
"""

from __future__ import annotations

import re
from importlib import resources
from pathlib import Path

import duckdb
import yaml

from . import profile
from .load import db_version
from .versions import get_profile, schema


class InventoryError(RuntimeError):
    pass


def annotations() -> dict:
    text = resources.files("mimic_histories.resources").joinpath("inventory_annotations.yaml").read_text()
    return yaml.safe_load(text)


_LINK = re.compile(r"^(\w+) -> (\w+)\.(\w+)")
_COMPOSITE = re.compile(r"^\(([\w, ]+)\) -> (\w+)$")


def parse_link(link: str) -> tuple[str, str, str] | None:
    """'hadm_id -> admissions.hadm_id (nullable)' -> ('hadm_id', 'admissions', 'hadm_id')."""
    m = _LINK.match(link)
    return m.groups() if m else None


def parse_composite_link(link: str) -> tuple[list[str], str] | None:
    """'(icd_code, icd_version) -> d_icd_diagnoses' -> (['icd_code', 'icd_version'], 'd_icd_diagnoses')."""
    m = _COMPOSITE.match(link)
    return ([c.strip() for c in m.group(1).split(",")], m.group(2)) if m else None


def _q(con, sql: str):
    return con.execute(sql).fetchone()


def table_facts(con, table: str, ann: dict) -> dict:
    spec = schema()["tables"][table]
    module = spec["module"]
    fq = f"{module}.{table}"
    names = [c["name"] for c in spec["columns"]]
    rows = _q(con, f"SELECT count(*) FROM {fq}")[0]
    null_counts = dict(zip(names, _q(con, "SELECT " + ", ".join(
        f"count(*) - count({c})" for c in names) + f" FROM {fq}")))
    key = ann["key"]
    dup_keys = _q(con, f"SELECT count(*) FROM (SELECT {', '.join(key)} FROM {fq} "
                       f"GROUP BY ALL HAVING count(*) > 1)")[0]
    distinct = {}
    for c in ("subject_id", "hadm_id", "stay_id"):
        if c in names:
            distinct[c] = _q(con, f"SELECT count(DISTINCT {c}) FROM {fq}")[0]
    links = []
    for link in ann.get("links", []):
        parsed = parse_link(link)
        if parsed is None:
            comp = parse_composite_link(link)
            if comp is None:
                raise InventoryError(f"{table}: cannot parse link {link!r}")
            cols, ttable = comp
            tmod = schema()["tables"][ttable]["module"]
            present = " AND ".join(f"x.{c} IS NOT NULL" for c in cols)
            match = " AND ".join(f"y.{c} = x.{c}" for c in cols)
            with_value, orphans = _q(con, f"""
              SELECT count(*) FILTER ({present}),
                     count(*) FILTER ({present} AND NOT EXISTS
                       (SELECT 1 FROM {tmod}.{ttable} y WHERE {match}))
              FROM {fq} x""")
            links.append({"link": link, "rows_with_value": int(with_value), "orphan_rows": int(orphans)})
            continue
        col, ttable, tcol = parsed
        tmod = schema()["tables"][ttable]["module"]
        orphans = _q(con, f"SELECT count(*) FROM {fq} x WHERE x.{col} IS NOT NULL AND NOT EXISTS "
                          f"(SELECT 1 FROM {tmod}.{ttable} y WHERE y.{tcol} = x.{col})")[0]
        links.append({"link": link, "rows_with_value": rows - null_counts[col],
                      "orphan_rows": orphans})
    columns = [{"name": c["name"], "type": c["type"], "documented_not_null": c["not_null"],
                "null_rows": int(null_counts[c["name"]])} for c in spec["columns"]]
    return {
        "module": module,
        "entity_level": ann["entity_level"],
        "grain": ann["grain"],
        "source": ann["source"],
        "rows": int(rows),
        "key": key,
        "key_unique": dup_keys == 0,
        "duplicated_key_values": int(dup_keys),
        "distinct_ids": {k: int(v) for k, v in distinct.items()},
        "links": links,
        "time_columns": [{"name": k, "meaning": v, "null_rows": int(null_counts[k])}
                         for k, v in (ann.get("time") or {}).items()],
        "coding": ann.get("coding"),
        "notes": ann.get("notes"),
        "columns": columns,
    }


def coding_summary(con) -> dict:
    def grouped(sql):
        return {str(k): int(v) for k, v in con.execute(sql).fetchall()}

    return {
        "diagnoses_icd_rows_by_icd_version": grouped(
            "SELECT icd_version, count(*) FROM hosp.diagnoses_icd GROUP BY 1 ORDER BY 1"),
        "procedures_icd_rows_by_icd_version": grouped(
            "SELECT icd_version, count(*) FROM hosp.procedures_icd GROUP BY 1 ORDER BY 1"),
        "admissions_coded_with_icd_version": grouped(
            "SELECT v, count(*) FROM (SELECT hadm_id, string_agg(DISTINCT CAST(icd_version AS VARCHAR), '+' "
            "ORDER BY CAST(icd_version AS VARCHAR)) AS v FROM hosp.diagnoses_icd GROUP BY 1) GROUP BY 1 ORDER BY 1"),
        "drgcodes_rows_by_drg_type": grouped(
            "SELECT drg_type, count(*) FROM hosp.drgcodes GROUP BY 1 ORDER BY 1"),
        "lab_itemids": {
            "defined_in_d_labitems": int(_q(con, "SELECT count(*) FROM hosp.d_labitems")[0]),
            "used_in_labevents": int(_q(con, "SELECT count(DISTINCT itemid) FROM hosp.labevents")[0]),
        },
        "icu_itemids": {
            "defined_in_d_items": int(_q(con, "SELECT count(*) FROM icu.d_items")[0]),
            "used_in_chartevents": int(_q(con, "SELECT count(DISTINCT itemid) FROM icu.chartevents")[0]),
        },
        "prescriptions_with_code": {
            "rows": int(_q(con, "SELECT count(*) FROM hosp.prescriptions")[0]),
            "ndc_present": int(_q(con, "SELECT count(*) FROM hosp.prescriptions "
                                      "WHERE ndc IS NOT NULL AND ndc NOT IN ('0', '')")[0]),
            "gsn_present": int(_q(con, "SELECT count(*) FROM hosp.prescriptions "
                                      "WHERE gsn IS NOT NULL AND gsn <> ''")[0]),
        },
    }


def dates_summary(con) -> dict:
    groups = {k: int(v) for k, v in con.execute(
        "SELECT anchor_year_group, count(*) FROM hosp.patients GROUP BY 1 ORDER BY 1").fetchall()}
    span = _q(con, """
      SELECT min(y), max(y) FROM (
        SELECT year(a.admittime) - p.anchor_year AS y
        FROM hosp.admissions a JOIN hosp.patients p USING (subject_id))""")
    return {
        "patients_by_anchor_year_group": groups,
        "admission_year_minus_anchor_year": {"min": int(span[0]), "max": int(span[1])},
    }


def death_summary(con) -> dict:
    r = _q(con, """
      WITH last AS (SELECT subject_id, max(dischtime) AS last_disch,
                           bool_or(hospital_expire_flag = 1) AS died_in_hospital
                    FROM hosp.admissions GROUP BY 1)
      SELECT count(*) FILTER (p.dod IS NOT NULL),
             count(*) FILTER (p.dod IS NOT NULL AND l.died_in_hospital),
             count(*) FILTER (p.dod IS NOT NULL AND NOT coalesce(l.died_in_hospital, false)),
             max(date_diff('day', CAST(l.last_disch AS DATE), CAST(p.dod AS DATE)))
               FILTER (NOT coalesce(l.died_in_hospital, false)),
             count(*)
      FROM hosp.patients p LEFT JOIN last l USING (subject_id)""")
    return {
        "patients": int(r[4]),
        "patients_with_dod": int(r[0]),
        "dod_with_in_hospital_death": int(r[1]),
        "dod_after_discharge_out_of_hospital": int(r[2]),
        "max_days_last_discharge_to_out_of_hospital_dod": None if r[3] is None else int(r[3]),
        "sources": "hospital records and Massachusetts state death records; hospital record wins "
                   "if both exist; censored one year after the last discharge [MIV][T-patients]",
    }


def store_lags(con) -> dict:
    out = {}
    for table, store in (("hosp.labevents", "storetime"), ("hosp.microbiologyevents", "storetime"),
                         ("hosp.emar", "storetime"), ("icu.chartevents", "storetime")):
        r = _q(con, f"""
          SELECT count(*), count(*) FILTER ({store} IS NOT NULL AND charttime IS NOT NULL),
                 count(*) FILTER ({store} < charttime),
                 quantile_cont(date_diff('minute', charttime, {store}), 0.5),
                 quantile_cont(date_diff('minute', charttime, {store}), 0.9)
          FROM {table}""")
        out[table] = {"rows": int(r[0]), "rows_with_both_times": int(r[1]),
                      "storetime_before_charttime": int(r[2]),
                      "median_minutes_charttime_to_storetime": float(r[3]),
                      "p90_minutes_charttime_to_storetime": float(r[4])}
    return out


def build_inventory(con: duckdb.DuckDBPyConnection, load_manifest: dict | None = None) -> dict:
    version = db_version(con)
    prof = get_profile(version)
    if not prof.is_demo:
        raise InventoryError(
            "the inventory writes exact small counts and is for the open demo only; "
            "full-data aggregates are produced with small-cell suppression")
    ann = annotations()
    tables = {t: table_facts(con, t, a) for t, a in ann["tables"].items()}
    return {
        "mimic_version": version,
        "citation": prof.citation,
        "schema_source": schema()["source"],
        "entity_levels": ann["entity_levels"],
        "load_notices": (load_manifest or {}).get("notices", []),
        "tables": tables,
        "time_handling": {
            "charttime_vs_storetime": store_lags(con),
            "date_shifting": dates_summary(con),
        },
        "coding": coding_summary(con),
        "date_of_death": death_summary(con),
        "reconciliation_profile": profile.run_all(con),
    }


def write_yaml(inv: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    header = ("# Generated by `mimic-histories inventory`; do not edit by hand.\n"
              "# Source data: MIMIC-IV Clinical Database Demo v2.2 (ODbL), "
              "https://doi.org/10.13026/dp1f-ex47\n")
    path.write_text(header + yaml.safe_dump(inv, sort_keys=False, width=110, allow_unicode=True))
