# -*- coding: utf-8 -*-
"""Tests for LAZ tile downloading and the on-disk tile cache."""
import pytest

import pipeline
from test_index_cache import FakeResponse


class FakeRow(dict):
    """Stands in for a GeoDataFrame row: dict access plus .get()."""
    def __getitem__(self, k):
        return dict.__getitem__(self, k)


def make_rows(n=2, size_mo=1.0):
    return [FakeRow({"TELECHARGEMENT_TUILE": f"https://example.invalid/data/tile_{i}.laz",
                     "NOM_TUILE": f"tile_{i}", "TAILLE_MO": size_mo,
                     "CODE_EPSG": "2949"})
            for i in range(n)]


class FakeGdf:
    def __init__(self, rows):
        self._rows = rows

    def iterrows(self):
        return enumerate(self._rows)


def body_of(size_mo=1.0):
    return b"\x00" * int(size_mo * 1e6)


# --- filename safety ------------------------------------------------------

@pytest.mark.parametrize("url", [
    "https://x.invalid/a/../../../../evil.laz",
    "https://x.invalid/a/..%2f..%2fevil.laz",
    "https://x.invalid/a/tile.laz?token=1",
    "https://x.invalid/a/C:\\Windows\\evil.laz",
    "https://x.invalid/a/.hidden",
])
def test_tile_names_stay_inside_the_cache(tmp_path, url):
    """The index is remote data: a tile name must never resolve outside the cache."""
    row = FakeRow({"NOM_TUILE": "t1"})
    name = pipeline._safe_tile_name(url, row)
    assert "/" not in name and "\\" not in name
    assert not name.startswith(".")
    resolved = (tmp_path / name).resolve()
    assert resolved.parent == tmp_path.resolve()


def test_tile_name_falls_back_to_the_tile_id():
    row = FakeRow({"NOM_TUILE": "31H02NE"})
    assert pipeline._safe_tile_name("https://x.invalid/data/", row) == "31H02NE.laz"


# --- cached-file validation ----------------------------------------------

def test_cached_tile_rejected_when_much_smaller_than_expected(tmp_path):
    p = tmp_path / "t.laz"
    p.write_bytes(b"\x00" * 1000)
    assert not pipeline._cached_tile_ok(p, expected_bytes=1e6)


def test_cached_tile_accepted_at_expected_size(tmp_path):
    p = tmp_path / "t.laz"
    p.write_bytes(b"\x00" * int(1e6))
    assert pipeline._cached_tile_ok(p, expected_bytes=1e6)


def test_cached_tile_accepted_when_no_size_is_known(tmp_path):
    p = tmp_path / "t.laz"
    p.write_bytes(b"\x00" * 10)
    assert pipeline._cached_tile_ok(p, expected_bytes=0)


def test_empty_cached_tile_is_rejected(tmp_path):
    p = tmp_path / "t.laz"
    p.write_bytes(b"")
    assert not pipeline._cached_tile_ok(p, expected_bytes=0)


# --- download flow --------------------------------------------------------

def test_tiles_are_downloaded_and_reused_from_cache(tmp_path, monkeypatch):
    rows = make_rows(2)
    calls = []
    monkeypatch.setattr(pipeline.requests, "get",
                        lambda url, **kw: calls.append(url) or FakeResponse(body_of()))
    out = pipeline.download_tiles(FakeGdf(rows), tmp_path, log=lambda _m: None)
    assert len(out) == 2
    assert all(p.is_file() for p, _r in out)
    assert len(calls) == 2

    out2 = pipeline.download_tiles(FakeGdf(rows), tmp_path, log=lambda _m: None)
    assert len(out2) == 2
    assert len(calls) == 2                  # served from cache


