"""Experimental: refine 50 m watersheds with 1 m flow directions only near divides.

Idea (see docs/lidar_exploration.md):

* **Shared units.** At 50 m, label every cell with the *signature* of its
  flow path: the set of protected sites it passes through (a bitmask, so at
  most 64 sites per processing window).  Cells with the same signature form a
  drainage unit.  Every site's watershed is the union of the units whose
  signature contains it, so units, and the divides between them, are shared by
  all sites, nested or neighbouring.
* **Bands.** Only cells within a band either side of a divide between units
  (a change of signature) are relabelled from 1 m flow directions.  Each band
  cell follows its 1 m path until it leaves the band; it then takes the
  signature of the 50 m cell it reaches, plus any sites it passed at 1 m.
  The labelling is done once for all sites.
* **Leak check.** Water can only change unit by crossing a band, so the
  50 m labels outside the band are tested where 1 m flow enters the band:
  a cell just outside the band whose 1 m path leads into a band cell with a
  different signature reveals 50 m interior that actually drains elsewhere.
  The 1 m area upstream of each such cell is added to the refined area, and
  labelling repeats until nothing leaks.

The result reproduces a full 1 m labelling, while reading 1 m data only for
the bands, their one-cell rim and the leak expansions.
"""

from __future__ import annotations

import numpy as np
from numba import njit

from .hydrology import DCOL, DROW


@njit(cache=True)
def label_paths(dirs, nrows, ncols, active, base, bits, out, done, stack):
    """Signature of every active cell: the sites on its 1 m path, OR-ed with
    the 50 m signature (``base``) of the first inactive cell it reaches.

    ``dirs`` are 1 m D8 codes (>= 8: outlet or no data), ``bits`` the sites
    containing each 1 m cell, ``base`` the assumed signature of each cell
    (only read for inactive cells).  ``done`` marks finished active cells.
    """
    n = dirs.size
    for c in range(n):
        if active[c] == 0 or done[c] != 0:
            continue
        top = 0
        i = c
        lab = np.uint64(0)
        while True:
            if active[i] == 0:
                lab = base[i]
                break
            if done[i] != 0:
                lab = out[i]
                break
            stack[top] = i
            top += 1
            d = dirs[i]
            if d >= 8:
                break
            r = i // ncols
            cc = i - r * ncols + DCOL[d]
            r = r + DROW[d]
            if r < 0 or r >= nrows or cc < 0 or cc >= ncols:
                break
            i = r * ncols + cc
        for t in range(top - 1, -1, -1):
            j = stack[t]
            lab = lab | bits[j]
            out[j] = lab
            done[j] = 1
    return out


@njit(cache=True)
def find_leaks(dirs, nrows, ncols, active, base, bits, out, seen):
    """Inactive cells whose 1 m flow enters an active cell of another signature.

    An inactive cell ``j`` is assumed to have signature ``base[j]``; if its
    1 m direction leads into an active cell ``c``, its true signature is
    ``bits[j] | out[c]``.  Marks every inactive cell bordering the active
    area in ``seen`` (its 1 m direction had to be read) and returns the
    cells where the two differ.
    """
    n = dirs.size
    leaks = np.empty(1024, dtype=np.int64)
    k = 0
    for c in range(n):
        if active[c] == 0:
            continue
        r = c // ncols
        col = c - r * ncols
        for q in range(8):
            rr = r + DROW[q]
            cc = col + DCOL[q]
            if rr < 0 or rr >= nrows or cc < 0 or cc >= ncols:
                continue
            j = rr * ncols + cc
            if active[j] != 0:
                continue
            seen[j] = 1
            if dirs[j] == (q + 4) % 8 and (bits[j] | out[c]) != base[j]:
                if k == leaks.size:
                    bigger = np.empty(2 * k, dtype=np.int64)
                    bigger[:k] = leaks
                    leaks = bigger
                leaks[k] = j
                k += 1
    return leaks[:k]


@njit(cache=True)
def expand_upstream(dirs, nrows, ncols, seeds, active, queue, seen):
    """Activate every inactive cell draining (at 1 m) to ``seeds``."""
    count = 0
    for s in seeds:
        if active[s] == 0:
            active[s] = 1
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
            seen[j] = 1
            if active[j] == 0 and dirs[j] == (k + 4) % 8:
                active[j] = 1
                queue[count] = j
                count += 1
    return count


def refine(dirs, nrows, ncols, active, base, bits, max_rounds=20):
    """Band labelling with leak expansion.  Modifies ``active`` in place.

    Returns ``(labels, seen, rounds, expanded)``: ``labels`` holds the
    signature of every cell (refined in the active area, ``base`` elsewhere),
    ``seen`` marks every cell whose 1 m direction was read.
    """
    n = dirs.size
    out = np.zeros(n, np.uint64)
    done = np.zeros(n, np.uint8)
    stack = np.empty(n, np.int32)
    seen = active.copy()
    queue = np.empty(n, np.int32)
    expanded = 0
    for rounds in range(1, max_rounds + 1):
        done[:] = 0
        label_paths(dirs, nrows, ncols, active, base, bits, out, done, stack)
        leaks = find_leaks(dirs, nrows, ncols, active, base, bits, out, seen)
        if leaks.size == 0:
            break
        expanded += expand_upstream(dirs, nrows, ncols, leaks, active, queue, seen)
    labels = np.where(active != 0, out, base)
    return labels, seen, rounds, expanded


@njit(cache=True)
def label_paths_core(dirs, nrows, ncols, active, base, bits, r0, r1, c0, c1,
                     out, exits, done, stack):
    """Like :func:`label_paths`, but only for active cells of the core rows ``r0:r1``,
    columns ``c0:c1``, and a path stops where it leaves the core.

    ``out`` gets the sites met on the path (plus ``base`` of the inactive core cell
    where it ends, if any); ``exits`` the window index of the first cell outside the
    core that the path enters, or -1 if the path ended inside the core.  The
    signature of a cell is then ``out | signature(exit)``, where the signature of
    the exit cell is decided by the neighbouring window that holds it in its core.
    """
    for r in range(r0, r1):
        for col in range(c0, c1):
            c = r * ncols + col
            if active[c] == 0 or done[c] != 0:
                continue
            top = 0
            i = c
            lab = np.uint64(0)
            ex = -1
            while True:
                ri = i // ncols
                ci = i - ri * ncols
                if ri < r0 or ri >= r1 or ci < c0 or ci >= c1:
                    ex = i
                    break
                if active[i] == 0:
                    lab = base[i]
                    break
                if done[i] != 0:
                    lab = out[i]
                    ex = exits[i]
                    break
                stack[top] = i
                top += 1
                d = dirs[i]
                if d >= 8:
                    break
                rr = ri + DROW[d]
                cc = ci + DCOL[d]
                if rr < 0 or rr >= nrows or cc < 0 or cc >= ncols:
                    break
                i = rr * ncols + cc
            for t in range(top - 1, -1, -1):
                j = stack[t]
                lab = lab | bits[j]
                out[j] = lab
                exits[j] = ex
                done[j] = 1
    return out
