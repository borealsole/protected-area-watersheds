"""Numba kernels for DEM conditioning, D8 flow directions and upstream tracing.

All kernels work on flattened (row-major) grids so that a cell is a single
integer index ``i = row * ncols + col``.  Row 0 is the northern edge.

Flow direction encoding (``uint8``)::

    5 6 7        k : (drow, dcol)
    4 . 0        0 E, 1 SE, 2 S, 3 SW, 4 W, 5 NW, 6 N, 7 NE
    3 2 1

``OUTLET`` (254) marks a cell that drains out of the grid (domain edge or
next to a no-data cell, i.e. open sea) and ``NODATA`` (255) marks cells
without elevation.  The receiving direction of a neighbour at offset ``k``
that drains *into* the current cell is ``(k + 4) % 8``.
"""

from __future__ import annotations

import numpy as np
from numba import njit, prange

DROW = np.array([0, 1, 1, 1, 0, -1, -1, -1], dtype=np.int64)
DCOL = np.array([1, 1, 0, -1, -1, -1, 0, 1], dtype=np.int64)
DIST = np.array([1.0, np.sqrt(2.0)] * 4, dtype=np.float64)
OUTLET = np.uint8(254)
NODATA = np.uint8(255)


@njit(cache=True, inline="always")
def _less(z1, s1, z2, s2):
    return z1 < z2 or (z1 == z2 and s1 < s2)


@njit(cache=True)
def priority_flood_d8(z, valid, nrows, ncols):
    """Fill depressions and assign drainage directions in one pass.

    Implements the Priority-Flood of Barnes et al. (2014, Computers &
    Geosciences 62:117-127) with the "improved" plain FIFO queue for cells in
    depressions and on flats.  ``z`` (flattened float32) is modified in place
    to become the depression-filled surface.

    Every cell receives the direction towards the neighbour from which the
    flood reached it.  Because the flood is processed in order of (elevation,
    insertion sequence) these directions form a tree draining to the grid
    outlets, which routes water across flats (lakes, tidal flats, filled
    depressions) along shortest paths towards their spill point.

    Returns the ``uint8`` direction grid.
    """
    n = nrows * ncols
    dirs = np.full(n, NODATA, dtype=np.uint8)
    closed = np.zeros(n, dtype=np.uint8)

    hcap = 1 << 20
    hz = np.empty(hcap, dtype=np.float32)
    hs = np.empty(hcap, dtype=np.int64)
    hi = np.empty(hcap, dtype=np.int64)
    hn = 0
    seq = 0

    qcap = 1 << 20
    q = np.empty(qcap, dtype=np.int64)
    qhead = 0
    qlen = 0

    # Seed the flood with every valid cell on the grid edge or touching
    # no-data: these drain out of the domain (to the sea or across the edge).
    for i in range(n):
        if not valid[i]:
            continue
        r = i // ncols
        c = i - r * ncols
        edge = r == 0 or c == 0 or r == nrows - 1 or c == ncols - 1
        if not edge:
            for k in range(8):
                if not valid[(r + DROW[k]) * ncols + c + DCOL[k]]:
                    edge = True
                    break
        if edge:
            closed[i] = 1
            dirs[i] = OUTLET
            if hn == hcap:
                hz2 = np.empty(hcap * 2, dtype=np.float32)
                hs2 = np.empty(hcap * 2, dtype=np.int64)
                hi2 = np.empty(hcap * 2, dtype=np.int64)
                hz2[:hcap] = hz
                hs2[:hcap] = hs
                hi2[:hcap] = hi
                hz, hs, hi = hz2, hs2, hi2
                hcap *= 2
            # sift up
            zz = z[i]
            pos = hn
            while pos > 0:
                par = (pos - 1) >> 1
                if _less(hz[par], hs[par], zz, seq):
                    break
                hz[pos] = hz[par]
                hs[pos] = hs[par]
                hi[pos] = hi[par]
                pos = par
            hz[pos] = zz
            hs[pos] = seq
            hi[pos] = i
            hn += 1
            seq += 1

    while hn > 0 or qlen > 0:
        if qlen > 0:
            ci = q[qhead]
            qhead += 1
            if qhead == qcap:
                qhead = 0
            qlen -= 1
        else:
            ci = hi[0]
            # pop
            hn -= 1
            lz = hz[hn]
            ls = hs[hn]
            li = hi[hn]
            pos = 0
            while True:
                ch = 2 * pos + 1
                if ch >= hn:
                    break
                if ch + 1 < hn and _less(hz[ch + 1], hs[ch + 1], hz[ch], hs[ch]):
                    ch += 1
                if _less(hz[ch], hs[ch], lz, ls):
                    hz[pos] = hz[ch]
                    hs[pos] = hs[ch]
                    hi[pos] = hi[ch]
                    pos = ch
                else:
                    break
            hz[pos] = lz
            hs[pos] = ls
            hi[pos] = li

        zc = z[ci]
        r = ci // ncols
        c = ci - r * ncols
        for k in range(8):
            rr = r + DROW[k]
            cc = c + DCOL[k]
            if rr < 0 or cc < 0 or rr >= nrows or cc >= ncols:
                continue
            j = rr * ncols + cc
            if closed[j] or not valid[j]:
                continue
            closed[j] = 1
            dirs[j] = (k + 4) % 8
            if z[j] <= zc:
                z[j] = zc
                if qlen == qcap:
                    q2 = np.empty(qcap * 2, dtype=np.int64)
                    for t in range(qlen):
                        idx = qhead + t
                        if idx >= qcap:
                            idx -= qcap
                        q2[t] = q[idx]
                    q = q2
                    qhead = 0
                    qcap *= 2
                tail = qhead + qlen
                if tail >= qcap:
                    tail -= qcap
                q[tail] = j
                qlen += 1
            else:
                if hn == hcap:
                    hz2 = np.empty(hcap * 2, dtype=np.float32)
                    hs2 = np.empty(hcap * 2, dtype=np.int64)
                    hi2 = np.empty(hcap * 2, dtype=np.int64)
                    hz2[:hcap] = hz
                    hs2[:hcap] = hs
                    hi2[:hcap] = hi
                    hz, hs, hi = hz2, hs2, hi2
                    hcap *= 2
                zz = z[j]
                pos = hn
                while pos > 0:
                    par = (pos - 1) >> 1
                    if _less(hz[par], hs[par], zz, seq):
                        break
                    hz[pos] = hz[par]
                    hs[pos] = hs[par]
                    hi[pos] = hi[par]
                    pos = par
                hz[pos] = zz
                hs[pos] = seq
                hi[pos] = j
                hn += 1
                seq += 1
    return dirs


