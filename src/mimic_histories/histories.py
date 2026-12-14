"""Patient-level histories, built from the source tables through the reconciliation rules (rules.py).

history.events   one row per event: who, which admission / ICU stay / ED visit, when it happened and when
                 it was known, what it is (type, code, label, concept), its value and unit, the entity
                 level the source record was linked at, and provenance (source table, source row key,
                 rules applied, flags).
history.periods  one row per period: hospital admissions (with their care windows), ED visits without
                 admission, ward stays, ICU stays, and one follow-up period per patient.

Provenance columns:
  source_table   schema.table the row comes from (work.* for values parsed by a rule from a source table)
  source_key     the source row's identifier, where the table has one
  rules          the rules that placed or changed the row (space-separated ids); NULL = copied as recorded
  flags          conditions the rules found but did not change (space-separated); NULL = none

Left out on purpose: poe and poe_detail (orders; their effect is in emar and prescriptions), pharmacy and
emar_detail (dispensing detail of prescriptions and emar), ingredientevents (derived from inputevents),
and the d_* dictionaries (used for labels).
"""

from __future__ import annotations

from .rules import run_rules
from .versions import VersionProfile

HISTORY = "history"

ENTITY_LEVELS = ("patient", "admission", "ed_visit", "ward_stay", "icu_stay")
EVENT_TYPES = ("lab", "microbiology", "medication_administration", "prescription", "diagnosis",
               "procedure", "drg", "service", "chart", "chart_datetime", "icu_input", "icu_output",
               "icu_procedure", "outpatient_measurement", "death")


def _ids(*parts: str | None) -> str:
    """SQL for a space-separated id list from SQL expressions that are an id or NULL."""
    return "nullif(concat_ws(' ', " + ", ".join(p or "NULL" for p in parts) + "), '')"


def _available(time_col: str, resolution: str, store: str | None = None) -> str:
    """R14/R15: when the event was known. Day-resolution events become known at the end of the day;
    a storetime counts only when it is not earlier than that."""
    base = f"({time_col} + INTERVAL 1 DAY)" if resolution == "day" else time_col
    return f"greatest({base}, coalesce({store}, {base}))" if store else base


