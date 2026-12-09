"""Experimental: 1 m flow directions derived from the EA LIDAR Composite DTM (OGL).

The LIDAR Composite DTM 2022 (1 m) is open data under the Open Government
Licence.  This module downloads its 5 km tiles from the EA survey download
service (politely: one request at a time, spaced out, with long back-off when
the service is busy, and cached), and conditions it hydrologically:

1. **No-data.** Cells without data that touch the window edge (sea, outside
   the survey) stay no-data and act as outlets.  Enclosed holes (e.g. water
   surfaces without LIDAR returns) are filled with the lowest elevation on
   their rim, so water crosses them instead of vanishing.
2. **Stream burning.** OS Open Rivers watercourses (canals excluded) are
   lowered by ``burn_depth``.  This carries mapped rivers through bridges and
   culverts, which the bare-earth DTM shows as embankments.
3. **Breaching.** Remaining pits are breached rather than filled where a short
   channel (at most ``max_dist`` cells, cutting at most ``max_depth`` metres)
   reaches lower ground: a least-cost (Dijkstra) search from each pit, whose
   path is then lowered to a steady descent.  This opens culverts under
   unmapped ditches, roads and field boundaries.
4. **Fill and route.** What is left is filled with the Priority-Flood used by
   the 50 m pipeline, which also routes water across flats; non-flat cells
   take the steepest-descent D8 direction.
"""

from __future__ import annotations

import json
import logging
import time
import zipfile
from pathlib import Path

import numpy as np
import rasterio
import rasterio.windows
import requests
from numba import njit
from pyproj import Transformer

from .hydrology import DCOL, DROW, priority_flood_d8, steepest_descent

log = logging.getLogger(__name__)

SEARCH_URL = "https://environment.data.gov.uk/tiles/collections/survey/search"
PRODUCT, YEAR, RESOLUTION = "lidar_composite_dtm", "2022", "1"
DTM_PAGE = "https://environment.data.gov.uk/dataset/13787b9a-26a4-4775-8523-806d13af58fc"
DTM_TITLE = "LIDAR Composite Digital Terrain Model (DTM) - 1m, 2022"
DTM_ATTRIBUTION = "Contains Environment Agency information © Environment Agency and/or database right 2022."


class SurveyTiles:
    """The EA survey download service: 5 km GeoTIFF tiles of the 1 m DTM (OGL).

    Tiles are found with the same search the download page uses (a WGS84
    polygon), downloaded one at a time ``min_interval`` seconds apart with
    long back-off when the service is busy, and cached as zip files.  (The
    public WCS for this dataset rate-limits shared cloud addresses heavily, so
    the tile downloads are used instead.)
    """

    def __init__(self, cache_dir: Path, min_interval: float = 30.0, max_requests: int = 20):
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.min_interval = min_interval
        self.max_requests = max_requests
        self.requests = 0
        self._last = 0.0
        self._s = requests.Session()
        self._s.headers["User-Agent"] = "protected-area-watersheds (research; low volume)"

    def _request(self, method: str, url: str, **kw) -> requests.Response:
        for attempt in range(5):
            if self.requests >= self.max_requests:
                raise RuntimeError(f"request budget of {self.max_requests} used up")
            wait = self._last + self.min_interval - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            self.requests += 1
            try:
                r = self._s.request(method, url, timeout=900, **kw)
            except requests.RequestException as e:
                log.warning("request failed (%s); backing off", e.__class__.__name__)
                time.sleep(120 * (attempt + 1))
                continue
            if r.status_code == 200:
                return r
            log.warning("HTTP %s from %s; backing off", r.status_code, url)
            # 404 can mean the tile is still being prepared ("a delay of up to a
            # couple of minutes"); 429 and 5xx mean the service is busy.
            if r.status_code < 500 and r.status_code not in (404, 429):
                break
            time.sleep(180 * (attempt + 1))
        raise RuntimeError(f"could not fetch {url}")

    def tiles(self, bbox) -> list[dict]:
        """The 1 m composite DTM tiles intersecting ``bbox`` (BNG metres)."""
        x0, y0, x1, y1 = bbox
        cache = self.cache_dir / f"search_{x0}_{y0}_{x1}_{y1}.json"
        if not cache.exists():
            t = Transformer.from_crs(27700, 4326, always_xy=True)
            ring = [list(t.transform(x, y)) for x, y in
                    ((x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0))]
            r = self._request("POST", SEARCH_URL, json={"type": "Polygon", "coordinates": [ring]},
                              headers={"Content-Type": "application/geo+json"})
            cache.write_text(r.text)
        res = json.loads(cache.read_text()).get("results", [])
        return [x for x in res if x["product"]["id"] == PRODUCT and x["year"]["id"] == YEAR
                and x["resolution"]["id"] == RESOLUTION]

    def tile_path(self, tile: dict) -> Path:
        dest = self.cache_dir / f"{PRODUCT}_{YEAR}_{RESOLUTION}m_{tile['tile']['id']}.zip"
        if not dest.exists():
            log.info("downloading DTM tile %s (request %d)", tile["tile"]["label"], self.requests + 1)
            r = self._request("GET", tile["uri"])
            tmp = dest.with_suffix(".part")
            tmp.write_bytes(r.content)
            tmp.rename(dest)
        return dest

    def window(self, bbox) -> np.ndarray:
        """float32 elevations of ``bbox`` (BNG metres), NaN where no data."""
        x0, y0, x1, y1 = bbox
        out = np.full((y1 - y0, x1 - x0), np.nan, np.float32)
        for tile in self.tiles(bbox):
            z = self.tile_path(tile)
            with zipfile.ZipFile(z) as zf:
                names = [n for n in zf.namelist() if n.lower().endswith((".tif", ".tiff"))]
            for name in names:
                with rasterio.open(f"/vsizip/{z}/{name}") as src:
                    b = src.bounds
                    ix0, iy0 = max(x0, int(round(b.left))), max(y0, int(round(b.bottom)))
                    ix1, iy1 = min(x1, int(round(b.right))), min(y1, int(round(b.top)))
                    if ix0 >= ix1 or iy0 >= iy1:
                        continue
                    win = rasterio.windows.from_bounds(ix0, iy0, ix1, iy1, src.transform)
                    a = src.read(1, window=win, boundless=False).astype(np.float32)
                    if src.nodata is not None:
                        a[a == src.nodata] = np.nan
                a[a < -1000] = np.nan
                r0, c0 = y1 - iy1, ix0 - x0
                h, w = min(a.shape[0], out.shape[0] - r0), min(a.shape[1], out.shape[1] - c0)
                sub = out[r0:r0 + h, c0:c0 + w]
                np.copyto(sub, a[:h, :w], where=np.isnan(sub))
        return out


