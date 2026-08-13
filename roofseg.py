# -*- coding: utf-8 -*-
"""
Roof plane segmentation on building-class points — TerraScan-style.

Steps:
  1. Cluster building points into individual buildings (occupancy grid,
     morphological closing, connected components — max-gap rule).
  2. Per-point PCA normals + curvature (k-NN, vectorized batched eigh).
  3. Curvature-seeded region growing: a point joins a plane if its
     point-to-plane distance is within PLANARITY_TOL and its normal agrees
     with the plane normal within ANGLE_TOL. Plane refitted as it grows.

This is the foundation for LOD2 v2 (ridge intersection + regularization
come after). Validation output: LAZ colored by segment for TerraScan review.
"""
import math
import time

import numpy as np
from scipy import ndimage
from scipy.spatial import cKDTree

K_NEIGHBORS = 12
PLANARITY_TOL = 0.15      # m, point-to-plane distance
ANGLE_TOL_DEG = 25.0      # normal agreement within a plane
MIN_SEG_PTS = 40
MAX_GAP_CELL = 0.5        # m, building clustering grid
REFIT_EVERY = 250
MAX_ROOF_SLOPE_DEG = 75.0  # steeper fits are walls/antennas, rejected as seeds


GRID_MARGIN = 2   # cells of empty border kept around the occupancy grid


def cluster_buildings(pts, cell=MAX_GAP_CELL):
    """Label points by building using occupancy grid + closing + 8-conn components.

    The grid carries an empty margin: binary_closing erodes with border_value=0,
    so a grid sized exactly to the points would shave off each building's outer
    ring of cells and leave those (eave) points unlabelled.
    """
    x0, y0 = pts[:, 0].min(), pts[:, 1].min()
    ix = ((pts[:, 0] - x0) / cell).astype(np.int64) + GRID_MARGIN
    iy = ((pts[:, 1] - y0) / cell).astype(np.int64) + GRID_MARGIN
    nx = int(ix.max()) + 1 + GRID_MARGIN
    ny = int(iy.max()) + 1 + GRID_MARGIN
    occ = np.zeros((nx, ny), dtype=bool)
    occ[ix, iy] = True
    closed = ndimage.binary_closing(occ, structure=np.ones((3, 3)))
    lbl, n = ndimage.label(closed, structure=np.ones((3, 3)))
    return lbl[ix, iy], n


def pca_normals(pts, k=K_NEIGHBORS):
    """Batched PCA normals + curvature for all points."""
    tree = cKDTree(pts)
    _, nn = tree.query(pts, k=k)
    nbh = pts[nn]                                  # (N, k, 3)
    nbh = nbh - nbh.mean(axis=1, keepdims=True)
    cov = np.einsum("nki,nkj->nij", nbh, nbh) / k  # (N, 3, 3)
    w, v = np.linalg.eigh(cov)                     # ascending eigenvalues
    normals = v[:, :, 0]
    flip = normals[:, 2] < 0
    normals[flip] = -normals[flip]
    curvature = w[:, 0] / np.maximum(w.sum(axis=1), 1e-12)
    return normals, curvature, tree, nn


def _fit_plane(pts):
    c = pts.mean(axis=0)
    q = pts - c
    cov = q.T @ q
    w, v = np.linalg.eigh(cov)
    n = v[:, 0]
    if n[2] < 0:
        n = -n
    return n, c


