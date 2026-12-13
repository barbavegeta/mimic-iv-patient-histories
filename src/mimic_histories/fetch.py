"""Download the open MIMIC-IV Clinical Database Demo v2.2 and verify every file's SHA-256.

Only the demo is ever downloaded by this code. It is open data (Open Data Commons Open Database
License v1.0): https://physionet.org/content/mimic-iv-demo/2.2/
"""

from __future__ import annotations

import hashlib
import shutil
import time
import urllib.error
import urllib.request
from pathlib import Path

DEMO_BASE_URL = "https://physionet.org/files/mimic-iv-demo/2.2/"
# SHA-256 of the published SHA256SUMS.txt (fetched 2026-12-13); pins the whole file list.
DEMO_SHA256SUMS_SHA256 = "19dfd55fac45035ba8e9f4c7e59180ee5184e877504f098e517a434d2646366a"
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


def fetch_demo(dest: Path, base_url: str = DEMO_BASE_URL, log=print) -> dict[str, str]:
    """Download (or reuse) every demo file into ``dest``; return {relative path: sha256}."""
    dest = Path(dest)
    sums_path = dest / "SHA256SUMS.txt"
    if not sums_path.exists() or sha256_file(sums_path) != DEMO_SHA256SUMS_SHA256:
        _download(base_url + "SHA256SUMS.txt", sums_path)
    got = sha256_file(sums_path)
    if got != DEMO_SHA256SUMS_SHA256:
        raise ChecksumError(f"SHA256SUMS.txt has sha256 {got}, expected {DEMO_SHA256SUMS_SHA256}")
    sums = parse_sha256sums(sums_path.read_text())
    fetched = reused = 0
    for name, digest in sums.items():
        path = dest / name
        if path.exists() and sha256_file(path) == digest:
            reused += 1
            continue
        _download(base_url + name, path)
        if sha256_file(path) != digest:
            raise ChecksumError(f"{name}: checksum mismatch after download")
        fetched += 1
    log(f"demo v2.2 in {dest}: {len(sums)} files verified ({fetched} downloaded, {reused} reused)")
    return sums
