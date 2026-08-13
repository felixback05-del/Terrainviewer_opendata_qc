# -*- coding: utf-8 -*-
"""Shared fixtures and synthetic geometry builders.

Every test in this package runs offline: no LiDAR download, no MERN index, no
cadastre or imagery request. Anything that needs the network lives in
`validation/` instead.
"""
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def flat_ground(n=60, size=40.0, z=10.0, seed=0):
    """(n*n, 3) ground points on a horizontal plane, jittered in Z."""
    rng = np.random.default_rng(seed)
    g = np.linspace(0.0, size, n)
    xx, yy = np.meshgrid(g, g, indexing="ij")
    zz = np.full(xx.size, z) + rng.normal(0.0, 0.01, xx.size)
    return np.column_stack((xx.ravel(), yy.ravel(), zz))


def gable_roof(width=10.0, length=14.0, eave_z=13.0, ridge_rise=2.5,
               spacing=0.18, x0=12.0, y0=12.0, seed=1):
    """Points on a symmetric two-slope roof, ridge running along +Y.

    Returns (points, ridge_x, ridge_z) so tests can assert on the exact ridge.
    """
    rng = np.random.default_rng(seed)
    xs = np.arange(0.0, width + spacing, spacing)
    ys = np.arange(0.0, length + spacing, spacing)
    xx, yy = np.meshgrid(xs, ys, indexing="ij")
    half = width / 2.0
    # height falls linearly from the ridge at x = half towards both eaves
    zz = eave_z + ridge_rise * (1.0 - np.abs(xx - half) / half)
    pts = np.column_stack((xx.ravel() + x0, yy.ravel() + y0, zz.ravel()))
    pts[:, 2] += rng.normal(0.0, 0.01, len(pts))
    return pts, x0 + half, eave_z + ridge_rise


def flat_roof(width=8.0, length=8.0, z=16.0, spacing=0.2, x0=12.0, y0=12.0, seed=2):
    rng = np.random.default_rng(seed)
    xs = np.arange(0.0, width + spacing, spacing)
    ys = np.arange(0.0, length + spacing, spacing)
    xx, yy = np.meshgrid(xs, ys, indexing="ij")
    pts = np.column_stack((xx.ravel() + x0, yy.ravel() + y0,
                           np.full(xx.size, z)))
    pts[:, 2] += rng.normal(0.0, 0.01, len(pts))
    return pts


@pytest.fixture
def ground():
    return flat_ground()


@pytest.fixture
def tin_verts(ground):
    return ground.copy()
