# MIMIC-IV dataset assessment

**Purpose.** Decide whether to license MIMIC-IV for building reconciled patient-level histories and a
prognostic model, and what the data can and cannot support. This memo uses only public documentation
(PhysioNet project pages, the MIMIC-IV online documentation, the MIMIC-IV data descriptor paper and the
PhysioNet licence and policy pages). No MIMIC-IV data was opened to write it.

**Documentation checked:** 2026-12-13. **Latest full release at that date:** MIMIC-IV v3.1, published
2024-10-11 [MIV]. **Open demo:** MIMIC-IV Clinical Database Demo v2.2, published 2023-01-31 [DEMO].

Citation keys in square brackets refer to the [sources](#sources) at the end. Statements marked
*Assessment* are this memo's own judgement, drawn from the cited facts.

---

## 1. Recommendation

License MIMIC-IV v3.1, subject to the conditions below.

*Assessment.* MIMIC-IV fits a project about reconciling records held at several entity levels into
patient-level histories. It publishes patient, hospitalisation, ward-transfer, ICU-stay and event records
as separate tables from two source systems. Its documentation is candid about where they disagree. It has
linked out-of-hospital death, which supports outcomes beyond discharge. Its main weaknesses for
prognostic work are:

- it covers a single centre;
- follow-up is capped at one year after the last discharge;
- dates are shifted, so calendar time is coarse;
- the population is restricted to people who reached the ED or an ICU.

Each of these can be designed around. None blocks the project.

Conditions:

1. Use v3.1, not v3.0, which had unintended laboratory `itemid` changes [MIV].
2. Develop against the open demo (schema v2.2), which shares the full database's schema [DEMO]. Have the
   code check which version it is given and handle the documented v2.2 → v3.1 differences (section 6).
3. Run all full-data processing on the credentialed user's own machine, and release only aggregate,
   small-cell-suppressed outputs (section 5).
4. Fix the outcome definition, follow-up window and time-zero rules around the censoring and observability
   limits in section 7 before any full-data run.

---

## 2. What the data contains

### Source, population and years

- Deidentified records of patients admitted to the emergency department or an ICU at the Beth Israel
  Deaconess Medical Center (BIDMC), Boston, MA [MIV].
- The master patient list holds every medical record number admitted to an ICU or the ED between
  2008 and 2022. All source tables were filtered to those patients [MIV].
- Patients younger than 18 at their first visit, and people on a known list requiring enhanced
  protection, were excluded [PAPER]. Neonates were removed in v2.0 [MIV].
- No data cleaning was applied, so that the data reflect a real-world clinical dataset. Implausible values
  may be present [MIV].

### Size (v3.0 counts; v3.1 then removed two `subject_id` that were missing from `patients` [MIV])

| Entity | Count | Source |
|---|---|---|
| Unique individuals (`subject_id`) | 364,627 | [MIV] |
| … with at least one hospitalisation | 223,452 | [MIV] |
| … seen only in the ED (verifiable via `transfers`) | 141,175 | [MIV] |
| Hospitalisations (`hadm_id`) | 546,028 | [MIV] |
| ICU stays (`stay_id`) | 94,458, for 65,366 individuals | [MIV] |

### Modules and tables

MIMIC-IV proper has two modules, organised by provenance [MIV]:

- **hosp**: from the hospital-wide EHR [MIV].
  - Demographics: `patients`.
  - Hospitalisations and ward movements: `admissions`, `transfers`.
  - Laboratory: `labevents`, `d_labitems`.
  - Microbiology: `microbiologyevents` (the description also lists `d_micro`, which the release notes say
    was removed in v0.4; see section 4).
  - Provider orders: `poe`, `poe_detail`.
  - Medication administration: `emar`, `emar_detail`.
  - Prescribing: `prescriptions`, `pharmacy`.
  - Billing: `diagnoses_icd`, `d_icd_diagnoses`, `procedures_icd`, `d_icd_procedures`, `hcpcsevents`,
    `d_hcpcs`, `drgcodes`.
  - Online medical record: `omr`.
  - Services: `services`.
  - Providers: `provider`.

  Some hosp tables include data from outside an inpatient stay, such as outpatient or ED laboratory tests
  in `labevents` [MIV].
- **icu**: from the MetaVision ICU clinical information system, as a star schema around `icustays` and
  `d_items` [MIV]. The tables are:
  - `chartevents`, `datetimeevents`, `inputevents`, `ingredientevents`, `outputevents` and
    `procedureevents`;
  - `caregiver`.

  MetaVision was the only ICU information system in use over the collection period [PAPER].

Related data are published as **separate PhysioNet projects**, each with its own DUA, and link to MIMIC-IV
on `subject_id` [MIV][ACCESS]: MIMIC-IV-ED, MIMIC-IV-Note, MIMIC-CXR and MIMIC-IV-ECG. Linking can
introduce selection bias. For example, MIMIC-CXR covers only 2011–2016 and only ED patients [MIV].

`omr` holds outpatient and inpatient blood pressure, height, weight, BMI and eGFR. It often includes a
"baseline" value from before a hospitalisation [MIV][T-omr].

### The demo

- 100 patients, all tables, open access under the Open Data Commons Open Database License v1.0 [DEMO].
- No free-text notes [DEMO].
- The same schema and structure as the equivalent MIMIC-IV version [DEMO].
- Patients were the first 100 `subject_id` with `anchor_year_group` 2011–2013 or 2014–2016 [DEMO].
  `subject_id` is random, so this is a random subset within those groups [DEMO].
- 15.5 MB uncompressed, as RFC 4180 CSV files, with `SHA256SUMS.txt` published alongside [DEMO].

*Assessment.* The demo covers only two of the five year groups. Temporal-validation code can be tested for
shape on the demo, but not for behaviour across all periods.

---

## 3. Scientific value for prognostic modelling

*Assessment, from the cited content:*

- **Outcomes with documented definitions:**
  - in-hospital death: `admissions.deathtime`, `hospital_expire_flag` [T-admissions];
  - death after discharge up to one year: `patients.dod`, from hospital and Massachusetts state records
    [MIV][T-patients];
  - return admissions to BIDMC: repeated `subject_id` in `admissions` [T-admissions];
  - ICU readmission: non-consecutive `stay_id` [MIV].
- **Predictors at several time scales:**
  - laboratory results with specimen grouping, reference ranges and abnormal flags [T-labevents];
  - baseline outpatient vitals and eGFR [T-omr];
  - prescriptions, pharmacy dispensing and barcode-scanned administrations [T-prescriptions][T-emar];
  - billed diagnoses and procedures for comorbidity history [T-diagnoses_icd];
  - service changes [T-services];
  - ICU charted physiology [T-chartevents].
- **Temporal validation:** five three-year `anchor_year_group` bands from 2008–2010 to 2020–2022 [MIV].
- **Comparability:** the PhysioNet page lists 6,103 citing publications as of the check date [MIV]. The
  MIMIC Code Repository publishes shared concept definitions and build scripts [MIV][PAPER]. Cohort sizes
  and definitions can therefore be compared with published work (step 4).

---

## 4. Technical fit

### Keys and entity levels

| Level | Key | Defined in | Notes |
|---|---|---|---|
| Patient | `subject_id` | `patients` (primary key) | An anonymised version of the medical record number [CONCEPTS][T-patients] |
| Hospitalisation | `hadm_id` | `admissions` | Range 2000000–2999999 [T-admissions] |
| Ward stay | `transfer_id` | `transfers` | Generated; a new one each time the tracking system records a move [CONCEPTS]. Event types are `ed`, `admit`, `transfer` and `discharge`. `hadm_id` is nullable, for example for ED-only visits [T-transfers] |
| ICU or ED stay | `stay_id` | `icustays` (and `edstays` in MIMIC-IV-ED) | Derived from `transfers`. Equals the first `transfer_id` of the stay [T-transfers][SCHEMA] |
| Lab result | `labevent_id`, grouped by `specimen_id` | `labevents` | `hadm_id` is nullable [T-labevents] |
| Microbiology | `microevent_id`, `micro_specimen_id` | `microbiologyevents` | [T-micro] |
| Order | `poe_id` = `subject_id-poe_seq` | `poe` | [T-poe] |
| Administration | `emar_id` = `subject_id-emar_seq` | `emar` | Links to `poe_id` and `pharmacy_id` [T-emar] |
| Dispensing | `pharmacy_id` | `pharmacy` | [T-pharmacy] |
| Concept dictionaries | `itemid` | `d_labitems`, `d_items` (ICU `itemid` > 220000) | [T-d_labitems][T-d_items] |

The hospital EHR and the ICU system are not intrinsically linked; `stay_id` has no raw-data counterpart
[T-icustays]. Laboratory values are copied from the laboratory system into `chartevents`. Where the two
disagree, `labevents` is the ground truth [T-chartevents][PAPER].

### Coding systems

- **Diagnoses:** ICD-9-CM and ICD-10-CM, told apart by `icd_version` [T-diagnoses_icd][PAPER].
  - Codes are stored without the decimal point.
  - ICD-9 codes are kept as strings because leading zeros matter [T-d_icd_diagnoses].
  - The dictionaries include every code valid at any point in the collection period [PAPER].
- **Procedures:** ICD-9 and ICD-10 procedure codes, billed by the hospital only. Procedures billed by the
  provider are absent [T-procedures_icd].
- **Billing groups:** DRG (All Payer and Medicare Severity) [PAPER] and HCPCS [T-hcpcsevents].
- **Labs:** local `itemid` defined by (fluid, category, label) [T-d_labitems]. The `loinc_code` column was
  removed in v2.0 after errors were found; LOINC mapping is now kept in the MIMIC Code Repository
  [MIV][T-d_labitems].
- **Drugs:**
  - NDC, GSN and the hospital `formulary_drug_cd` in `prescriptions` [T-prescriptions];
  - free-text medication names in `emar` and `pharmacy` [T-emar][T-pharmacy].

### Time handling

- **Date shifting.** Each patient's dates are moved into 2100–2200 by a single per-patient offset in days
  [MIV]:
  - intervals within a patient are preserved;
  - two patients' calendar dates are not comparable [MIV];
  - the shift also removes seasonality and day of the week [DEMO].
- **Real period.** `patients` gives one `anchor_year` per patient, with its real three-year
  `anchor_year_group`. Each stay must be aligned to the anchor year by its own date [MIV][T-patients].
- **Age.** `anchor_age` is age in the anchor year. Ages over 89 are set to 91 [MIV][T-patients].
- **Resolution.** `*time` columns are to the minute. `*date` columns are day-only, and their 00:00:00 does
  not mean midnight [CONCEPTS].
- **charttime vs storetime.**
  - `charttime` is when an observation was made or charted: the time that best matches the measurement
    [CONCEPTS].
  - `storetime` is when it was validated or recorded, usually later and occasionally earlier [CONCEPTS].
  - For labs, `charttime` is usually specimen acquisition, and `storetime` is when the result became
    available to care providers [T-labevents].
  - For microbiology, `charttime` can be null while `chartdate` is always present, and `storetime` is the
    last update [T-micro].
- **Billing codes.** Diagnoses are assigned on hospital discharge by coders reading signed notes
  [T-diagnoses_icd]. `seq_num` is only an approximate priority [PAPER].
- **Death times.** `deathtime` is in-hospital only and almost always equals `dischtime`, apart from
  occasional typographical discrepancies [T-admissions]. `dod` combines hospital and state records, with
  hospital records taking precedence [MIV].

*Assessment, for prognostic modelling:*

- Predictors must be filtered by when they became available, not only when they were measured. That means
  `storetime` for labs.
- Billing codes of the index admission are not known at admission. They can define the cohort, or serve as
  history from earlier admissions, but they are not admission-time predictors.

### Format and tooling

- **Format:** CSV following RFC 4180 [DEMO][PAPER], distributed as `.csv.gz` [DUCKDB].
- **Official build scripts:** the MIT-LCP mimic-code repository has them for PostgreSQL, MySQL, SQLite,
  BigQuery and DuckDB [LOCAL][MIMICCODE-DIR]. The DuckDB scripts are tested against the 1.4.x LTS line
  (1.4.5) and say they run on Windows through WSL [DUCKDB].

**Database choice for this project: DuckDB 1.4.5.**

*Assessment.*

- DuckDB is an in-process analytical database stored in a single file [DUCKDB]. It needs no server, runs
  the same in GitHub Actions as on the laptop, and reads gzipped CSV directly.
- Its memory use can be capped, which matters on a 12–16 GB laptop shared with other jobs.
- PostgreSQL would add a server to administer and a service container in CI, and nothing in this project
  needs concurrent writes.

### Documentation inconsistencies to resolve on the demo

The demo results for each row are in [the inventory](../reports/demo/inventory.md#7-documentation-claims-checked-on-the-demo).

| Topic | One source says | Another says |
|---|---|---|
| How `stay_id` groups ICU transfers | Ward stays of the same type within 24 h share a `stay_id` [CONCEPTS][T-icustays] | Only *consecutive* ICU transfers are merged; non-consecutive ICU stays keep separate `stay_id`, and investigators handle them [MIV] |
| ICU stays left out of `icustays` | ICU stays with no heart-rate measurement are excluded (~5%) [T-icustays] | Not mentioned on [MIV] |
| Age of the over-89s | Age fixed to 300 [CONCEPTS] (MIMIC-III convention) | `anchor_age` set to 91 [MIV][T-patients] |
| eMAR roll-out | Implemented 2011–2013 [T-emar] | Deployed 2014–2016, all units by 2016 [PAPER] |
| Death follow-up | Up to one year after *hospital* discharge [T-patients][MIV] | Up to one year after hospital *or ED* discharge, from v3.0 [MIV release notes] |
| Latest version | "The latest version of MIMIC-IV is v2.2" [CHANGELOG] | v3.1 is the current release [MIV] |
| `d_micro` table | Listed among the hosp tables in the v3.1 data description [MIV] | Removed in v0.4 per the release notes [MIV]; absent from mimic-code's schema [MIMICCODE-CREATE] |

*Assessment.* The per-table online documentation describes v2.2: its row counts are v2.2's [T-icustays],
and its changelog stops at v2.2 [CHANGELOG]. For v3.x, the PhysioNet release notes are the only
authoritative source of changes.

---

## 5. Governance terms

### Access requirements

1. **PhysioNet credentialing** [MIV][FAQ]. An application reviewed by PhysioNet staff. Students and
   postdocs must name their supervisor as a reference [FAQ][ACCESS].
2. **Training** [MIV][FAQ][CITI]: the CITI "Data or Specimens Only Research" course, under the
   "Massachusetts Institute of Technology Affiliates" affiliation. Upload the completion *report*, not the
   certificate.
3. **Signing the PhysioNet Credentialed Health Data Use Agreement 1.5.0** for MIMIC-IV [MIV]. MIMIC-IV-ED,
   MIMIC-IV-Note, MIMIC-IV-ECG and MIMIC-CXR each need their own DUA [ACCESS].

### What the DUA and licence forbid

- Attempting to identify any individual or institution [DUA].
- Sharing access to the data with anyone else [DUA][LIC]. This includes sharing within a team or class:
  each user needs individual access [FAQ].
- Use for anything other than lawful scientific research [DUA][LIC].
- Sending the data to third-party services. The PhysioNet guidance says the DUA prohibits sharing access
  with third parties, including through APIs or online platforms [LLM]. It also says:
  - MIMIC data must not be stored or retained by third-party LLM services (zero data retention);
  - locally deployed LLMs are strongly recommended;
  - a service whose data handling cannot be fully verified should not be used [LLM][FAQ].
- Publishing individual records, images or notes without patient consent; PhysioNet recommends synthetic
  data or examples already published in the original MIMIC papers [FAQ].

### What the DUA and licence require

- Reasonable care to keep the data physically and electronically secure, and to avoid disclosing identity
  in any publication [DUA].
- Prompt reporting of possibly identifying information to PHI-report@physionet.org [DUA].
- If results are disseminated openly, contributing the code to a repository open to the research
  community [DUA][LIC].
- Keeping human-subjects and HIPAA certification up to date [LIC].
- These obligations continue after the agreement ends [DUA][LIC].

### Derived data and models

- Datasets and models derived from MIMIC are treated as containing sensitive information.
- They may be shared only on PhysioNet, under the same agreement as the source data.
- Projects using the MIMIC name must include "Ext" [MIV].

### Ethics basis

The BIDMC Institutional Review Board granted a waiver of informed consent and approved the data sharing
[MIV].

### How this project complies

*Assessment; design rules, not PhysioNet rules:*

- The AI assistant used to write the code never receives MIMIC-IV data. Development uses the open demo
  and synthetic fixtures.
- The credentialed user runs one command on their own machine. The data path comes from an environment
  variable that is never committed.
- Full runs write only aggregate outputs. Any count below 10 is suppressed, together with any value that
  would allow it to be back-calculated. The user reviews every file before it leaves their machine. The
  threshold of 10 is this project's choice; the PhysioNet pages cited here set no numeric threshold.
- Fitted models are never committed or shared, consistent with the PhysioNet guidance on derived models.
- A pre-commit hook and a CI check refuse data, archive, spreadsheet and model files outside the
  synthetic fixtures folder.
- All analysis code is public, which meets the DUA's code-contribution clause.

---

## 6. Versions and schema differences from the demo (v2.2)

Published versions [MIV]:

| Version | Date |
|---|---|
| 0.3 | 2020-08-13 |
| 0.4 | 2020-08-13 |
| 1.0 | 2021-03-16 |
| 2.0 | 2022-06-12 |
| 2.1 | 2022-11-16 |
| 2.2 | 2023-01-06 |
| 3.0 | 2024-07-23 |
| 3.1 | 2024-10-11 |

The demo is v2.2 [DEMO].

Differences between v2.2 and v3.1, from the release notes [MIV]:

| Change | Version | Effect on this project |
|---|---|---|
| Stays from 2020–2022 added. Patients 299,712 → 364,627, admissions 431,231 → 546,028, ICU stays 73,181 → 94,458 | 3.0 | New `anchor_year_group` value "2020 - 2022"; the demo has none. Year-group handling must accept it |
| Out-of-hospital death available up to 1 year after hospital **or ED** discharge | 3.0 | The follow-up end is defined differently in v2.2 and v3.x. Censoring rules take the version as input |
| `admissions.language` gives a standardised primary language instead of "?" | 3.0 | The language predictor needs version-specific category mapping |
| `admissions.insurance` categories expanded to Medicare, Medicaid, Private, Self-pay, No charge, Other | 3.0 | The insurance predictor needs version-specific category mapping |
| Some `d_labitems`/`labevents` `itemid` changed unintentionally in v3.0, then restored to v2.2 values in v3.1 | 3.0 → 3.1 | Lab `itemid` lists built on the v2.2 demo are valid for v3.1. **v3.0 must be refused** |
| Two `subject_id` present in data tables but missing from `patients` were removed | 3.1 | Foreign keys to `patients` hold in v3.1. The code still checks them |
| Tables modified in 3.1: `d_labitems`, `diagnoses_icd`, `drgcodes`, `labevents`, `microbiologyevents`, `omr`, `transfers`, `icustays` | 3.1 | None beyond the two rows above |

The release notes for 3.0 and 3.1 document **no added, removed or renamed tables or columns**. The changes
are in values and coverage. One column-width change is visible in the MIT-LCP build scripts: commit
b52db56 (2024-08-08) widened `admissions.language` from `VARCHAR(10)` to `VARCHAR(25)` for the standardised
language names [MIMICCODE-CREATE]. DuckDB's `VARCHAR` has no length limit, so the loader is unaffected. *Assessment.* Undocumented differences remain possible, so:

- the code checks every table's header against the expected column list for the declared version before
  loading;
- it reports mismatches by table and column name only, never by value;
- it records the version in every output.

---

## 7. Known limitations

| Limitation | Documentation | *Assessment:* consequence |
|---|---|---|
| Single centre (BIDMC, Boston) | [MIV] | Transportability to other hospitals is untested. Results are internal and temporal validation only |
| Population limited to people who reached the ED or an ICU | [MIV] | Not a general-hospital or general-population sample. Cohort definitions inherit this selection |
| Care at other hospitals not observable | Data were extracted from BIDMC's own systems only [MIV][PAPER] | Readmissions elsewhere are missed, so readmission rates are underestimates. Prior history from other providers is invisible |
| Death follow-up capped at one year after last discharge; later deaths censored | [MIV][T-patients] | Mortality horizons up to one year after a discharge are observable. Longer horizons are not |
| State death linkage is Massachusetts only, by a custom rule-based match on name, date of birth and SSN | [T-patients][MIV][PAPER] | Deaths outside Massachusetts, and missed links, look like survival. Absolute mortality is underestimated |
| Date shifting | [MIV][DEMO] | Calendar effects (season, weekday, exact year) are unavailable. Periods are known only to a three-year band |
| No data cleaning; implausible values present | [MIV] | Range checks and unit harmonisation are part of the build, with counts reported |
| Labs outside the transfers windows lack `hadm_id`; ~98% of time-joinable labs carry it (as of v2.1) | [T-labevents] | Labs are attributed to admissions by time, as a documented rule with counts |
| Organ-donor accounts appear as separate admissions with very short or negative length of stay | [T-admissions] | They are detected and excluded as a reconciliation rule |
| Diagnoses are billing codes, assigned at discharge; `seq_num` is approximate | [T-diagnoses_icd][PAPER] | Comorbidity comes from codes, with known under-coding. There is no admission-time leakage only if index-admission codes are excluded from predictors |
| ICD-9 and ICD-10 both present within the coverage period | [T-diagnoses_icd][PAPER] | Code lists need both versions, and cohort composition can shift at the switch |
| eMAR is not available for all patients (roll-out dates differ between sources) | [T-emar][PAPER] | Administration-based predictors are missing by design in early years. Prescriptions are the consistent source |
| A held-out test set of patients is kept internally by the MIMIC team (removed in v2.1) | [MIV] | The public data is a subset. This does not bias analyses, but published counts from v2.0 or earlier differ |
| Overlap with MIMIC-III for 2008–2012, and identifiers cannot be linked across them | [PAPER] | Do not pool MIMIC-III and MIMIC-IV |

---

## 8. Cost and access time

| Item | Cost | Time | Source |
|---|---|---|---|
| CITI "Data or Specimens Only Research" | Free under the MIT Affiliates affiliation | Self-paced | [FAQ][CITI] |
| PhysioNet credentialing and training-report approval | Free | Typically 1–2 weeks; no expedited review | [FAQ][ACCESS] |
| DUA signature | Free | On signing; cloud access is immediate | [ACCESS] |
| Download from PhysioNet | Free, bandwidth-limited per download | Slow for tens of GB | [FAQ] |
| BigQuery (`physionet-data`) | Queries billed to the user's own GCP project ("mostly trivial") | Immediate after linking | [BQ][FAQ] |
| Google Cloud download | Charged to the user | n/a | [FAQ] |

*Assessment.*

- The binding constraint is credentialing time, not money.
- This project uses a local download into DuckDB rather than BigQuery. Data then stays on the
  credentialed user's own machine, as the zero-retention guidance favours.
- File sizes for v3.1 are shown only to credentialed users. Disk needs are confirmed from the Files listing
  after access is granted.

---

## 9. How this project cites the data

As required on the project pages [MIV][DEMO]:

- Johnson, A., Bulgarelli, L., Pollard, T., Gow, B., Moody, B., Horng, S., Celi, L. A., & Mark, R.
  (2024). MIMIC-IV (version 3.1). PhysioNet. RRID:SCR_007345. https://doi.org/10.13026/kpb9-mt58
- Johnson, A.E.W., Bulgarelli, L., Shen, L. et al. MIMIC-IV, a freely accessible electronic health record
  dataset. Sci Data 10, 1 (2023). https://doi.org/10.1038/s41597-022-01899-x
- Johnson, A., Bulgarelli, L., Pollard, T., Horng, S., Celi, L. A., & Mark, R. (2023). MIMIC-IV Clinical
  Database Demo (version 2.2). PhysioNet. RRID:SCR_007345. https://doi.org/10.13026/dp1f-ex47
- PhysioNet standard citation: Pollard, T., Moody, B. E., Lehman, L., Gow, B., Fernandes, C., Xie, C.,
  Johnson, A., Mark, R. G., & Heldt, T. (2026). PhysioNet as a global platform for biomedical research.
  Nature Health. https://doi.org/10.1038/s44360-026-00096-z

---

## Sources

All accessed 2026-12-13.

| Key | Source |
|---|---|
| [MIV] | PhysioNet, *MIMIC-IV* v3.1 project page: abstract, methods, data description, usage notes, release notes, access, versions. https://physionet.org/content/mimiciv/3.1/ |
| [DEMO] | PhysioNet, *MIMIC-IV Clinical Database Demo* v2.2. https://physionet.org/content/mimic-iv-demo/2.2/ |
| [PAPER] | Johnson AEW et al. MIMIC-IV, a freely accessible electronic health record dataset. *Sci Data* 10, 1 (2023). https://doi.org/10.1038/s41597-022-01899-x |
| [DUA] | PhysioNet Credentialed Health Data Use Agreement 1.5.0 (as shown for MIMIC-IV 3.1). https://physionet.org/content/mimiciv/view-dua/3.1/ |
| [LIC] | PhysioNet Credentialed Health Data License 1.5.0. https://physionet.org/about/licenses/physionet-credentialed-health-data-license-150/ |
| [LLM] | PhysioNet news, *Use of MIMIC Data with Large Language Models and Online Services* (2025-09-24). https://physionet.org/news/post/llm-responsible-use/ |
| [FAQ] | PhysioNet FAQs. https://physionet.org/about/faqs/ |
| [CITI] | PhysioNet, CITI course instructions. https://physionet.org/about/citi-course/ |
| [ACCESS] | MIMIC documentation, *How do I get access to MIMIC?* https://mimic.mit.edu/docs/faq/how-to-get-access.html |
| [LOCAL] | MIMIC documentation, local install. https://mimic.mit.edu/docs/gettingstarted/local/ |
| [BQ] | MIMIC documentation, BigQuery tutorial. https://mimic.mit.edu/docs/iv/tutorials/bigquery.html |
| [CONCEPTS] | MIMIC-IV documentation, core concepts. https://mimic.mit.edu/docs/iv/about/concepts.html |
| [SCHEMA] | MIMIC-IV documentation, schema overview. https://mimic.mit.edu/docs/iv/about/schema-overview.html |
| [CHANGELOG] | MIMIC-IV documentation, changelog. https://mimic.mit.edu/docs/iv/about/changelog.html |
| [T-*table*] | MIMIC-IV documentation, table page, e.g. [T-labevents] = https://mimic.mit.edu/docs/iv/modules/hosp/labevents.html; ICU tables under `/modules/icu/` ([T-icustays], [T-chartevents], [T-d_items]); all others under `/modules/hosp/`, with [T-micro] = `microbiologyevents.html` |
| [DUCKDB] | MIT-LCP mimic-code, DuckDB build README. https://github.com/MIT-LCP/mimic-code/blob/main/mimic-iv/buildmimic/duckdb/README.md |
| [MIMICCODE-DIR] | MIT-LCP mimic-code, `mimic-iv/buildmimic/` directory listing. https://github.com/MIT-LCP/mimic-code/tree/main/mimic-iv/buildmimic |
| [MIMICCODE-CREATE] | MIT-LCP mimic-code, PostgreSQL schema `mimic-iv/buildmimic/postgres/create.sql` at commit e3e0310. https://github.com/MIT-LCP/mimic-code/blob/e3e0310d9ad49dfba7947f630a55e4c7fdfa68f2/mimic-iv/buildmimic/postgres/create.sql |
