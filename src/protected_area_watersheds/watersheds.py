"""Delineating the watershed of every cell of each protected-site polygon."""

from __future__ import annotations

import logging
import os
import time
from multiprocessing import get_context
from pathlib import Path

import numpy as np
import shapely
from rasterio import features
from shapely.geometry import shape

from .dem import Grid
from .hydrology import NODATA, drop_clipped_seeds, upstream_cells
from .marine import MIN_OFFSHORE_KM2, lookup_at
from .sites import site_cells

log = logging.getLogger(__name__)

# Per-worker state (set by _init_worker).
_G: Grid | None = None
_DIRS: np.ndarray | None = None
_ACC: np.ndarray | None = None
_SEA: np.ndarray | None = None
_OFFSHORE: np.ndarray | None = None
_VISITED: np.ndarray | None = None
_QUEUE: np.ndarray | None = None
_SIMPLIFY = 0.0
_ESTUARIES: list = []  # WKB of estuary polygons, indexed as in the tasks
_ESTUARY_SEEDS: dict[int, np.ndarray] = {}  # per-worker cache
_MARINE: dict | None = None  # marine drainage index and tables (see marine.py)


# Clip filter: see hydrology.drop_clipped_seeds.
CLIP_MAX_RUN = 3  # cells (150 m)
CLIP_MIN_ACC = 400  # cells (1 km2)


def _init_worker(grids: dict, grid: Grid, simplify: float, estuaries=(), marine=None) -> None:
    global _G, _DIRS, _ACC, _SEA, _OFFSHORE, _VISITED, _QUEUE, _SIMPLIFY, _ESTUARIES, _MARINE
    _G = grid
    # Memory-mapped and read-only: all workers share the page cache.
    _DIRS, _ACC, _SEA, _OFFSHORE = (
        np.asarray(np.load(grids[k], mmap_mode="r")).reshape(-1)
        for k in ("d8", "acc", "sea", "offshore")
    )
    n = _DIRS.size
    # Untouched pages of these buffers are never committed, so memory use
    # scales with the largest watershed, not with the grid.
    _VISITED = np.zeros(n, dtype=np.uint8)
    _QUEUE = np.empty(n, dtype=np.int32)
    _SIMPLIFY = simplify
    _ESTUARIES = list(estuaries)
    _ESTUARY_SEEDS.clear()
    _MARINE = None
    if marine is not None:
        _MARINE = dict(marine)
        for k in ("cells", "offsets", "zone", "lookup"):
            _MARINE[k] = np.load(grids[f"marine_{k}" if f"marine_{k}" in grids else k], mmap_mode="r")
        _MARINE["zone"] = np.asarray(_MARINE["zone"]).reshape(-1)


def marine_units(all_cells: np.ndarray, coastal: tuple) -> tuple[tuple, tuple, np.ndarray]:
    """OSPAR units a site covers offshore, and the land cells draining to its marine units.

    ``coastal`` are the coastal water bodies the site covers.  Returns
    ``(coastal, ospar, cells)``.
    """
    m = _MARINE
    off = all_cells[((_DIRS[all_cells] == NODATA) | (_SEA[all_cells] == 1))
                    & (m["zone"][all_cells] == 0)]
    ospar: tuple = ()
    if off.size:
        r = off // _G.ncols
        c = off - r * _G.ncols
        u, n = np.unique(lookup_at(np.asarray(m["lookup"]), r, c), return_counts=True)
        min_cells = MIN_OFFSHORE_KM2 * 1e6 / _G.cellsize ** 2
        ospar = tuple(int(v) - 1 for v, k in zip(u, n) if v > 0 and k >= min_cells)
    nc = m["n_coastal"]
    labels = {i + 1 for i in coastal}
    for j in ospar:
        labels.add(nc + j + 1)
        labels.update(i + 1 for i, f in enumerate(m["feeds"]) if j in f)
    offs = m["offsets"]
    parts = [np.asarray(m["cells"][offs[lab]:offs[lab + 1]]) for lab in sorted(labels)]
    cells = np.concatenate(parts).astype(np.int64) if parts else np.empty(0, np.int64)
    return coastal, ospar, cells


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


def estuary_seeds(i: int) -> np.ndarray:
    if i not in _ESTUARY_SEEDS:
        _ESTUARY_SEEDS[i] = _polygon_seeds(shapely.from_wkb(_ESTUARIES[i]))[0]
    return _ESTUARY_SEEDS[i]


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
    """Worker entry point: ``task = (key, code, name, wkb[, estuary_indices])``.

    ``estuary_indices`` are the estuaries (see :mod:`.estuaries`) the site
    covers part of; their cells are traced upstream together with the site's.
    """
    key, code, name, wkb = task[:4]
    est = task[4] if len(task) > 4 else ()
    coastal = task[5] if len(task) > 5 else ()
    t0 = time.perf_counter()
    geom = shapely.from_wkb(wkb)
    site_seeds, clipped, all_cells = _polygon_seeds(geom)
    n_seeds = int(all_cells.size)
    # The site's own flow trace: land draining to it directly.
    count = upstream_cells(_DIRS, _G.nrows, _G.ncols, site_seeds, _VISITED, _QUEUE, _OFFSHORE)
    direct = _QUEUE[:count].astype(np.int64)
    in_sea = _SEA[direct] == 1
    # Did water reach the site across open sea outside it?
    via_sea = bool(np.setdiff1d(direct[in_sea], site_seeds, assume_unique=True).size)
    direct = direct[~in_sea]
    cells = direct
    if est:
        # Estuaries the site covers are traced upstream with it.
        seeds = np.unique(np.concatenate([site_seeds] + [estuary_seeds(i) for i in est]))
        count = upstream_cells(_DIRS, _G.nrows, _G.ncols, seeds, _VISITED, _QUEUE, _OFFSHORE)
        cells = _QUEUE[:count].astype(np.int64)
        # Open sea is not drawn as watershed: the near-shore sea is only a
        # route, and sea inside the site is covered by the site polygon itself.
        cells = cells[_SEA[cells] == 0]
    ospar: tuple = ()
    if _MARINE is not None and all_cells.size:
        coastal, ospar, extra = marine_units(all_cells, coastal)
        if extra.size:
            cells = np.union1d(cells, extra)
    if not via_sea and cells.size > direct.size:
        # Land added by the estuary or marine rules that is not in the site's
        # own trace (or the site itself) reaches it only across tidal water or sea.
        via_sea = _has_extra(cells, direct, all_cells)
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
        "estuaries": tuple(est),
        "coastal": tuple(coastal),
        "ospar": tuple(ospar),
        "watershed_cells": int(cells.size),
        "via_sea": via_sea,
        "wkb": shapely.to_wkb(ws),
        "seconds": time.perf_counter() - t0,
    }


def delineate_all(tasks, grids: dict, grid: Grid, workers: int, simplify: float = 0.0,
                  estuaries=(), marine=None):
    """Delineate all ``tasks`` in a pool of worker processes.

    Yields result dicts as they complete.  Tasks should be ordered largest
    first for good load balancing.
    """
    workers = max(1, min(workers, os.cpu_count() or 1))
    ctx = get_context("fork")
    with ctx.Pool(workers, _init_worker, ({k: str(v) for k, v in grids.items()}, grid, simplify, list(estuaries), marine)) as pool:
        yield from pool.imap_unordered(delineate, tasks, chunksize=1)
