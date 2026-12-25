"""Delineating the watershed of every cell of each protected-site polygon."""

from __future__ import annotations

import logging
import os
import time
from multiprocessing import get_context

import numpy as np
import shapely
from rasterio import features
from shapely.geometry import shape

from .dem import Grid
from .hydrology import NODATA, drop_clipped_seeds, upstream_cells
from .plume import near_water
from .sites import site_cells

log = logging.getLogger(__name__)

# Per-worker state (set by _init_worker).
_G: Grid | None = None
_DIRS: np.ndarray | None = None  # land D8 directions
_ACC: np.ndarray | None = None
_SEA: np.ndarray | None = None
_ROUTE: np.ndarray | None = None  # D8 on land, seaward routing on water (see plume.py)
_WATER: np.ndarray | None = None
_WB: np.ndarray | None = None  # water body label per cell (0 = none)
_WET: np.ndarray | None = None  # water cells a site covers if their centre is in it
_NOBLOCK: np.ndarray | None = None
_VISITED: np.ndarray | None = None
_QUEUE: np.ndarray | None = None
_DIST: np.ndarray | None = None
_SIMPLIFY = 0.0
_REACH = 0  # chamfer units (5 per cell)


# Clip filter: see hydrology.drop_clipped_seeds.
CLIP_MAX_RUN = 3  # cells (150 m)
CLIP_MIN_ACC = 400  # cells (1 km2)


def _init_worker(grids: dict, grid: Grid, simplify: float, reach_m: float = 0.0) -> None:
    """Pool initialiser: map the grids into the worker and allocate its scratch arrays."""
    global _G, _DIRS, _ACC, _SEA, _ROUTE, _WATER, _WB, _WET, _NOBLOCK, _VISITED, _QUEUE, _DIST
    global _SIMPLIFY, _REACH
    _G = grid
    # Memory-mapped and read-only: all workers share the page cache.
    _DIRS, _ACC, _SEA = (np.asarray(np.load(grids[k], mmap_mode="r")).reshape(-1)
                         for k in ("d8", "acc", "sea"))
    n = _DIRS.size
    if "route" in grids:
        _ROUTE, _WATER, _WB, _WET = (np.asarray(np.load(grids[k], mmap_mode="r")).reshape(-1)
                                     for k in ("route", "water", "wb", "wet"))
    else:  # no plume rule: water is never crossed
        _ROUTE = _DIRS
        _WATER = ((_DIRS == NODATA) | (_SEA == 1)).astype(np.uint8)
        _WB = _WET = None
    # Untouched pages of these buffers are never committed, so memory use
    # scales with the largest watershed, not with the grid.
    _NOBLOCK = np.zeros(n, dtype=np.uint8)
    _VISITED = np.zeros(n, dtype=np.uint8)
    _QUEUE = np.empty(n, dtype=np.int32)
    _DIST = np.zeros(n, dtype=np.int32)
    _SIMPLIFY = simplify
    _REACH = round(5 * reach_m / grid.cellsize)


def _polygon_seeds(geom) -> tuple[np.ndarray, int, int]:
    """Cells of a polygon, less touched-only cells that just clip a passing river.

    Returns ``(seeds, n_clipped, all_cells)``.
    """
    seeds, touched_only = site_cells(geom, _G)
    n = seeds
    clipped = 0
    if touched_only.any():
        keep = drop_clipped_seeds(_DIRS, _ACC, _G.nrows, _G.ncols, seeds, touched_only,
                                  _VISITED, CLIP_MAX_RUN, CLIP_MIN_ACC)
        if keep.any():
            clipped = int((~keep).sum())
            seeds = seeds[keep]
    return seeds, clipped, n


def _has_extra(cells: np.ndarray, direct: np.ndarray, site: np.ndarray) -> bool:
    """Whether ``cells`` holds any cell outside ``direct`` and ``site``."""
    _VISITED[direct] = 1
    _VISITED[site] = 1
    out = bool((_VISITED[cells] == 0).any())
    _VISITED[direct] = 0
    _VISITED[site] = 0
    return out


