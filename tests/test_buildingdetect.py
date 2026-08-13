# -*- coding: utf-8 -*-
"""Offline tests for rule-based building detection (used when class 6 is absent)."""
import numpy as np
import pytest

import buildingdetect
from buildingdetect import detect_buildings
from conftest import flat_ground, flat_roof, gable_roof


def _scatter_vegetation(n=4000, size=40.0, ground_z=10.0, seed=7):
    """Multi-return points at random heights — the thing that must NOT be
    detected as a building."""
    rng = np.random.default_rng(seed)
    xy = rng.uniform(0.0, size, (n, 2))
    z = ground_z + rng.uniform(3.0, 12.0, n)
    inten = rng.uniform(0, 200, n)
    nret = rng.integers(2, 5, n).astype(float)     # multi-return = vegetation
    return np.column_stack((xy, z, inten, nret))


def _as_lidar(pts, nret=1.0, inten=120.0):
    return np.column_stack((pts, np.full(len(pts), inten), np.full(len(pts), nret)))


def test_detects_a_large_flat_roof():
    ground = flat_ground(n=80, size=40.0, z=10.0)
    roof = _as_lidar(flat_roof(width=12.0, length=12.0, z=16.0))
    mask = detect_buildings(roof, ground, log=lambda _m: None)
    assert mask.mean() > 0.8


def test_detects_a_gable_roof():
    ground = flat_ground(n=80, size=40.0, z=10.0)
    pts, _rx, _rz = gable_roof(eave_z=13.0, ridge_rise=2.5)
    mask = detect_buildings(_as_lidar(pts), ground, log=lambda _m: None)
    assert mask.mean() > 0.8


def test_does_not_flag_scattered_vegetation():
    ground = flat_ground(n=80, size=40.0, z=10.0)
    veg = _scatter_vegetation()
    mask = detect_buildings(veg, ground, log=lambda _m: None)
    assert mask.mean() < 0.10


def test_separates_a_roof_from_surrounding_vegetation():
    ground = flat_ground(n=80, size=40.0, z=10.0)
    roof = _as_lidar(flat_roof(width=12.0, length=12.0, z=16.0, x0=14.0, y0=14.0))
    veg = _scatter_vegetation(n=3000)
    pts = np.vstack((veg, roof))
    truth = np.zeros(len(pts), dtype=bool)
    truth[len(veg):] = True

    mask = detect_buildings(pts, ground, log=lambda _m: None)
    tp = int((mask & truth).sum())
    fp = int((mask & ~truth).sum())
    fn = int((~mask & truth).sum())
    precision = tp / max(tp + fp, 1)
    recall = tp / max(tp + fn, 1)
    assert precision > 0.75
    assert recall > 0.75


def test_ignores_points_below_the_height_threshold():
    """A roof lying on the ground is not a building."""
    ground = flat_ground(n=80, size=40.0, z=10.0)
    low = _as_lidar(flat_roof(width=12.0, length=12.0,
                              z=10.0 + buildingdetect.HAG_MIN - 0.5))
    mask = detect_buildings(low, ground, log=lambda _m: None)
    assert not mask.any()


def test_rejects_a_surface_smaller_than_the_minimum_area():
    ground = flat_ground(n=80, size=40.0, z=10.0)
    tiny = _as_lidar(flat_roof(width=1.5, length=1.5, z=16.0, spacing=0.1))
    mask = detect_buildings(tiny, ground, log=lambda _m: None)
    assert not mask.any()


def test_rejects_a_multi_return_planar_surface():
    """Planar but multi-return (tree canopy top) is not a hard roof."""
    ground = flat_ground(n=80, size=40.0, z=10.0)
    canopy = _as_lidar(flat_roof(width=12.0, length=12.0, z=16.0), nret=3.0)
    mask = detect_buildings(canopy, ground, log=lambda _m: None)
    assert mask.mean() < 0.10


def test_returns_empty_mask_for_too_few_points():
    ground = flat_ground(n=20, size=20.0)
    pts = _as_lidar(np.zeros((5, 3)))
    mask = detect_buildings(pts, ground, log=lambda _m: None)
    assert mask.shape == (5,)
    assert not mask.any()


def test_mask_length_always_matches_the_input():
    ground = flat_ground(n=80, size=40.0, z=10.0)
    pts = np.vstack((_scatter_vegetation(n=1500),
                     _as_lidar(flat_roof(width=12.0, length=12.0, z=16.0))))
    mask = detect_buildings(pts, ground, log=lambda _m: None)
    assert mask.shape == (len(pts),)
    assert mask.dtype == bool
