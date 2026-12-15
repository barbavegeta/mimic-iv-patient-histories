"""Demo download: checksum pinning and verification, against a local file:// mirror."""

from __future__ import annotations

import hashlib
import zipfile

import pytest

from mimic_histories import fetch


def _mirror(tmp_path, content=b"a,b\n1,2\n"):
    mirror = tmp_path / "mirror"
    (mirror / "hosp").mkdir(parents=True)
    (mirror / "hosp" / "x.csv.gz").write_bytes(content)
    sums = f"{hashlib.sha256(content).hexdigest()} hosp/x.csv.gz\n"
    (mirror / "SHA256SUMS.txt").write_text(sums)
    return mirror, hashlib.sha256(sums.encode()).hexdigest()


def test_parse_sha256sums():
    assert fetch.parse_sha256sums("ab  hosp/a.csv.gz\ncd *b.txt\n\n") == {
        "hosp/a.csv.gz": "ab", "b.txt": "cd"}


def test_fetch_verifies_and_reuses(tmp_path, monkeypatch):
    mirror, sums_hash = _mirror(tmp_path)
    monkeypatch.setattr(fetch, "DEMO_SHA256SUMS_SHA256", sums_hash)
    logs = []
    dest = tmp_path / "dest"
    fetch.fetch_demo(dest, base_url=mirror.as_uri() + "/", log=logs.append)
    assert (dest / "hosp" / "x.csv.gz").read_bytes() == b"a,b\n1,2\n"
    fetch.fetch_demo(dest, base_url=mirror.as_uri() + "/", log=logs.append)
    assert "0 downloaded, 1 reused" in logs[-1]


def test_unpinned_checksum_list_is_refused(tmp_path):
    mirror, _ = _mirror(tmp_path)
    with pytest.raises(fetch.ChecksumError, match="SHA256SUMS"):
        fetch.fetch_demo(tmp_path / "dest", base_url=mirror.as_uri() + "/", log=lambda *_: None)


def test_corrupted_file_is_refused(tmp_path, monkeypatch):
    mirror, sums_hash = _mirror(tmp_path)
    monkeypatch.setattr(fetch, "DEMO_SHA256SUMS_SHA256", sums_hash)
    (mirror / "hosp" / "x.csv.gz").write_bytes(b"tampered")
    with pytest.raises(fetch.ChecksumError, match="mismatch"):
        fetch.fetch_demo(tmp_path / "dest", base_url=mirror.as_uri() + "/", log=lambda *_: None)


def _omop_mirror(tmp_path, tamper=False):
    files = {"1_omop_data_csv/person.csv": b"person_id\n1\n", "LICENSE.txt": b"ODbL\n",
             "2_achilles_json/person.json": b"{}"}
    mirror = tmp_path / "omop_mirror"
    mirror.mkdir()
    sums = "".join(f"{hashlib.sha256(v).hexdigest()} {k}\n" for k, v in files.items())
    (mirror / "SHA256SUMS.txt").write_text(sums)
    with zipfile.ZipFile(mirror / "release.zip", "w") as z:
        for k, v in files.items():
            z.writestr("mimic-iv-demo-omop-0.9/" + k, b"tampered" if tamper else v)
    return mirror, hashlib.sha256(sums.encode()).hexdigest()


def test_omop_fetch_extracts_only_the_cdm_tables_and_reuses(tmp_path, monkeypatch):
    mirror, sums_hash = _omop_mirror(tmp_path)
    monkeypatch.setattr(fetch, "OMOP_SHA256SUMS_SHA256", sums_hash)
    dest, logs = tmp_path / "dest", []
    got = fetch.fetch_omop_demo(dest, base_url=mirror.as_uri() + "/",
                                zip_url=(mirror / "release.zip").as_uri(), log=logs.append)
    assert set(got) == {"1_omop_data_csv/person.csv", "LICENSE.txt"}
    assert (dest / "1_omop_data_csv" / "person.csv").read_bytes() == b"person_id\n1\n"
    assert not (dest / "2_achilles_json").exists() and not (dest / "release.zip").exists()
    # a second call needs no zip at all
    fetch.fetch_omop_demo(dest, base_url=mirror.as_uri() + "/",
                          zip_url=(mirror / "absent.zip").as_uri(), log=logs.append)
    assert "0 extracted, 2 reused" in logs[-1]


def test_omop_fetch_refuses_a_tampered_zip(tmp_path, monkeypatch):
    mirror, sums_hash = _omop_mirror(tmp_path, tamper=True)
    monkeypatch.setattr(fetch, "OMOP_SHA256SUMS_SHA256", sums_hash)
    with pytest.raises(fetch.ChecksumError, match="mismatch after extraction"):
        fetch.fetch_omop_demo(tmp_path / "dest", base_url=mirror.as_uri() + "/",
                              zip_url=(mirror / "release.zip").as_uri(), log=lambda *_: None)