def cells_to_polygon(cells: np.ndarray, grid: Grid):
    """Polygonise a set of flat cell indices (exact cell edges)."""
    rows = cells // grid.ncols
    cols = cells - rows * grid.ncols
    r0, r1 = rows.min(), rows.max() + 1
    c0, c1 = cols.min(), cols.max() + 1
    mask = np.zeros((r1 - r0, c1 - c0), dtype=np.uint8)
    mask[rows - r0, cols - c0] = 1
    tr = grid.transform @ grid.transform.translation(c0, r0)
    polys = [
        shape(g)
        for g, v in features.shapes(mask, mask=mask.astype(bool), transform=tr, connectivity=4)
        if v == 1
    ]
    return shapely.union_all(polys)


def delineate(task):
    """Worker entry point: ``task = (key, code, name, wkb)``."""
    key, code, name, wkb = task[:4]
    t0 = time.perf_counter()
    geom = shapely.from_wkb(wkb)
    site_seeds, clipped, all_cells = _polygon_seeds(geom)
    n_seeds = int(all_cells.size)
    # The site's own flow trace: land draining into it without crossing water.
    count = upstream_cells(_ROUTE, _G.nrows, _G.ncols, site_seeds, _VISITED, _QUEUE, _WATER)
    direct = _QUEUE[:count].astype(np.int64)
    seeds = site_seeds
    if _WB is not None and _REACH > 0:
        # Rivers whose seaward path passes within the reach of the water the site
        # covers (cells whose centre is in the site) also reach it.
        centre, touched = site_cells(geom, _G)
        centre = centre[~touched]
        near = near_water(centre[_WET[centre] == 1].astype(np.int64), _WATER,
                          _G.nrows, _G.ncols, _REACH, _DIST, _QUEUE)
        if near.size:
            seeds = np.union1d(site_seeds, near)
    if seeds is site_seeds:
        traced = direct
    else:
        count = upstream_cells(_ROUTE, _G.nrows, _G.ncols, seeds, _VISITED, _QUEUE, _NOBLOCK)
        traced = _QUEUE[:count].astype(np.int64)
    # Open sea is not drawn as watershed: it is only a route, and sea inside the
    # site is covered by the site polygon itself.
    keep = (_SEA[traced] == 0) & (_DIRS[traced] != NODATA)
    cells = traced[keep]
    wb: tuple = ()
    if _WB is not None:
        lab = _WB[traced[_WATER[traced] == 1]]
        wb = tuple(int(v) for v in np.unique(lab[lab > 0]))
    # Land not in the site's own trace reaches it only across tidal water or sea.  (Their
    # sizes say nothing: ``direct`` holds the site's own sea cells, ``cells`` does not.)
    via_sea = traced is not direct and _has_extra(cells, direct, all_cells)
    if cells.size:
        ws = cells_to_polygon(cells, _G)
        if _SIMPLIFY > 0:
            ws = shapely.simplify(ws, _SIMPLIFY, preserve_topology=True)
        # The site polygon itself is always part of its watershed (this also
        # covers marine parts of sites that lie beyond the DEM).
        ws = shapely.union_all([ws, geom])
    else:
        ws = geom
    ws = shapely.make_valid(ws)
    return {
        "key": key,
        "site_code": code,
        "site_name": name,
        "site_cells": n_seeds,
        "clipped_cells": clipped,
        "water_bodies": wb,
        "watershed_cells": int(cells.size),
        "via_sea": bool(via_sea),
        "wkb": shapely.to_wkb(ws),
        "seconds": time.perf_counter() - t0,
    }


def delineate_all(tasks, grids: dict, grid: Grid, workers: int, simplify: float = 0.0,
                  reach_m: float = 0.0):
    """Delineate all ``tasks`` in a pool of worker processes.

    Yields result dicts as they complete.  Tasks should be ordered largest
    first for good load balancing.
    """
    workers = max(1, min(workers, os.cpu_count() or 1))
    ctx = get_context("fork")
    with ctx.Pool(workers, _init_worker, ({k: str(v) for k, v in grids.items()}, grid, simplify, reach_m)) as pool:
        yield from pool.imap_unordered(delineate, tasks, chunksize=1)