def _source_sql(src: dict[str, str]) -> list[str]:
    """One SELECT per source, all with the same columns (see EVENT_COLUMNS)."""
    lab = f"""
    SELECT l.subject_id, coalesce(l.hadm_id, a.hadm_id) AS hadm_id,
      CASE WHEN l.hadm_id IS NOT NULL THEN 'recorded' WHEN a.hadm_id IS NOT NULL THEN 'attached_by_time' END
        AS hadm_source,
      NULL AS stay_id, a.ed_transfer_id,
      CASE WHEN l.hadm_id IS NOT NULL THEN 'admission' ELSE a.encounter_type END AS encounter_type,
      l.charttime AS event_time, NULL AS end_time, 'minute' AS time_resolution,
      {_available('l.charttime', 'minute', 'l.storetime')} AS available_time,
      'lab' AS event_type, 'mimic_lab_itemid' AS code_system, CAST(l.itemid AS VARCHAR) AS code,
      d.label, m.concept,
      coalesce(CASE WHEN m.factor IS NOT NULL THEN l.valuenum * m.factor END, z.value_canonical) AS value_num,
      l.value AS value_text,
      CASE WHEN m.factor IS NOT NULL THEN nullif(m.canonical_unit, '')
           WHEN z.value_canonical IS NOT NULL THEN nullif(z.canonical_unit, '')
           ELSE nullif(l.valueuom, '') END AS unit,
      CASE WHEN l.hadm_id IS NOT NULL THEN 'admission' ELSE 'patient' END AS entity_level,
      'hosp.labevents' AS source_table, CAST(l.labevent_id AS VARCHAR) AS source_key,
      {_ids("CASE WHEN l.hadm_id IS NULL THEN 'R04' END", src['dup:hosp.labevents'], "'R11'", "'R12'", "'R14'",
            "CASE WHEN z.value_canonical IS NOT NULL THEN 'R21' END")}
        AS rules,
      {_ids("CASE WHEN m.status = 'alias' THEN 'unit_relabelled' WHEN m.status = 'converted' THEN 'unit_converted' "
            "WHEN m.status = 'unit_missing' THEN 'unit_label_missing' "
            "WHEN m.status IN ('incompatible', 'unresolved') AND l.valuenum IS NOT NULL THEN 'unit_unresolved' END",
            "CASE WHEN a.pre_admission_24h THEN 'pre_admission_24h' END",
            "CASE WHEN a.n_windows > 1 THEN 'several_windows' END",
            "CASE WHEN z.value_canonical IS NOT NULL THEN z.direction || '_detection_limit' END")} AS flags
    FROM {src['hosp.labevents']} l
    JOIN hosp.d_labitems d USING (itemid)
    JOIN work.lab_unit_map m ON m.itemid = l.itemid AND m.unit = coalesce(l.valueuom, '')
    LEFT JOIN work.attach_labevents a ON a.row_id = l.labevent_id
    LEFT JOIN work.lab_censored z ON z.labevent_id = l.labevent_id"""

    micro = f"""
    SELECT m.subject_id, coalesce(m.hadm_id, a.hadm_id),
      CASE WHEN m.hadm_id IS NOT NULL THEN 'recorded' WHEN a.hadm_id IS NOT NULL THEN 'attached_by_time' END,
      NULL, a.ed_transfer_id,
      CASE WHEN m.hadm_id IS NOT NULL THEN 'admission' ELSE a.encounter_type END,
      coalesce(m.charttime, CAST(m.chartdate AS TIMESTAMP)), NULL,
      CASE WHEN m.charttime IS NULL THEN 'day' ELSE 'minute' END,
      CASE WHEN m.charttime IS NULL
           THEN {_available('CAST(m.chartdate AS TIMESTAMP)', 'day',
                            "coalesce(m.storetime, CAST(m.storedate AS TIMESTAMP) + INTERVAL 1 DAY)")}
           ELSE {_available('m.charttime', 'minute',
                            "coalesce(m.storetime, CAST(m.storedate AS TIMESTAMP) + INTERVAL 1 DAY)")} END,
      'microbiology', 'mimic_micro_test_itemid', CAST(m.test_itemid AS VARCHAR),
      concat_ws(' | ', m.spec_type_desc, m.test_name), NULL,
      m.dilution_value,
      nullif(concat_ws(' | ', m.org_name,
                       CASE WHEN m.ab_name IS NOT NULL THEN m.ab_name || ': ' || coalesce(m.interpretation, '?') END),
             ''),
      NULL,
      CASE WHEN m.hadm_id IS NOT NULL THEN 'admission' ELSE 'patient' END,
      'hosp.microbiologyevents', CAST(m.microevent_id AS VARCHAR),
      {_ids("CASE WHEN m.hadm_id IS NULL THEN 'R04' END", src['dup:hosp.microbiologyevents'], "'R14'",
            "CASE WHEN m.charttime IS NULL THEN 'R15' END")},
      {_ids("CASE WHEN a.pre_admission_24h THEN 'pre_admission_24h' END",
            "CASE WHEN a.n_windows > 1 THEN 'several_windows' END")}
    FROM {src['hosp.microbiologyevents']} m
    LEFT JOIN work.attach_microbiologyevents a ON a.row_id = m.microevent_id"""

    emar = f"""
    SELECT e.subject_id, coalesce(e.hadm_id, a.hadm_id),
      CASE WHEN e.hadm_id IS NOT NULL THEN 'recorded' WHEN a.hadm_id IS NOT NULL THEN 'attached_by_time' END,
      NULL, a.ed_transfer_id,
      CASE WHEN e.hadm_id IS NOT NULL THEN 'admission' ELSE a.encounter_type END,
      e.charttime, NULL, 'minute', {_available('e.charttime', 'minute', 'e.storetime')},
      'medication_administration', 'medication_name', e.medication, e.medication, NULL,
      NULL, e.event_txt, NULL,
      CASE WHEN e.hadm_id IS NOT NULL THEN 'admission' ELSE 'patient' END,
      'hosp.emar', e.emar_id,
      {_ids("CASE WHEN e.hadm_id IS NULL THEN 'R04' END", src['dup:hosp.emar'], "'R14'")},
      {_ids("CASE WHEN a.pre_admission_24h THEN 'pre_admission_24h' END",
            "CASE WHEN a.n_windows > 1 THEN 'several_windows' END")}
    FROM {src['hosp.emar']} e
    LEFT JOIN work.attach_emar a ON a.row_id = e.emar_id"""

    rx = f"""
    SELECT p.subject_id, p.hadm_id, 'recorded', NULL, NULL, 'admission',
      p.starttime, p.stoptime, 'minute', {_available('p.starttime', 'minute')},
      'prescription', 'drug_name', p.drug, concat_ws(' ', p.drug, p.route), NULL,
      TRY_CAST(p.dose_val_rx AS DOUBLE), p.dose_val_rx, p.dose_unit_rx,
      'admission', 'hosp.prescriptions', CAST(p.pharmacy_id AS VARCHAR),
      {_ids(src['dup:hosp.prescriptions'], "'R14'")}, NULL
    FROM {src['hosp.prescriptions']} p"""

    # R14: billing codes become known at discharge; they describe the admission as a whole
    dx = f"""
    SELECT x.subject_id, x.hadm_id, 'recorded', NULL, NULL, 'admission',
      a.admittime, a.dischtime, 'admission', a.dischtime,
      'diagnosis', CASE x.icd_version WHEN 9 THEN 'ICD-9-CM' ELSE 'ICD-10-CM' END, x.icd_code,
      d.long_title, NULL, x.seq_num, NULL, 'seq_num',
      'admission', 'hosp.diagnoses_icd', NULL,
      {_ids(src['dup:hosp.diagnoses_icd'], "'R14'")}, NULL
    FROM {src['hosp.diagnoses_icd']} x JOIN hosp.admissions a USING (hadm_id)
    LEFT JOIN hosp.d_icd_diagnoses d ON d.icd_code = x.icd_code AND d.icd_version = x.icd_version"""

    px = f"""
    SELECT x.subject_id, x.hadm_id, 'recorded', NULL, NULL, 'admission',
      CAST(x.chartdate AS TIMESTAMP), NULL, 'day',
      greatest(CAST(x.chartdate AS TIMESTAMP) + INTERVAL 1 DAY, a.dischtime),
      'procedure', CASE x.icd_version WHEN 9 THEN 'ICD-9-CM' ELSE 'ICD-10-PCS' END, x.icd_code,
      d.long_title, NULL, x.seq_num, NULL, 'seq_num',
      'admission', 'hosp.procedures_icd', NULL,
      {_ids(src['dup:hosp.procedures_icd'], "'R14'", "'R15'")}, NULL
    FROM {src['hosp.procedures_icd']} x JOIN hosp.admissions a USING (hadm_id)
    LEFT JOIN hosp.d_icd_procedures d ON d.icd_code = x.icd_code AND d.icd_version = x.icd_version"""

    hcpcs = f"""
    SELECT x.subject_id, x.hadm_id, 'recorded', NULL, NULL, 'admission',
      CAST(x.chartdate AS TIMESTAMP), NULL, 'day',
      greatest(CAST(x.chartdate AS TIMESTAMP) + INTERVAL 1 DAY, a.dischtime),
      'procedure', 'HCPCS', x.hcpcs_cd, x.short_description, NULL, x.seq_num, NULL, 'seq_num',
      'admission', 'hosp.hcpcsevents', NULL,
      {_ids(src['dup:hosp.hcpcsevents'], "'R14'", "'R15'")}, NULL
    FROM {src['hosp.hcpcsevents']} x JOIN hosp.admissions a USING (hadm_id)"""

    drg = f"""
    SELECT x.subject_id, x.hadm_id, 'recorded', NULL, NULL, 'admission',
      a.admittime, a.dischtime, 'admission', a.dischtime,
      'drg', 'DRG-' || x.drg_type, x.drg_code, x.description, NULL, NULL,
      nullif(concat_ws(', ', 'severity ' || x.drg_severity, 'mortality ' || x.drg_mortality), ''), NULL,
      'admission', 'hosp.drgcodes', NULL,
      {_ids(src['dup:hosp.drgcodes'], "'R14'")}, NULL
    FROM {src['hosp.drgcodes']} x JOIN hosp.admissions a USING (hadm_id)"""

    service = f"""
    SELECT s.subject_id, s.hadm_id, 'recorded', NULL, NULL, 'admission',
      s.transfertime, NULL, 'minute', s.transfertime,
      'service', 'mimic_service', s.curr_service, s.curr_service, NULL, NULL, s.prev_service, NULL,
      'admission', 'hosp.services', NULL, {_ids(src['dup:hosp.services'])}, NULL
    FROM {src['hosp.services']} s"""

    def icu(table: str, event_type: str, t0: str, t1: str | None, value_num: str, value_text: str,
            unit: str, extra_rules: str | None = None, where: str = "") -> str:
        return f"""
    SELECT x.subject_id, x.hadm_id, 'recorded', x.stay_id, NULL, 'admission',
      x.{t0}, {('x.' + t1) if t1 else 'NULL'}, 'minute', {_available('x.' + t0, 'minute', 'x.storetime')},
      '{event_type}', 'mimic_icu_itemid', CAST(x.itemid AS VARCHAR), d.label, NULL,
      {value_num}, {value_text}, {unit},
      'icu_stay', 'icu.{table}', NULL,
      {_ids(src['dup:icu.' + table], extra_rules, "'R14'")}, NULL
    FROM {src['icu.' + table]} x LEFT JOIN icu.d_items d USING (itemid) {where}"""

    chart = icu("chartevents", "chart", "charttime", None, "x.valuenum", "x.value", "nullif(x.valueuom, '')",
                "CASE WHEN d.category = 'Labs' THEN 'R10' END",
                where="""WHERE NOT EXISTS (SELECT 1 FROM work.chartevents_lab_copy k
                         WHERE k.stay_id = x.stay_id AND k.itemid = x.itemid
                           AND k.charttime = x.charttime AND k.value = x.value)""")
    chart_dt = icu("datetimeevents", "chart_datetime", "charttime", None, "NULL",
                   "CAST(x.value AS VARCHAR)", "nullif(x.valueuom, '')")
    inputs = icu("inputevents", "icu_input", "starttime", "endtime", "x.amount",
                 "CASE WHEN x.rate IS NOT NULL THEN 'rate ' || x.rate || ' ' || coalesce(x.rateuom, '') END",
                 "x.amountuom")
    outputs = icu("outputevents", "icu_output", "charttime", None, "x.value", "NULL", "x.valueuom")
    procs = icu("procedureevents", "icu_procedure", "starttime", "endtime", "x.value", "NULL", "x.valueuom")

    omr = f"""
    SELECT o.subject_id, NULL, NULL, NULL, NULL, 'outpatient',
      CAST(o.chartdate AS TIMESTAMP), NULL, 'day', {_available('CAST(o.chartdate AS TIMESTAMP)', 'day')},
      'outpatient_measurement', 'omr', coalesce(o.concept, o.result_name), o.result_name, o.concept,
      CASE WHEN o.status = 'parsed' THEN o.value_num END, o.result_value,
      CASE WHEN o.status = 'parsed' THEN o.unit END,
      'patient', 'work.omr_value', concat_ws('|', o.chartdate, o.seq_num, o.result_name),
      {_ids(src['dup:hosp.omr'], "'R13'", "'R14'", "'R15'")},
      CASE WHEN o.status <> 'parsed' THEN o.status END
    FROM work.omr_value o"""

    death = f"""
    SELECT d.subject_id, NULL, NULL, NULL, NULL, NULL,
      d.death_time, NULL, d.resolution,
      CASE WHEN d.resolution = 'day' THEN d.death_time + INTERVAL 1 DAY ELSE d.death_time END,
      'death', 'death_source', d.source, 'death', NULL, NULL, NULL, NULL,
      'patient', 'work.death', NULL,
      {_ids("'R16'", "CASE WHEN d.resolution = 'day' THEN 'R15' END")},
      CASE WHEN d.dates_disagree THEN 'death_dates_disagree' END
    FROM work.death d"""

    return [lab, micro, emar, rx, dx, px, hcpcs, drg, service, chart, chart_dt, inputs, outputs, procs,
            omr, death]


