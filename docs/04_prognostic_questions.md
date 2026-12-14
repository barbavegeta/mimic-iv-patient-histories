# Three prognostic questions for MIMIC-IV

Each question below fits what MIMIC-IV records well and can be built from the patient histories
(`history.events`, `history.periods`, [reports/demo/histories.md](../reports/demo/histories.md)). Each
gives the cohort and its codes, time zero, the outcome with its observability limits, the likely cohort
size, and the main bias risks.

**Where the cohort sizes come from.** Every size is quoted from a published MIMIC-IV study, never
computed from MIMIC-IV data. Studies differ in version and inclusion rules, so each size is a range to
plan around, not a target. Source keys in brackets refer to the [sources](#sources) at the end; keys
such as [MIV] and [T-patients] refer to the sources of the
[dataset assessment](01_dataset_assessment.md#sources).

## Summary

| | Question | Time zero | Outcome | Published MIMIC-IV cohorts | Main risk |
|---|---|---|---|---|---|
| 1 | 1-year mortality after a heart-failure hospitalisation | Discharge alive | Death within 365 days | 3,235 HFpEF hospitalisations, 1-year mortality 29.2% [SHIN]; 21,031 patients with any HF code [SHAKYA] | Out-of-state deaths missed |
| 2 | 30-day unplanned readmission after discharge | Discharge alive | Unplanned readmission within 30 days | 415,231 adult admissions, 18.0% readmitted [ADISA, preprint]; HF subset 21,031 patients, 19% [SHAKYA] | Readmissions to other hospitals unseen |
| 3 | In-hospital mortality in ICU sepsis | 24 h after ICU admission | Death before hospital discharge | 24,272 Sepsis-3 patients, 15.5% died in hospital [LI] | Sepsis definition depends on ordering habits |

**Recommendation: question 1.**
- It uses the patient histories most fully: earlier admissions, outpatient labs placed by R04, outpatient
  measurements (R13), and billing codes from the index admission, which are available at discharge
  (R14).
- Its outcome is observable by design.
- It is less crowded in the literature than sepsis mortality.

The reasons are set out [after the three questions](#recommendation).

---

## 1. One-year mortality after a heart-failure hospitalisation

**Question.** At discharge from a hospitalisation for heart failure, what is the patient's risk of
dying from any cause within one year?

**Cohort.**
- Adults (age at admission ≥ 18, R18) with a hospital admission whose *principal* diagnosis
  (`diagnoses_icd.seq_num = 1`) is heart failure, discharged alive.
- Administrative accounts excluded (R02).
- One index admission per patient: the first qualifying one. Later admissions remain part of the
  patient's history and outcome window.

Codes (principal position):

| Category | ICD-10-CM | ICD-9-CM (same title) |
|---|---|---|
| Heart failure | I50.1–I50.4, I50.8–I50.9 (all of I50) | 428.x |
| Hypertensive heart disease with heart failure | I11.0 | 402.01, 402.11, 402.91 |
| Hypertensive heart and chronic kidney disease with heart failure | I13.0, I13.2 | 404.01, 404.03, 404.11, 404.13, 404.91, 404.93 |
| Rheumatic heart failure | I09.81 | 398.91 |

The ICD-10-CM set is the Healthy People 2030 definition of a heart-failure hospitalisation (principal
diagnosis, adults) [HP2030]; its predecessor used ICD-9-CM 428 [HP2030]. The ICD-9-CM codes are those
with the same titles in `d_icd_diagnoses`, checked on the open demo dictionary.

**Time zero.** The index discharge (`dischtime`). Predictors may use only what was available by then
(R14):
- the index admission's labs, vitals, medications and billing codes;
- all earlier admissions;
- outpatient labs and outpatient measurements from before admission.

**Outcome.** Death from any cause within 365 days after discharge (R16: in-hospital `deathtime` at a
later admission, else `patients.dod`).

Observability:
- *Observed by design.* Deaths are captured up to one year after a patient's *last* discharge [MIV].
  The last discharge is never earlier than the index discharge, so every death within 365 days of the
  index discharge falls inside the observed window (R17).
- *Missed.* Date of death comes from hospital records and Massachusetts state records linked by name,
  date of birth and social security number [MIV]. Deaths outside Massachusetts, and failed links, look
  like survival, so mortality is underestimated.
- *Date only.* Out-of-hospital death has day resolution (R15); this is harmless at a 365-day horizon.

**Likely cohort size (published).** No published MIMIC-IV count matches this exact definition. The
nearest are:

| Study | Cohort | Size | Outcome |
|---|---|---|---|
| [SHIN] | Primary diagnosis of HFpEF only, adults, 2008–2019 | 3,235 hospitalisations | 1-year mortality 29.2% |
| [WANG] | ICU patients with any HF code (428*, I50*), v3.1 | 8,960 patients | 1-year mortality |
| [SHAKYA] | Any heart-failure code, v2.2 | 21,031 patients | 30-day readmission |

All heart-failure types as principal diagnosis, first admission per patient, in v3.1 (2008–2022),
should fall between these: a few thousand to about ten thousand patients. At a 1-year mortality near
30%, that gives roughly 1,000–3,000 deaths, enough for a pre-specified model with a modest number of
predictors (the analysis plan sizes this formally).

**Main bias risks.**
- **Outcome misclassification.** Deaths outside Massachusetts or missed by the linkage count as
  survivors. The miss rate may differ by residence or insurance.
- **Selection.** MIMIC-IV holds only patients seen in the ED or an ICU [MIV]. Heart-failure admissions
  that never passed through either are absent, which is probably few, as most arrive through the ED.
- **Coding.** Principal-diagnosis coding and the ICD-9 to ICD-10 switch change case mix across years.
  HF type (preserved or reduced ejection fraction) is often unspecified (I50.9, 428.0), and ejection
  fraction is not a structured field.
- **Discharge to hospice.** These patients have very high mortality and different goals of care.
  Excluding them or keeping them with an indicator changes the model; the analysis plan must choose.
- **Time drift.** The data span 2008–2022 and include the COVID-19 years. Validation by period must
  use the approximate real-year ranges (R19), not shifted dates.
- **Informative measurement.** NT-proBNP and other tests are ordered selectively, so whether a test
  was done carries information.

---

## 2. Thirty-day unplanned readmission after discharge

**Question.** At discharge from a hospital admission, what is the risk of an unplanned readmission
within 30 days?

**Cohort.**
- Adult admissions (R18) discharged alive.
- Excluded:
  - administrative accounts (R02);
  - discharge to hospice (`discharge_location = 'HOSPICE'`);
  - discharge against medical advice (`'AGAINST ADVICE'`);
  - transfer to another acute hospital (`'ACUTE HOSPITAL'`).
- Every eligible admission is an index admission. Patients are kept whole within one data split.
- No diagnosis codes define the cohort; a heart-failure-only variant would reuse the codes of
  question 1.

**Time zero.** Discharge of the index admission.

**Outcome.** The next admission starting within 30 days of discharge whose `admission_type` is not
`ELECTIVE` or `SURGICAL SAME DAY ADMISSION`. This approximates "unplanned": MIMIC-IV has no planned-
readmission flag. Death within 30 days before any readmission is a competing event; the analysis plan
chooses between a composite outcome and a competing-risks analysis.

Observability:
- *Not seen.* Readmissions to any other hospital: MIMIC-IV covers one hospital [MIV]. This
  under-ascertainment cannot be measured from the data.
- *Seen.* Deaths within 30 days are captured (R17).

**Likely cohort size (published).**

| Study | Cohort | Size | 30-day readmission |
|---|---|---|---|
| [ADISA], preprint, not peer reviewed | Adults, stay ≥ 1 day, in-hospital deaths excluded, v2.2 | 415,231 admissions | 18.0%, unplanned |
| [SHAKYA], peer reviewed | Heart-failure patients, v2.2 | 21,031 patients | 19% (any readmission) |

v3.1 adds 2020–2022. The exclusions above remove a small share.

**Main bias risks.**
- **Outcome under-ascertainment.** Patients readmitted elsewhere count as not readmitted, plausibly
  differently by distance from the hospital, insurance and discharge destination.
- **Planned vs unplanned.** Using `admission_type` misclassifies some planned admissions in both
  directions. Observation stays (`EU OBSERVATION`, `OBSERVATION ADMIT`) need a rule: count them as
  readmissions or not.
- **Leakage across splits.** The same patient contributes many admissions; splitting by admission
  rather than by patient inflates performance.
- **False chronology.** Dates are shifted per patient, so a "chronological" split on shifted dates
  (as in [ADISA]) does not separate real periods. Temporal validation must use R19.
- **Competing risk.** Patients who die soon after discharge cannot be readmitted. Ignoring this makes
  sicker patients look low-risk.
- **Missing discharge destination.** `discharge_location` is empty for some admissions, so the
  exclusions above cannot be applied to them.

---

## 3. In-hospital mortality in adults with sepsis in the ICU

**Question.** Twenty-four hours after ICU admission, what is the risk that an adult with sepsis dies
before leaving hospital?

**Cohort.**
- Adults (R18) at their first ICU stay, staying at least 24 h, who meet Sepsis-3 at ICU admission:
  suspected infection and SOFA ≥ 2.
  - *Suspected infection:* an antibiotic in `prescriptions` together with a culture in
    `microbiologyevents`, inside the Sepsis-3 time windows.
  - *SOFA:* from labs, vitals, vasopressors, ventilation, GCS and urine output.
- MIT-LCP mimic-code publishes this definition for DuckDB (`concepts_duckdb/sepsis/sepsis3.sql`,
  `suspicion_of_infection.sql`) [MIMICCODE-SEPSIS]. The project already pins that repository.
- Sensitivity cohort from explicit sepsis codes, in any position: ICD-10-CM A40.x, A41.x, R65.20,
  R65.21; ICD-9-CM 995.91, 995.92, 785.52. These codes are known to miss many cases.

**Time zero.** ICU admission (`intime`) + 24 h. Predictors use the first 24 h of the stay and
everything earlier. Patients who die or leave the ICU before 24 h are outside the cohort, as in [LI].

**Outcome.** Death before hospital discharge (`admissions.deathtime`). This is fully observed within
the hospital. Death within 30 days of ICU admission, which is also observable (R17), is the planned
sensitivity outcome. It removes the dependence on when patients are discharged.

**Likely cohort size (published).** [LI] (v2.1, Sepsis-3 with SOFA ≥ 2 at any time in the
hospitalisation, adults, first ICU stay ≥ 24 h, 2008–2019): 24,272 patients, 15.5% in-hospital mortality, with temporal validation on 2017–2019.
v3.1 adds 2020–2022.

**Main bias risks.**
- **Definition depends on practice.** Suspected infection is inferred from antibiotic and culture
  orders, which change over time and between units.
- **Measurement.** SOFA treats unmeasured components as normal, and how often patients are measured
  follows how sick they look.
- **Treatment limitation.** Code status and comfort care shape mortality. The model predicts death
  under the care given, not the patient's underlying risk.
- **Discharge practice.** In-hospital mortality depends on discharge practice: discharge to hospice
  converts deaths into survivors. The 30-day outcome guards against this.
- **Crowded field.** The literature is crowded, so the contribution would rest on the history-based
  predictors and the temporal validation, not the question.

---

## Recommendation

Question 1, for these reasons:
1. **The outcome matches the data's design.** MIMIC-IV observes death for exactly one year after the
   last discharge, so 1-year mortality from an index discharge is never cut short. Question 2's outcome
   is partly invisible (other hospitals). Question 3's in-hospital outcome depends on discharge
   practice.
2. **It uses the reconciliation work.** Prior admissions, ED visits, outpatient labs attached by time
   (R04), outpatient weight and blood pressure (R13), and billing codes available at discharge (R14)
   are all legitimate predictors at time zero.
3. **It is the right size for a pre-specified model** and has a published external reference point
   [SHIN] for calibration of expectations.
4. **It supports the temporal validation the plan needs.** v3.1's 2020–2022 group gives a later
   period for testing, as [WANG] did.

## Sources

| Key | Source |
|---|---|
| [SHIN] | Shin I, Bhatt N, Alashi A, Kandala K, Murugiah K. Predicting 30-day and 1-year mortality in heart failure with preserved ejection fraction (HFpEF). *PLOS ONE* 2025. https://doi.org/10.1371/journal.pone.0336809 |
| [WANG] | Wang J, Kang Q, Tian S, Zhang S, Wang K, Feng G. Development, validation, and deployment of a time-dependent machine learning model for predicting one-year mortality risk in critically ill patients with heart failure. *Bioengineering* 2025;12(5):511. https://doi.org/10.3390/bioengineering12050511 |
| [SHAKYA] | Shakya P, Khaneja A, Wagholikar KB. Predicting 30-days hospital readmission for patients with heart failure using electronic health record embeddings: comparative evaluation. *JMIR Med Inform* 2025. https://doi.org/10.2196/73020 |
| [ADISA] | Adisa IT. An integrated framework for explainable, fair, and observable hospital readmission prediction: development and validation on MIMIC-IV. arXiv:2604.22535 (2026), preprint, not peer reviewed. https://arxiv.org/abs/2604.22535 |
| [LI] | Li S, Dou R, Song X, Lui KY, Xu J, Guo Z, Hu X, Guan X, Cai C. Developing an interpretable machine learning model to predict in-hospital mortality in sepsis patients: a retrospective temporal validation study. *J Clin Med* 2023;12(3):915. https://doi.org/10.3390/jcm12030915 |
| [HP2030] | Healthy People 2030, HDS-09 *Reduce hospitalizations for heart failure in adults*, data methodology. https://odphp.health.gov/healthypeople/objectives-and-data/browse-objectives/heart-disease-and-stroke/reduce-heart-failure-hospitalizations-adults-hds-09/data-methodology |
| [MIMICCODE-SEPSIS] | MIT-LCP mimic-code, `mimic-iv/concepts_duckdb/sepsis/` at commit e3e0310. https://github.com/MIT-LCP/mimic-code/tree/e3e0310d9ad49dfba7947f630a55e4c7fdfa68f2/mimic-iv/concepts_duckdb/sepsis |