def test_truncated_tile_is_not_promoted_into_the_cache(tmp_path, monkeypatch):
    # the body must span several chunks for the server to hang up mid-stream
    rows = make_rows(1, size_mo=8.0)
    body = body_of(8.0)
    monkeypatch.setattr(pipeline.requests, "get",
                        lambda url, **kw: FakeResponse(body, cut_after=len(body) // 4))
    monkeypatch.setattr(pipeline.time, "sleep", lambda _s: None)
    with pytest.raises(RuntimeError, match="Aucune tuile"):
        pipeline.download_tiles(FakeGdf(rows), tmp_path, log=lambda _m: None)
    assert list(tmp_path.glob("*.laz")) == []
    assert list(tmp_path.glob("*.part")) == []


def test_a_transient_failure_is_retried(tmp_path, monkeypatch):
    rows = make_rows(1)
    attempts = {"n": 0}

    def flaky(url, **kw):
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise OSError("connexion reinitialisee")
        return FakeResponse(body_of())

    monkeypatch.setattr(pipeline.requests, "get", flaky)
    monkeypatch.setattr(pipeline.time, "sleep", lambda _s: None)
    out = pipeline.download_tiles(FakeGdf(rows), tmp_path, log=lambda _m: None)
    assert len(out) == 1
    assert attempts["n"] == 3


def test_one_dead_tile_does_not_sink_the_whole_batch(tmp_path, monkeypatch):
    rows = make_rows(3)

    def selective(url, **kw):
        if url.endswith("tile_1.laz"):
            raise OSError("404")
        return FakeResponse(body_of())

    monkeypatch.setattr(pipeline.requests, "get", selective)
    monkeypatch.setattr(pipeline.time, "sleep", lambda _s: None)
    msgs = []
    out = pipeline.download_tiles(FakeGdf(rows), tmp_path, log=msgs.append)
    assert len(out) == 2
    assert any("manquante" in m for m in msgs)


def test_all_tiles_failing_raises(tmp_path, monkeypatch):
    rows = make_rows(2)
    monkeypatch.setattr(pipeline.requests, "get",
                        lambda url, **kw: (_ for _ in ()).throw(OSError("reseau")))
    monkeypatch.setattr(pipeline.time, "sleep", lambda _s: None)
    with pytest.raises(RuntimeError, match="Aucune tuile"):
        pipeline.download_tiles(FakeGdf(rows), tmp_path, log=lambda _m: None)


def test_an_incomplete_cached_tile_is_refetched(tmp_path, monkeypatch):
    rows = make_rows(1)
    stale = tmp_path / "tile_0.laz"
    tmp_path.mkdir(parents=True, exist_ok=True)
    stale.write_bytes(b"\x00" * 5000)       # far below the 1 Mo announced
    calls = []
    monkeypatch.setattr(pipeline.requests, "get",
                        lambda url, **kw: calls.append(url) or FakeResponse(body_of()))
    out = pipeline.download_tiles(FakeGdf(rows), tmp_path, log=lambda _m: None)
    assert len(calls) == 1
    assert out[0][0].stat().st_size == int(1e6)


def test_stale_part_files_are_swept(tmp_path, monkeypatch):
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "leftover.laz.part").write_bytes(b"\x00" * 100)
    rows = make_rows(1)
    monkeypatch.setattr(pipeline.requests, "get",
                        lambda url, **kw: FakeResponse(body_of()))
    pipeline.download_tiles(FakeGdf(rows), tmp_path, log=lambda _m: None)
    assert list(tmp_path.glob("*.part")) == []


def test_progress_reaches_one(tmp_path, monkeypatch):
    rows = make_rows(3)
    monkeypatch.setattr(pipeline.requests, "get",
                        lambda url, **kw: FakeResponse(body_of()))
    seen = []
    pipeline.download_tiles(FakeGdf(rows), tmp_path, log=lambda _m: None,
                            progress=seen.append)
    assert seen
    assert seen[-1] == pytest.approx(1.0, abs=1e-6)
    assert all(0.0 <= f <= 1.0 for f in seen)


# --- cache maintenance ----------------------------------------------------

def test_cache_size_and_clearing(tmp_path):
    for i in range(3):
        (tmp_path / f"t{i}.laz").write_bytes(b"\x00" * int(1e6))
    assert pipeline.cache_size_bytes(tmp_path) == pytest.approx(3e6)

    freed = pipeline.clear_tile_cache(tmp_path, log=lambda _m: None, keep_bytes=int(1.5e6))
    assert freed == pytest.approx(2e6)
    assert pipeline.cache_size_bytes(tmp_path) == pytest.approx(1e6)

    pipeline.clear_tile_cache(tmp_path, log=lambda _m: None)
    assert pipeline.cache_size_bytes(tmp_path) == 0


def test_cache_size_of_missing_dir_is_zero(tmp_path):
    assert pipeline.cache_size_bytes(tmp_path / "nope") == 0