@njit(cache=True, parallel=True)
def steepest_descent(zf, dirs, nrows, ncols, cellsize):
    """Replace the flood-tree direction with the D8 steepest descent wherever a
    cell has a strictly lower neighbour on the filled surface.

    Cells without a lower neighbour (flats and filled depressions) keep the
    flood-tree direction.  The result is guaranteed acyclic: steepest-descent
    steps strictly lower the filled elevation and flood-tree steps never raise
    it and always lead to a cell processed earlier by the flood.
    """
    n = nrows * ncols
    for i in prange(n):
        d = dirs[i]
        if d == NODATA or d == OUTLET:
            continue
        r = i // ncols
        c = i - r * ncols
        zi = zf[i]
        best = 0.0
        bk = -1
        for k in range(8):
            rr = r + DROW[k]
            cc = c + DCOL[k]
            if rr < 0 or cc < 0 or rr >= nrows or cc >= ncols:
                continue
            j = rr * ncols + cc
            if dirs[j] == NODATA:
                continue
            drop = (zi - zf[j]) / (DIST[k] * cellsize)
            if drop > best:
                best = drop
                bk = k
        if bk >= 0:
            dirs[i] = bk
    return dirs


@njit(cache=True)
def flow_accumulation(dirs, nrows, ncols):
    """Number of cells draining through each cell (including itself).

    Uses a topological (Kahn) ordering, so it doubles as a check that the
    direction grid is acyclic: the second return value is the number of valid
    cells that were never released, which must be zero.
    """
    n = nrows * ncols
    indeg = np.zeros(n, dtype=np.uint8)
    acc = np.zeros(n, dtype=np.int32)
    for i in range(n):
        d = dirs[i]
        if d < 8:
            r = i // ncols
            c = i - r * ncols
            indeg[(r + DROW[d]) * ncols + c + DCOL[d]] += 1
    stack = np.empty(n, dtype=np.int32)
    sp = 0
    nvalid = 0
    for i in range(n):
        if dirs[i] != NODATA:
            nvalid += 1
            acc[i] = 1
            if indeg[i] == 0:
                stack[sp] = i
                sp += 1
    done = 0
    while sp > 0:
        sp -= 1
        i = stack[sp]
        done += 1
        d = dirs[i]
        if d < 8:
            r = i // ncols
            c = i - r * ncols
            j = (r + DROW[d]) * ncols + c + DCOL[d]
            acc[j] += acc[i]
            indeg[j] -= 1
            if indeg[j] == 0:
                stack[sp] = j
                sp += 1
    return acc, nvalid - done


