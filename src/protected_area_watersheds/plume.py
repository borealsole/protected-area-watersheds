"""Seaward routing of river water through estuaries and near-shore sea ("plume" rule).

On land, water follows the D8 flow directions.  Once it reaches tidal water or
the sea, D8 is no longer meaningful: the DEM is flat there.  Instead, river
water is taken to continue *seaward*: down the estuary, out through its mouth,
and across the near-shore sea, until it is ``plume_m`` beyond the coastal
zone.  Beyond that point it is no longer followed.

* **Water** is every cell without DEM data (open sea beyond the coastal
  tiles), every open-sea flat of the DEM, and every cell touched by an
  estuary (WFD transitional water body) or a WFD coastal water body.  Water
  that is not connected to the sea through other water cells is treated as
  land, so D8 carries rivers on through it.
* The **coastal zone** is the estuaries and coastal water bodies (which reach
  about one nautical mile out from the coast) plus any water within
  ``NEAR_M`` of land, for coasts without mapped water bodies (Scotland and
  most of Wales).
* **Far sea** is water more than ``plume_m`` (by straight-line distance) beyond
  the coastal zone.  Every other water cell gets its distance *through water*
  to the far sea, ``d``, and drains to its neighbour with the lowest ``d``:
  down an estuary, out through its mouth and straight out to sea.  Land keeps
  its D8 directions, so the combined grid routes every river to the far sea.
* A site receives the land whose water passes within ``reach_m`` (through
  water) of the water cells it covers (cells whose centre is in the site):
  those cells are traced upstream together with the site.  The reach allows
  for the width of a river's water in an estuary or bay, which a single
  routed path does not have.

This excludes water that would reach a site only by tides, mixing or coastal
currents (for example the Solent's rivers reaching Chichester Harbour, or
the Welsh and Scottish coasts reaching Liverpool Bay), while keeping rivers
whose water flows down an estuary or a short way across near-shore water into
a site (for example the Wash's rivers reaching the Greater Wash).
"""

from __future__ import annotations

import numpy as np
from numba import njit

from .hydrology import DCOL, DROW, NODATA, OUTLET

# Water within this distance of land belongs to the coastal zone, where no
# water body is mapped (roughly the one-nautical-mile extent of the WFD
# coastal water bodies).
NEAR_M = 1852.0
# River water is followed this far beyond the coastal zone.
PLUME_M = 5000.0
# A site receives the rivers whose seaward path passes within this distance of
# the water it covers (measured through water).
REACH_M = 1000.0


@njit(cache=True)
def chamfer_distance(src, nrows, ncols):
    """5-7 chamfer distance (in fifths of a cell) from cells flagged in ``src``."""
    n = nrows * ncols
    big = np.int32(1 << 30)
    d = np.full(n, big, dtype=np.int32)
    for i in range(n):
        if src[i]:
            d[i] = 0
    for r in range(nrows):
        for c in range(ncols):
            i = r * ncols + c
            v = d[i]
            if c > 0 and d[i - 1] + 5 < v:
                v = d[i - 1] + 5
            if r > 0:
                j = i - ncols
                v = min(v, d[j] + 5)
                if c > 0 and d[j - 1] + 7 < v:
                    v = d[j - 1] + 7
                if c < ncols - 1 and d[j + 1] + 7 < v:
                    v = d[j + 1] + 7
            d[i] = v
    for r in range(nrows - 1, -1, -1):
        for c in range(ncols - 1, -1, -1):
            i = r * ncols + c
            v = d[i]
            if c < ncols - 1 and d[i + 1] + 5 < v:
                v = d[i + 1] + 5
            if r < nrows - 1:
                j = i + ncols
                v = min(v, d[j] + 5)
                if c < ncols - 1 and d[j + 1] + 7 < v:
                    v = d[j + 1] + 7
                if c > 0 and d[j - 1] + 7 < v:
                    v = d[j - 1] + 7
            d[i] = v
    return d


@njit(cache=True)
def _sweep(d, region, nrows, ncols, forward):
    """One chamfer (5-7) sweep of ``d`` restricted to ``region``; True if anything changed."""
    changed = False
    for t in range(nrows):
        r = t if forward else nrows - 1 - t
        for u in range(ncols):
            c = u if forward else ncols - 1 - u
            i = r * ncols + c
            if not region[i]:
                continue
            v = d[i]
            for k in range(8):
                # neighbours already visited in this sweep's order
                dr, dc = DROW[k], DCOL[k]
                if forward and not (dr < 0 or (dr == 0 and dc < 0)):
                    continue
                if not forward and not (dr > 0 or (dr == 0 and dc > 0)):
                    continue
                rr = r + dr
                cc = c + dc
                if rr < 0 or cc < 0 or rr >= nrows or cc >= ncols:
                    continue
                j = rr * ncols + cc
                if not region[j]:
                    continue
                w = d[j] + (5 if k % 2 == 0 else 7)
                v = min(v, w)
            if v < d[i]:
                d[i] = v
                changed = True
    return changed


