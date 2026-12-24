"""Prototype: shared drainage units and 1 m band refinement in one test window.

Fetches the EA 1 m flow directions for the whole window (two requests, then
cached) so that the band method can be checked against a full 1 m labelling,
and reports how much 1 m data the band method actually read.

The EA endpoint is shared privately: set ``EA_OVERLAND_FLOW_URL`` and never
commit or publish it.  Outputs go to ``WORKDIR/lidar`` (git-ignored); nothing
derived from the EA grid may be committed.

Usage: python scripts/prototype_bands.py WORKDIR [--max-requests N]
"""

from __future__ import annotations

import argparse
import glob
import json
import logging
import time
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
from rasterio import features
from rasterio.transform import from_origin

from protected_area_watersheds.dem import Grid
from protected_area_watersheds.hydrology import drop_clipped_seeds
from protected_area_watersheds.lidar import DIRECTION_SERVICE, Client, window_directions
from protected_area_watersheds.lidar_bands import label_paths, refine
from protected_area_watersheds.sites import site_cells

# Leighton Moss and Silverdale, Lancashire: nested Ramsar/SPA/SSSI, limestone hills, mosses.
WINDOW = (342000, 472000, 352000, 480000)
BANDS_M = (100, 250)
CODE_COLS = ("spa_code", "sac_code", "code", "ref_code")
F = 50  # 1 m cells per 50 m cell

log = logging.getLogger("prototype_bands")


def load_sites(workdir: Path, window) -> gpd.GeoDataFrame:
    """The protected sites that meet the window, dissolved by code (at most 64, one per label bit)."""
    x0, y0, x1, y1 = window
    parts = []
    for des in ("spa", "sac", "ramsar", "sssi"):
        g = gpd.read_file(workdir / "raw" / "sites" / f"{des}.geojson", bbox=window, engine="pyogrio")
        col = next(c for c in CODE_COLS if c in g)
        g = g.assign(code=g[col].astype(str)).dissolve("code", as_index=False)[["code", "geometry"]]
        parts.append(g.assign(des=des))
    s = pd.concat(parts, ignore_index=True)
    if len(s) > 64:
        raise SystemExit(f"{len(s)} sites intersect the window; at most 64 fit a bitmask")
    return gpd.GeoDataFrame(s, crs=27700)


def signatures(dirs, bits, nrows, ncols):
    """For every cell, the set of sites its flow path crosses, one bit per site."""
    n = dirs.size
    out = np.zeros(n, np.uint64)
    label_paths(dirs, nrows, ncols, np.ones(n, np.uint8), np.zeros(n, np.uint64),
                bits, out, np.zeros(n, np.uint8), np.empty(n, np.int32))
    return out


def dilate(mask: np.ndarray, k: int) -> np.ndarray:
    """Grow a mask by ``k`` cells."""
    out = mask.copy()
    for _ in range(k):
        m = out.copy()
        m[1:] |= out[:-1]; m[:-1] |= out[1:]
        out = m
        m = out.copy()
        m[:, 1:] |= out[:, :-1]; m[:, :-1] |= out[:, 1:]
        out = m
    return out


def changes(sig: np.ndarray) -> np.ndarray:
    """Cells with an 8-neighbour of a different signature."""
    e = np.zeros(sig.shape, bool)
    nr, nc = sig.shape
    for dr, dc in ((0, 1), (1, 0), (1, 1), (1, -1)):
        a = sig[dr:, max(dc, 0):nc + min(dc, 0)]
        b = sig[:nr - dr, max(-dc, 0):nc - max(dc, 0)]
        d = a != b
        e[dr:, max(dc, 0):nc + min(dc, 0)] |= d
        e[:nr - dr, max(-dc, 0):nc - max(dc, 0)] |= d
    return e