@njit(cache=True)
def upstream_cells(dirs, nrows, ncols, seeds, visited, queue, block):
    """Breadth-first search up the D8 tree from all ``seeds`` at once.

    The search does not enter cells flagged in ``block`` (offshore sea)
    unless they are seeds themselves: water is routed across the sea only to
    give every cell a valid path out of the grid, and offshore those paths
    are arbitrary, so a site must not inherit catchments whose water reaches
    it only across open sea.

    ``visited`` (uint8, all zero on entry) and ``queue`` (int32, length >=
    number of grid cells) are caller-owned work buffers so that they can be
    reused between sites without reallocation.  On return ``queue[:count]``
    holds every cell whose flow path passes through at least one seed (the
    seeds included) and ``visited`` is reset to zero again.
    """
    count = 0
    for s in seeds:
        if dirs[s] != NODATA and visited[s] == 0:
            visited[s] = 1
            queue[count] = s
            count += 1
    head = 0
    while head < count:
        ci = queue[head]
        head += 1
        r = ci // ncols
        c = ci - r * ncols
        for k in range(8):
            rr = r + DROW[k]
            cc = c + DCOL[k]
            if rr < 0 or cc < 0 or rr >= nrows or cc >= ncols:
                continue
            j = rr * ncols + cc
            if visited[j] == 0 and block[j] == 0 and dirs[j] == (k + 4) % 8:
                visited[j] = 1
                queue[count] = j
                count += 1
    for t in range(count):
        visited[queue[t]] = 0
    return count


def condition_and_route(z: np.ndarray, cellsize: float) -> np.ndarray:
    """Fill ``z`` (2-D float32, NaN = no data) in place and return D8 directions."""
    nrows, ncols = z.shape
    valid = np.isfinite(z).ravel()
    zf = z.reshape(-1)
    zf[~valid] = np.float32(-1e30)
    dirs = priority_flood_d8(zf, valid, nrows, ncols)
    steepest_descent(zf, dirs, nrows, ncols, float(cellsize))
    zf[~valid] = np.nan
    return dirs.reshape(nrows, ncols)


@njit(cache=True)
def drop_clipped_seeds(dirs, acc, nrows, ncols, seeds, touched_only, mark, max_run, min_acc):
    """Flag seed cells that only clip a large river passing by the site.

    A narrow site (e.g. a tributary river polygon) rasterised with the
    all-touched rule can pick up a cell of the *main* river where it ends at
    a confluence; tracing upstream from that cell would wrongly add the whole
    main-river catchment.  A ``touched_only`` seed is dropped when the main
    flow through it (the D8 path downstream, and the largest donor chain
    upstream) stays inside the site for at most ``max_run`` cells in both
    directions, and that flow drains at least ``min_acc`` cells.  Cells of a
    genuine river corridor are kept because their flow path runs along the
    site.

    ``mark`` is a caller-owned zeroed uint8 buffer of grid size; it is reset
    on return.  Returns a boolean ``keep`` array aligned with ``seeds``.
    """
    ns = seeds.size
    keep = np.ones(ns, dtype=np.bool_)
    for t in range(ns):
        mark[seeds[t]] = 1
    for t in range(ns):
        c = seeds[t]
        if not touched_only[t] or dirs[c] == NODATA or acc[c] < min_acc:
            continue
        # run of site cells downstream
        down = 0
        i = c
        while down <= max_run:
            d = dirs[i]
            if d >= 8:
                break
            r = i // ncols
            j = (r + DROW[d]) * ncols + (i - r * ncols) + DCOL[d]
            if mark[j] == 0:
                break
            down += 1
            i = j
        if down > max_run:
            continue
        # run of site cells upstream along the largest donor
        up = 0
        i = c
        while up <= max_run:
            r = i // ncols
            cc = i - r * ncols
            best = -1
            bacc = -1
            for k in range(8):
                rr = r + DROW[k]
                c2 = cc + DCOL[k]
                if rr < 0 or c2 < 0 or rr >= nrows or c2 >= ncols:
                    continue
                j = rr * ncols + c2
                if dirs[j] == (k + 4) % 8 and acc[j] > bacc:
                    bacc = acc[j]
                    best = j
            if best < 0 or mark[best] == 0:
                break
            up += 1
            i = best
        if up > max_run:
            continue
        keep[t] = False
    for t in range(ns):
        mark[seeds[t]] = 0
    return keep


