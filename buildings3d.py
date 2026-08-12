# -*- coding: utf-8 -*-
"""
Building model assembly from segmented roof planes (LOD2 v2).

Per building:
  1. Rotate into the building's dominant-orientation frame (from the
     horizontal components of sloped roof normals) so the assembly grid
     aligns with the walls — straight eaves/outlines instead of grid jags.
  2. Coplanar merge of grown segments (kills oversegmentation).
  3. Gap-free cell partition: every footprint cell gets the plane that
     best explains its height; holes inherit the nearest plane.
  4. Label hygiene: 3x3 majority filter + dissolve plane patches smaller
     than MIN_PLANE_CELLS into their neighbours (no more sliver planes).
  5. Adjacent-plane boundaries snapped to the exact plane intersection
     line — ridges/valleys/hips become real lines.
  6. Mesh on the grid: corners welded across planes within WELD_TOL
     (crisp ridges), bigger jumps become step walls; outer walls draped
     to the ground TIN. Vertices rotated back to world at the end.
"""
import math
import time

import numpy as np
from scipy import ndimage
from scipy.spatial import cKDTree

import roofseg

CELL = 0.4
MERGE_ANGLE_DEG = 12.0
MERGE_OFFSET = 0.20
ASSIGN_MAX_RESID = 0.60
ALLOW_DILATE = 4
WELD_TOL = 0.50
WALL_BASE_DROP = 0.30
MIN_PLANE_CELLS = 16       # ~2.5 m2 — smaller patches dissolve into neighbours
SNAP_MIN_ANGLE_DEG = 8.0   # plane pairs at least this apart get line-snapped
SNAP_BAND_CELLS = 2        # cells around a pair boundary that may be reassigned


def _fit_plane(pts):
    c = pts.mean(axis=0)
    q = pts - c
    w, v = np.linalg.eigh(q.T @ q)
    n = v[:, 0]
    if n[2] < 0:
        n = -n
    return n, c


def _plane_z(n, c, x, y):
    if abs(n[2]) < 1e-6:
        return np.full_like(np.asarray(x, dtype=float), c[2])
    return c[2] - (n[0] * (x - c[0]) + n[1] * (y - c[1])) / n[2]


def _dominant_angle(pts, seg_local, planes):
    """Building orientation (radians, mod 90 deg) from sloped-plane normals,
    falling back to footprint PCA. Uses 4x-angle vector averaging."""
    vx = vy = 0.0
    for s, (n, _c) in planes.items():
        horiz = math.hypot(n[0], n[1])
        if horiz < 0.05:
            continue
        w = float((seg_local == s).sum())
        a = math.atan2(n[1], n[0])
        vx += w * math.cos(4 * a)
        vy += w * math.sin(4 * a)
    if vx * vx + vy * vy > 1e-9:
        return math.atan2(vy, vx) / 4.0
    q = pts[:, :2] - pts[:, :2].mean(axis=0)
    w, v = np.linalg.eigh(q.T @ q)
    return math.atan2(v[1, 1], v[0, 1])


def _rot(pts_xy, theta, origin):
    c, s = math.cos(theta), math.sin(theta)
    q = pts_xy - origin
    return np.column_stack((q[:, 0] * c + q[:, 1] * s,
                            -q[:, 0] * s + q[:, 1] * c))


def _unrot(pts_xy, theta, origin):
    c, s = math.cos(theta), math.sin(theta)
    return np.column_stack((pts_xy[:, 0] * c - pts_xy[:, 1] * s,
                            pts_xy[:, 0] * s + pts_xy[:, 1] * c)) + origin