EVENT_COLUMNS = ("subject_id", "hadm_id", "hadm_source", "stay_id", "ed_transfer_id", "encounter_type",
                 "event_time", "end_time", "time_resolution", "available_time", "event_type",
                 "code_system", "code", "label", "concept", "value_num", "value_text", "unit",
                 "entity_level", "source_table", "source_key", "rules", "flags")

SOURCE_TABLES = ("hosp.labevents", "hosp.microbiologyevents", "hosp.emar", "hosp.prescriptions",
                 "hosp.diagnoses_icd", "hosp.procedures_icd", "hosp.hcpcsevents", "hosp.drgcodes",
                 "hosp.services", "icu.chartevents", "icu.datetimeevents", "icu.inputevents",
                 "icu.outputevents", "icu.procedureevents", "hosp.omr")


def _sources(duplicates: dict[str, int]) -> dict[str, str]:
    """R08: a table with exact duplicate rows is read with SELECT DISTINCT (and its rows carry R08);
    a table without any is read directly, which gives the same rows at lower cost."""
    src = {}
    for t in SOURCE_TABLES:
        dup = duplicates.get(t, 0) > 0
        src[t] = f"(SELECT DISTINCT * FROM {t})" if dup else t
        src["dup:" + t] = "'R08'" if dup else None
    return src


