# MIMIC-IV patient histories

[![CI](https://github.com/barbavegeta/mimic-iv-patient-histories/actions/workflows/ci.yml/badge.svg)](https://github.com/barbavegeta/mimic-iv-patient-histories/actions/workflows/ci.yml)

Patient-level histories reconciled across the patient, admission, ICU-stay, transfer and event levels of
MIMIC-IV hospital records, and a pre-specified prognostic model built on them.

**Status.** Everything in this repository is built and tested on the open
[MIMIC-IV Clinical Database Demo v2.2](https://physionet.org/content/mimic-iv-demo/2.2/) (100 real
patients, ODbL licence) and on synthetic test fixtures. The analysis on the full credentialed database is
one command (`make full-run`, [below](#on-the-full-data)). It has not been run for this repository, because
the author does not hold credentialed access to MIMIC-IV. So the repository reports no model performance.
Every count below comes from the demo and shows the method, not an estimate for the full database.

## The question

At discharge from a hospitalisation with a principal diagnosis of heart failure, what is the patient's risk
of death from any cause within 365 days? The intended use is a risk estimate on the day of discharge, to
help decide who is offered a palliative-care assessment or closer follow-up
([analysis plan, section 1](docs/05_analysis_plan.md#1-question-and-design)).

The question was chosen from three candidates written up with cohort definitions, time zero, outcome,
observability limits and published cohort sizes
([04_prognostic_questions.md](docs/04_prognostic_questions.md)). It uses the histories most fully: earlier
admissions, outpatient labs, outpatient measurements and discharge billing codes. Its outcome is also
observable by design, since MIMIC-IV records out-of-hospital deaths up to one year after a patient's last
discharge.

## Governance: why the data never leaves the credentialed machine

MIMIC-IV is credentialed data. The PhysioNet Credentialed Data Use Agreement forbids sharing access with
third parties, and PhysioNet's
[guidance on LLMs](https://physionet.org/news/post/llm-responsible-use/) requires zero data retention.
This project was built with an AI coding assistant, so the design keeps the assistant, and anyone other than
the credentialed user, away from the full data:

- **Development only on open data.** All code is written and tested against the open demo, which has the
  same schema as the full database, and against hand-written synthetic fixtures. The assistant never opens,
  lists, queries or runs code against a full MIMIC-IV file, and never sees error messages produced on it.
- **One command on the credentialed machine.** The credentialed user runs `make full-run`. The data path
  comes from `.env`, which is never committed. The terminal shows stage names only, and an unexpected
  error is reported by its type without its message, so no value can leak through a traceback.
- **Aggregate outputs only, with small-cell suppression.** A full run writes only aggregate tables to
  `outputs/aggregate/`. Counts from 1 to 9 become "<10". Values that would let a suppressed count be
  recovered by subtraction are suppressed too, and minima, maxima, extreme percentiles and fitted models are
  never written ([plan, section 15](docs/05_analysis_plan.md#15-outputs-and-disclosure-control)). The
  user reviews every file before sharing any of it.
- **Nothing derived from the data in git.** `.gitignore`, a pre-commit hook and a CI step refuse CSV,
  Parquet, database, model and archive files outside `tests/fixtures/`.
- **Version checks.** The code checks which MIMIC-IV version it is given and handles the documented
  v2.2 → v3.1 differences. It refuses v3.0, whose laboratory `itemid` changes were corrected in v3.1.

## Dataset assessment

Before any data was touched, a licensing memo assessed MIMIC-IV from its public documentation only, with
every claim cited ([01_dataset_assessment.md](docs/01_dataset_assessment.md); documentation checked
2026-12-13). It covers what the data contains, its value for prognostic modelling, keys, coding systems and
time handling, governance terms, schema differences from the demo, cost and access time.

It recommends licensing v3.1, not v3.0. Its main limitations for prognostic work are a single centre, a
population limited to people who reached the ED or an ICU, no view of care at other hospitals, death
follow-up that ends one year after the last discharge, state death linkage for Massachusetts only, and
shifted dates, so the real year is known only to a three-year band.

## Inventory of the demo

A machine-readable inventory ([inventory.yaml](reports/demo/inventory.yaml), rendered as
[inventory.md](reports/demo/inventory.md)) covers all 31 tables. For each it gives the entity level, key,
row count, time columns and their meaning (`charttime` against `storetime`), and coding systems. It also has
an entity-relationship diagram and the sources and reach of the date of death. Then it profiles the problems
that reconciliation has to solve:

| Problem on the demo | Count |
|---|---|
| Lab results with no `hadm_id` | 28,420 of 107,727 (26.4%) |
| … of which fall inside an admission or in the ED before it | 8,335 |
| Admissions whose `dischtime` and `transfers` discharge event disagree | 203 of 275 |
| ICU chart rows timed after `dischtime` | 4,567 |
| ICU events before their stay's `intime` or after its `outtime` | 3,276 |
| Admissions starting less than 24 h after the previous discharge | 4 |
| Lab itemids with more than one unit | 6 of 498 |
| Exact duplicate rows, all tables | 0 |
| Repeated lab keys (patient, item, time) with conflicting values | 280 |
| Deaths: in hospital / after discharge | 15 / 16 |

## Reconciliation rules

Twenty-one rules answer the inventory's problems. They are listed with their counts on the demo in
[rules.md](reports/demo/rules.md), and each one is a tested function with synthetic edge cases. Rules never
change a source value. They add derived tables that the histories read through, and every derived row
records the rules that placed or changed it. A selection:

| Rule | What it does | Effect on the demo |
|---|---|---|
| R01 | Admission care window from ED registration to the later of the two discharge times | 181 windows start at ED registration; 203 end after `dischtime` |
| R04 | Rows without `hadm_id` attached by time to an admission, an ED visit or outpatient care | 30,397 rows: 8,928 to an admission, 1,771 to an ED visit, 19,698 outpatient |
| R05 / R06 | Recorded `hadm_id` and `stay_id` kept, and rows outside their window flagged | 1,221 and 3,276 rows flagged |
| R10 | ICU chart copies of lab results dropped in favour of the lab record | 24,203 of 25,954 rows |
| R11 | Lab units harmonised | 1,211 relabelled, 16 converted, 4 unresolved |
| R14 | Each event's time and the time it was known (`storetime`; billing codes at discharge) | 55,261 rows stored before their event time; 5,743 billing rows available at discharge |
| R16 / R17 | One death per patient; follow-up end per patient | 31 deaths, 0 disagreements; 69 patients censored |
| R19 | Approximate real calendar period of each admission | 145 of 275 admissions outside the anchor year |
| R21 | Lab results given only as a detection limit in the comment ("<0.01") | 492 values set |

## Patient histories

The rules feed two tables ([histories.md](reports/demo/histories.md)):

- `history.events`: one row per event, with its patient, admission, ICU stay or ED visit, when it happened
  and when it was known, its code, value and unit, the entity level its source record was linked at, and its
  provenance (source table, source row and rules applied). The demo gives 865,650 events, and every source
  row is accounted for: source rows minus the rows the rules drop equal the events built.
- `history.periods`: 275 admissions with their care windows, 54 ED visits that led to no admission, 861
  ward stays, 140 ICU stays and one follow-up period per patient.

## Cohort, outcome and analysis plan

The analysis plan ([05_analysis_plan.md](docs/05_analysis_plan.md)) was frozen on 2026-12-14 with SHA-256
sums. The code reads only its YAML part, and refuses to run if either file differs from its frozen sum.

- **Cohort.** The earliest eligible admission per adult patient, with a principal heart-failure diagnosis
  (ICD-10-CM I50, I11.0, I13.0, I13.2, I09.81 and their ICD-9-CM equivalents), discharged alive, and not to
  hospice or to another acute hospital.
- **Time zero and outcome.** Discharge time. Death from any cause within 365 days, from in-hospital death
  times and from the linked date of death. The whole window is observed for every patient, and the code
  checks this before fitting.
- **Models.** Logistic regression with bootstrap shrinkage, and gradient-boosted trees with the same
  predictors. Twenty tier-1 predictors, or 49 with tier 2 when the development set meets the Riley
  sample-size criteria.
- **Validation.** Temporal validation, developing on 2008–2019 and testing on 2020–2022 (a secondary split
  tests on 2017–2019, before the COVID-19 years), plus 200-replicate bootstrap optimism correction.
- **Measures.** C-statistic; observed/expected ratio, calibration intercept and slope, integrated
  calibration index and flexible calibration curve; Brier score; decision curve. Also predictor value over
  three horizons (0–30, 31–90 and 91–365 days), checks in seven subgroups and seven sensitivity analyses.

**Cohort flow on the demo.** The frozen definition finds 7 heart-failure index admissions in the 100 demo
patients ([omop_comparison.md](reports/demo/omop_comparison.md)). Published MIMIC-IV cohorts suggest a few
thousand to about ten thousand patients over all years
([04_prognostic_questions.md](docs/04_prognostic_questions.md#1-one-year-mortality-after-a-heart-failure-hospitalisation)).

## Results and calibration

There are no results to report. Seven patients cannot support a model, and the full database has not been
analysed. `mimic-histories analyse` runs the whole plan on the demo as a **shape run**, with every admission
as a candidate and few bootstrap replicates. It produces every table and figure of the results page: cohort
flow diagram, baseline table, performance with confidence intervals, calibration curve and tables, decision
curve, predictor value, horizons, subgroups and sensitivity analyses. Those numbers carry no meaning and are
not committed. On the full data, `mimic-histories report` turns the reviewed aggregate outputs into the same
page, with the suppression checked again.

## What a common data model keeps

PhysioNet publishes an open conversion of the demo to the OMOP Common Data Model. Comparing it with the
histories for the same patients ([07_omop_comparison.md](docs/07_omop_comparison.md)) shows that it could not
support this question as published:

- its death table holds 15 deaths, all in hospital, against 31 in the histories;
- no column holds the calendar period that temporal validation needs;
- only 3 of the 7 heart-failure index admissions get an inpatient visit concept;
- ICU stays have no record of their own, and no chart row carries a `visit_detail_id`;
- 6,202 lab rows follow an `itemid` numbering that matches neither demo release.

## Limitations

- **No full-data results.** The method is complete and tested, but its performance on MIMIC-IV is unknown
  until a credentialed user runs it.
- **The demo is small.** 100 patients from two of the five anchor-year groups. Rule counts show the size
  of each problem, not its rate in the full database.
- **Inherited from MIMIC-IV.** A single centre; ED and ICU patients only; care and deaths outside BIDMC's
  records and Massachusetts are unseen, so absolute risk is underestimated; dates are shifted, so periods
  are approximate; diagnoses are billing codes assigned at discharge.
- **Choices that could differ.** Rules marked *choice* in [rules.md](reports/demo/rules.md) are
  judgement calls. Each is documented with its rationale and counts, so its effect can be checked.

## How to run it

### On the open demo

```sh
uv sync                      # pinned environment (Python 3.12, DuckDB 1.4.5 LTS)
uv run pre-commit install    # refuse data, model and archive files at commit time

uv run mimic-histories fetch-demo                     # download + SHA-256-verify the open demo v2.2
uv run mimic-histories build-db --mimic-version demo-2.2 \
    --data-dir data/demo/mimic-iv-demo-2.2 --db data/demo/mimic_iv_demo_2.2.duckdb
uv run mimic-histories inventory                      # writes reports/demo/inventory.{yaml,md}
uv run mimic-histories rules                          # writes reports/demo/rules.{yaml,md}
uv run mimic-histories histories                      # builds history.events and history.periods; writes reports/demo/histories.{yaml,md}
uv run mimic-histories plan                           # checks the frozen analysis plan; prints its sample-size table
uv run mimic-histories analyse                        # the whole analysis on the demo (shape run); writes outputs/demo/
uv run mimic-histories report                         # results tables, flow diagram and figures from outputs/demo/
uv run mimic-histories fetch-omop-demo                # download + verify the open OMOP conversion of the demo
uv run mimic-histories fetch-demo-v1                  # and the demo v1.0 tables it is compared against
uv run mimic-histories omop-compare                   # writes reports/demo/omop_comparison.{yaml,md}
uv run pytest
```

### On the full data

On a machine with credentialed access to MIMIC-IV v3.1, copy `.env.example` to `.env`, set `MIMIC_IV_DIR`
to the folder that holds `hosp/` and `icu/` (all 31 tables), and run:

```sh
make full-run                # optional: THREADS=4 MEMORY=8GB; MIMIC_IV_VERSION=2.2 in .env for v2.2
```

It checks the frozen plan, loads the release into `data/full/`, builds the histories and runs the
pre-specified analysis. The only outputs are small-cell-suppressed aggregate tables in `outputs/aggregate/`,
with a `manifest.json` that records the plan's SHA-256 sums, the code commit and the package versions.

After reviewing those files, `uv run mimic-histories report --in outputs/aggregate --out reports/full` turns
them into the results page. It reads only the aggregate files, refuses outputs made under a different plan,
and checks again that no count from 1 to 9 is shown.

## Data and citation

MIMIC-IV and its demo are published on PhysioNet. As their project pages require, this work cites:

- Johnson, A., Bulgarelli, L., Pollard, T., Gow, B., Moody, B., Horng, S., Celi, L. A., & Mark, R.
  (2024). MIMIC-IV (version 3.1). PhysioNet. RRID:SCR_007345. https://doi.org/10.13026/kpb9-mt58
- Johnson, A.E.W., Bulgarelli, L., Shen, L. et al. MIMIC-IV, a freely accessible electronic health record
  dataset. Sci Data 10, 1 (2023). https://doi.org/10.1038/s41597-022-01899-x
- Johnson, A., Bulgarelli, L., Pollard, T., Horng, S., Celi, L. A., & Mark, R. (2023). MIMIC-IV Clinical
  Database Demo (version 2.2). PhysioNet. RRID:SCR_007345. https://doi.org/10.13026/dp1f-ex47
- Kallfelz, M., Tsvetkova, A., Pollard, T., Kwong, M., Lipori, G., Huser, V., Osborn, J., Hao, S., &
  Williams, A. (2021). MIMIC-IV demo data in the OMOP Common Data Model (version 0.9). PhysioNet.
  RRID:SCR_007345. https://doi.org/10.13026/p1f5-7x35
- Pollard, T., Moody, B. E., Lehman, L., Gow, B., Fernandes, C., Xie, C., Johnson, A., Mark, R. G., &
  Heldt, T. (2026). PhysioNet as a global platform for biomedical research. Nature Health.
  https://doi.org/10.1038/s44360-026-00096-z

The demo and its OMOP conversion are under the Open Data Commons Open Database License v1.0. No MIMIC-IV
data, derived data or fitted models are stored in this repository.

**Skills shown:** real-world hospital records; governance design for credentialed data (DUA compliance,
zero data retention, small-cell suppression); dataset assessment from documentation; entity resolution
across patient, admission, stay and event levels; longitudinal patient histories with provenance;
pre-specified prognostic modelling with temporal validation and calibration; Python, SQL (DuckDB), pytest,
GitHub Actions.
