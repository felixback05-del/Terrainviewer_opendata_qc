# -*- coding: utf-8 -*-
"""Validate building auto-detection: merge veg+building points (hiding the
class labels), detect, then score against the true class 6."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import numpy as np
from scipy.spatial import cKDTree

import pipeline
from buildingdetect import detect_buildings, HAG_MIN

LAT, LON, RADIUS = 46.945913, -71.282267, 180.0
OUT = ROOT / "out"


def main():
    gdf = pipeline.query_tiles(LAT, LON, RADIUS)
    tiles = pipeline.download_tiles(gdf, OUT / "cache")
    classes, epsg = pipeline.extract_points(tiles, LAT, LON, RADIUS)

    veg = classes["veg"]
    bld = classes["building"]
    tin_verts, _ = pipeline.build_tin(classes["ground"][:, :3])

    merged = np.vstack((veg, bld))
    truth = np.zeros(len(merged), dtype=bool)
    truth[len(veg):] = True

    mask = detect_buildings(merged, tin_verts)

    g = cKDTree(tin_verts[:, :2])
    _, gi = g.query(merged[:, :2], k=1)
    hag = merged[:, 2] - tin_verts[gi, 2]
    eligible = hag >= HAG_MIN

    tp = int((mask & truth).sum())
    fp = int((mask & ~truth).sum())
    fn = int((~mask & truth).sum())
    fn_elig = int((~mask & truth & eligible).sum())
    prec = 100.0 * tp / max(tp + fp, 1)
    rec = 100.0 * tp / max(tp + fn, 1)
    rec_elig = 100.0 * tp / max(tp + fn_elig, 1)
    print(f"RESULTATS: precision={prec:.1f}%  rappel={rec:.1f}%  "
          f"rappel (points >= {HAG_MIN} m)={rec_elig:.1f}%")
    print(f"  TP={tp:,}  FP={fp:,}  FN={fn:,} (dont eligibles {fn_elig:,})")


if __name__ == "__main__":
    main()
