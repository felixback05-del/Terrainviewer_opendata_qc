# -*- coding: utf-8 -*-
"""Generate a web viewer showing the roof-plane segmentation colored per plane."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import base64
import time
import numpy as np

import pipeline
import roofseg

LAT, LON, RADIUS = 46.945913, -71.282267, 180.0
OUT = ROOT / "out"


def main():
    from pyproj import Transformer

    gdf = pipeline.query_tiles(LAT, LON, RADIUS)
    tiles = pipeline.download_tiles(gdf, OUT / "cache")
    classes, epsg = pipeline.extract_points(tiles, LAT, LON, RADIUS)

    ground = classes["ground"]
    bpts = classes["building"][:, :3]
    tin_verts, tin_tris = pipeline.build_tin(ground[:, :3])
    _bld, seg, stats = roofseg.segment_roofs(bpts)

    tr = Transformer.from_crs("EPSG:4326", f"EPSG:{epsg}", always_xy=True)
    center_xy = tr.transform(LON, LAT)

    display = {
        "sol": pipeline.subsample(ground, pipeline.CAP_GROUND_PTS),
        "vegetation": pipeline.subsample(classes["veg"], pipeline.CAP_VEG),
        "batiments": bpts,
        "eau": pipeline.subsample(classes["water"], pipeline.CAP_WATER),
    }
    payload = pipeline.encode_payload(tin_verts, tin_tris, display, center_xy)

    # segment layer: same quantization frame as the rest of the payload
    lo = np.array(payload["lo"])
    span = np.array(payload["span"])
    rng = np.random.default_rng(7)
    n_seg = int(seg.max()) + 1 if seg.max() >= 0 else 1
    palette = rng.integers(40, 255, size=(n_seg, 3), dtype=np.uint8)
    col = np.full((len(bpts), 3), 70, dtype=np.uint8)
    assigned = seg >= 0
    col[assigned] = palette[seg[assigned]]
    payload["segments"] = {
        "pos": base64.b64encode(pipeline.q16(bpts, lo, span).tobytes()).decode("ascii"),
        "col": base64.b64encode(col.tobytes()).decode("ascii"),
        "n": int(len(bpts)),
        "nPlanes": int(stats["n_planes"]),
    }

    def uniq(colname):
        return ", ".join(sorted({str(v).strip() for v in gdf[colname].dropna().astype(str)}))

    meta = {
        "title": "Segmentation des toits — Lac-Beauport",
        "lat": LAT, "lon": LON, "radius": RADIUS,
        "dates": uniq("DATES_ACQUISITION"), "projet": uniq("PROJET"),
        "licence": uniq("LICENCE"), "densite": uniq("DENSITE"),
        "tuiles": ", ".join(gdf["NOM_TUILE"].astype(str)), "epsg": epsg,
        "npts": {k: int(len(v)) for k, v in display.items()},
        "ntris": int(len(tin_tris)),
    }
    out_path = OUT / f"viewer_segmentation_{int(time.time())}.html"
    pipeline.write_viewer(payload, meta, out_path)
    print(f"RESULT: {out_path}")


if __name__ == "__main__":
    main()
