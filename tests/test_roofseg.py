# -*- coding: utf-8 -*-
"""Offline tests for roof-plane segmentation on synthetic roofs."""
import numpy as np
import pytest

import roofseg
from conftest import flat_roof, gable_roof


def test_cluster_buildings_separates_two_distant_blobs():
    a = flat_roof(x0=0.0, y0=0.0)
    b = flat_roof(x0=40.0, y0=40.0, seed=5)
    pts = np.vstack((a, b))
    labels, n = roofseg.cluster_buildings(pts)
    assert n == 2
    assert len(np.unique(labels)) == 2


def test_cluster_buildings_keeps_a_contiguous_roof_whole():
    pts, _rx, _rz = gable_roof()
    labels, n = roofseg.cluster_buildings(pts)
    assert n == 1


def test_pca_normals_are_vertical_on_a_flat_roof():
    pts = flat_roof()
    normals, curvature, _tree, _nn = roofseg.pca_normals(pts)
    assert np.abs(normals[:, 2]).min() > 0.99
    assert (normals[:, 2] > 0).all()          # normals are oriented upward
    assert curvature.max() < 0.05             # a plane has near-zero curvature


def test_pca_normals_match_a_known_slope():
    """A 30 deg slope has a normal with nz = cos(30 deg)."""
    spacing = 0.15
    g = np.arange(0.0, 8.0, spacing)
    xx, yy = np.meshgrid(g, g, indexing="ij")
    zz = 10.0 + np.tan(np.radians(30.0)) * xx
    pts = np.column_stack((xx.ravel(), yy.ravel(), zz.ravel()))
    normals, _c, _t, _nn = roofseg.pca_normals(pts)
    assert np.median(normals[:, 2]) == pytest.approx(np.cos(np.radians(30.0)), abs=0.02)


def test_gable_roof_segments_into_two_planes():
    pts, _rx, _rz = gable_roof()
    _bld, seg, stats = roofseg.segment_roofs(pts, log=lambda _m: None)
    assert stats["n_buildings"] == 1
    assert stats["n_planes"] == 2
    assert stats["pct_assigned"] > 90.0
    assert stats["mean_residual_mm"] < 60.0
    assert set(np.unique(seg[seg >= 0])) == {0, 1}


def test_gable_segments_split_on_the_ridge():
    pts, ridge_x, _rz = gable_roof()
    _bld, seg, _stats = roofseg.segment_roofs(pts, log=lambda _m: None)
    left = pts[(seg == 0)][:, 0].mean()
    right = pts[(seg == 1)][:, 0].mean()
    lo, hi = sorted((left, right))
    assert lo < ridge_x < hi


def test_flat_roof_is_a_single_plane():
    pts = flat_roof()
    _bld, _seg, stats = roofseg.segment_roofs(pts, log=lambda _m: None)
    assert stats["n_planes"] == 1


def test_two_buildings_get_independent_plane_ids():
    a, _rx, _rz = gable_roof(x0=0.0, y0=0.0)
    b = flat_roof(x0=50.0, y0=50.0)
    pts = np.vstack((a, b))
    _bld, seg, stats = roofseg.segment_roofs(pts, log=lambda _m: None)
    assert stats["n_buildings"] == 2
    assert stats["n_planes"] == 3          # 2 gable slopes + 1 flat roof
    assert len(np.unique(seg[seg >= 0])) == 3


def test_segmentation_ignores_clusters_below_the_minimum():
    pts = flat_roof(width=0.6, length=0.6, spacing=0.2)   # a handful of points
    _bld, seg, stats = roofseg.segment_roofs(pts, log=lambda _m: None)
    assert stats["n_planes"] == 0
    assert (seg < 0).all()
