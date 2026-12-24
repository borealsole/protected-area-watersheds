"""Compare 1 m watersheds from the OGL LIDAR Composite DTM with the EA flow direction grid.

Runs the shared-unit band prototype (scripts/prototype_bands.py) on flow
directions derived from the 1 m DTM under three levels of hydrological
conditioning (optionally with culverts from EA River Obstacles and/or
OpenStreetMap opened first, see protected_area_watersheds.culverts), and compares each with the EA's own 1 m flow direction grid.

Needs the DTM window (5 km tiles downloaded politely and cached, see
protected_area_watersheds.lidar_dtm) and, for the comparison, the cached EA
flow direction window from prototype_bands.py (EA_OVERLAND_FLOW_URL; never
commit or publish it).  Results go to WORKDIR/lidar_dtm (git-ignored).

Usage: python scripts/compare_dtm_flow.py WORKDIR [--max-requests N]
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
import pyogrio
from rasterio import features

sys.path.insert(0, str(Path(__file__).parent))
from prototype_bands import WINDOW, run_bands, setup  # noqa: E402

from protected_area_watersheds.lidar import DIRECTION_SERVICE, Client, window_directions  # noqa: E402
from protected_area_watersheds import culverts  # noqa: E402
from protected_area_watersheds.lidar_dtm import SurveyTiles, condition  # noqa: E402

log = logging.getLogger("compare_dtm_flow")
VARIANTS = {
    "fill": dict(burn=False, breach=False),
    "burn+fill": dict(burn=True, breach=False),
    "burn+breach+fill": dict(burn=True, breach=True),
    "coast+burn+breach+fill": dict(burn=True, breach=True, sea_level=4.0),
    "full+ro_culverts": dict(burn=True, breach=True, sea_level=4.0, culverts=("ro",)),
    "full+osm_culverts": dict(burn=True, breach=True, sea_level=4.0, culverts=("osm",)),
    "full+both_culverts": dict(burn=True, breach=True, sea_level=4.0, culverts=("ro", "osm")),
}
BURN_DEPTH = 5.0


def river_mask(workdir: Path, window, shape, transform) -> np.ndarray:
    """OS Open Rivers, without canals, as a 1 m mask of the window."""
    gpkg = next(workdir.glob("raw/**/oprvrs_gb.gpkg"))
    df = pyogrio.read_dataframe(gpkg, layer="watercourse_link", columns=["form"],
                                where="form <> 'canal'", bbox=window)
    log.info("burning %d Open Rivers links", len(df))
    return features.rasterize(((g, 1) for g in df.geometry.values), out_shape=shape,
                              transform=transform, all_touched=True, dtype=np.uint8).astype(bool)


def site_stats(ctx, ref, other):
    """Per evaluated site: areas and IoU of watersheds in two signature grids."""
    out = {}
    for k, name, des in ctx["evaluate"]:
        b = np.uint64(1 << k)
        a = (ref & b) != 0
        o = (other & b) != 0
        inter = int((a & o).sum())
        union = int((a | o).sum())
        out[(des, name)] = (int(a.sum()), int(o.sum()), inter / union if union else 1.0)
    return out


def main() -> None:
    """Condition the DTM in each variant, label the test window and compare it with the EA flow grid."""
    ap = argparse.ArgumentParser()
    ap.add_argument("workdir", type=Path)
    ap.add_argument("--outputs", type=Path, default=Path("outputs"))
    ap.add_argument("--max-requests", type=int, default=8, help="DTM download requests allowed")
    ap.add_argument("--variants", nargs="+", choices=list(VARIANTS), default=list(VARIANTS))
    ap.add_argument("--tag", default="", help="suffix for the output file names")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    W = args.workdir
    out_dir = W / "lidar_dtm"
    ctx = setup(W, args.outputs)
    nr1, nc1 = ctx["nr1"], ctx["nc1"]

    ea = window_directions(Client(W / "lidar", max_requests=0).window(DIRECTION_SERVICE, WINDOW)).ravel()
    ref_ea, _, sum_ea = run_bands(ctx, ea, bands=(100,))
    base50 = ctx["base"]

    dtm = SurveyTiles(out_dir, max_requests=args.max_requests).window(WINDOW)
    rivers = river_mask(W, WINDOW, (nr1, nc1), ctx["transform"])
    summary = {"ea_grid": sum_ea, "dtm_nodata_pct": round(100 * float(np.isnan(dtm).mean()), 2),
               "ea_no_direction_pct": round(100 * float((ea >= 8).mean()), 1)}
    rows = {}
    cache = W / "culverts"
    cache.mkdir(exist_ok=True)
    culv = {"ro": dict(points=culverts.river_obstacle_culverts(WINDOW, cache).geometry),
            "osm": dict(lines=culverts.osm_features(WINDOW, cache)["culverts"].geometry)}
    for name in args.variants:
        v = VARIANTS[name]
        t = time.time()
        z = dtm.copy()
        lowered = sum(culverts.burn_culverts(z, ctx["transform"], **culv[k]) for k in v.get("culverts", ()))
        dirs, stats = condition(z, rivers if v["burn"] else None, BURN_DEPTH, breach=v["breach"],
                                sea_level=v.get("sea_level"))
        stats["culvert_cells_lowered"] = lowered
        dirs = dirs.ravel()
        both = (dirs < 8) & (ea < 8)
        stats["dtm_no_direction_pct"] = round(100 * float((dirs >= 8).mean()), 1)
        stats["same_direction_as_ea_pct"] = round(100 * float((dirs[both] == ea[both]).mean()), 1)
        ref_v, _, sum_v = run_bands(ctx, dirs, bands=(100,))
        stats["bands"] = sum_v["band_100"]
        stats["total_seconds"] = round(time.time() - t, 1)
        summary[name] = stats
        log.info("%s: %s", name, stats)
        for key, (a_ea, a_v, iou) in site_stats(ctx, ref_ea, ref_v).items():
            rows.setdefault(key, {"ea_km2": a_ea / 1e6})
            rows[key][f"{name}_km2"] = a_v / 1e6
            rows[key][f"{name}_iou_vs_ea"] = iou
        del ref_v, dirs
    for key, (a_ea, a_50, iou) in site_stats(ctx, ref_ea, base50).items():
        rows[key]["50m_km2"] = a_50 / 1e6
        rows[key]["50m_iou_vs_ea"] = iou
    df = pd.DataFrame.from_dict(rows, orient="index").round(3)
    df.index = [f"{n} ({d})" for d, n in df.index]
    df.to_csv(out_dir / f"dtm_vs_ea_sites{args.tag}.csv")
    (out_dir / f"dtm_vs_ea_summary{args.tag}.json").write_text(json.dumps(summary, indent=1))
    print(df.to_string())
    print(json.dumps(summary, indent=1))
    ious = df[[c for c in df.columns if c.endswith("_iou_vs_ea")]]
    print("median IoU vs EA grid:\n", ious.median().round(3).to_string())
    print("area-weighted IoU vs EA grid:\n",
          (ious.mul(df.ea_km2, axis=0).sum() / df.ea_km2.sum()).round(3).to_string())


if __name__ == "__main__":
    main()
