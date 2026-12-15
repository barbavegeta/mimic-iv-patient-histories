# What a common data model keeps: the OMOP conversion of the demo

**Question.** PhysioNet publishes an open conversion of the MIMIC-IV demo to the OMOP Common Data Model
[OMOP]. For the same 100 patients, which source records map cleanly into it, and which does it collapse or
lose, compared with this project's patient histories?

**Material.** Three open releases on PhysioNet [PHYSIONET], all under the Open Data Commons ODbL licence:

- the conversion, *MIMIC-IV demo data in the OMOP Common Data Model* 0.9, published 2021-06-21 [OMOP];
- MIMIC-IV Clinical Database Demo v1.0, published 2022-06-22 [DEMO1];
- the histories, built by this project from demo v2.2 [DEMO].

The conversion and demo v1.0 both name MIMIC-IV v1.0 as their parent. That makes demo v1.0 the published
release closest to what the conversion was built from. It is read here so that a change between demo releases
is not mistaken for something the data model lost.

Rows are matched on keys that survive the conversion: `subject_id`, `hadm_id`, the `itemid` with the event time,
and the admission with the billing code. Every count below comes from
[reports/demo/omop_comparison.md](../reports/demo/omop_comparison.md), which `mimic-histories omop-compare`
regenerates. The conversion's ETL code is read at commit 3bea93d [ETL], made on 2021-05-17, the date on the
published files.

## What maps cleanly

Patients and admissions carry over intact. All 100 persons keep their `subject_id` as `person_source_value`, and
`year_of_birth` equals `anchor_year` minus `anchor_age` for every one of them. Each of the 275 admissions
becomes a visit keyed by its `hadm_id`, ending at `dischtime`. The visit starts at ED registration when that
comes first, which is the start this project's care window uses (R01): the two agree for 274 of 275 admissions.

Most coded events also survive with their identity. 4,456 of 4,506 diagnosis codes reappear on the right
admission, as do 61 of 61 HCPCS codes and 448 of 454 DRG codes (APR-DRG codes are stored with the severity
appended to the code). 18,151 of 18,154 prescriptions have a drug exposure for the same patient at the same
start time. For labs, 98,396 of 105,556 demo v1.0 results (93.2%) have an OMOP measurement with the same
patient, `itemid` and time. Where a lab result matches one to one, the number is the same in 86,844 of 97,740
cases, and 10,299 more have no number on either side.

## What is collapsed

**ICU stays.** OMOP has no record for an ICU stay. The 140 stays, identical in both demo releases, survive only
as 176 transfer rows in ICU units, and 11 stays span more than one unit. None of the 231,231 OMOP rows that come
from `chartevents` carries a `visit_detail_id`, so a chart value can be tied to its stay only by comparing
times. In the histories all 644,659 chart rows keep their `stay_id`.

**Transfers.** 861 of the 915 transfers in demo v1.0 (discharge events excluded) become visit-detail rows. All
54 that do not are ED transfers without a `hadm_id`, that is, ED visits that led to no admission. The histories
keep such visits as periods of their own, 54 of them in demo v2.2.

**Results with no admission.** The conversion attaches a lab without `hadm_id` to an admission when its time
falls inside the visit (7,766 results). Otherwise the result goes into a visit made for that patient and that
calendar day: 16,803 results in 577 such visits. The histories follow a similar rule (R04) but use a care
window that runs to the transfers discharge event, and they keep ED visits without admission as their own
encounters. They place 8,335 results in an admission, 1,638 in an ED visit and 18,447 outside any hospital
encounter.

**Visit type.** The admission type sets the visit concept. Only 51 of the 275 admissions get an inpatient
concept (9201 Inpatient Visit or 262 Emergency Room and Inpatient Visit). The others are typed Emergency Room -
Hospital (119), Observation Room (82), Ambulatory Surgical Center (18) or Ambulatory Clinic / Center (5). A
cohort that finds hospital stays through the inpatient concepts would see 3 of this project's 7 heart-failure
index admissions in the demo.

**Time.** Each OMOP row has one time. For labs it is `charttime`; `storetime` has no column. In the histories,
results become available a median 65 minutes after `charttime`, and 57,661 of 107,727 arrive more than an hour
later (R14). Billing codes are dated at the visit start: 3,806 of 3,833 condition rows and 850 of 882
observation rows. The histories make them available at discharge (R14), a median 6.1 days after the care window
opens. A model scored at discharge loses nothing from this. A model scored during the stay would see codes that
were not yet billed. For `datetimeevents` the conversion keeps the recorded date of the event (13,638 of 15,280
rows) and drops the time it was charted.

