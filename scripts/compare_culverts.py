"""Compare culvert coverage of EA River Obstacles and OpenStreetMap.

For a few contrasting 10 x 8 km windows, counts each source's culverts and
measures how many *road and rail crossings of OS Open Rivers watercourses*
each explains.  A crossing that is not a bridge must pass the water through a
culvert (or an unmapped bridge), so the share of crossings with a culvert from
a source within ``MATCH_M`` is a measure of that source's completeness.  Open
Rivers omits most field drains and ditches, so these crossings are a subset of
the culverts that matter for 1 m flow routing.

Usage: python scripts/compare_culverts.py WORKDIR

Writes ``WORKDIR/culverts/coverage.csv``; nothing derived is committed.
"""

from __future__ import annotations

import argparse
import logging
from pathlib import Path

import geopandas as gpd
import pandas as pd
import pyogrio
import shapely

from protected_area_watersheds import culverts

log = logging.getLogger(__name__)

WINDOWS = {
    "Leighton Moss (limestone coast)": (342000, 472000, 352000, 480000),
    "Somerset Levels (drained peat)": (340000, 136000, 350000, 144000),
    "Fens, Woodwalton (drained fen)": (518000, 280000, 528000, 288000),
    "Manchester (urban)": (380000, 394000, 390000, 402000),
    "Dark Peak (upland)": (404000, 384000, 414000, 392000),
}
MATCH_M = 30.0


def crossings(rivers: gpd.GeoDataFrame, lines: gpd.GeoDataFrame) -> gpd.GeoSeries:
    """Points where watercourses cross non-bridge roads/railways (deduplicated to 10 m)."""
    lines = lines[~lines["bridge"].astype(bool)]
    if not len(rivers) or not len(lines):
        return gpd.GeoSeries([], crs=27700)
    idx_r, idx_l = lines.sindex.query(rivers.geometry, predicate="intersects")
    pts = []
    for i, j in zip(idx_r, idx_l):
        x = rivers.geometry.iloc[i].intersection(lines.geometry.iloc[j])
        pts += [p for p in getattr(x, "geoms", [x]) if p.geom_type == "Point"]
    if not pts:
        return gpd.GeoSeries([], crs=27700)
    merged = shapely.union_all(shapely.buffer(pts, 5.0))
    return gpd.GeoSeries([g.centroid for g in getattr(merged, "geoms", [merged])], crs=27700)


def near(a: gpd.GeoSeries, b: gpd.GeoSeries, d: float) -> pd.Series:
    """For each geometry in ``a``: is any geometry of ``b`` within ``d``?"""
    if not len(a) or not len(b):
        return pd.Series(False, index=a.index)
    ia, _ = b.sindex.query(a, predicate="dwithin", distance=d)
    hit = pd.Series(False, index=a.index)
    hit.iloc[sorted(set(ia))] = True
    return hit


def main() -> None:
    """Count the crossings of each source in the five test windows and compare their coverage."""
    ap = argparse.ArgumentParser()
    ap.add_argument("workdir", type=Path)
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    cache = args.workdir / "culverts"
    cache.mkdir(exist_ok=True)
    gpkg = next(args.workdir.glob("raw/**/oprvrs_gb.gpkg"))
    rows = []
    for name, bbox in WINDOWS.items():
        log.info("%s", name)
        km2 = (bbox[2] - bbox[0]) * (bbox[3] - bbox[1]) / 1e6
        ro = culverts.river_obstacle_culverts(bbox, cache).geometry
        osm = culverts.osm_features(bbox, cache)
        oc = osm["culverts"].geometry
        rivers = pyogrio.read_dataframe(gpkg, layer="watercourse_link", columns=["form"],
                                        where="form <> 'canal'", bbox=bbox)
        rivers = rivers.explode(ignore_index=True)
        lines = pd.concat([osm["roads"], osm["rails"]], ignore_index=True)
        x = crossings(rivers, lines)
        ro_hit, osm_hit = near(x, ro, MATCH_M), near(x, oc, MATCH_M)
        rows.append({
            "window": name,
            "ro_culverts_per_km2": round(len(ro) / km2, 2),
            "osm_culverts_per_km2": round(len(oc) / km2, 2),
            "osm_culvert_km": round(oc.length.sum() / 1000, 2),
            "ro_with_osm_within_30m": round(near(ro, oc, MATCH_M).mean(), 2) if len(ro) else None,
            "osm_with_ro_within_30m": round(near(oc, ro, MATCH_M).mean(), 2) if len(oc) else None,
            "open_rivers_crossings": len(x),
            "crossings_ro": round(ro_hit.mean(), 2) if len(x) else None,
            "crossings_osm": round(osm_hit.mean(), 2) if len(x) else None,
            "crossings_either": round((ro_hit | osm_hit).mean(), 2) if len(x) else None,
        })
        log.info("%s", rows[-1])
    df = pd.DataFrame(rows)
    df.to_csv(cache / "coverage.csv", index=False)
    with pd.option_context("display.width", 250, "display.max_columns", 20):
        print(df.to_string(index=False))


if __name__ == "__main__":
    main()
