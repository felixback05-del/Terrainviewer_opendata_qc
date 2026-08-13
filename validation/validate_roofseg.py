# -*- coding: utf-8 -*-
"""Test roof segmentation on the Lac-Beauport demo AOI; writes a colored LAZ."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pipeline
import roofseg

LAT, LON, RADIUS = 46.945913, -71.282267, 180.0
OUT = ROOT / "out"


def main():
    gdf = pipeline.query_tiles(LAT, LON, RADIUS)
    tiles = pipeline.download_tiles(gdf, OUT / "cache")
    classes, epsg = pipeline.extract_points(tiles, LAT, LON, RADIUS)

    bpts = classes["building"][:, :3]
    bld, seg, stats = roofseg.segment_roofs(bpts)
    roofseg.write_debug_laz(bpts, seg, OUT / "roofseg_lacbeauport.laz", epsg)
    print("STATS:", stats)


if __name__ == "__main__":
    main()
