# -*- coding: utf-8 -*-
"""Offline tests for LOD2 assembly: plane maths, regularization helpers, and
end-to-end mesh construction on a synthetic gable roof."""
import math

import numpy as np
import pytest

import buildings3d
from conftest import flat_ground, flat_roof, gable_roof


# --- plane maths ----------------------------------------------------------

def test_fit_plane_recovers_a_known_slope_and_orients_upward():
    g = np.linspace(0.0, 5.0, 40)
    xx, yy = np.meshgrid(g, g, indexing="ij")
    zz = 3.0 + 0.5 * xx
    pts = np.column_stack((xx.ravel(), yy.ravel(), zz.ravel()))
    n, c = buildings3d._fit_plane(pts)
    assert n[2] > 0
    # plane z = 3 + 0.5x  ->  normal proportional to (-0.5, 0, 1)
    assert n[0] / n[2] == pytest.approx(-0.5, abs=1e-6)
    assert abs(n[1]) < 1e-6
    assert buildings3d._plane_z(n, c, 0.0, 0.0) == pytest.approx(3.0, abs=1e-6)


def test_plane_z_is_constant_for_a_vertical_normal():
    n = np.array([1.0, 0.0, 0.0])
    c = np.array([0.0, 0.0, 7.0])
    z = buildings3d._plane_z(n, c, np.array([1.0, 2.0, 3.0]), np.array([4.0, 5.0, 6.0]))
    assert np.allclose(z, 7.0)


def test_rot_unrot_round_trip():
    pts = np.random.default_rng(0).normal(size=(50, 2)) * 10.0
    origin = np.array([3.0, -4.0])
    theta = 0.7
    back = buildings3d._unrot(buildings3d._rot(pts, theta, origin), theta, origin)
    np.testing.assert_allclose(back, pts, atol=1e-9)


def test_pair_line_puts_the_ridge_where_the_two_slopes_meet():
    """Two symmetric slopes meeting at x = 5 must intersect on x = 5."""
    planes = {
        0: (np.array([-0.5, 0.0, 1.0]) / math.hypot(0.5, 1.0),
            np.array([0.0, 0.0, 10.0])),                  # z = 10 + 0.5x
        1: (np.array([0.5, 0.0, 1.0]) / math.hypot(0.5, 1.0),
            np.array([10.0, 0.0, 10.0])),                 # z = 10 - 0.5(x-10)
    }
    line = buildings3d._pair_line(planes, 0, 1)
    assert line is not None
    P, Q, R = line
    # the intersection is where P*x + Q*y + R == 0
    x_ridge = -R / P
    assert x_ridge == pytest.approx(5.0, abs=1e-6)
    assert abs(Q) < 1e-9


def test_pair_line_rejects_near_parallel_planes():
    n = np.array([0.0, 0.0, 1.0])
    planes = {0: (n, np.array([0.0, 0.0, 10.0])),
              1: (n, np.array([5.0, 5.0, 10.05]))}
    assert buildings3d._pair_line(planes, 0, 1) is None


# --- regularization helpers ----------------------------------------------

def test_rdp_collapses_a_straight_line_to_its_endpoints():
    pts = np.column_stack((np.linspace(0.0, 10.0, 40), np.zeros(40)))
    simp = buildings3d._rdp(pts, tol=0.05)
    assert len(simp) == 2
    np.testing.assert_allclose(simp[0], [0.0, 0.0])
    np.testing.assert_allclose(simp[-1], [10.0, 0.0])


def test_rdp_keeps_a_real_corner():
    pts = np.array([[0.0, 0.0], [1.0, 0.0], [2.0, 0.0],
                    [2.0, 1.0], [2.0, 2.0]])
    simp = buildings3d._rdp(pts, tol=0.1)
    assert len(simp) == 3
    np.testing.assert_allclose(simp[1], [2.0, 0.0])


def test_project_polyline_snaps_onto_the_nearest_segment():
    poly = np.array([[0.0, 0.0], [10.0, 0.0]])
    q = buildings3d._project_polyline(np.array([4.0, 3.0]), poly)
    np.testing.assert_allclose(q, [4.0, 0.0], atol=1e-9)


