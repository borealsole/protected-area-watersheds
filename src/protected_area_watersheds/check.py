"""Check finished watershed layers, and compare them with another set.

    python -m protected_area_watersheds.check layers outputs                      # the files alone
    python -m protected_area_watersheds.check layers work/final --workdir work    # and against the run
    python -m protected_area_watersheds.check compare outputs work/final          # published and rerun

``layers`` exits with an error if any check fails.  ``compare`` matches the sites of two sets by
their codes and reports which watersheds differ and by how much; a rerun months later is expected
to differ a little (see ``docs/reproducing.md``).
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import pyarrow.parquet as pq
import shapely

log = logging.getLogger(__name__)

LAYERS = ("spa", "sac", "ramsar", "sssi")
# The fields of a final layer, in order; the site page is ``ne_url`` in England, else ``site_url``.
COLUMNS = ("designation", "site_code", "site_name", "URL", "site_area_ha", "site_cells", "clipped_cells",
           "estuaries", "estuary_ids", "coastal_waters", "coastal_water_ids", "watershed_cells", "via_sea",
           "floodplain_river", "flood_rivers", "watershed_area_km2", "watershed_area_local_km2",
           "watershed_area_50m_km2", "lidar_1m", "geometry")
METADATA = ("title", "description", "licence", "attribution", "source_sites", "source_dem", "source_rivers",
            "source_water_bodies", "source_dtm_1m", "source_culverts", "processing")
AREA_TOL_KM2 = 0.001
SAME_SHARE = 0.001  # watersheds whose areas of difference are under this share count as the same


def _read(outdir: Path, layer: str) -> gpd.GeoDataFrame:
    """One layer of ``outdir``."""
    return gpd.read_parquet(Path(outdir) / f"{layer}_watersheds.parquet")


def check_layer(path: Path, sites: gpd.GeoDataFrame | None = None) -> dict[str, bool]:
    """The checks of one layer file, by what each one asserts.  With ``sites`` (codes and
    polygons of the layer's sites), also that every site is there and lies in its watershed."""
    g = gpd.read_parquet(path)
    md = pq.read_metadata(path).metadata or {}
    geo = json.loads(md.get(b"geo", b"{}"))
    area = shapely.area(g.geometry.values) / 1e6
    out = {
        "has the documented fields": tuple("URL" if c in ("ne_url", "site_url") else c for c in g.columns) == COLUMNS,
        "is in British National Grid": g.crs is not None and g.crs.to_epsg() == 27700,
        "has valid, non-empty geometries": bool(shapely.is_valid(g.geometry.values).all()
                                                and not shapely.is_empty(g.geometry.values).any()),
        "has each site once": bool(g.site_code.is_unique and g.site_code.notna().all()),
        "names its sources and licence": all(k.encode() in md for k in METADATA),
        "has bounding boxes for fast reading": "covering" in geo.get("columns", {}).get("geometry", {}),
    }
    if out["has the documented fields"]:
        same = ~g.floodplain_river
        out.update({
            "gives the area of each watershed": bool(np.allclose(area, g.watershed_area_km2, atol=AREA_TOL_KM2, rtol=1e-5)),
            "has watersheds no smaller than their sites": bool((area * 100 >= g.site_area_ha * 0.999 - 0.02).all()),
            "has local areas within the total": bool((g.watershed_area_local_km2 <= g.watershed_area_km2).all()
                                                     and (g.watershed_area_local_km2[same] == g.watershed_area_km2[same]).all()),
            "names flood rivers only at connected sites": bool((g.flood_rivers[same] == "").all()),
        })
    if sites is not None:
        at = dict(zip(sites.site_code, sites.geometry))
        out["holds every site"] = set(at) == set(g.site_code)
        if out["holds every site"]:
            poly = np.array([at[c] for c in g.site_code], dtype=object)
            box = shapely.bounds(poly) + [-1, -1, 1, 1]
            near = np.array([shapely.clip_by_rect(w, *b) for w, b in zip(g.geometry.values, box)], dtype=object)
            # simplifying the outline moves it by up to 2 m, which leaves slivers: thin them away
            missed = shapely.area(shapely.buffer(shapely.difference(poly, near), -1.5))
            out["has every site inside its watershed"] = bool((missed <= 0.001 * shapely.area(poly)).all())
    return {k: bool(v) for k, v in out.items()}


def check_layers(outdir: Path, workdir: Path | None = None) -> bool:
    """Run :func:`check_layer` on the four layers of ``outdir`` and print the outcome; with
    ``workdir``, against the sites of that run.  True if every check passes."""
    sites = gpd.read_parquet(Path(workdir) / "refine" / "sites.parquet") if workdir else None
    ok = True
    for k in LAYERS:
        path = Path(outdir) / f"{k}_watersheds.parquet"
        if not path.exists():
            print(f"{k}: FAILED: {path} is missing")
            ok = False
            continue
        got = check_layer(path, None if sites is None else sites[sites.layer == k])
        bad = [name for name, v in got.items() if not v]
        n = pq.read_metadata(path).num_rows
        print(f"{k}: {n} watersheds, " + (f"all {len(got)} checks passed" if not bad else
                                          "FAILED: it no longer " + "; ".join(bad)))
        ok &= not bad
    return ok


def compare(a: Path, b: Path) -> pd.DataFrame:
    """The watersheds of two sets of layers side by side, one row per site in either:
    ``status`` (``same``, ``differs``, ``only in first``, ``only in second``), the two areas
    and the area in one watershed but not the other (km²)."""
    rows = []
    for k in LAYERS:
        x, y = (_read(d, k).set_index("site_code") for d in (a, b))
        both = x.index.intersection(y.index)
        gx, gy = x.geometry.loc[both].values, y.geometry.loc[both].values
        diff = np.zeros(len(both))
        todo = ~shapely.equals_exact(gx, gy, 0)
        diff[todo] = shapely.area(shapely.symmetric_difference(gx[todo], gy[todo])) / 1e6
        ax, ay = x.watershed_area_km2.loc[both].values, y.watershed_area_km2.loc[both].values
        rows.append(pd.DataFrame({"layer": k, "site_code": both, "site_name": x.site_name.loc[both].values,
                                  "status": np.where(diff <= SAME_SHARE * np.maximum(ax, ay), "same", "differs"),
                                  "first_km2": ax, "second_km2": ay, "difference_km2": diff}))
        for one, other, status in ((x, both, "only in first"), (y, both, "only in second")):
            m = one[~one.index.isin(other)]
            rows.append(pd.DataFrame({"layer": k, "site_code": m.index, "site_name": m.site_name.values,
                                      "status": status,
                                      ("first_km2" if one is x else "second_km2"): m.watershed_area_km2.values}))
    return pd.concat([r for r in rows if len(r)], ignore_index=True)


def main(argv=None) -> None:
    """Command line: ``layers`` checks a set of layers, ``compare`` sets two side by side."""
    ap = argparse.ArgumentParser(prog="python -m protected_area_watersheds.check",
                                 description="Check finished layers, or compare two sets of them.")
    sub = ap.add_subparsers(dest="command", required=True)
    p = sub.add_parser("layers", help="check the four layers of a directory")
    p.add_argument("outdir", type=Path, help="the directory, such as outputs or work/final")
    p.add_argument("--workdir", type=Path, help="also check them against the sites of this run")
    c = sub.add_parser("compare", help="compare the watersheds of two directories")
    c.add_argument("first", type=Path, help="a directory of layers, such as outputs")
    c.add_argument("second", type=Path, help="the directory to compare it with, such as work/final")
    c.add_argument("--table", type=Path, help="write the comparison of every site to this CSV")
    c.add_argument("--common", action="store_true",
                   help="only the sites in both (as after a run on a small area)")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if a.command == "layers":
        sys.exit(0 if check_layers(a.outdir, a.workdir) else 1)
    t = compare(a.first, a.second)
    if a.common:
        t = t[t.status.isin(["same", "differs"])]
    if a.table:
        t.to_csv(a.table, index=False)
    print(t.groupby(["layer", "status"]).size().unstack(fill_value=0).to_string())
    d = t[t.status == "differs"].sort_values("difference_km2", ascending=False)
    if len(d):
        print(f"\nLargest differences (of {len(d)}):")
        print(d.head(20).round(3).to_string(index=False))


if __name__ == "__main__":
    main()