def build_events(con, duplicates: dict[str, int]) -> None:
    # the first SELECT names every column (EVENT_COLUMNS); UNION ALL matches the others by position
    union = "\nUNION ALL\n".join(_source_sql(_sources(duplicates)))
    con.execute(f"""
    CREATE OR REPLACE TABLE {HISTORY}.events AS
    WITH e AS ({union}),
    f AS (
      SELECT e.*,
        e.hadm_source = 'recorded' AND e.time_resolution <> 'admission' AND w.hadm_id IS NOT NULL AND (
          CASE WHEN e.time_resolution = 'day'
               THEN CAST(e.event_time AS DATE) NOT BETWEEN CAST(w.care_start AS DATE) AND CAST(w.care_end AS DATE)
               ELSE e.event_time NOT BETWEEN w.care_start AND w.care_end END) AS out_adm,
        e.stay_id IS NOT NULL AND (e.event_time < i.intime OR e.event_time > i.outtime) AS out_icu,
        x.hadm_id IS NOT NULL AS excluded
      FROM e
      LEFT JOIN work.admission_window w ON w.hadm_id = e.hadm_id
      LEFT JOIN icu.icustays i ON i.stay_id = e.stay_id
      LEFT JOIN work.excluded_admission x ON x.hadm_id = e.hadm_id)
    SELECT f.* EXCLUDE (rules, flags, out_adm, out_icu, excluded),
      nullif(array_to_string(list_sort(list_distinct(string_split(concat_ws(' ', f.rules,
        CASE WHEN f.out_adm THEN 'R05' END, CASE WHEN f.out_icu THEN 'R06' END,
        CASE WHEN f.excluded THEN 'R02' END), ' '))), ' '), '') AS rules,
      nullif(array_to_string(list_sort(list_distinct(string_split(concat_ws(' ', f.flags,
        CASE WHEN f.out_adm THEN 'outside_care_window' END, CASE WHEN f.out_icu THEN 'outside_icu_stay' END,
        CASE WHEN f.excluded THEN 'excluded_admission' END), ' '))), ' '), '') AS flags
    FROM f
    """)