## What is lost

**Deaths after discharge.** The OMOP death table holds 15 deaths, all in hospital, each on the same date as in
the histories. The histories hold 31: 16 come only from `patients.dod`, the out-of-hospital date of death. Demo
v1.0 has no date of death for any patient, and the ETL reads only `admissions.deathtime` [ETL]. Of the 4 deaths
within a year of the 7 heart-failure index discharges, the OMOP death table has 1.

**Calendar period.** No OMOP column holds `anchor_year_group`. The histories keep the approximate real years for
all 275 admissions (R19), and this project's temporal validation depends on them.

**Whole sources.** `inputevents` (20,404 rows in demo v1.0) and `outputevents` (9,362, none of which match)
are not converted, as the project page says [OMOP]. Drug exposures come from prescriptions, so the 35,211
administrations in `emar` are absent too. Of `chartevents`, 153 of 1,317 items reach OMOP, carrying 231,231 of
667,703 rows (34.6%). None of the 401 ICD-9 procedure codes appears, against 305 of 321 ICD-10-PCS codes.
`omr` is missing for another reason: demo v1.0 has no such table. That is a release difference, and the
histories have 3,836 rows from it.

**Lab identity.** 6,208 OMOP lab rows match no demo v1.0 result, and 6,202 of them carry an `itemid` that the
patient never has in demo v1.0. These rows follow a numbering that matches neither published demo release. In
OMOP, 52167 is RDW-SD (1,495 rows); in demo v1.0 and v2.2, 52167 is "PTT mea" and RDW-SD is 52172. Fifteen local
concepts name a different test from the release label of the same `itemid`. All 555 one-to-one matches with
different numbers fit this shift: the OMOP number is the demo v1.0 value of another item at the same moment.
Joining `measurement_source_value` to `d_labitems` from either release mislabels these rows.

**Values beyond a detection limit.** 492 results in the histories take their value from a limit written in the
comment (R21). For 486 of them, OMOP holds the same result without a value. In the other direction, the
conversion reads a number out of 42 texts that MIMIC leaves without one, so "0-2" becomes 0 and ">300" becomes
300.

**Provenance.** No column in the published tables identifies the source row. The ETL builds trace columns, but
they are not in the files. In the histories every one of the 865,650 event rows names its source table. The
168,384 rows from tables with a row identifier also carry it, and 865,351 rows list the rules that placed or
changed them.

## What this means here

The OMOP release could not support this project's question as published. The outcome needs deaths after
discharge, and the temporal validation needs the calendar period. Both are absent. A heart-failure cohort found
through inpatient visit concepts would miss most index admissions, and lab predictors would need the `itemid`
shift fixed first.

## Sources

| Key | Source |
|---|---|
| [OMOP] | Kallfelz, M., Tsvetkova, A., Pollard, T., Kwong, M., Lipori, G., Huser, V., Osborn, J., Hao, S., & Williams, A. (2021). MIMIC-IV demo data in the OMOP Common Data Model (version 0.9). PhysioNet. RRID:SCR_007345. https://doi.org/10.13026/p1f5-7x35 |
| [DEMO1] | Johnson, A., Bulgarelli, L., Pollard, T., Horng, S., Celi, L. A., & Mark, R. (2022). MIMIC-IV Clinical Database Demo (version 1.0). PhysioNet. RRID:SCR_007345. https://doi.org/10.13026/jwtp-v091 |
| [DEMO] | Johnson, A., Bulgarelli, L., Pollard, T., Horng, S., Celi, L. A., & Mark, R. (2023). MIMIC-IV Clinical Database Demo (version 2.2). PhysioNet. RRID:SCR_007345. https://doi.org/10.13026/dp1f-ex47 |
| [ETL] | OHDSI/MIMIC, MIMIC-IV to OMOP CDM conversion, commit 3bea93d (2021-05-17), `etl/etl/cdm_death.sql`, `lk_vis_part_1.sql`, `lk_vis_part_2.sql`, `lk_meas_labevents.sql`, `lk_cond_diagnoses.sql`. https://github.com/OHDSI/MIMIC/tree/3bea93d69dc252a0c04a590f841a417d154941fd |
| [PHYSIONET] | Pollard, T., Moody, B. E., Lehman, L., Gow, B., Fernandes, C., Xie, C., Johnson, A., Mark, R. G., & Heldt, T. (2026). PhysioNet as a global platform for biomedical research. Nature Health. https://doi.org/10.1038/s44360-026-00096-z |

Visit concept names are those of the standard OHDSI vocabulary; the published files include only the local
concepts.