def test_dominant_angle_follows_the_roof_orientation():
    """Slopes falling along +/-X mean the building frame is axis-aligned."""
    planes = {0: (np.array([-0.45, 0.0, 0.9]), np.array([0.0, 0.0, 10.0])),
              1: (np.array([0.45, 0.0, 0.9]), np.array([10.0, 0.0, 10.0]))}
    seg = np.array([0] * 100 + [1] * 100)
    pts = np.zeros((200, 3))
    theta = buildings3d._dominant_angle(pts, seg, planes)
    assert abs(math.sin(4 * theta)) < 1e-6      # a multiple of 45 deg


def test_dissolve_small_absorbs_a_sliver_patch():
    L = np.zeros((20, 20), dtype=np.int64)
    L[5:7, 5:7] = 1                              # 4 cells, below MIN_PLANE_CELLS
    footprint = np.ones((20, 20), dtype=bool)
    out = buildings3d._dissolve_small(L.copy(), footprint, min_cells=16)
    assert (out == 1).sum() == 0
    assert (out == 0).all()


def test_adjacent_pairs_finds_the_shared_boundary():
    L = np.full((10, 10), 0, dtype=np.int64)
    L[5:, :] = 1
    assert buildings3d._adjacent_pairs(L) == {(0, 1)}


def test_adjacent_pairs_ignores_unlabelled_cells():
    L = np.full((10, 10), -1, dtype=np.int64)
    L[0:3, :] = 0
    assert buildings3d._adjacent_pairs(L) == set()


# --- end to end -----------------------------------------------------------

@pytest.fixture(scope="module")
def gable_model():
    pts, ridge_x, ridge_z = gable_roof()
    ground = flat_ground(n=80, size=40.0, z=10.0)
    model = buildings3d.build_models(pts, ground, log=lambda _m: None)
    return model, ridge_x, ridge_z


def test_build_models_produces_a_watertight_looking_mesh(gable_model):
    model, _rx, _rz = gable_model
    assert model is not None
    assert model["n_buildings"] == 1
    assert model["n_planes"] == 2
    assert len(model["roof_tris"]) > 0
    assert len(model["wall_tris"]) > 0
    nv = len(model["verts"])
    assert model["roof_tris"].max() < nv
    assert model["wall_tris"].max() < nv
    assert model["roof_tris"].min() >= 0
    assert model["wall_tris"].min() >= 0


def test_roof_apex_matches_the_synthetic_ridge_height(gable_model):
    model, _rx, ridge_z = gable_model
    roof_v = model["verts"][np.unique(model["roof_tris"])]
    assert roof_v[:, 2].max() == pytest.approx(ridge_z, abs=0.35)


def test_walls_reach_down_to_the_ground(gable_model):
    model, _rx, _rz = gable_model
    wall_v = model["verts"][np.unique(model["wall_tris"])]
    # ground sits at z = 10, walls are dropped WALL_BASE_DROP below it
    assert wall_v[:, 2].min() == pytest.approx(10.0 - buildings3d.WALL_BASE_DROP, abs=0.2)


def test_build_models_returns_none_when_there_is_no_roof():
    pts = flat_roof(width=0.4, length=0.4, spacing=0.2)
    ground = flat_ground(n=20, size=20.0)
    assert buildings3d.build_models(pts, ground, log=lambda _m: None) is None


def test_flat_roof_yields_a_single_plane_model():
    pts = flat_roof(z=16.0)
    ground = flat_ground(n=80, size=40.0, z=10.0)
    model = buildings3d.build_models(pts, ground, log=lambda _m: None)
    assert model is not None
    assert model["n_planes"] == 1
    roof_v = model["verts"][np.unique(model["roof_tris"])]
    assert roof_v[:, 2].max() == pytest.approx(16.0, abs=0.2)
    assert roof_v[:, 2].min() == pytest.approx(16.0, abs=0.2)