def grow_planes(pts, normals, curvature, nn,
                tol=PLANARITY_TOL, ang_tol_deg=ANGLE_TOL_DEG,
                min_pts=MIN_SEG_PTS):
    """Region growing over the k-NN graph. Returns per-point segment id (-1 = unassigned)."""
    n_pts = len(pts)
    seg = np.full(n_pts, -1, dtype=np.int64)
    cos_tol = math.cos(math.radians(ang_tol_deg))
    max_slope_nz = math.cos(math.radians(MAX_ROOF_SLOPE_DEG))
    order = np.argsort(curvature)
    seg_id = 0

    for seed in order:
        if seg[seed] >= 0:
            continue
        if normals[seed, 2] < max_slope_nz:
            continue
        pn, pc = normals[seed].copy(), pts[seed].copy()
        members = [seed]
        seg[seed] = seg_id
        queue = [seed]
        since_refit = 0
        while queue:
            cur = queue.pop()
            for nb in nn[cur]:
                if seg[nb] >= 0:
                    continue
                if abs(np.dot(pts[nb] - pc, pn)) > tol:
                    continue
                if np.dot(normals[nb], pn) < cos_tol:
                    continue
                seg[nb] = seg_id
                members.append(nb)
                queue.append(nb)
                since_refit += 1
                if since_refit >= REFIT_EVERY:
                    pn, pc = _fit_plane(pts[np.asarray(members)])
                    since_refit = 0
        if len(members) < min_pts:
            seg[np.asarray(members)] = -2   # too small, discarded
        else:
            seg_id += 1
    seg[seg == -2] = -1
    return seg, seg_id


def segment_roofs(bpts, log=print):
    """Full segmentation. Returns (labels_building, seg_global, stats).
    seg_global is a per-point roof-plane id unique across buildings (-1 unassigned)."""
    t0 = time.time()
    bld, n_bld = cluster_buildings(bpts)
    log(f"Segmentation: {n_bld} batiment(s), {len(bpts):,} points de toit")

    seg_global = np.full(len(bpts), -1, dtype=np.int64)
    next_id = 0
    n_planes_total = 0
    residuals = []

    for b in range(1, n_bld + 1):
        idx = np.flatnonzero(bld == b)
        if len(idx) < MIN_SEG_PTS:
            continue
        pts = bpts[idx]
        normals, curvature, _tree, nn = pca_normals(pts, k=min(K_NEIGHBORS, len(pts) - 1))
        seg, n_seg = grow_planes(pts, normals, curvature, nn)
        assigned = seg >= 0
        seg_global[idx[assigned]] = seg[assigned] + next_id
        next_id += n_seg
        n_planes_total += n_seg
        for s in range(n_seg):
            m = pts[seg == s]
            n, c = _fit_plane(m)
            residuals.append(np.abs((m - c) @ n).mean())

    stats = {
        "n_buildings": n_bld,
        "n_planes": n_planes_total,
        "pct_assigned": 100.0 * float((seg_global >= 0).sum()) / max(len(bpts), 1),
        "mean_residual_mm": 1000.0 * float(np.mean(residuals)) if residuals else 0.0,
        "seconds": time.time() - t0,
    }
    log(f"Segmentation: {n_planes_total} plan(s), "
        f"{stats['pct_assigned']:.1f}% des points assignes, "
        f"residu moyen {stats['mean_residual_mm']:.0f} mm, {stats['seconds']:.1f}s")
    return bld, seg_global, stats


def write_debug_laz(bpts, seg_global, out_path, epsg, log=print):
    """LAZ colored per roof plane (random RGB) for review in TerraScan/CloudCompare."""
    import laspy

    header = laspy.LasHeader(point_format=3, version="1.2")
    header.scales = (0.001, 0.001, 0.001)
    header.offsets = bpts.min(axis=0)
    las = laspy.LasData(header)
    las.x, las.y, las.z = bpts[:, 0], bpts[:, 1], bpts[:, 2]
    las.classification = np.where(seg_global >= 0, 6, 1).astype(np.uint8)

    rng = np.random.default_rng(7)
    n_seg = int(seg_global.max()) + 1 if seg_global.max() >= 0 else 0
    palette = rng.integers(20, 255, size=(max(n_seg, 1), 3), dtype=np.uint16) * 256
    rgb = np.zeros((len(bpts), 3), dtype=np.uint16)
    assigned = seg_global >= 0
    rgb[assigned] = palette[seg_global[assigned]]
    rgb[~assigned] = 30 * 256
    las.red, las.green, las.blue = rgb[:, 0], rgb[:, 1], rgb[:, 2]
    las.point_source_id = np.clip(seg_global + 1, 0, 65535).astype(np.uint16)
    las.write(str(out_path))
    log(f"LAZ diagnostic ecrit: {out_path} (RGB par plan, point_source_id = no du plan)")
    return out_path