def _merge_coplanar(pts, seg_local, seg_ids, ix, iy, nxg, nyg):
    masks, planes = {}, {}
    for s in seg_ids:
        m = np.zeros((nxg, nyg), dtype=bool)
        sel = seg_local == s
        m[ix[sel], iy[sel]] = True
        masks[s] = ndimage.binary_dilation(m, iterations=2)
        planes[s] = _fit_plane(pts[sel])

    parent = {s: s for s in seg_ids}

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    cos_tol = math.cos(math.radians(MERGE_ANGLE_DEG))
    ids = list(seg_ids)
    for i, a in enumerate(ids):
        na, ca = planes[a]
        for b in ids[i + 1:]:
            if find(a) == find(b):
                continue
            if not (masks[a] & masks[b]).any():
                continue
            nb, cb = planes[b]
            if abs(np.dot(na, nb)) < cos_tol:
                continue
            if abs(np.dot(cb - ca, na)) > MERGE_OFFSET or abs(np.dot(ca - cb, nb)) > MERGE_OFFSET:
                continue
            parent[find(b)] = find(a)

    new = np.full(max(seg_ids) + 1, -1, dtype=np.int64)
    for s in seg_ids:
        new[s] = find(s)
    out = seg_local.copy()
    valid = seg_local >= 0
    out[valid] = new[seg_local[valid]]
    return out


def _mode_filter(L, footprint, labels, iterations=2):
    for _ in range(iterations):
        counts = np.stack([ndimage.uniform_filter((L == l).astype(np.float32), size=3)
                           for l in labels])
        best = np.asarray(labels)[np.argmax(counts, axis=0)]
        has = counts.max(axis=0) > 0
        L = np.where(footprint & has, best, L)
        L[~footprint] = -1
    return L


def _dissolve_small(L, footprint, min_cells):
    """Remove per-label connected components smaller than min_cells."""
    for l in np.unique(L):
        if l < 0:
            continue
        comp, n = ndimage.label(L == l, structure=np.ones((3, 3)))
        if n == 0:
            continue
        sizes = np.bincount(comp.ravel())
        for k in range(1, n + 1):
            if sizes[k] < min_cells:
                L[comp == k] = -1
    unass = footprint & (L < 0)
    if unass.any() and (L >= 0).any():
        ind = ndimage.distance_transform_edt(L < 0, return_distances=False,
                                             return_indices=True)
        L[unass] = L[tuple(i[unass] for i in ind)]
    return L


def _pair_line(planes, a, b):
    """Plan-view line where plane a and plane b intersect, as (P, Q, R) with
    P*x + Q*y + R = za - zb. None if near-parallel or near-vertical."""
    na, ca = planes[a]
    nb, cb = planes[b]
    if np.linalg.norm(np.cross(na, nb)) < math.sin(math.radians(SNAP_MIN_ANGLE_DEG)):
        return None
    if abs(na[2]) < 1e-6 or abs(nb[2]) < 1e-6:
        return None
    P = -na[0] / na[2] + nb[0] / nb[2]
    Q = -na[1] / na[2] + nb[1] / nb[2]
    Ka = ca[2] + (na[0] * ca[0] + na[1] * ca[1]) / na[2]
    Kb = cb[2] + (nb[0] * cb[0] + nb[1] * cb[1]) / nb[2]
    if P * P + Q * Q < 1e-12:
        return None
    return P, Q, Ka - Kb


def _adjacent_pairs(L):
    pairs = set()
    a_r, a_d = L[:-1, :], L[1:, :]
    m = (a_r >= 0) & (a_d >= 0) & (a_r != a_d)
    for a, b in zip(a_r[m].ravel(), a_d[m].ravel()):
        pairs.add((int(min(a, b)), int(max(a, b))))
    b_r, b_d = L[:, :-1], L[:, 1:]
    m = (b_r >= 0) & (b_d >= 0) & (b_r != b_d)
    for a, b in zip(b_r[m].ravel(), b_d[m].ravel()):
        pairs.add((int(min(a, b)), int(max(a, b))))
    return pairs


