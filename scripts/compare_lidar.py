"""Compare 50 m watersheds with ones traced on the EA's 1 m LIDAR flow directions.

An exploratory check on a handful of small sites (see ``SITES``); not part of
the pipeline.  The EA endpoint is shared privately: set ``EA_OVERLAND_FLOW_URL``
(see :mod:`protected_area_watersheds.lidar`) and never commit or publish it.
Requests are throttled and cached under ``WORKDIR/lidar``; nothing fetched or
derived here may be committed (EA: all rights reserved).

Usage: python scripts/compare_lidar.py WORKDIR [--max-requests N]
"""

from __future__ import annotations

import argparse
import logging
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
from rasterio import features

from protected_area_watersheds.lidar import Client, mask_to_polygon, watershed_1m, window_for

# (designation, site code): small sites in contrasting terrain
SITES = [
    ("sssi", "1004034"),  # Blea Tarn, Lake District: steep upland
    ("sssi", "1481375"),  # Waterfall Meadows, Peak District
    ("sssi", "1001434"),  # Blackslade Mire, Dartmoor: upland mire
    ("sssi", "1002263"),  # Draycote Meadows, Warwickshire: lowland clay
    ("sssi", "1000202"),  # Paines Cross Meadow, Weald
    ("sssi", "1001733"),  # Buxton Heath, Norfolk: flat lowland
]
PAD = 500  # metres around the 50 m watershed


def river_crossings(boundary, rivers) -> int:
    """Number of points where mapped watercourses cross a watershed boundary."""
    hits = rivers[rivers.intersects(boundary)].geometry.intersection(boundary)
    return int(sum(len(getattr(g, "geoms", [g])) for g in hits if not g.is_empty))


def main() -> None:
    """Retrace the ten test sites at 1 m and compare them with their 50 m watersheds."""
    ap = argparse.ArgumentParser()
    ap.add_argument("workdir", type=Path)
    ap.add_argument("--outputs", type=Path, default=Path("outputs"))
    ap.add_argument("--max-requests", type=int, default=20)
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    client = Client(args.workdir / "lidar", max_requests=args.max_requests)
    rivers_path = next(args.workdir.glob("raw/**/oprvrs_gb.gpkg"))
    rows = []
    for des, code in SITES:
        ws = gpd.read_parquet(args.outputs / f"{des}_watersheds.parquet")
        r = ws[ws.site_code == code].iloc[0]
        sites = gpd.read_file(next(args.workdir.glob(f"raw/sites/{des}*")), engine="pyogrio")
        code_col = next(c for c in ("ref_code", "code", "sac_code", "spa_code") if c in sites)
        site = sites[sites[code_col].astype(str) == code].geometry.union_all()
        win = window_for(r.geometry, PAD)
        mask, tr, edge, nodata = watershed_1m(client, site, win)
        ws50 = features.rasterize([(r.geometry, 1)], out_shape=mask.shape, transform=tr,
                                  dtype=np.uint8).astype(bool)
        a1, a50 = mask.sum() / 1e6, ws50.sum() / 1e6
        inter = (mask & ws50).sum() / 1e6
        poly1 = mask_to_polygon(mask, tr)
        rivers = gpd.read_file(rivers_path, layer="watercourse_link", bbox=win, engine="pyogrio")
        rows.append({
            "site": r.site_name, "site_ha": round(r.site_area_ha, 1),
            "ws50_km2": round(a50, 3), "ws1_km2": round(a1, 3),
            "iou": round(inter / (a1 + a50 - inter), 3),
            "only50_km2": round(a50 - inter, 3), "only1_km2": round(a1 - inter, 3),
            "river_x_50": river_crossings(r.geometry.boundary, rivers),
            "river_x_1": river_crossings(poly1.boundary, rivers),
            "truncated": edge, "nodata_pct": round(100 * nodata / mask.size, 2),
        })
        gpd.GeoDataFrame({"res": ["50m", "1m"]}, geometry=[r.geometry, poly1], crs=27700).to_file(
            args.workdir / "lidar" / f"compare_{des}_{code}.gpkg", engine="pyogrio")
        print(pd.DataFrame(rows[-1:]).to_string(index=False), flush=True)
    df = pd.DataFrame(rows)
    df.to_csv(args.workdir / "lidar" / "comparison.csv", index=False)
    print(df.to_string(index=False))
    print(f"{client.requests} requests made")


if __name__ == "__main__":
    main()
