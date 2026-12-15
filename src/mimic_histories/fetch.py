"""Download the open MIMIC-IV demo releases and verify every file's SHA-256.

Only open data is ever downloaded by this code, all of it under the Open Data Commons Open Database
License v1.0:
  MIMIC-IV Clinical Database Demo v2.2   https://physionet.org/content/mimic-iv-demo/2.2/
  MIMIC-IV demo data in the OMOP CDM 0.9 https://physionet.org/content/mimic-iv-demo-omop/0.9/
  MIMIC-IV Clinical Database Demo v1.0   https://physionet.org/content/mimic-iv-demo/1.0/
                                         (the tables the OMOP comparison reads: like the
                                         conversion, it derives from MIMIC-IV v1.0, so it tells
                                         release differences apart from what the conversion changed)
"""

from __future__ import annotations

import hashlib
import shutil
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

DEMO_BASE_URL = "https://physionet.org/files/mimic-iv-demo/2.2/"
# SHA-256 of the published SHA256SUMS.txt (fetched 2026-12-13); pins the whole file list.
DEMO_SHA256SUMS_SHA256 = "19dfd55fac45035ba8e9f4c7e59180ee5184e877504f098e517a434d2646366a"
OMOP_BASE_URL = "https://physionet.org/files/mimic-iv-demo-omop/0.9/"
# PhysioNet serves this release much faster as one zip than file by file
OMOP_ZIP_URL = "https://physionet.org/content/mimic-iv-demo-omop/get-zip/0.9/"
# fetched 2026-12-15; only the CDM tables and the licence are kept (not the Achilles and
# data-quality dashboard files)
OMOP_SHA256SUMS_SHA256 = "411539303b25534e26af4057b60e8a3727433808a100fd95c92da6113c786220"
OMOP_PREFIXES = ("1_omop_data_csv/", "LICENSE.txt")
DEMO_V1_BASE_URL = "https://physionet.org/files/mimic-iv-demo/1.0/"
# fetched 2026-12-15
DEMO_V1_SHA256SUMS_SHA256 = "b0f876d28b5c33edd8e1e90aea260507f2643344f6cce0fded64b1114625b781"
DEMO_V1_PREFIXES = ("core/", "icu/", "hosp/d_labitems.", "hosp/labevents.", "hosp/microbiologyevents.",
                    "hosp/prescriptions.", "hosp/emar.", "hosp/diagnoses_icd.", "hosp/procedures_icd.",
                    "hosp/hcpcsevents.", "hosp/drgcodes.", "hosp/services.", "LICENSE.txt")
USER_AGENT = "mimic-iv-patient-histories/0.1 (demo fetch)"


class ChecksumError(RuntimeError):
    pass


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _download(url: str, dest: Path, attempts: int = 5) -> None:
    """Download to a .part file and rename; retry transient HTTP 5xx and network errors."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for attempt in range(1, attempts + 1):
        try:
            with urllib.request.urlopen(req, timeout=120) as r, part.open("wb") as f:
                shutil.copyfileobj(r, f)
            part.replace(dest)
            return
        except urllib.error.HTTPError as e:
            if e.code < 500 or attempt == attempts:
                raise
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if attempt == attempts:
                raise
        time.sleep(2 ** attempt)


def parse_sha256sums(text: str) -> dict[str, str]:
    sums = {}
    for line in text.splitlines():
        if line.strip():
            digest, name = line.split(maxsplit=1)
            sums[name.strip().lstrip("*")] = digest
    return sums


def _pinned_sums(dest: Path, base_url: str, sums_sha256: str,
                 prefixes: tuple[str, ...] | None) -> dict[str, str]:
    sums_path = dest / "SHA256SUMS.txt"
    if not sums_path.exists() or sha256_file(sums_path) != sums_sha256:
        _download(base_url + "SHA256SUMS.txt", sums_path)
    got = sha256_file(sums_path)
    if got != sums_sha256:
        raise ChecksumError(f"SHA256SUMS.txt has sha256 {got}, expected {sums_sha256}")
    sums = parse_sha256sums(sums_path.read_text())
    if prefixes is not None:
        sums = {k: v for k, v in sums.items() if k.startswith(prefixes)}
    return sums


def _fetch(dest: Path, base_url: str, sums_sha256: str, name: str, log,
           prefixes: tuple[str, ...] | None = None) -> dict[str, str]:
    dest = Path(dest)
    sums = _pinned_sums(dest, base_url, sums_sha256, prefixes)
    fetched = reused = 0
    for rel, digest in sums.items():
        path = dest / rel
        if path.exists() and sha256_file(path) == digest:
            reused += 1
            continue
        _download(base_url + rel, path)
        if sha256_file(path) != digest:
            raise ChecksumError(f"{rel}: checksum mismatch after download")
        fetched += 1
    log(f"{name} in {dest}: {len(sums)} files verified ({fetched} downloaded, {reused} reused)")
    return sums


def fetch_demo(dest: Path, base_url: str = DEMO_BASE_URL, log=print) -> dict[str, str]:
    """Download (or reuse) every demo file into ``dest``; return {relative path: sha256}."""
    return _fetch(dest, base_url, DEMO_SHA256SUMS_SHA256, "demo v2.2", log)


def fetch_demo_v1(dest: Path, base_url: str = DEMO_V1_BASE_URL, log=print) -> dict[str, str]:
    """Download (or reuse) into ``dest`` the demo v1.0 tables that the OMOP comparison reads."""
    return _fetch(dest, base_url, DEMO_V1_SHA256SUMS_SHA256, "demo v1.0", log,
                  DEMO_V1_PREFIXES)


def fetch_omop_demo(dest: Path, base_url: str = OMOP_BASE_URL, zip_url: str = OMOP_ZIP_URL,
                    log=print) -> dict[str, str]:
    """Download (or reuse) the OMOP CDM tables of the demo conversion into ``dest``.

    Missing files are taken from the release zip. Only names in the pinned SHA256SUMS.txt are
    extracted, to paths built from that list, and each must match its checksum.
    """
    dest = Path(dest)
    sums = _pinned_sums(dest, base_url, OMOP_SHA256SUMS_SHA256, OMOP_PREFIXES)
    missing = [rel for rel, digest in sums.items()
               if not (dest / rel).exists() or sha256_file(dest / rel) != digest]
    if missing:
        archive = dest / "release.zip"
        _download(zip_url, archive)
        with zipfile.ZipFile(archive) as z:
            # members may sit under one top folder (the project name and version)
            members = {}
            for member in z.namelist():
                parts = member.split("/", 1)
                members[member] = member
                if len(parts) == 2:
                    members.setdefault(parts[1], member)
            for rel in missing:
                if rel not in members:
                    raise ChecksumError(f"{rel}: not in the release zip")
                path = dest / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                with z.open(members[rel]) as src, path.open("wb") as out:
                    shutil.copyfileobj(src, out)
                if sha256_file(path) != sums[rel]:
                    raise ChecksumError(f"{rel}: checksum mismatch after extraction")
        archive.unlink()
    log(f"OMOP demo 0.9 in {dest}: {len(sums)} files verified "
        f"({len(missing)} extracted, {len(sums) - len(missing)} reused)")
    return sums
