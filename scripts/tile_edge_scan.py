"""Find straight boundary runs along 5 km tile edges in the 1 m watersheds.

A run of 50 m or more along a tile edge that is not on the original 50 m boundary is
almost always a seam between two tiles labelled separately, not a real divide. Seams
the stitching check cannot see are caught here, for example where a re-traced 50 m base
copied a seam (step 9, *Rebase*).

    python scripts/tile_edge_scan.py OUTDIR BASE50_DIR [MIN_M]

OUTDIR holds the published ``*_watersheds.parquet``; BASE50_DIR the 50 m layers of
steps 1-8. Prints the affected watersheds and writes ``tile_edge_runs.gpkg`` in OUTDIR.
"""
import sys
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely

TILE = 5000
TOL = 2.5  # m: boundaries are simplified at 2 m


def runs(geom, min_seg=50.0):
    """The stretches of a boundary, each a segment of at least ``min_seg`` metres, that lie on a tile edge."""
    segs = []
    for poly in shapely.get_parts(geom):
        for ring in [poly.exterior, *poly.interiors]:
            c = np.asarray(ring.coords)
            a, b = c[:-1], c[1:]
            length = np.hypot(*(b - a).T)
            for ax in (0, 1):
                k = np.round(a[:, ax] / TILE) * TILE
                on = (np.abs(a[:, ax] - k) <= TOL) & (np.abs(b[:, ax] - k) <= TOL) & (length >= min_seg)
                segs += [shapely.LineString([a[j], b[j]]) for j in np.flatnonzero(on)]
    return shapely.union_all(segs) if segs else None


def main(outdir, base50, min_m=50.0):
    """List the 1 m watersheds with at least ``min_m`` metres of boundary on tile edges that is not on their 50 m
    boundary too."""
    rows, geoms = [], []
    for layer in ("spa", "sac", "ramsar", "sssi"):
        pub = gpd.read_parquet(Path(outdir) / f"{layer}_watersheds.parquet")
        b50 = gpd.read_parquet(Path(base50) / f"{layer}_watersheds.parquet").set_index("site_code")
        for r in pub.itertuples():
            if not r.lidar_1m:
                continue
            m = runs(r.geometry)
            if m is None:
                continue
            if r.site_code in b50.index:
                m = m.difference(b50.loc[r.site_code].geometry.boundary.buffer(TOL))
            if m.length >= min_m:
                rows.append((layer, r.site_code, r.site_name, r.watershed_area_km2, round(m.length)))
                geoms.append(m)
    d = gpd.GeoDataFrame(rows, columns=["layer", "site_code", "site_name", "watershed_area_km2", "run_m"],
                         geometry=geoms, crs=27700)
    d.to_file(Path(outdir) / "tile_edge_runs.gpkg", driver="GPKG")
    pd.set_option("display.width", 200)
    print(f"{len(d)} watersheds with >= {min_m:.0f} m of straight tile-edge boundary")
    print(d.drop(columns="geometry").sort_values("run_m", ascending=False).to_string(index=False))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], float(sys.argv[3]) if len(sys.argv) > 3 else 50.0)