def _snap_boundaries(L, planes, x0, y0):
    """Reassign cells near each adjacent-plane boundary by the side of the
    exact plane intersection line — ridges become straight."""
    labels = [l for l in np.unique(L) if l >= 0]
    sin_min = math.sin(math.radians(SNAP_MIN_ANGLE_DEG))
    pairs = set()
    a_r, a_d = L[:-1, :], L[1:, :]
    m = (a_r >= 0) & (a_d >= 0) & (a_r != a_d)
    for a, b in zip(a_r[m].ravel(), a_d[m].ravel()):
        pairs.add((min(a, b), max(a, b)))
    b_r, b_d = L[:, :-1], L[:, 1:]
    m = (b_r >= 0) & (b_d >= 0) & (b_r != b_d)
    for a, b in zip(b_r[m].ravel(), b_d[m].ravel()):
        pairs.add((min(a, b), max(a, b)))

    nxg, nyg = L.shape
    ii, jj = np.meshgrid(np.arange(nxg), np.arange(nyg), indexing="ij")
    cx = x0 + (ii + 0.5) * CELL
    cy = y0 + (jj + 0.5) * CELL

    for a, b in pairs:
        na, ca = planes[a]
        nb, cb = planes[b]
        cross = np.cross(na, nb)
        if np.linalg.norm(cross) < sin_min:
            continue
        if abs(na[2]) < 1e-6 or abs(nb[2]) < 1e-6:
            continue
        P = -na[0] / na[2] + nb[0] / nb[2]
        Q = -na[1] / na[2] + nb[1] / nb[2]
        Ka = ca[2] + (na[0] * ca[0] + na[1] * ca[1]) / na[2]
        Kb = cb[2] + (nb[0] * cb[0] + nb[1] * cb[1]) / nb[2]
        R = Ka - Kb
        f = P * cx + Q * cy + R          # za - zb per cell

        ma, mb = L == a, L == b
        band = (ndimage.binary_dilation(ma, iterations=SNAP_BAND_CELLS) & mb) | \
               (ndimage.binary_dilation(mb, iterations=SNAP_BAND_CELLS) & ma)
        if not band.any():
            continue
        sa = np.median(f[ma])
        sb = np.median(f[mb])
        if sa == sb or np.sign(sa) == np.sign(sb):
            continue
        take_a = band & ((f * np.sign(sa)) >= 0)
        take_b = band & ((f * np.sign(sb)) > 0)
        L[take_a] = a
        L[take_b] = b
    return L


def _rdp(points, tol):
    """Douglas-Peucker on an (N,2) array; returns the simplified (M,2) array."""
    pts = np.asarray(points, dtype=float)
    keep = np.zeros(len(pts), dtype=bool)
    keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        a, b = stack.pop()
        if b - a < 2:
            continue
        seg = pts[b] - pts[a]
        L2 = seg @ seg
        rel = pts[a + 1:b] - pts[a]
        if L2 < 1e-12:
            d = np.sqrt((rel ** 2).sum(axis=1))
        else:
            t = np.clip((rel @ seg) / L2, 0, 1)
            d = np.sqrt(((rel - t[:, None] * seg) ** 2).sum(axis=1))
        k = int(np.argmax(d))
        if d[k] > tol:
            m = a + 1 + k
            keep[m] = True
            stack.append((a, m))
            stack.append((m, b))
    return pts[keep]


def _project_polyline(p, poly):
    best, bd = p, np.inf
    for k in range(len(poly) - 1):
        a, b = poly[k], poly[k + 1]
        seg = b - a
        L2 = seg @ seg
        t = 0.0 if L2 < 1e-12 else float(np.clip((p - a) @ seg / L2, 0, 1))
        q = a + t * seg
        d = (q - p) @ (q - p)
        if d < bd:
            bd, best = d, q
    return best