@njit(cache=True)
def fill_enclosed_nodata(z, nrows, ncols):
    """Fill no-data holes not connected to the window edge with their rim minimum."""
    n = nrows * ncols
    lab = np.zeros(n, np.int32)
    queue = np.empty(n, np.int32)
    filled = 0
    nlab = 0
    for s in range(n):
        if not np.isnan(z[s]) or lab[s] != 0:
            continue
        nlab += 1
        lab[s] = nlab
        queue[0] = s
        head, count = 0, 1
        touches_edge = False
        rim = np.inf
        while head < count:
            i = queue[head]
            head += 1
            r = i // ncols
            c = i - r * ncols
            if r == 0 or c == 0 or r == nrows - 1 or c == ncols - 1:
                touches_edge = True
            for k in range(8):
                rr = r + DROW[k]
                cc = c + DCOL[k]
                if rr < 0 or cc < 0 or rr >= nrows or cc >= ncols:
                    continue
                j = rr * ncols + cc
                if np.isnan(z[j]):
                    if lab[j] == 0:
                        lab[j] = nlab
                        queue[count] = j
                        count += 1
                elif z[j] < rim:
                    rim = z[j]
        if not touches_edge and rim < np.inf:
            for t in range(count):
                z[queue[t]] = rim
            filled += count
    return filled


@njit(cache=True)
def _heap_push(hk, hv, hn, key, val):
    pos = hn
    while pos > 0:
        par = (pos - 1) >> 1
        if hk[par] <= key:
            break
        hk[pos] = hk[par]
        hv[pos] = hv[par]
        pos = par
    hk[pos] = key
    hv[pos] = val
    return hn + 1


@njit(cache=True)
def _heap_pop(hk, hv, hn):
    key, val = hk[0], hv[0]
    hn -= 1
    lk, lv = hk[hn], hv[hn]
    pos = 0
    while True:
        ch = 2 * pos + 1
        if ch >= hn:
            break
        if ch + 1 < hn and hk[ch + 1] < hk[ch]:
            ch += 1
        if hk[ch] < lk:
            hk[pos] = hk[ch]
            hv[pos] = hv[ch]
            pos = ch
        else:
            break
    hk[pos] = lk
    hv[pos] = lv
    return key, val, hn