def tiles_touched(mask2d: np.ndarray, size: int) -> int:
    """How many ``size`` x ``size`` tiles hold any cell of the mask."""
    nr, nc = mask2d.shape
    return int(mask2d.reshape(nr // size, size, nc // size, size).any(axis=(1, 3)).sum())


def setup(W: Path, outputs: Path, window=WINDOW) -> dict:
    """50 m signatures and units, 1 m site bits and the sites to evaluate."""
    x0, y0, x1, y1 = window
    grid = Grid(0, 0, 700_000, 700_000, 50.0)
    d8 = np.load(sorted(glob.glob(f"{W}/d8_*.npy"))[-1], mmap_mode="r").reshape(-1)
    acc = np.load(sorted(glob.glob(f"{W}/acc_*.npy"))[-1], mmap_mode="r").reshape(-1)
    sites = load_sites(W, window)
    log.info("%d sites intersect the window", len(sites))

    # ---- 50 m: seeds as in the pipeline, signatures, units ----
    r0, c0 = int((grid.ymax - y1) // 50), int(x0 // 50)
    nr50, nc50 = (y1 - y0) // 50, (x1 - x0) // 50
    bits50 = np.zeros((nr50, nc50), np.uint64)
    visited = np.zeros(d8.size, np.uint8)
    for k, g in enumerate(sites.geometry):
        seeds, touched = site_cells(g, grid)
        if touched.any():
            keep = drop_clipped_seeds(d8, acc, grid.nrows, grid.ncols, seeds, touched, visited, 3, 400)
            if keep.any():
                seeds = seeds[keep]
        rr, cc = seeds // grid.ncols - r0, seeds % grid.ncols - c0
        ok = (rr >= 0) & (rr < nr50) & (cc >= 0) & (cc < nc50)
        bits50[rr[ok], cc[ok]] |= np.uint64(1 << k)
    dirs50 = np.ascontiguousarray(np.asarray(d8).reshape(grid.shape)[r0:r0 + nr50, c0:c0 + nc50])
    s50 = signatures(dirs50.ravel(), bits50.ravel(), nr50, nc50).reshape(nr50, nc50)
    land50 = dirs50 != 255
    units = np.unique(s50[land50 & (s50 != 0)])
    log.info("50 m: %d drainage units with at least one site", units.size)

    # ---- 1 m site bits ----
    nr1, nc1 = y1 - y0, x1 - x0
    tr = from_origin(x0, y1, 1.0, 1.0)
    bits1 = np.zeros((nr1, nc1), np.uint64)
    for k, g in enumerate(sites.geometry):
        m = features.rasterize([(g, 1)], out_shape=(nr1, nc1), transform=tr, dtype=np.uint8)
        bits1[m.astype(bool)] |= np.uint64(1 << k)
        del m
    bits1 = bits1.ravel()
    base = (np.repeat(np.repeat(s50, F, 0), F, 1).ravel() | bits1)

    # sites to evaluate: 50 m watershed well inside the window
    ws_pub = pd.concat([gpd.read_parquet(outputs / f"{d}_watersheds.parquet").assign(des=d)
                        for d in ("spa", "sac", "ramsar", "sssi")])
    ws_pub = ws_pub.set_index(["des", "site_code"])
    evaluate = []
    for k, r in sites.iterrows():
        key = (r.des, r.code)
        if key not in ws_pub.index:
            continue
        p = ws_pub.loc[key]
        bx = p.geometry.bounds
        if bx[0] >= x0 + 300 and bx[2] <= x1 - 300 and bx[1] >= y0 + 300 and bx[3] <= y1 - 300 \
                and p.estuaries == "" and p.coastal_waters == "":
            evaluate.append((k, p.site_name, r.des))
    log.info("evaluating %d sites fully inside the window", len(evaluate))
    evalmask = np.uint64(0)
    for k, _, _ in evaluate:
        evalmask |= np.uint64(1 << k)
    return {"sites": sites, "s50": s50, "land50": land50, "units": units, "nr1": nr1, "nc1": nc1,
            "bits1": bits1, "base": base, "evaluate": evaluate, "evalmask": evalmask,
            "transform": tr}


def area(lab, k):
    """Number of cells whose label holds site ``k``."""
    return int(((lab & np.uint64(1 << k)) != 0).sum())


def run_bands(ctx: dict, dirs1: np.ndarray, bands=BANDS_M):
    """Full 1 m labelling and band refinement for one 1 m direction grid.

    Returns ``(ref, rows, summary)``: the full 1 m signatures, per-site rows
    and band statistics.
    """
    nr1, nc1, bits1, base = ctx["nr1"], ctx["nc1"], ctx["bits1"], ctx["base"]
    s50, evaluate, evalmask = ctx["s50"], ctx["evaluate"], ctx["evalmask"]
    log.info("1 m reference labelling of %d cells", dirs1.size)
    ref = signatures(dirs1, bits1, nr1, nc1)
    rows = []
    summary = {"window_km2": nr1 * nc1 / 1e6, "units": int(ctx["units"].size),
               "sites_in_window": len(ctx["sites"]), "sites_evaluated": len(evaluate)}
    edge50 = changes(np.where(ctx["land50"], s50, np.uint64(0)))
    for B in bands:
        band50 = dilate(edge50, B // 50)
        active = np.repeat(np.repeat(band50, F, 0), F, 1).astype(np.uint8).ravel()
        n_band = int(active.sum())
        t = time.time()
        labels, seen, rounds, expanded = refine(dirs1, nr1, nc1, active, base, bits1)
        seen2 = seen.reshape(nr1, nc1).astype(bool)
        per_site_band = 0
        for k, name, des in evaluate:
            m = ((s50 & np.uint64(1 << k)) != 0)
            per_site_band += int(dilate(changes(m.astype(np.uint8)), B // 50).sum()) * F * F
        summary[f"band_{B}"] = {
            "band_pct": round(100 * n_band / dirs1.size, 1),
            "read_pct": round(100 * float(seen2.mean()), 1),
            "expanded_km2": round(expanded / 1e6, 3),
            "rounds": rounds,
            # differences in the bits of evaluated sites (others run off the window)
            "cells_differing_from_full_1m": int((((labels ^ ref) & evalmask) != 0).sum()),
            "cells_differing_any_site": int((labels != ref).sum()),
            "tiles_1km_read": tiles_touched(seen2, 1000), "tiles_1km_total": (nr1 // 1000) * (nc1 // 1000),
            "tiles_250m_read": tiles_touched(seen2, 250), "tiles_250m_total": (nr1 // 250) * (nc1 // 250),
            "band_km2_shared": round(n_band / 1e6, 2),
            "band_km2_if_per_site": round(per_site_band / 1e6, 2),
            "seconds": round(time.time() - t, 1),
        }
        log.info("band %d m: %s", B, summary[f"band_{B}"])
        for k, name, des in evaluate:
            a50, a1, ab = area(base, k), area(ref, k), area(labels, k)
            both = int((((ref & labels) & np.uint64(1 << k)) != 0).sum())
            rows.append({"band_m": B, "designation": des, "site": name,
                         "ws_50m_km2": round(a50 / 1e6, 3), "ws_1m_full_km2": round(a1 / 1e6, 3),
                         "ws_1m_band_km2": round(ab / 1e6, 3),
                         "band_vs_full_mismatch_m2": a1 + ab - 2 * both})
        del labels, seen, active
    return ref, rows, summary


def main() -> None:
    """Label the test window by the band method and check it against a full 1 m labelling."""
    ap = argparse.ArgumentParser()
    ap.add_argument("workdir", type=Path)
    ap.add_argument("--outputs", type=Path, default=Path("outputs"))
    ap.add_argument("--max-requests", type=int, default=4)
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    t0 = time.time()
    W = args.workdir
    ctx = setup(W, args.outputs)
    client = Client(W / "lidar", max_requests=args.max_requests)
    dirs1 = window_directions(client.window(DIRECTION_SERVICE, WINDOW)).ravel()
    ref, rows, summary = run_bands(ctx, dirs1)
    summary["requests"] = client.requests
    df = pd.DataFrame(rows)
    out = W / "lidar"
    df.to_csv(out / "prototype_bands_sites.csv", index=False)
    (out / "prototype_bands_summary.json").write_text(json.dumps(summary, indent=1))
    print(df[df.band_m == BANDS_M[0]].drop(columns="band_m").to_string(index=False))
    print(json.dumps(summary, indent=1))
    print(f"{time.time() - t0:.0f} s, {client.requests} requests")


if __name__ == "__main__":
    main()
