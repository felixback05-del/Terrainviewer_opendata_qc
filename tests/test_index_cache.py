# -*- coding: utf-8 -*-
"""Tests for the MERN index download and its on-disk cache.

Everything here runs offline: HTTP is replaced by a fake that can be told to
truncate, fail intermittently, or count how many times it was called.
"""
import io
import json
import zipfile

import pytest

import pipeline

SQLITE_MAGIC = b"SQLite format 3\x00"


def make_gpkg_bytes(size=pipeline.INDEX_MIN_BYTES + 4096):
    """A byte blob that passes the structural GeoPackage check."""
    head = bytearray(SQLITE_MAGIC + b"\x00" * (68 - len(SQLITE_MAGIC)) + b"GPKG")
    return bytes(head) + b"\x00" * (size - len(head))


def make_index_zip(gpkg_bytes=None):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("Index_Lidar.gpkg", gpkg_bytes or make_gpkg_bytes())
    return buf.getvalue()


class FakeResponse:
    def __init__(self, body, status=200, announce_len=None, cut_after=None):
        self._body = body
        self.status_code = status
        self.headers = {"Content-Length": str(
            announce_len if announce_len is not None else len(body))}
        self._cut_after = cut_after

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def iter_content(self, chunk_size=1024):
        sent = 0
        for i in range(0, len(self._body), chunk_size):
            chunk = self._body[i:i + chunk_size]
            if self._cut_after is not None and sent >= self._cut_after:
                return                      # server hangs up, no exception
            sent += len(chunk)
            yield chunk

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def index_home(tmp_path, monkeypatch):
    """Point the index cache at a temp dir and reset in-process state."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.delenv("TERRAIN3D_INDEX", raising=False)
    pipeline._index_cache.clear()
    yield tmp_path / "Terrain3D"
    pipeline._index_cache.clear()


# --- structural validation ------------------------------------------------

def test_looks_like_gpkg_accepts_a_well_formed_file(tmp_path):
    p = tmp_path / "i.gpkg"
    p.write_bytes(make_gpkg_bytes())
    assert pipeline._looks_like_gpkg(p)


def test_looks_like_gpkg_rejects_a_truncated_file(tmp_path):
    p = tmp_path / "i.gpkg"
    p.write_bytes(make_gpkg_bytes()[:1000])       # below INDEX_MIN_BYTES
    assert not pipeline._looks_like_gpkg(p)


def test_looks_like_gpkg_rejects_html_error_pages(tmp_path):
    """A proxy or captive portal returning HTML must not be cached as an index."""
    p = tmp_path / "i.gpkg"
    p.write_bytes(b"<html>503 Service Unavailable</html>" * 4_000_000)
    assert not pipeline._looks_like_gpkg(p)


def test_index_is_valid_rejects_a_size_mismatch_against_the_stamp(tmp_path):
    p = tmp_path / "i.gpkg"
    p.write_bytes(make_gpkg_bytes())
    stamp = tmp_path / "s.json"
    stamp.write_text(json.dumps({"size": p.stat().st_size + 1}), encoding="utf-8")
    assert not pipeline.index_is_valid(p, stamp)


def test_index_is_valid_accepts_a_matching_stamp(tmp_path):
    p = tmp_path / "i.gpkg"
    p.write_bytes(make_gpkg_bytes())
    stamp = tmp_path / "s.json"
    stamp.write_text(json.dumps({"size": p.stat().st_size}), encoding="utf-8")
    assert pipeline.index_is_valid(p, stamp)


def test_index_is_valid_tolerates_an_unreadable_stamp(tmp_path):
    p = tmp_path / "i.gpkg"
    p.write_bytes(make_gpkg_bytes())
    stamp = tmp_path / "s.json"
    stamp.write_text("not json", encoding="utf-8")
    assert pipeline.index_is_valid(p, stamp)


# --- download behaviour ---------------------------------------------------

def test_index_is_downloaded_and_extracted_once(index_home, monkeypatch):
    calls = []

    def fake_get(url, **kw):
        calls.append(url)
        return FakeResponse(make_index_zip())

    monkeypatch.setattr(pipeline.requests, "get", fake_get)
    p1 = pipeline.ensure_index(log=lambda _m: None)
    assert p1.is_file()
    assert pipeline._looks_like_gpkg(p1)
    assert (index_home / pipeline.INDEX_STAMP_NAME).is_file()

    pipeline._index_cache.clear()          # force a fresh disk lookup
    p2 = pipeline.ensure_index(log=lambda _m: None)
    assert p2 == p1
    assert len(calls) == 1                 # not downloaded a second time


def test_zip_is_removed_after_extraction(index_home, monkeypatch):
    monkeypatch.setattr(pipeline.requests, "get",
                        lambda url, **kw: FakeResponse(make_index_zip()))
    pipeline.ensure_index(log=lambda _m: None)
    assert not (index_home / "Index_Lidar_GPKG.zip").exists()
    assert not list(index_home.glob("*.part"))


def test_truncated_download_raises_and_leaves_no_index(index_home, monkeypatch):
    """The original bug: a partial write became a permanent, broken cache."""
    body = make_index_zip()
    monkeypatch.setattr(pipeline.requests, "get",
                        lambda url, **kw: FakeResponse(body, cut_after=len(body) // 3))
    with pytest.raises(RuntimeError, match="tronquee"):
        pipeline.ensure_index(log=lambda _m: None)
    assert not (index_home / pipeline.INDEX_NAME).exists()
    assert not list(index_home.glob("*.part"))


def test_a_corrupt_cached_index_is_discarded_and_refetched(index_home, monkeypatch):
    index_home.mkdir(parents=True, exist_ok=True)
    bad = index_home / pipeline.INDEX_NAME
    bad.write_bytes(b"garbage")            # what an interrupted run used to leave

    calls = []

    def fake_get(url, **kw):
        calls.append(url)
        return FakeResponse(make_index_zip())

    monkeypatch.setattr(pipeline.requests, "get", fake_get)
    out = pipeline.ensure_index(log=lambda _m: None)
    assert len(calls) == 1
    assert pipeline._looks_like_gpkg(out)


def test_archive_without_a_gpkg_member_is_rejected(index_home, monkeypatch):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("readme.txt", "nothing useful")
    monkeypatch.setattr(pipeline.requests, "get",
                        lambda url, **kw: FakeResponse(buf.getvalue()))
    with pytest.raises(RuntimeError, match="aucun .gpkg"):
        pipeline.ensure_index(log=lambda _m: None)
    assert not (index_home / pipeline.INDEX_NAME).exists()


def test_extracted_non_gpkg_is_rejected(index_home, monkeypatch):
    zip_bytes = make_index_zip(gpkg_bytes=b"<html>error</html>" * 4_000_000)
    monkeypatch.setattr(pipeline.requests, "get",
                        lambda url, **kw: FakeResponse(zip_bytes))
    with pytest.raises(RuntimeError, match="GeoPackage"):
        pipeline.ensure_index(log=lambda _m: None)
    assert not (index_home / pipeline.INDEX_NAME).exists()


def test_insufficient_disk_space_fails_before_downloading(index_home, monkeypatch):
    monkeypatch.setattr(pipeline, "_free_bytes", lambda _p: 10 << 20)
    called = []
    monkeypatch.setattr(pipeline.requests, "get",
                        lambda url, **kw: called.append(url) or FakeResponse(b""))
    with pytest.raises(RuntimeError, match="Espace disque"):
        pipeline.ensure_index(log=lambda _m: None)
    assert called == []


def test_progress_is_reported_and_ends_at_one(index_home, monkeypatch):
    monkeypatch.setattr(pipeline.requests, "get",
                        lambda url, **kw: FakeResponse(make_index_zip()))
    seen = []
    pipeline.ensure_index(log=lambda _m: None, progress=seen.append)
    assert seen
    assert seen[-1] == 1.0
    assert all(0.0 <= f <= 1.0 for f in seen)
    assert seen == sorted(seen)


def test_env_override_is_used_without_downloading(tmp_path, monkeypatch):
    custom = tmp_path / "mine.gpkg"
    custom.write_bytes(make_gpkg_bytes())
    monkeypatch.setenv("TERRAIN3D_INDEX", str(custom))
    pipeline._index_cache.clear()
    called = []
    monkeypatch.setattr(pipeline.requests, "get",
                        lambda url, **kw: called.append(url) or FakeResponse(b""))
    assert pipeline.ensure_index(log=lambda _m: None) == custom
    assert called == []
    pipeline._index_cache.clear()


def test_clear_index_removes_everything(index_home, monkeypatch):
    monkeypatch.setattr(pipeline.requests, "get",
                        lambda url, **kw: FakeResponse(make_index_zip()))
    pipeline.ensure_index(log=lambda _m: None)
    assert (index_home / pipeline.INDEX_NAME).is_file()
    pipeline.clear_index(log=lambda _m: None)
    assert not (index_home / pipeline.INDEX_NAME).exists()
    assert not (index_home / pipeline.INDEX_STAMP_NAME).exists()
    assert "path" not in pipeline._index_cache
