# -*- coding: utf-8 -*-
"""Offline tests for the pure geometry / encoding helpers in pipeline.py."""
import math

import numpy as np
import pytest

import pipeline
from conftest import flat_ground


# --- AOI ------------------------------------------------------------------

def test_aoi_bbox_is_centred_and_widens_with_latitude():
    lon0, lat0, lon1, lat1 = pipeline._aoi_bbox(46.8, -71.2, 150.0)
    assert lon0 < -71.2 < lon1
    assert lat0 < 46.8 < lat1
    # a degree of longitude is shorter than a degree of latitude this far north
    assert (lon1 - lon0) > (lat1 - lat0)


def test_aoi_geom_polygon_takes_precedence_over_radius():
    aoi = [(46.80, -71.21), (46.80, -71.19), (46.82, -71.19), (46.82, -71.21)]
    geom = pipeline._aoi_geom(46.81, -71.20, 10_000.0, aoi=aoi)
    # the polygon wins: a huge radius must not inflate it
    minx, miny, maxx, maxy = geom.bounds
    assert minx == pytest.approx(-71.21)
    assert maxx == pytest.approx(-71.19)
    assert miny == pytest.approx(46.80)
    assert maxy == pytest.approx(46.82)


def test_aoi_geom_circle_contains_centre_and_excludes_far_point():
    geom = pipeline._aoi_geom(46.81, -71.20, 150.0)
    from shapely.geometry import Point
    assert geom.contains(Point(-71.20, 46.81))
    assert not geom.contains(Point(-71.20, 46.83))   # ~2 km north


# --- thinning / subsampling -----------------------------------------------

def test_thin_lowest_always_returns_points_and_cell():
    pts = flat_ground(n=20)
    kept, cell = pipeline.thin_lowest(pts, target=10_000)   # no thinning needed
    assert kept.shape == pts.shape
    assert cell == pipeline.THIN_START_CELL

    kept, cell = pipeline.thin_lowest(pts, target=50)       # thinning needed
    assert len(kept) <= 50
    assert cell > 0


def test_thin_lowest_keeps_the_lowest_point_of_each_cell():
    # two points in the same 0.4 m cell, 5 m apart in Z
    pts = np.array([[0.10, 0.10, 100.0],
                    [0.20, 0.20, 105.0],
                    [50.0, 50.0, 7.0]])
    kept, _ = pipeline.thin_lowest(pts, target=2)
    zs = sorted(kept[:, 2].tolist())
    assert 105.0 not in zs          # the higher of the colocated pair is dropped
    assert 100.0 in zs and 7.0 in zs


def test_subsample_caps_and_is_deterministic():
    pts = flat_ground(n=40)
    a = pipeline.subsample(pts, 100)
    b = pipeline.subsample(pts, 100)
    assert len(a) == 100
    np.testing.assert_array_equal(a, b)
    # under the cap the array is returned untouched
    assert pipeline.subsample(pts, len(pts) + 1) is pts


# --- quantization ---------------------------------------------------------

def test_q16_round_trips_within_quantization_error():
    pts = flat_ground(n=30) * np.array([1.0, 1.0, 3.0])
    lo = pts.min(axis=0)
    span = pts.max(axis=0) - lo
    q = pipeline.q16(pts, lo, span)
    back = lo + q.astype(np.float64) / 65535.0 * span
    assert np.abs(back - pts).max() < span.max() / 65535.0 * 2


def test_q16_handles_zero_span_without_dividing_by_zero():
    pts = np.array([[5.0, 5.0, 5.0], [5.0, 5.0, 5.0]])
    q = pipeline.q16(pts, np.zeros(3), np.zeros(3))
    assert np.isfinite(q).all()


def test_q16_clips_out_of_range_values():
    pts = np.array([[-100.0, 200.0, 0.5]])
    q = pipeline.q16(pts, np.zeros(3), np.ones(3))
    assert q[0, 0] == 0
    assert q[0, 1] == 65535


# --- TIN ------------------------------------------------------------------

def test_build_tin_triangulates_a_flat_field():
    ground = flat_ground(n=40, size=20.0)
    verts, tris = pipeline.build_tin(ground, log=lambda _m: None, target=500)
    assert len(verts) <= 500
    assert len(tris) > 0
    assert tris.max() < len(verts)
    assert tris.shape[1] == 3


def test_build_tin_integral_mode_keeps_every_distinct_xy():
    ground = flat_ground(n=25, size=20.0)
    verts, tris = pipeline.build_tin(ground, log=lambda _m: None, target=0)
    assert len(verts) == len(ground)     # no duplicate XY in the synthetic grid
    assert len(tris) > 0


def test_build_tin_drops_long_triangles_spanning_a_gap():
    """Two clusters 200 m apart must not be bridged by sliver triangles."""
    left = flat_ground(n=20, size=10.0)
    right = flat_ground(n=20, size=10.0, seed=3) + np.array([200.0, 0.0, 0.0])
    ground = np.vstack((left, right))
    verts, tris = pipeline.build_tin(ground, log=lambda _m: None, target=0)
    a, b, c = verts[tris[:, 0]], verts[tris[:, 1]], verts[tris[:, 2]]
    longest = np.sqrt(np.maximum.reduce([
        ((a - b) ** 2).sum(1), ((b - c) ** 2).sum(1), ((c - a) ** 2).sum(1)]))
    assert longest.max() < 100.0


# --- payload --------------------------------------------------------------

def test_encode_payload_shapes_and_counts():
    ground = flat_ground(n=30, size=20.0)
    verts, tris = pipeline.build_tin(ground, log=lambda _m: None, target=400)
    classes = {"sol": np.column_stack((ground, np.full((len(ground), 2), 1.0)))}
    payload = pipeline.encode_payload(verts, tris, classes, (0.0, 0.0),
                                      log=lambda _m: None)
    assert payload["tin"]["nverts"] == len(verts)
    assert payload["tin"]["ntris"] == len(tris)
    assert payload["classes"]["sol"]["n"] == len(ground)
    assert len(payload["lo"]) == 3 and len(payload["span"]) == 3
    assert all(s > 0 for s in payload["span"])
    # intensity column present -> encoded
    assert "inten" in payload["classes"]["sol"]


def test_encode_payload_hag_is_normalised_and_bounded():
    ground = flat_ground(n=20, size=20.0)
    verts, tris = pipeline.build_tin(ground, log=lambda _m: None, target=200)
    pts = np.column_stack((ground[:50], np.full((50, 2), 1.0)))
    hags = {"batiments": np.linspace(0.0, 8.0, 50)}
    payload = pipeline.encode_payload(verts, tris, {"batiments": pts}, (0.0, 0.0),
                                      log=lambda _m: None, hags=hags)
    ent = payload["classes"]["batiments"]
    assert ent["hagMax"] == pytest.approx(8.0)
    assert "hag" in ent