PERIOD_COLUMNS = {
    "subject_id": "INTEGER", "period_type": "VARCHAR", "period_id": "BIGINT", "hadm_id": "INTEGER",
    "stay_id": "INTEGER", "start_time": "TIMESTAMP", "end_time": "TIMESTAMP",
    "care_start": "TIMESTAMP", "care_end": "TIMESTAMP", "detail": "VARCHAR",
    "sequence_number": "INTEGER", "hours_since_previous": "DOUBLE", "age": "INTEGER",
    "age_over_89": "BOOLEAN", "real_year_from": "INTEGER", "real_year_to": "INTEGER",
    "insurance_group": "VARCHAR", "language_group": "VARCHAR", "discharge_location": "VARCHAR",
    "in_hospital_death": "BOOLEAN", "end_reason": "VARCHAR", "entity_level": "VARCHAR",
    "source_table": "VARCHAR", "rules": "VARCHAR", "flags": "VARCHAR",
}


def build_periods(con) -> None:
    cols = ", ".join(f"{c} {t}" for c, t in PERIOD_COLUMNS.items())
    con.execute(f"CREATE OR REPLACE TABLE {HISTORY}.periods ({cols})")
    con.execute(f"""
    INSERT INTO {HISTORY}.periods BY NAME
    SELECT a.subject_id, 'admission' AS period_type, a.hadm_id AS period_id, a.hadm_id,
      a.admittime AS start_time, a.dischtime AS end_time, w.care_start, w.care_end,
      a.admission_type AS detail, s.admission_number AS sequence_number,
      s.hours_since_prev_discharge AS hours_since_previous,
      g.age, g.age_top_coded AS age_over_89, pe.real_year_from, pe.real_year_to,
      pl.insurance_group, pl.language_group, a.discharge_location,
      a.deathtime IS NOT NULL AS in_hospital_death,
      'admission' AS entity_level, 'hosp.admissions' AS source_table,
      CASE WHEN x.hadm_id IS NOT NULL THEN 'R02 R18 R19 R20' ELSE 'R01 R03 R18 R19 R20' END AS rules,
      nullif(concat_ws(' ', CASE WHEN s.back_to_back THEN 'back_to_back' END,
                       CASE WHEN s.overlaps_previous THEN 'overlaps_previous' END,
                       CASE WHEN x.hadm_id IS NOT NULL THEN 'excluded_admission' END), '') AS flags
    FROM hosp.admissions a
    JOIN work.admission_window w USING (hadm_id)
    LEFT JOIN work.admission_sequence s USING (hadm_id)
    LEFT JOIN work.excluded_admission x USING (hadm_id)
    JOIN work.admission_age g USING (hadm_id)
    JOIN work.admission_period pe USING (hadm_id)
    JOIN work.admission_payer_language pl USING (hadm_id)
    """)
    # ward stays within admissions, and ED visits that led to no admission (R04 attaches events to them)
    con.execute(f"""
    INSERT INTO {HISTORY}.periods BY NAME
    SELECT t.subject_id, CASE WHEN t.hadm_id IS NULL THEN 'ed_visit' ELSE 'ward_stay' END AS period_type,
      t.transfer_id AS period_id, t.hadm_id, t.intime AS start_time, t.outtime AS end_time,
      t.careunit AS detail,
      CASE WHEN t.hadm_id IS NULL THEN 'ed_visit' ELSE 'ward_stay' END AS entity_level,
      'hosp.transfers' AS source_table, CASE WHEN t.hadm_id IS NULL THEN 'R04' END AS rules
    FROM hosp.transfers t
    WHERE t.eventtype <> 'discharge' AND (t.hadm_id IS NOT NULL OR upper(t.eventtype) = 'ED')
    """)
    con.execute(f"""
    INSERT INTO {HISTORY}.periods BY NAME
    SELECT i.subject_id, 'icu_stay' AS period_type, i.stay_id AS period_id, i.hadm_id, i.stay_id,
      i.intime AS start_time, i.outtime AS end_time,
      i.first_careunit || CASE WHEN i.last_careunit <> i.first_careunit THEN ' -> ' || i.last_careunit
                               ELSE '' END AS detail,
      row_number() OVER (PARTITION BY i.subject_id ORDER BY i.intime, i.stay_id) AS sequence_number,
      i.hours_since_prev_icu_stay AS hours_since_previous,
      'icu_stay' AS entity_level, 'icu.icustays' AS source_table, 'R07' AS rules,
      nullif(concat_ws(' ', CASE WHEN i.reentry_under_24h THEN 'reentry_under_24h' END,
                       CASE WHEN i.non_icu_unit THEN 'non_icu_unit' END), '') AS flags
    FROM work.icu_stay i
    """)


