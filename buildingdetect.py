# -*- coding: utf-8 -*-
"""
Building detection for datasets without a building classification.

Rule-based, no ML: above-ground points forming large, coherent, not-too-steep
planar regions are buildings; scattered/multi-normal clusters are vegetation.
Reuses the roofseg plane-growing engine.
"""
import math

import numpy as np

import roofseg

HAG_MIN = 2.5            # m above ground before a point is a candidate
MAX_INPUT = 500_000      # subsample cap for the detector
PLANE_TOL = 0.20         # looser than classified data (raw returns noisier)
ANGLE_TOL = 30.0
MIN_SEG_PTS = 80
MIN_AREA_M2 = 18.0       # a real roof, not a picnic table
MAX_SLOPE_DEG = 75.0
FOOT_CELL = 0.5
MIN_SINGLE_ECHO = 0.55   # roofs are hard surfaces: single-return dominant

# second pass: small planar details attached to an accepted main plane
SMALL_MIN_PTS = 20
SMALL_MIN_AREA = 2.5     # m2 — dormers, porch roofs, extensions
SMALL_MIN_ECHO = 0.45
ATTACH_DIST = 1.0        # m — max gap to the accepted building surface


def detect_buildings(pts, tin_verts, log=print):
    """pts: (N,>=3) candidate points (typically 'non classe' class 1).
    Returns a boolean mask over pts marking detected building points."""
    from scipy.spatial import cKDTree

    mask_out = np.zeros(len(pts), dtype=bool)
    if len(pts) < MIN_SEG_PTS:
        return mask_out

    g = cKDTree(tin_verts[:, :2])
    _, gi = g.query(pts[:, :2], k=1)
    hag = pts[:, 2] - tin_verts[gi, 2]
    cand_idx = np.flatnonzero(hag >= HAG_MIN)
    if len(cand_idx) < MIN_SEG_PTS:
        return mask_out

    sub = cand_idx
    if len(sub) > MAX_INPUT:
        sub = np.random.default_rng(11).choice(sub, MAX_INPUT, replace=False)
    p = pts[sub][:, :3]
    nret = pts[sub][:, 4] if pts.shape[1] >= 5 else None
    log(f"Detection batiments: {len(p):,} candidats au-dessus de {HAG_MIN} m...")

    normals, curvature, _t, nn = roofseg.pca_normals(p, k=min(12, len(p) - 1))
    seg, n_seg = roofseg.grow_planes(p, normals, curvature, nn,
                                     tol=PLANE_TOL, ang_tol_deg=ANGLE_TOL,
                                     min_pts=SMALL_MIN_PTS)
    if n_seg == 0:
        log("Detection batiments: aucun plan trouve.")
        return mask_out

    min_nz = math.cos(math.radians(MAX_SLOPE_DEG))
    accepted = np.zeros(len(p), dtype=bool)
    small_cands = []
    n_ok = 0
    for s in range(n_seg):
        m = seg == s
        sp = p[m]
        c = sp.mean(axis=0)
        q = sp - c
        w, v = np.linalg.eigh(q.T @ q)
        nrm = v[:, 0]
        if abs(nrm[2]) < min_nz:
            continue
        cells = {(int(x // FOOT_CELL), int(y // FOOT_CELL)) for x, y in sp[:, :2]}
        area = len(cells) * FOOT_CELL * FOOT_CELL
        single = float(np.mean(nret[m] <= 1)) if nret is not None else 1.0
        n_pts = int(m.sum())
        if n_pts >= MIN_SEG_PTS and area >= MIN_AREA_M2 and single >= MIN_SINGLE_ECHO:
            accepted[m] = True
            n_ok += 1
        elif area >= SMALL_MIN_AREA and single >= SMALL_MIN_ECHO:
            small_cands.append(m)
    if not accepted.any():
        log("Detection batiments: aucun plan assez grand.")
        return mask_out

    # attach small planar details connected to the accepted surface
    n_attach = 0
    for _round in range(3):
        if not small_cands:
            break
        at = cKDTree(p[accepted])
        remaining = []
        grew = False
        for m in small_cands:
            d, _ = at.query(p[m], k=1, distance_upper_bound=ATTACH_DIST)
            if np.isfinite(d).any():
                accepted[m] = True
                n_attach += 1
                grew = True
            else:
                remaining.append(m)
        small_cands = remaining
        if not grew:
            break

    # extend acceptance from the subsample back to all candidate points
    bt = cKDTree(p[accepted])
    d, _ = bt.query(pts[cand_idx][:, :2 + 1], k=1, distance_upper_bound=0.8)
    near = np.isfinite(d)
    mask_out[cand_idx[near]] = True
    log(f"Detection batiments: {n_ok} plan(s) principaux + {n_attach} detail(s) rattache(s), "
        f"{int(mask_out.sum()):,} points reclasses en batiment.")
    return mask_out
