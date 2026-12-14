# Analysis plan: one-year mortality after a heart-failure hospitalisation

Plan version 1, frozen on 2026-12-14, before any run on the full MIMIC-IV data.

This document and its machine-readable part,
[`analysis_plan.yaml`](../src/mimic_histories/resources/analysis_plan.yaml), are frozen together. Their
SHA-256 sums are in [`05_analysis_plan.sha256`](05_analysis_plan.sha256). The analysis code reads only the
YAML file, and `mimic_histories.plan.load_plan()` stops it if either file differs from its frozen sum.
Later changes are recorded as dated amendments (section 16); the frozen files are never edited.

The question was chosen from the three in [04_prognostic_questions.md](04_prognostic_questions.md).
Reporting will follow TRIPOD+AI [TRIPOD-AI]. Rule ids R01 to R20 refer to the
[rules table](../reports/demo/rules.md). R21 is new and is specified in section 6.3. Source keys in
brackets refer to the [sources](#sources) at the end; [MIV] and the [T-*table*] keys are those of the
[dataset assessment](01_dataset_assessment.md#sources).

## Contents

1. [Question and design](#1-question-and-design)
2. [Data](#2-data)
3. [Cohort](#3-cohort)
4. [Time zero and outcome](#4-time-zero-and-outcome)
5. [Temporal validation periods](#5-temporal-validation-periods)
6. [Predictors](#6-predictors)
7. [Missing data and preprocessing](#7-missing-data-and-preprocessing)
8. [Sample size](#8-sample-size)
9. [Models](#9-models)
10. [Validation](#10-validation)
11. [Performance measures](#11-performance-measures)
12. [Predictor value and horizons](#12-predictor-value-and-horizons)
13. [Subgroup checks](#13-subgroup-checks)
14. [Sensitivity analyses](#14-sensitivity-analyses)
15. [Outputs and disclosure control](#15-outputs-and-disclosure-control)
16. [Amendments](#16-amendments)

---

## 1. Question and design

**Question.** At discharge from a hospitalisation with a principal diagnosis of heart failure, what is the
patient's risk of death from any cause within 365 days?

**Intended use, as this plan assumes it.** A risk estimate on the day of discharge, to help decide who is
offered a palliative-care assessment or closer follow-up. The model is meant for risk stratification.
Its predictors are markers of risk, and no causal reading of them is intended.

**Design.** A retrospective cohort built from the patient histories (`history.events`,
`history.periods`). Models are developed on the earlier years and tested unchanged on the later years
(temporal validation), with bootstrap optimism correction inside the development years. Two model types
use the same candidate predictors: a logistic regression and gradient-boosted trees.

## 2. Data

| MIMIC-IV version | Role | Coverage |
|---|---|---|
| 3.1 | Full analysis, both temporal splits | 2008–2022 |
| 2.2 | Secondary temporal split only | 2008–2019 |
| demo 2.2 | Development and shape tests only; no result is interpreted | 2 of the anchor year groups |
| 3.0 | Refused by the code (lab `itemid` changes, corrected in 3.1 [MIV]) | |

Every variable comes from `history.events` and `history.periods`
([histories.md](../reports/demo/histories.md)). Where a field is not carried into the histories
(prescription route, lab comments), the code follows the event's `source_key` back to its source row.

## 3. Cohort

**Index admissions.** Admissions whose principal diagnosis (`diagnoses_icd.seq_num = 1`) is a
heart-failure code. The ICD-10-CM set is the Healthy People 2030 definition of a heart-failure
hospitalisation [HP2030]; the ICD-9-CM codes have the same titles in `d_icd_diagnoses`.

| Category | ICD-10-CM | ICD-9-CM |
|---|---|---|
| Heart failure | I50 (all) | 428 (all) |
| Hypertensive heart disease with heart failure | I11.0 | 402.01, 402.11, 402.91 |
| Hypertensive heart and chronic kidney disease with heart failure | I13.0, I13.2 | 404.01, 404.03, 404.11, 404.13, 404.91, 404.93 |
| Rheumatic heart failure | I09.81 | 398.91 |

**Selection steps.** Applied in this order. Each step is one row of the cohort flow diagram.

| Step | Rule |
|---|---|
| principal_hf | Admission with a heart-failure code at `seq_num` 1 |
| adult | Age at admission 18 or more (R18) |
| not_administrative | Not an excluded admission (R02) |
| discharged_alive | `deathtime` is empty and `discharge_location` is not `DIED` |
| not_hospice | `discharge_location` is not `HOSPICE` |
| not_acute_transfer | `discharge_location` is not `ACUTE HOSPITAL` |
| no_death_before_discharge | No death (R16) dated before the discharge date |
| earliest_per_patient | The earliest remaining admission of each patient (by `admittime`, then `hadm_id`) |
| in_a_split_period | The index period (section 5) falls inside the split's years |

Reasons for the choices:

- **Hospice discharges are excluded.** These patients are expected to die soon, and their care already
  aims at comfort. A discharge-time risk estimate changes little for them. Sensitivity
  analysis S2 keeps them.
- **Transfers to another acute hospital are excluded.** Care continues at a hospital that MIMIC-IV cannot
  see [MIV], so the discharge is not the end of the hospital episode and time zero would be wrong.
- **Discharges against medical advice are kept**, in the `other_unknown` destination.
- **Observation stays are kept.** Admission type is a tier 2 predictor, and S3 restricts the cohort to
  stays of 24 hours or longer.
- **One index admission per patient**, the earliest eligible one. A heart-failure admission removed by a
  step (for example a transfer) stays in the patient's history and counts towards
  `prior_hf_admission`. "Earliest" means the earliest seen at this hospital since 2008. Care before
  2008 or at other hospitals is unobserved.

## 4. Time zero and outcome

**Time zero** is `admissions.dischtime` of the index admission. A predictor may use only what was
available by then (section 6.1).

**Outcome.** Death from any cause within 365 days of time zero. The death is the one rule R16 keeps: the
`deathtime` of a later admission when the patient died in hospital, otherwise `patients.dod`.

- A death known to the minute counts when `death_time - time_zero` is at most 365 days.
- A death known to the day (`dod`, R15) counts when `death_date - date(time_zero)` is at most 365 days.
  A `dod` on the discharge date counts as day 0.

**Observability.**

- *Observed by design.* Out-of-hospital death is recorded up to one year after a patient's last discharge
  [MIV]. The last discharge is never earlier than the index discharge, so the whole 365-day window is
  observed for every patient (R17).
- *Missed.* Dates of death come from hospital records and Massachusetts state records linked by name,
  date of birth and social security number [MIV]. Deaths outside Massachusetts, and failed links, look
  like survival. Absolute risk is therefore underestimated by an amount the data cannot show.

**Follow-up check.** Before any model is fitted, the code confirms that every index patient has an R17
follow-up end at or after time zero + 365 days, or a death within 365 days. If any patient fails, the
run stops.

**Intervals for the horizon analysis** (section 12). A death at day *d* after time zero (a fraction of a
day for deaths known to the minute) falls in days 0–30 when *d* ≤ 30, in days 31–90 when 30 < *d* ≤ 90,
and in days 91–365 when 90 < *d* ≤ 365.

## 5. Temporal validation periods

Dates in MIMIC-IV are shifted per patient, and only the three-year `anchor_year_group` is real
[T-patients]. Rule R19 gives every admission an approximate real-year range: the patient's anchor year
group moved by the number of shifted years between `anchor_year` and the admission. The range is three
years wide.

**Period of an index admission.** The R19 range is clipped to the version's coverage years, and the
period is the floor of the clipped range's midpoint. For example, an admission two shifted years after
the anchor year of a patient in group 2017–2019 has the range 2019–2021 and the period 2020.

| Split | Versions | Development | Temporal test |
|---|---|---|---|
| Primary | 3.1 | 2008–2019 | 2020–2022 |
| Secondary (S4) | 3.1 and 2.2 | 2008–2016 | 2017–2019 |

- The primary test uses the latest years, the closest to the period in which a model would be used. It
  includes the COVID-19 years, so the secondary split gives a test before them as well.
- Each patient has one index admission and so belongs to one side of a split only.
- The temporal test needs at least 100 events and 100 non-events [COLLINS-VAL]. When the primary test
  falls short, the secondary split becomes the reported temporal validation.
- On version 2.2 only the secondary split runs.

## 6. Predictors

### 6.1 Look-back windows

| Window | From | To |
|---|---|---|
| index | Care start of the index admission (R01, includes its ED time) | Time zero |
| prior_year | Index care start minus 365 days | Index care start |
| all_history | The patient's first record | Index care start |
| all_history_and_index | The patient's first record | Time zero |
| last_24h | Time zero minus 24 hours | Time zero |

An event is used only when its `available_time` is at or before time zero (R14, R15). Lab results count
from the time they were stored, so a result returned after discharge is not used. Billing codes of the
index admission become available at discharge (R14). Coders assign them at discharge from the signed
notes [T-diagnoses_icd], so they may not be ready at the moment the patient leaves; S1 repeats the
analysis without them.

Outpatient labs taken up to 24 hours before the admission are flagged by R04 and never attached to it.
They count as prior-year outpatient labs, not as index labs.

### 6.2 Codes

**Comorbidities.** Diagnosis codes in any position, on the index admission and every earlier admission.
The code lists are those of the Charlson comorbidity concept in MIT-LCP mimic-code at the pinned commit
[MIMICCODE-CHARLSON], which implements the ICD-9-CM and ICD-10 coding algorithms of Quan et al. [QUAN].
The YAML file holds every list. Diabetes joins the two diabetes conditions, and liver disease joins mild
and severe liver disease. Malignancy excludes patients with metastatic solid tumour, who form their own
predictor. Atrial fibrillation or flutter is added: ICD-10-CM I48, ICD-9-CM 427.31 and 427.32.

**Heart-failure type**, from index-admission codes in any position:

| Type | ICD-10-CM | ICD-9-CM |
|---|---|---|
| reduced | I50.2x (systolic), I50.4x (combined) | 428.2x, 428.4x |
| preserved | I50.3x (diastolic) | 428.3x |
| unspecified (reference) | none of the above | none of the above |

A patient with codes of both kinds is classed as reduced. Ejection fraction is not a structured field, so
the type comes from codes alone, and many admissions carry only an unspecified code.

**Prior heart-failure admission.** An earlier admission with a cohort heart-failure code in any position.

### 6.3 Laboratory results

The last result in the index window: latest `event_time`, then latest `available_time`. Values are in the
canonical unit (R11), and results flagged `unit_unresolved` count as missing. A concept is matched on its
`d_labitems` label, fluid and category, so it picks up every item with those three values in any
version. Blood-gas items are never used.

| Predictor | Label | Fluid | Category | Unit | Item ids in the demo dictionary |
|---|---|---|---|---|---|
| sodium | Sodium | Blood | Chemistry | mEq/L | 50983, 52623 |
| urea_nitrogen | Urea Nitrogen | Blood | Chemistry | mg/dL | 51006, 52647 |
| creatinine | Creatinine | Blood | Chemistry | mg/dL | 50912, 52546 |
| hemoglobin | Hemoglobin | Blood | Hematology | g/dL | 51222 |
| rdw | RDW | Blood | Hematology | % | 51277 |
| albumin | Albumin | Blood | Chemistry | g/dL | 50862, 53085 |
| ntprobnp | NTproBNP | Blood | Chemistry | pg/mL | 50963 |
| troponin_t | Troponin T | Blood | Chemistry | ng/mL | 51003 |

**R21, results recorded only in the comments.** On the demo, 145 of the 278 troponin T results have no
value and read "<0.01" in `labevents.comments`. One NT-proBNP result reads "GREATER THAN 70000". Read as
missing, a result below the detection limit would be treated like a test never done. R21 sets a value
when `valuenum` is empty and the comment starts with a limit:

- "<" or "LESS THAN" followed by a number *x* gives *x* / 2;
- ">" or "GREATER THAN" followed by *x* gives *x*.

R21 is built in step 6 as a tested rule with synthetic edge cases. Its counts join the rules table, and
every value it sets carries R21 in its provenance.

### 6.4 Outpatient measurements

From OMR (R13): the latest body-mass index and the latest systolic blood pressure in the prior-year
window. Values R13 marks implausible count as missing. OMR holds measurements from this hospital's
outpatient visits, so these values are likely to exist only for patients seen in its clinics.

### 6.5 Medicines

The `prescriptions` table holds orders written during the admission. Orders active in the last 24 hours
before discharge serve as a proxy for the medicines a patient leaves with: `starttime` at or before time
zero and `stoptime` (or time zero, when empty) at or after time zero minus 24 hours. Only oral or enteral
routes count, so an intravenous dose given for an acute problem is ignored. Drug names are matched as
case-insensitive substrings; the demo uses generic names.

| Class | Generic names |
|---|---|
| beta_blocker | metoprolol, carvedilol, bisoprolol, atenolol, nebivolol, labetalol, propranolol, nadolol |
| ras_inhibitor | ACE inhibitors (lisinopril, enalapril, captopril, ramipril, quinapril, benazepril, fosinopril, trandolapril, moexipril, perindopril), angiotensin receptor blockers (losartan, valsartan, irbesartan, candesartan, olmesartan, telmisartan, azilsartan, eprosartan), sacubitril |
| mra | spironolactone, eplerenone |
| loop_diuretic | furosemide, torsemide, bumetanide, ethacrynic acid |

### 6.6 Categories

| Variable | Levels (first is the reference) |
|---|---|
| discharge_destination | home; home_services (`HOME HEALTH CARE`); facility (skilled nursing, rehabilitation, long-term acute care, assisted living, psychiatric and other facilities); other_unknown (against advice, empty, any other value) |
| admission_type_group | emergency (`EW EMER.`, `DIRECT EMER.`, `URGENT`); observation (the four observation types); elective (`ELECTIVE`, `SURGICAL SAME DAY ADMISSION`) |
| insurance_group | Medicare; Medicaid; Other (R20, the same in every version) |
| race_group | Subgroup checks only, never a predictor: White, Black, Hispanic or Latino, Asian, Other, Unknown |

A value the YAML file does not list goes to the last level of its variable, and the run counts such
values without listing them.

### 6.7 Candidate predictors

Predictors are grouped in two tiers, fixed before any data were seen. Tier 1 is the set this plan treats
as essential: age, sex, the index stay and its discharge destination, recent admissions, five
comorbidities and the routine heart-failure labs. Tier 2 adds the remaining history, codes, labs,
outpatient measurements and medicines. Section 8 decides which tiers enter the models. No predictor is
selected or dropped on the basis of its association with the outcome.

| Predictor | Tier | Parameters | Definition | Window | Transform | Missing |
|---|---|---|---|---|---|---|
| age | 1 | 2 | Age at admission (R18); "over 89" set to 90 | index | spline | none |
| sex | 1 | 1 | `patients.gender` | index | binary | none |
| length_of_stay | 1 | 1 | Days from `admittime` to `dischtime` | index | log(1 + x) | none |
| icu_during_index | 1 | 1 | An ICU stay within the index admission | index | binary | absent = no |
| discharge_destination | 1 | 3 | Section 6.6 | index | categorical | own level |
| prior_admissions_365d | 1 | 1 | Admissions starting in the window, capped at 5 | prior_year | linear | absent = 0 |
| renal_disease | 1 | 1 | Section 6.2 | all_history_and_index | binary | absent = no |
| chronic_pulmonary_disease | 1 | 1 | Section 6.2 | all_history_and_index | binary | absent = no |
| dementia | 1 | 1 | Section 6.2 | all_history_and_index | binary | absent = no |
| malignancy | 1 | 1 | Section 6.2, without metastases | all_history_and_index | binary | absent = no |
| metastatic_solid_tumour | 1 | 1 | Section 6.2 | all_history_and_index | binary | absent = no |
| sodium | 1 | 2 | Section 6.3 | index | spline | median |
| urea_nitrogen | 1 | 1 | Section 6.3 | index | log | median |
| hemoglobin | 1 | 1 | Section 6.3 | index | linear | median |
| ntprobnp | 1 | 2 | Section 6.3 | index | log | median + indicator |
| insurance_group | 2 | 2 | Section 6.6 | index | categorical | own level |
| admission_type_group | 2 | 2 | Section 6.6 | index | categorical | own level |
| prior_ed_visits_365d | 2 | 1 | ED visits without admission starting in the window, capped at 5 | prior_year | linear | absent = 0 |
| prior_hf_admission | 2 | 1 | Section 6.2 | all_history | binary | absent = no |
| outpatient_lab_days_365d | 2 | 1 | Distinct dates with outpatient lab results (R04) | prior_year | log(1 + x) | absent = 0 |
| myocardial_infarction | 2 | 1 | Section 6.2 | all_history_and_index | binary | absent = no |
| cerebrovascular_disease | 2 | 1 | Section 6.2 | all_history_and_index | binary | absent = no |
| diabetes | 2 | 1 | Section 6.2 | all_history_and_index | binary | absent = no |
| liver_disease | 2 | 1 | Section 6.2 | all_history_and_index | binary | absent = no |
| atrial_fibrillation | 2 | 1 | Section 6.2 | all_history_and_index | binary | absent = no |
| peripheral_vascular_disease | 2 | 1 | Section 6.2 | all_history_and_index | binary | absent = no |
| hf_type | 2 | 2 | Section 6.2 | index | categorical | own level |
| creatinine | 2 | 1 | Section 6.3 | index | log | median |
| rdw | 2 | 1 | Section 6.3 | index | linear | median |
| albumin | 2 | 2 | Section 6.3 | index | linear | median + indicator |
| troponin_t | 2 | 2 | Section 6.3 | index | log | median + indicator |
| bmi | 2 | 2 | Section 6.4 | prior_year | linear | median + indicator |
| systolic_bp | 2 | 2 | Section 6.4 | prior_year | linear | median + indicator |
| beta_blocker | 2 | 1 | Section 6.5 | last_24h | binary | absent = no |
| ras_inhibitor | 2 | 1 | Section 6.5 | last_24h | binary | absent = no |
| mra | 2 | 1 | Section 6.5 | last_24h | binary | absent = no |
| loop_diuretic | 2 | 1 | Section 6.5 | last_24h | binary | absent = no |

Tier 1 has 20 parameters and tiers 1 and 2 together have 49. "Spline" is a restricted cubic spline with
knots at the 10th, 50th and 90th percentiles of the development data. Missing-indicator parameters are
counted in the table.

## 7. Missing data and preprocessing

| Kind | Handling in the logistic model | Handling in gradient boosting |
|---|---|---|
| Codes, medicines, counts | No record means no (or 0) | The same |
| Categorical fields | An explicit level for empty or unknown values | The same |
| Labs measured in nearly every admission (sodium, urea nitrogen, creatinine, haemoglobin, RDW) | Development median | Left missing (native handling) |
| Selectively measured values (NT-proBNP, albumin, troponin T, BMI, systolic blood pressure) | Development median plus a missing indicator | Left missing (native handling) |

Whether a test was ordered carries information about the patient, and the same ordering habits apply
when the model is used. For prediction, keeping that information with missing indicators is appropriate
when missingness arises the same way at development and at use [SPERRIN]. The predictors that receive an
indicator were chosen in advance from how they are collected, not from observed missingness. S5 drops the
indicators.

Preprocessing is estimated on the development data only and applied unchanged to the test data. Inside
every bootstrap replicate it is estimated again on that replicate. It consists of the transforms in
section 6.7, winsorising each continuous predictor at its 1st and 99th percentiles after the transform,
the spline knots, and the medians used for imputation. The share of missing values of every predictor is
reported by split period.

## 8. Sample size

The minimum development size for each tier set follows the three criteria of Riley et al. for a binary
outcome [RILEY-SS]: expected uniform shrinkage of at least 0.9; an absolute difference of at most 0.05
between the apparent and adjusted Nagelkerke R²; and the overall risk estimated within ±0.05. The
anticipated Cox-Snell R² comes from an anticipated C-statistic, as in Riley, Van Calster and Collins
[RILEY-C]: the linear predictor is taken as normal with equal variances in patients who die and those who
survive. Their note simulates a large data set; `mimic_histories.plan.r2_cs_from_c` integrates the same
model numerically.

Anticipated values: a prevalence of 0.29, the 1-year mortality of the nearest published MIMIC-IV cohort
[SHIN], and 0.25 as a lower value; C-statistics of 0.70, 0.75 and 0.80. The table comes from
`mimic_histories.plan.anticipated_sample_sizes`.

| Tiers | Parameters | Prevalence | C | Cox-Snell R² | Criterion 1 | Criterion 2 | Criterion 3 | Minimum n | Events |
|---|---|---|---|---|---|---|---|---|---|
| 1 | 20 | 0.25 | 0.70 | 0.0933 | 1,828 | 554 | 289 | 1,828 | 457 |
| 1 | 20 | 0.25 | 0.75 | 0.1451 | 1,138 | 538 | 289 | 1,138 | 285 |
| 1 | 20 | 0.25 | 0.80 | 0.2080 | 761 | 518 | 289 | 761 | 191 |
| 1 | 20 | 0.29 | 0.70 | 0.1016 | 1,671 | 532 | 317 | 1,671 | 485 |
| 1 | 20 | 0.29 | 0.75 | 0.1572 | 1,042 | 515 | 317 | 1,042 | 303 |
| 1 | 20 | 0.29 | 0.80 | 0.2242 | 699 | 494 | 317 | 699 | 203 |
| 1 + 2 | 49 | 0.25 | 0.70 | 0.0933 | 4,477 | 1,358 | 289 | 4,477 | 1,120 |
| 1 + 2 | 49 | 0.25 | 0.75 | 0.1451 | 2,787 | 1,318 | 289 | 2,787 | 697 |
| 1 + 2 | 49 | 0.25 | 0.80 | 0.2080 | 1,865 | 1,268 | 289 | 1,865 | 467 |
| 1 + 2 | 49 | 0.29 | 0.70 | 0.1016 | 4,092 | 1,302 | 317 | 4,092 | 1,187 |
| 1 + 2 | 49 | 0.29 | 0.75 | 0.1572 | 2,552 | 1,261 | 317 | 2,552 | 741 |
| 1 + 2 | 49 | 0.29 | 0.80 | 0.2242 | 1,711 | 1,210 | 317 | 1,711 | 497 |

**Rule.** At run time the minimum is computed again with the observed development prevalence and an
anticipated C-statistic of 0.70, the most demanding value in the table. Both models use tiers 1 and 2
when the development set reaches their minimum, otherwise tier 1 alone. If the development set does not
reach the tier-1 minimum either, tier 1 is still fitted and the shortfall is reported. The rule uses the
number of patients and the outcome prevalence only, never an association between a predictor and the
outcome.

Published MIMIC-IV heart-failure cohorts suggest a few thousand to about ten thousand patients over all
years ([04_prognostic_questions.md](04_prognostic_questions.md#1-one-year-mortality-after-a-heart-failure-hospitalisation)),
so either tier set is plausible.

## 9. Models

**Logistic regression.** Maximum likelihood (statsmodels GLM, binomial family, logit link) with every
predictor of the chosen tiers and no interactions. Uniform shrinkage then multiplies the coefficients by
the bootstrap estimate of the calibration slope (capped at 1), and the intercept is re-estimated with the
shrunk linear predictor as an offset [HARRELL].

**Gradient boosting.** scikit-learn `HistGradientBoostingClassifier` with the same predictors, one-hot
categories and native missing-value handling. Fixed settings: learning rate 0.05, at most 2,000
iterations, early stopping on 10% of the training data after 50 iterations without improvement in log
loss. Tuned settings, by 5-fold stratified cross-validation on the development set (lowest mean log loss):

| Setting | Values |
|---|---|
| max_leaf_nodes | 7, 15, 31 |
| min_samples_leaf | 20, 100 |
| l2_regularization | 0, 1 |

**Reported model.** Logistic regression is the reported model. Gradient boosting replaces it only when
it raises the temporal-test C-statistic by at least 0.02, with a paired-bootstrap 95% CI above 0, and
its temporal-test calibration slope lies between 0.8 and 1.2. Both models' results are reported either
way.

Every random step uses the seed 20261214.

## 10. Validation

**Internal: bootstrap optimism correction** [HARRELL]. 200 bootstrap samples of the development set. In
each one the whole pipeline runs again: preprocessing, spline knots, model fitting and, for gradient
boosting, the tuning grid. The optimism of each measure is the mean difference between its value in the
bootstrap sample and in the original development set. The shrinkage factor of section 9 is the
calibration slope of each replicate's logistic model on the original development set, averaged over the
replicates; it is estimated once and not re-estimated inside them.

**Temporal.** Each model is fitted once on the whole development set and applied unchanged to the test
period. Confidence intervals come from 1,000 bootstrap samples of the test set (percentiles 2.5 and
97.5). The two models are compared on the same bootstrap samples (paired).

## 11. Performance measures

| Aspect | Measures |
|---|---|
| Discrimination | C-statistic |
| Calibration | Observed/expected ratio; calibration intercept (slope fixed at 1) and calibration slope [VANCALSTER-2016]; integrated calibration index with E50 and E90 [AUSTIN-ICI]; flexible calibration curve; observed and mean predicted risk by tenth of predicted risk |
| Overall | Brier score and scaled Brier score |
| Clinical usefulness | Decision curve: net benefit from thresholds 0.05 to 0.50 in steps of 0.01, against treating all and treating none [VICKERS-DCA]; thresholds 0.10, 0.20 and 0.30 are reported in the text |

The calibration curve is a lowess smoother of the outcome on the predicted risk (span 0.75, no robustness
iterations), shown between the 5th and 95th percentiles of predicted risk. Calibration is reported for
every model and every validation, following [VANCALSTER-2019].

## 12. Predictor value and horizons

- **Logistic model.** For each predictor, the likelihood-ratio chi-square for dropping all of its
  parameters together. Odds ratios with 95% CI, per interquartile range for a continuous predictor
  (contrasting its 75th and 25th percentiles, through the spline when it has one) and per level for a
  categorical one.
- **Gradient boosting.** Permutation importance on the temporal test set: the fall in C-statistic when
  a predictor's values are shuffled, averaged over 20 repeats.
- **Horizons.** Three interval-specific logistic models on the development set, with the same predictors
  and transforms: death in days 0–30 among all patients, in days 31–90 among those alive at day 30, and in
  days 91–365 among those alive at day 90. Comparing a predictor's odds ratio across the three intervals
  shows whether its value is early, late or constant.

## 13. Subgroup checks

On the temporal test set, for the reported model: C-statistic, observed/expected ratio and calibration
slope in each group below. A group is reported when it has at least 50 events and 50 non-events.

| Grouping | Groups |
|---|---|
| Sex | female, male |
| Age at admission | 18–64, 65–79, 80 and over |
| Race group | section 6.6 |
| Insurance group | Medicare, Medicaid, Other |
| Coding of the index diagnosis | ICD-9-CM, ICD-10-CM |
| ICU stay during the index admission | yes, no |
| Heart-failure type | unspecified, reduced, preserved |

Race group is used for these checks only. It is never a predictor.

## 14. Sensitivity analyses

| Id | Change | What it checks |
|---|---|---|
| S1 | Comorbidities and prior heart-failure admission from earlier admissions only; heart-failure type dropped | Performance without index billing codes, which are assigned after discharge |
| S2 | Hospice discharges kept, with an indicator | The effect of the hospice exclusion |
| S3 | Index stays of 24 hours or longer only | Short observation stays |
| S4 | Secondary split: develop 2008–2016, test 2017–2019 | A test period before the COVID-19 years |
| S5 | Logistic model without missing indicators | How much information the indicators carry |
| S6 | Temporal test without admissions whose clipped R19 range spans both sides of the split | Uncertainty in the real year (section 5) |
| S7 | The intercept updated on the test period | How much of any miscalibration a baseline-risk update corrects |

Each analysis changes only what its row says. The model type, tier set and settings stay as in the
primary analysis.

## 15. Outputs and disclosure control

A full run writes only aggregate files to `outputs/aggregate/`:

- the run manifest: MIMIC-IV version, the plan's SHA-256 sums, the code commit, package versions and the
  seed;
- the cohort flow (section 3) and the sample-size check (section 8);
- baseline characteristics and missingness by split period;
- performance with confidence intervals for both models, internal and temporal, with calibration tables,
  calibration curves and decision curves;
- predictor value, horizon models, subgroup checks and sensitivity analyses.

Every file passes automatic small-cell suppression before it is written:

- any count from 1 to 9 is shown as "<10";
- a percentage, rate or mean whose numerator or denominator is suppressed is suppressed too;
- when one cell of a row or column that has a shown total is suppressed, the next smallest cell is
  suppressed as well, so the first cannot be recovered by subtraction;
- a tenth of predicted risk with fewer than 10 events or 10 non-events shows no observed risk;
- a subgroup or sensitivity result is shown only when every count behind it passes.

Never written: individual rows, minimum and maximum values, percentiles below the 5th or above the 95th,
the model intercept, spline basis coefficients and fitted model objects. PhysioNet treats models derived
from MIMIC as containing sensitive information and allows them to be shared only on PhysioNet, under the
same agreement as the data [MIV], so fitted models stay on the credentialed user's machine. The user
reviews every file before sharing any of it.

## 16. Amendments

A change after freezing goes in `docs/05_analysis_plan_amendments.md` and never into this file or the
YAML file. Each amendment gives its date, the section it changes, the change, the reason, and whether
any full-data output had been seen when it was made. The code applies an amendment only through a
versioned addition to the plan that the run manifest records.

---

## Sources

All accessed 2026-12-14.

| Key | Source |
|---|---|
| [TRIPOD-AI] | Collins GS, Moons KGM, Dhiman P, et al. TRIPOD+AI statement: updated guidance for reporting clinical prediction models that use regression or machine learning methods. *BMJ* 2024;385:e078378. https://doi.org/10.1136/bmj-2023-078378 |
| [RILEY-SS] | Riley RD, Ensor J, Snell KIE, et al. Calculating the sample size required for developing a clinical prediction model. *BMJ* 2020;368:m441. https://doi.org/10.1136/bmj.m441 |
| [RILEY-C] | Riley RD, Van Calster B, Collins GS. A note on estimating the Cox-Snell R² from a reported C statistic (AUROC) to inform sample size calculations for developing a prediction model with a binary outcome. *Stat Med* 2021;40(4):859-864. https://doi.org/10.1002/sim.8806 |
| [HARRELL] | Harrell FE, Lee KL, Mark DB. Multivariable prognostic models: issues in developing models, evaluating assumptions and adequacy, and measuring and reducing errors. *Stat Med* 1996;15(4):361-387. https://doi.org/10.1002/(SICI)1097-0258(19960229)15:4<361::AID-SIM168>3.0.CO;2-4 |
| [VANCALSTER-2016] | Van Calster B, Nieboer D, Vergouwe Y, De Cock B, Pencina MJ, Steyerberg EW. A calibration hierarchy for risk models was defined: from utopia to empirical data. *J Clin Epidemiol* 2016;74:167-176. https://doi.org/10.1016/j.jclinepi.2015.12.005 |
| [VANCALSTER-2019] | Van Calster B, McLernon DJ, van Smeden M, Wynants L, Steyerberg EW. Calibration: the Achilles heel of predictive analytics. *BMC Med* 2019;17:230. https://doi.org/10.1186/s12916-019-1466-7 |
| [AUSTIN-ICI] | Austin PC, Steyerberg EW. The Integrated Calibration Index (ICI) and related metrics for quantifying the calibration of logistic regression models. *Stat Med* 2019;38(21):4051-4065. https://doi.org/10.1002/sim.8281 |
| [VICKERS-DCA] | Vickers AJ, Elkin EB. Decision curve analysis: a novel method for evaluating prediction models. *Med Decis Making* 2006;26(6):565-574. https://doi.org/10.1177/0272989X06295361 |
| [SPERRIN] | Sperrin M, Martin GP, Sisk R, Peek N. Missing data should be handled differently for prediction than for description or causal explanation. *J Clin Epidemiol* 2020;125:183-187. https://doi.org/10.1016/j.jclinepi.2020.03.028 |
| [COLLINS-VAL] | Collins GS, Ogundimu EO, Altman DG. Sample size considerations for the external validation of a multivariable prognostic model: a resampling study. *Stat Med* 2016;35(2):214-226. https://doi.org/10.1002/sim.6787 |
| [QUAN] | Quan H, Sundararajan V, Halfon P, et al. Coding algorithms for defining comorbidities in ICD-9-CM and ICD-10 administrative data. *Med Care* 2005;43(11):1130-1139. https://doi.org/10.1097/01.mlr.0000182534.19832.83 |
| [MIMICCODE-CHARLSON] | MIT-LCP mimic-code, `mimic-iv/concepts_duckdb/comorbidity/charlson.sql` at commit e3e0310 (MIT License). https://github.com/MIT-LCP/mimic-code/blob/e3e0310d9ad49dfba7947f630a55e4c7fdfa68f2/mimic-iv/concepts_duckdb/comorbidity/charlson.sql |
| [HP2030] | Healthy People 2030, HDS-09 *Reduce hospitalizations for heart failure in adults*, data methodology. https://odphp.health.gov/healthypeople/objectives-and-data/browse-objectives/heart-disease-and-stroke/reduce-heart-failure-hospitalizations-adults-hds-09/data-methodology |
| [SHIN] | Shin I, Bhatt N, Alashi A, Kandala K, Murugiah K. Predicting 30-day and 1-year mortality in heart failure with preserved ejection fraction (HFpEF). *PLOS ONE* 2025. https://doi.org/10.1371/journal.pone.0336809 |
