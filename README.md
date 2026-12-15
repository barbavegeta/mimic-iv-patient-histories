# MIMIC-IV patient histories

Patient-level histories reconciled across the patient, admission, ICU-stay, transfer and event levels of
MIMIC-IV hospital records, and a pre-specified prognostic model built on them.

MIMIC-IV is credentialed data. All code is developed and tested on the open
[MIMIC-IV Clinical Database Demo v2.2](https://physionet.org/content/mimic-iv-demo/2.2/) and on synthetic
fixtures. Full-data runs happen only on a credentialed user's machine and write small-cell-suppressed
aggregate outputs. No data, derived data or fitted models are stored in this repository.

- Dataset assessment: [docs/01_dataset_assessment.md](docs/01_dataset_assessment.md)
- Inventory and reconciliation profile of the demo: [reports/demo/inventory.md](reports/demo/inventory.md)
- Reconciliation rules with their counts on the demo: [reports/demo/rules.md](reports/demo/rules.md)
- Patient histories built on the demo: [reports/demo/histories.md](reports/demo/histories.md)
- Three candidate prognostic questions: [docs/04_prognostic_questions.md](docs/04_prognostic_questions.md)
- Pre-specified analysis plan for one-year mortality after a heart-failure hospitalisation, frozen with SHA-256
  sums that the analysis code checks before it runs: [docs/05_analysis_plan.md](docs/05_analysis_plan.md)
- What the open OMOP conversion of the demo keeps, collapses and loses, compared with the histories:
  [docs/07_omop_comparison.md](docs/07_omop_comparison.md), with counts in
  [reports/demo/omop_comparison.md](reports/demo/omop_comparison.md)

## Development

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

## Full run

On a machine with credentialed access to MIMIC-IV, copy `.env.example` to `.env`, set `MIMIC_IV_DIR` to the
folder that holds `hosp/` and `icu/`, and run:

```sh
make full-run                # optional: THREADS=4 MEMORY=8GB; MIMIC_IV_VERSION=2.2 in .env for v2.2
```

It checks the frozen plan, loads the release into `data/full/`, builds the histories and runs the
pre-specified analysis. The only outputs are small-cell-suppressed aggregate tables in `outputs/aggregate/`,
with a `manifest.json` that records the plan's SHA-256 sums, the code commit and the package versions. The
terminal shows stage names only, and an unexpected error is reported by its type without its message.

After reviewing those files, `uv run mimic-histories report --in outputs/aggregate --out reports/full` turns
them into a results page with the cohort flow diagram, tables and figures. It reads only the aggregate files,
refuses outputs made under a different plan, and checks again that no count from 1 to 9 is shown.