def _straighten_boundaries(L, corner_pos, moved, tol=0.5):
    """Straighten remaining jagged boundary chains (step edges, outer eaves):
    trace each boundary polyline, simplify it, project unmoved corners onto it."""
    nxg, nyg = L.shape

    def lab(i, j):
        return int(L[i, j]) if 0 <= i < nxg and 0 <= j < nyg else -1

    groups = {}
    for i in range(nxg):
        for j in range(nyg + 1):
            a, b = lab(i, j), lab(i, j - 1)
            if a != b:
                groups.setdefault((min(a, b), max(a, b)), []).append(((i, j), (i + 1, j)))
    for i in range(nxg + 1):
        for j in range(nyg):
            a, b = lab(i, j), lab(i - 1, j)
            if a != b:
                groups.setdefault((min(a, b), max(a, b)), []).append(((i, j), (i, j + 1)))

    for _key, edges in groups.items():
        adj = {}
        for u, v in edges:
            adj.setdefault(u, []).append(v)
            adj.setdefault(v, []).append(u)
        seen = set()

        def walk(start, nxt):
            chain = [start, nxt]
            seen.add((start, nxt))
            seen.add((nxt, start))
            prev, cur = start, nxt
            while cur in adj and len(adj[cur]) == 2:
                nn = adj[cur][0] if adj[cur][0] != prev else adj[cur][1]
                if (cur, nn) in seen:
                    break
                seen.add((cur, nn))
                seen.add((nn, cur))
                prev, cur = cur, nn
                chain.append(cur)
            return chain

        chains = []
        for node in adj:
            if len(adj[node]) != 2:
                for nb in adj[node]:
                    if (node, nb) not in seen:
                        chains.append(walk(node, nb))
        for node in adj:
            for nb in adj[node]:
                if (node, nb) not in seen:
                    chains.append(walk(node, nb))

        for chain in chains:
            if len(chain) < 5:
                continue
            ptsc = np.array([corner_pos[c] for c in chain])
            simp = _rdp(ptsc, tol)
            if len(simp) >= len(chain) - 1:
                continue
            for k in range(1, len(chain) - 1):
                cnode = chain[k]
                if cnode in moved:
                    continue
                q = _project_polyline(ptsc[k], simp)
                d2 = float((q - ptsc[k]) @ (q - ptsc[k]))
                if d2 <= tol * tol:
                    corner_pos[cnode] = (float(q[0]), float(q[1]))
                    moved.add(cnode)


