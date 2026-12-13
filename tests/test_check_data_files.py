"""The commit guard refuses data, model and archive files outside tests/fixtures/."""

import importlib.util
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "check_data_files", Path(__file__).parents[1] / "scripts" / "check_data_files.py"
)
guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(guard)


@pytest.mark.parametrize(
    "path",
    [
        "hosp/admissions.csv.gz",
        "labevents.csv",
        "notes/cohort.PARQUET",
        "mimic.duckdb",
        "mimic.duckdb.wal",
        "work/cache.sqlite3",
        "models/gbm.joblib",
        "models/logit.pkl",
        "export.xlsx",
        "bundle.zip",
        "src/mimic_histories/data/something.py",
        "outputs/aggregate/table1.json",
        "outputs/restricted/cohort_ids.txt",
        ".env",
        ".env.local",
        "docs\\windows\\path.csv",
    ],
)
def test_blocked(path):
    assert guard.violation(path) is not None


@pytest.mark.parametrize(
    "path",
    [
        "tests/fixtures/synthetic/admissions.csv",
        "tests/fixtures/demo_subset.duckdb",
        "src/mimic_histories/cli.py",
        "docs/01_dataset_assessment.md",
        "config/schema_v2.2.yaml",
        ".env.example",
        "README.md",
    ],
)
def test_allowed(path):
    assert guard.violation(path) is None


def test_large_file_refused_even_if_type_is_fine():
    assert guard.violation("docs/huge.html", size=guard.MAX_BYTES + 1) is not None
    assert guard.violation("docs/small.html", size=1000) is None


def test_main_reports_and_fails(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "x.csv").write_text("a,b\n")
    (tmp_path / "ok.py").write_text("print(1)\n")
    assert guard.main(["x.csv", "ok.py"]) == 1
    assert "BLOCKED x.csv" in capsys.readouterr().err
    assert guard.main(["ok.py"]) == 0