def build_followup(con) -> None:
    """One follow-up period per patient: from the first record to the follow-up end (R17)."""
    con.execute(f"""
    INSERT INTO {HISTORY}.periods BY NAME
    WITH first AS (
      SELECT subject_id, min(t) AS first_record FROM (
        SELECT subject_id, event_time AS t FROM {HISTORY}.events
        UNION ALL SELECT subject_id, start_time FROM {HISTORY}.periods) GROUP BY subject_id)
    SELECT f.subject_id, 'follow_up' AS period_type, f.subject_id AS period_id,
      first.first_record AS start_time, f.followup_end AS end_time, p.gender AS detail, f.end_reason,
      'patient' AS entity_level, 'work.followup' AS source_table, 'R16 R17' AS rules,
      CASE WHEN first.first_record IS NULL THEN 'no_records' END AS flags
    FROM work.followup f JOIN hosp.patients p USING (subject_id) LEFT JOIN first USING (subject_id)
    """)


def build_histories(con, profile: VersionProfile) -> list[dict]:
    """Apply the rules, then build history.events and history.periods. Returns the rules table."""
    table = run_rules(con, profile)
    duplicates = next(r for r in table if r["id"] == "R08")["counts"]["by_table"]
    con.execute(f"CREATE SCHEMA IF NOT EXISTS {HISTORY}")
    build_periods(con)
    build_events(con, duplicates)
    build_followup(con)
    return table
