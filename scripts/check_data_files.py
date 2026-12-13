#!/usr/bin/env python3
"""Refuse to commit data files, model files or anything under data/ or outputs/.

MIMIC-IV is credentialed data (PhysioNet Credentialed Health Data Use Agreement 1.5.0), and
models derived from it are treated as sensitive. Tabular data, database, archive, spreadsheet
and serialised-model files may only be committed under tests/fixtures/, which holds synthetic
fixtures only.

Used three ways:
  * pre-commit hook: pre-commit passes the staged file names as arguments
  * CI:              python3 scripts/check_data_files.py --all   (every tracked file)
  * by hand:         python3 scripts/check_data_files.py PATH [PATH ...]

Standard library only, so it runs before the project environment exists.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path, PurePosixPath

ALLOWED_PREFIX = "tests/fixtures/"
BLOCKED_DIRS = ("data/", "outputs/")
COMPRESSION_SUFFIXES = {".gz", ".bz2", ".xz", ".zst", ".zip", ".7z", ".tar", ".tgz"}
BLOCKED_SUFFIXES = {
    # tabular data
    ".csv", ".tsv", ".psv", ".parquet", ".pq", ".feather", ".arrow", ".ipc",
    ".avro", ".orc", ".jsonl", ".ndjson",
    # databases
    ".duckdb", ".wal", ".db", ".sqlite", ".sqlite3", ".mdb", ".accdb",
    # spreadsheets and statistical package formats
    ".xlsx", ".xls", ".xlsm", ".ods", ".dta", ".sas7bdat", ".sav", ".rds", ".rdata", ".rda",
    # arrays and serialised models (a model fitted on MIMIC-IV is treated as sensitive)
    ".npy", ".npz", ".h5", ".hdf5", ".pkl", ".pickle", ".joblib", ".onnx", ".ubj", ".cbm",
}
MAX_BYTES = 5 * 1024 * 1024  # large files outside fixtures are refused whatever their type


def _suffixes(path: PurePosixPath) -> list[str]:
    return [s.lower() for s in path.suffixes]


def violation(path_str: str, size: int | None = None) -> str | None:
    """Return the reason a path may not be committed, or None if it is allowed."""
    path = PurePosixPath(path_str.replace("\\", "/"))
    norm = str(path)
    if norm.startswith(ALLOWED_PREFIX):
        return None
    name = path.name.lower()
    if name == ".env" or (name.startswith(".env.") and name != ".env.example"):
        return "environment file (may hold the data path or credentials)"
    for d in BLOCKED_DIRS:
        if norm.startswith(d) or f"/{d}" in f"/{norm}":
            return f"inside {d} (data and run outputs are never committed)"
    sufs = _suffixes(path)
    for s in sufs:
        if s in BLOCKED_SUFFIXES:
            return f"data or model file type '{s}'"
    if sufs and sufs[-1] in COMPRESSION_SUFFIXES:
        return f"archive or compressed file '{sufs[-1]}'"
    if size is not None and size > MAX_BYTES:
        return f"file larger than {MAX_BYTES // (1024 * 1024)} MB"
    return None


def _tracked_files() -> list[str]:
    out = subprocess.run(["git", "ls-files", "-z"], check=True, capture_output=True)
    return [p for p in out.stdout.decode().split("\0") if p]


def main(argv: list[str]) -> int:
    paths = _tracked_files() if argv == ["--all"] else argv
    bad = []
    for p in paths:
        fp = Path(p)
        size = fp.stat().st_size if fp.is_file() else None
        reason = violation(p, size)
        if reason:
            bad.append((p, reason))
    for p, reason in bad:
        print(f"BLOCKED {p}: {reason}", file=sys.stderr)
    if bad:
        print(
            f"\n{len(bad)} file(s) refused. Data, model and archive files may only be committed "
            f"under {ALLOWED_PREFIX} (synthetic fixtures).",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