@njit(cache=True)
def open_sea_mask(z, nrows, ncols, min_cells, max_level=2.0):
    """Cells of open sea inside the DEM tiles.

    OS Terrain 50 represents the sea inside coastal tiles as a flat of one
    constant (often negative) value, and has no tiles at all over open sea
    (no data).  A sea cell is any cell of an 8-connected equal-elevation flat
    that touches no-data or the grid edge, lies no higher than ``max_level``
    metres and has at least ``min_cells`` cells.  Enclosed estuaries and tidal rivers, whose flats do not reach the
    open-sea edge of the data, are not included.  Land below sea level is not
    affected because it is never a perfect flat joined to the open sea.
    """
    n = nrows * ncols
    sea = np.zeros(n, dtype=np.uint8)
    seen = np.zeros(n, dtype=np.uint8)
    comp = np.empty(1 << 16, dtype=np.int64)
    for i in range(n):
        zi = z[i]
        if seen[i] or not np.isfinite(zi) or zi > max_level:
            continue
        r = i // ncols
        c = i - r * ncols
        edge = r == 0 or c == 0 or r == nrows - 1 or c == ncols - 1
        if not edge:
            for k in range(8):
                if not np.isfinite(z[(r + DROW[k]) * ncols + c + DCOL[k]]):
                    edge = True
                    break
        if not edge:
            continue
        # flood the equal-value flat containing i
        seen[i] = 1
        comp[0] = i
        size = 1
        head = 0
        while head < size:
            ci = comp[head]
            head += 1
            rr0 = ci // ncols
            cc0 = ci - rr0 * ncols
            for k in range(8):
                rr = rr0 + DROW[k]
                cc = cc0 + DCOL[k]
                if rr < 0 or cc < 0 or rr >= nrows or cc >= ncols:
                    continue
                j = rr * ncols + cc
                if seen[j] == 0 and z[j] == zi:
                    seen[j] = 1
                    if size == comp.size:
                        comp2 = np.empty(comp.size * 2, dtype=np.int64)
                        comp2[:size] = comp[:size]
                        comp = comp2
                    comp[size] = j
                    size += 1
        if size >= min_cells:
            for t in range(size):
                sea[comp[t]] = 1
    return sea


@njit(cache=True)
def offshore_mask(sea, valid, nrows, ncols, max_cells):
    """Open-sea cells further than ``max_cells`` from land (5-7 chamfer distance).

    Land is any valid cell that is not open sea.  Near-shore sea (harbours,
    inlets, river mouths) is left traversable; only the offshore part, where
    flat routing is arbitrary, is returned for blocking.
    """
    n = nrows * ncols
    big = np.int32(1 << 30)
    d = np.full(n, big, dtype=np.int32)
    for i in range(n):
        if valid[i] and sea[i] == 0:
            d[i] = 0
    # forward pass
    for r in range(nrows):
        for c in range(ncols):
            i = r * ncols + c
            v = d[i]
            if c > 0 and d[i - 1] + 5 < v:
                v = d[i - 1] + 5
            if r > 0:
                j = i - ncols
                if d[j] + 5 < v:
                    v = d[j] + 5
                if c > 0 and d[j - 1] + 7 < v:
                    v = d[j - 1] + 7
                if c < ncols - 1 and d[j + 1] + 7 < v:
                    v = d[j + 1] + 7
            d[i] = v
    # backward pass
    for r in range(nrows - 1, -1, -1):
        for c in range(ncols - 1, -1, -1):
            i = r * ncols + c
            v = d[i]
            if c < ncols - 1 and d[i + 1] + 5 < v:
                v = d[i + 1] + 5
            if r < nrows - 1:
                j = i + ncols
                if d[j] + 5 < v:
                    v = d[j] + 5
                if c < ncols - 1 and d[j + 1] + 7 < v:
                    v = d[j + 1] + 7
                if c > 0 and d[j - 1] + 7 < v:
                    v = d[j - 1] + 7
            d[i] = v
    out = np.zeros(n, dtype=np.uint8)
    lim = 5 * max_cells
    for i in range(n):
        if sea[i] and d[i] > lim:
            out[i] = 1
    return out