@njit(cache=True)
def breach_pits(z, nrows, ncols, max_dist, max_depth, eps):
    """Least-cost breaching of pits (Lindsay 2016, simplified and bounded).

    For each pit (a valid cell with no lower valid neighbour, away from the
    edge and no-data), a Dijkstra search over a box of radius ``max_dist``
    minimises the summed cut ``max(0, z - (z_pit - eps*steps))`` to the first
    cell lower than the pit (or an outlet).  If the deepest cut needed is at
    most ``max_depth``, the path is lowered to descend from the pit.  Returns
    ``(n_pits, n_breached)``.
    """
    w = 2 * max_dist + 1
    m = w * w
    cost = np.full(m, np.inf)
    prev = np.full(m, -1, np.int64)
    seen = np.zeros(m, np.uint8)
    touched = np.empty(m, np.int64)
    hk = np.empty(8 * m, np.float64)
    hv = np.empty(8 * m, np.int64)
    n_pits = 0
    n_breached = 0
    for p in range(nrows * ncols):
        zp = z[p]
        if np.isnan(zp):
            continue
        pr = p // ncols
        pc = p - pr * ncols
        if pr == 0 or pc == 0 or pr == nrows - 1 or pc == ncols - 1:
            continue
        pit = True
        for k in range(8):
            zj = z[(pr + DROW[k]) * ncols + pc + DCOL[k]]
            if np.isnan(zj) or zj < zp:
                pit = False
                break
        if not pit:
            continue
        n_pits += 1
        # Dijkstra in the local box (local index = (r - pr + max_dist) * w + (c - pc + max_dist))
        nt = 0
        hn = 0
        start = max_dist * w + max_dist
        cost[start] = 0.0
        touched[nt] = start
        nt += 1
        hn = _heap_push(hk, hv, hn, 0.0, start)
        target = -1
        while hn > 0:
            cst, li, hn = _heap_pop(hk, hv, hn)
            if seen[li]:
                continue
            seen[li] = 1
            lr = li // w
            lc = li - lr * w
            r = pr + lr - max_dist
            c = pc + lc - max_dist
            gi = r * ncols + c
            if li != start:
                zi = z[gi]
                if np.isnan(zi) or zi < zp or r == 0 or c == 0 or r == nrows - 1 or c == ncols - 1:
                    target = li
                    break
            for k in range(8):
                rr = r + DROW[k]
                cc = c + DCOL[k]
                nlr = lr + DROW[k]
                nlc = lc + DCOL[k]
                if nlr < 0 or nlc < 0 or nlr >= w or nlc >= w:
                    continue
                if rr < 0 or cc < 0 or rr >= nrows or cc >= ncols:
                    continue
                nl = nlr * w + nlc
                if seen[nl]:
                    continue
                zj = z[rr * ncols + cc]
                step = 0.0 if np.isnan(zj) else max(0.0, zj - zp)
                nc = cst + step + 1e-6
                if nc < cost[nl]:
                    if cost[nl] == np.inf:
                        touched[nt] = nl
                        nt += 1
                    cost[nl] = nc
                    prev[nl] = li
                    hn = _heap_push(hk, hv, hn, nc, nl)
        if target >= 0:
            # deepest cut along the path
            deepest = 0.0
            li = prev[target]
            steps = 0
            while li != start and li >= 0:
                lr = li // w
                lc = li - lr * w
                zi = z[(pr + lr - max_dist) * ncols + pc + lc - max_dist]
                if zi - zp > deepest:
                    deepest = zi - zp
                steps += 1
                li = prev[li]
            if deepest <= max_depth:
                # lower the path to descend steadily from the pit to the target
                li = prev[target]
                k = steps
                while li != start and li >= 0:
                    lr = li // w
                    lc = li - lr * w
                    gi = (pr + lr - max_dist) * ncols + pc + lc - max_dist
                    zt = zp - eps * k
                    if z[gi] > zt:
                        z[gi] = zt
                    k -= 1
                    li = prev[li]
                n_breached += 1
        for t in range(nt):
            cost[touched[t]] = np.inf
            prev[touched[t]] = -1
            seen[touched[t]] = 0
    return n_pits, n_breached


def condition(z: np.ndarray, river_mask: np.ndarray | None = None, burn_depth: float = 5.0,
              breach: bool = True, max_dist: int = 50, max_depth: float = 5.0) -> tuple[np.ndarray, dict]:
    """Hydrologically condition a 1 m DTM window and return (D8 directions, stats).

    ``z`` is modified in place.
    """
    nrows, ncols = z.shape
    zf = z.reshape(-1)
    stats = {}
    t = time.time()
    stats["nodata_filled_cells"] = int(fill_enclosed_nodata(zf, nrows, ncols))
    if river_mask is not None:
        sel = river_mask.reshape(-1) & np.isfinite(zf)
        zf[sel] -= np.float32(burn_depth)
        stats["burned_cells"] = int(sel.sum())
    if breach:
        n_pits, n_breached = breach_pits(zf, nrows, ncols, max_dist, max_depth, 1e-4)
        stats.update(pits=int(n_pits), breached=int(n_breached))
    valid = np.isfinite(zf)
    zf[~valid] = np.float32(-1e30)
    before = zf.copy()
    dirs = priority_flood_d8(zf, valid, nrows, ncols)
    stats["filled_cells"] = int((zf > before).sum())
    steepest_descent(zf, dirs, nrows, ncols, 1.0)
    zf[~valid] = np.nan
    stats["seconds"] = round(time.time() - t, 1)
    return dirs.reshape(nrows, ncols), stats