def _seaward_distance(region: np.ndarray, far: np.ndarray, nrows: int, ncols: int,
                      max_sweeps: int = 400) -> np.ndarray:
    """Distance through ``region`` (5-7 chamfer units) to ``far`` cells; ``far`` cells get 0
    and cells that cannot reach them a huge value. Sweeps repeat until nothing changes."""
    d = np.full(nrows * ncols, np.int32(1 << 30), dtype=np.int32)
    d[far] = 0
    for k in range(max_sweeps):
        a = _sweep(d, region, nrows, ncols, True)
        b = _sweep(d, region, nrows, ncols, False)
        if not (a or b):
            break
    return d


def seaward_grid(dirs: np.ndarray, sea: np.ndarray, zone: np.ndarray, nrows: int, ncols: int,
                 cellsize: float, plume_m: float = PLUME_M, near_m: float = NEAR_M):
    """Water mask (uint8) and seaward distance ``d`` (float32, cells; inf on land).

    ``zone`` flags cells in estuaries and coastal water bodies (flat uint8).
    Far-sea cells have ``d == 0``.
    """
    water = ((dirs == NODATA) | (sea == 1) | (zone == 1)).astype(np.uint8)
    dist = chamfer_distance(water == 0, nrows, ncols)
    coastal = (zone == 1) | ((water == 1) & (dist <= 5 * near_m / cellsize))
    dist = chamfer_distance(coastal, nrows, ncols)
    del coastal
    far = (water == 1) & (dist > 5 * plume_m / cellsize)
    del dist
    # water cells on the edge of the grid lead out of it: treat as far sea
    far2 = far.reshape(nrows, ncols)
    w2 = water.reshape(nrows, ncols) == 1
    for sl in (np.s_[0, :], np.s_[-1, :], np.s_[:, 0], np.s_[:, -1]):
        far2[sl] |= w2[sl]
    d = _seaward_distance(water == 1, far, nrows, ncols)
    # in cells (float32), inf where unreachable or on land
    out = d.astype(np.float32) / 5
    out[(d >= (1 << 30)) | (water == 0)] = np.inf
    # Water cut off from the sea (pools, lagoons, estuary pieces separated where the channel
    # is narrower than a cell) is treated as land: D8 carries the water on through it.
    water[(d >= (1 << 30)) & (dirs != NODATA)] = 0
    return water, out


@njit(cache=True)
def seaward_directions(dirs, water, d, nrows, ncols):
    """Flow directions with water cells routed seaward (combined land and water grid).

    Each water cell with a finite seaward distance drains to the neighbour with the
    lowest ``d`` (ties: first in D8 order); far-sea cells (``d == 0``) become outlets.
    Land cells that drained off the DEM edge (``OUTLET``) drain into their lowest
    neighbouring water cell instead.  Land directions are otherwise unchanged; water
    never drains back to land, so the grid stays acyclic.
    """
    out = dirs.copy()
    for i in range(nrows * ncols):
        land = water[i] == 0
        if land and dirs[i] != OUTLET:
            continue
        if not land:
            if not np.isfinite(d[i]):
                continue
            if d[i] == 0:
                out[i] = OUTLET
                continue
        r = i // ncols
        c = i - r * ncols
        best = -1
        bd = d[i] if not land else np.inf
        for k in range(8):
            rr = r + DROW[k]
            cc = c + DCOL[k]
            if rr < 0 or cc < 0 or rr >= nrows or cc >= ncols:
                continue
            j = rr * ncols + cc
            if water[j] == 1 and d[j] < bd:
                bd = d[j]
                best = k
        if best >= 0:
            out[i] = best
        elif not land:
            out[i] = OUTLET
    return out


@njit(cache=True)
def near_water(cells, water, nrows, ncols, radius, dist, queue):
    """Water cells within ``radius`` (5-7 chamfer units, through water) of the water
    cells among ``cells``.

    ``dist`` (int32, all ``-1`` on entry) and ``queue`` (int32, one slot per grid cell)
    are caller-owned work buffers; ``dist`` is reset on return.
    """
    count = 0
    for t in range(cells.size):
        i = cells[t]
        if water[i] == 1 and dist[i] < 0:
            dist[i] = 0
            queue[count] = i
            count += 1
    # label-correcting search: a cell is queued again when its distance improves
    head = 0
    n = queue.size
    seen = count
    while head != count:
        i = queue[head % n]
        head += 1
        di = dist[i]
        r = i // ncols
        c = i - r * ncols
        for k in range(8):
            rr = r + DROW[k]
            cc = c + DCOL[k]
            if rr < 0 or cc < 0 or rr >= nrows or cc >= ncols:
                continue
            j = rr * ncols + cc
            if water[j] == 0:
                continue
            nd = di + (5 if k % 2 == 0 else 7)
            if nd > radius or (dist[j] >= 0 and nd >= dist[j]):
                continue
            if dist[j] < 0:
                seen += 1
            dist[j] = nd
            queue[count % n] = j
            count += 1
    # collect the cells reached and reset the buffer
    out = np.empty(seen, dtype=np.int64)
    t = 0
    for q in range(max(0, count - n), count):
        i = queue[q % n]
        if dist[i] >= 0:
            out[t] = i
            t += 1
            dist[i] = -1
    return out[:t]