def build_models(bpts, tin_verts, log=print):
    t0 = time.time()
    bld, seg_global, seg_stats = roofseg.segment_roofs(bpts, log)
    gtree = cKDTree(tin_verts[:, :2])
    gz_all = tin_verts[:, 2]

    verts = []
    roof_tris = []
    wall_tris = []
    n_planes_final = 0
    n_built = 0

    for b in np.unique(bld):
        if b <= 0:
            continue
        idx = np.flatnonzero(bld == b)
        pts0 = bpts[idx]
        seg_local = seg_global[idx].copy()
        seg_ids0 = sorted({int(s) for s in seg_local if s >= 0})
        if not seg_ids0:
            continue
        remap = {s: i for i, s in enumerate(seg_ids0)}
        seg_local = np.array([remap.get(int(s), -1) for s in seg_local])

        # dominant orientation, rotate into building frame
        planes0 = {remap[s]: _fit_plane(pts0[seg_local == remap[s]]) for s in seg_ids0}
        origin = pts0[:, :2].mean(axis=0)
        theta = _dominant_angle(pts0, seg_local, planes0)
        pts = np.column_stack((_rot(pts0[:, :2], theta, origin), pts0[:, 2]))

        x0 = pts[:, 0].min() - CELL
        y0 = pts[:, 1].min() - CELL
        nxg = int((pts[:, 0].max() - x0) / CELL) + 3
        nyg = int((pts[:, 1].max() - y0) / CELL) + 3
        ix = ((pts[:, 0] - x0) / CELL).astype(np.int64)
        iy = ((pts[:, 1] - y0) / CELL).astype(np.int64)

        seg_ids = sorted({int(s) for s in seg_local if s >= 0})
        seg_local = _merge_coplanar(pts, seg_local, seg_ids, ix, iy, nxg, nyg)
        seg_ids = sorted({int(s) for s in seg_local if s >= 0})
        if not seg_ids:
            continue
        planes = {s: _fit_plane(pts[seg_local == s]) for s in seg_ids}

        # cell partition
        occ = np.zeros((nxg, nyg), dtype=bool)
        occ[ix, iy] = True
        footprint = ndimage.binary_fill_holes(
            ndimage.binary_closing(occ, structure=np.ones((3, 3))))

        Hf = np.full(nxg * nyg, -1e9)
        np.maximum.at(Hf, ix * nyg + iy, pts[:, 2])
        H = Hf.reshape(nxg, nyg)

        ci, cj = np.nonzero(footprint)
        cxs = x0 + (ci + 0.5) * CELL
        cys = y0 + (cj + 0.5) * CELL
        best_lbl = np.full(len(ci), -1, dtype=np.int64)
        best_res = np.full(len(ci), np.inf)
        for s in seg_ids:
            m = np.zeros((nxg, nyg), dtype=bool)
            sel = seg_local == s
            m[ix[sel], iy[sel]] = True
            allowed = ndimage.binary_dilation(m, iterations=ALLOW_DILATE)[ci, cj]
            n, c = planes[s]
            zp = _plane_z(n, c, cxs, cys)
            res = np.abs(H[ci, cj] - zp)
            res[H[ci, cj] < -1e8] = 0.0
            res[~allowed] = np.inf
            better = res < best_res
            take = better & (res <= ASSIGN_MAX_RESID)
            best_lbl[take] = s
            best_res[better] = res[better]

        L = np.full((nxg, nyg), -1, dtype=np.int64)
        L[ci, cj] = best_lbl
        unass = footprint & (L < 0)
        if unass.any() and (L >= 0).any():
            ind = ndimage.distance_transform_edt(L < 0, return_distances=False,
                                                 return_indices=True)
            L[unass] = L[tuple(i[unass] for i in ind)]

        # label hygiene + realistic boundaries
        labels = [l for l in np.unique(L) if l >= 0]
        if len(labels) > 1:
            L = _mode_filter(L, footprint, labels)
            L = _dissolve_small(L, footprint, MIN_PLANE_CELLS)
            L = _snap_boundaries(L, planes, x0, y0)
            L = _dissolve_small(L, footprint, MIN_PLANE_CELLS)
        else:
            L = _dissolve_small(L, footprint, MIN_PLANE_CELLS)

        # mesh assembly (rotated frame), rotate vertices back at the end
        cells = np.argwhere(L >= 0)
        if len(cells) == 0:
            continue
        corner_labels = {}
        for i, j in cells:
            l = int(L[i, j])
            for di, dj in ((0, 0), (1, 0), (1, 1), (0, 1)):
                corner_labels.setdefault((i + di, j + dj), set()).add(l)

        zmin, zmax = pts[:, 2].min() - 2.0, pts[:, 2].max() + 2.0
        base_vid = len(verts)
        local_xy = []
        vmap = {}
        label2cluster = {}

        pair_lines = {p: _pair_line(planes, *p) for p in _adjacent_pairs(L)}
        max_shift2 = (0.9 * CELL) ** 2

        def snapped_xy(x, y, lbls):
            """Move junction corners onto exact plane-intersection geometry."""
            ll = sorted(lbls)
            if len(ll) == 2:
                line = pair_lines.get((ll[0], ll[1]))
                if line is None:
                    return x, y
                na, ca = planes[ll[0]]
                nb, cb = planes[ll[1]]
                if abs(float(_plane_z(na, ca, x, y)) - float(_plane_z(nb, cb, x, y))) > WELD_TOL:
                    return x, y     # step edge, not a ridge/valley
                P, Q, R = line
                d = P * P + Q * Q
                f = P * x + Q * y + R
                dx, dy = f * P / d, f * Q / d
                if dx * dx + dy * dy <= max_shift2:
                    return x - dx, y - dy
                return x, y
            if len(ll) == 3:
                l1 = pair_lines.get((ll[0], ll[1]))
                l2 = pair_lines.get((ll[0], ll[2])) or pair_lines.get((ll[1], ll[2]))
                if l1 is None or l2 is None:
                    return x, y
                A = np.array([[l1[0], l1[1]], [l2[0], l2[1]]])
                rhs = np.array([-l1[2], -l2[2]])
                det = np.linalg.det(A)
                if abs(det) < 1e-9:
                    return x, y
                sx, sy = np.linalg.solve(A, rhs)
                if (sx - x) ** 2 + (sy - y) ** 2 > (1.3 * CELL) ** 2:
                    return x, y
                zs3 = [float(_plane_z(*planes[l], sx, sy)) for l in ll]
                if max(zs3) - min(zs3) > WELD_TOL:
                    return x, y
                return float(sx), float(sy)
            return x, y

        corner_pos = {}
        moved = set()
        for (i, j), lbls in corner_labels.items():
            x = x0 + i * CELL
            y = y0 + j * CELL
            if len(lbls) > 1:
                nx2, ny2 = snapped_xy(x, y, lbls)
                if nx2 != x or ny2 != y:
                    moved.add((i, j))
                x, y = nx2, ny2
            corner_pos[(i, j)] = (x, y)
        _straighten_boundaries(L, corner_pos, moved)

        for (i, j), lbls in corner_labels.items():
            x, y = corner_pos[(i, j)]
            zs = []
            for l in lbls:
                n, c = planes[l]
                zs.append((float(np.clip(_plane_z(n, c, x, y), zmin, zmax)), l))
            zs.sort()
            clusters = []
            for z, l in zs:
                if clusters and z - clusters[-1][0][-1] <= WELD_TOL:
                    clusters[-1][0].append(z)
                    clusters[-1][1].append(l)
                else:
                    clusters.append(([z], [l]))
            for k, (zlist, llist) in enumerate(clusters):
                zavg = float(np.mean(zlist))
                vmap[(i, j, k)] = len(verts)
                verts.append((x, y, zavg))       # rotated frame for now
                local_xy.append(True)
                for l in llist:
                    label2cluster[(i, j, l)] = (k, zavg)

        def vid(i, j, l):
            return vmap[(i, j, label2cluster[(i, j, l)][0])]

        for i, j in cells:
            l = int(L[i, j])
            roof_tris.append((vid(i, j, l), vid(i + 1, j, l), vid(i + 1, j + 1, l)))
            roof_tris.append((vid(i, j, l), vid(i + 1, j + 1, l), vid(i, j + 1, l)))

        ground_vid = {}

        def gvid(i, j):
            if (i, j) not in ground_vid:
                x, y = corner_pos[(i, j)]
                wx, wy = _unrot(np.array([[x, y]]), theta, origin)[0]
                _, gi = gtree.query((wx, wy), k=1)
                ground_vid[(i, j)] = len(verts)
                verts.append((x, y, float(gz_all[gi]) - WALL_BASE_DROP))
                local_xy.append(True)
            return ground_vid[(i, j)]

        for i, j in cells:
            l = int(L[i, j])
            for (ni, nj), (ca, cb) in (
                ((i + 1, j), ((i + 1, j), (i + 1, j + 1))),
                ((i - 1, j), ((i, j), (i, j + 1))),
                ((i, j + 1), ((i, j + 1), (i + 1, j + 1))),
                ((i, j - 1), ((i, j), (i + 1, j))),
            ):
                inside = 0 <= ni < nxg and 0 <= nj < nyg
                lb = int(L[ni, nj]) if inside else -1
                if lb == l:
                    continue
                if lb >= 0:
                    if ni < i or nj < j:
                        continue
                    a1, a2 = vid(*ca, l), vid(*cb, l)
                    b1, b2 = vid(*ca, lb), vid(*cb, lb)
                    if a1 == b1 and a2 == b2:
                        continue
                    wall_tris.append((a1, a2, b1))
                    wall_tris.append((a2, b2, b1))
                else:
                    a1, a2 = vid(*ca, l), vid(*cb, l)
                    g1, g2 = gvid(*ca), gvid(*cb)
                    wall_tris.append((a1, a2, g1))
                    wall_tris.append((a2, g2, g1))

        # rotate this building's vertices back to world coordinates
        sub = np.array(verts[base_vid:])
        world_xy = _unrot(sub[:, :2], theta, origin)
        for k in range(len(sub)):
            verts[base_vid + k] = (world_xy[k, 0], world_xy[k, 1], sub[k, 2])

        n_planes_final += len([l for l in np.unique(L) if l >= 0])
        n_built += 1

    if not roof_tris:
        return None
    result = {
        "verts": np.array(verts),
        "roof_tris": np.array(roof_tris, dtype=np.int64),
        "wall_tris": np.array(wall_tris, dtype=np.int64),
        "n_buildings": n_built,
        "n_planes": n_planes_final,
    }
    log(f"Modeles 3D: {n_built} batiment(s), {n_planes_final} plan(s) retenus "
        f"(depuis {seg_stats['n_planes']} segments), "
        f"{len(verts):,} sommets, {time.time() - t0:.1f}s")
    return result
