"""Experimental: watersheds from the Environment Agency's 1 m LIDAR overland flow directions.

The EA publishes 1 m flow direction and flow accumulation grids, derived from
its LIDAR composite DTM, through an ArcGIS ImageServer.  The EA has shared that
endpoint for limited external use only: it has little capacity and must not be
publicised.  So:

* the endpoint is **never stored in this repository**.  Set the environment
  variable ``EA_OVERLAND_FLOW_URL`` to the ``Overland_Flow_Products`` services
  folder you were given;
* requests are made one at a time, at least ``MIN_INTERVAL_S`` apart, and a run
  refuses to make more than ``max_requests`` of them;
* every response is cached on disk (in the work directory, which is
  git-ignored), so rerunning never fetches the same window twice.

The grids are "© Environment Agency copyright and/or database right. All rights
reserved", so nothing fetched or derived from them is committed to the
repository.

The direction grid uses the ESRI D8 encoding (1 = east, then clockwise in
powers of two to 128 = north-east), which is the same neighbour order as
:mod:`.hydrology` (code ``k`` = ``log2(value)``).  The accumulation grid is
16-bit and saturates at 65,535 cells (6.6 ha at 1 m), so it cannot be used to
measure catchments.
"""

from __future__ import annotations

import hashlib
import logging
import os
import time
from pathlib import Path

import numpy as np
import rasterio
import requests
import shapely
from rasterio import features
from rasterio.transform import from_origin

from .hydrology import DCOL, DROW, NODATA, OUTLET, upstream_cells

log = logging.getLogger(__name__)

ENV_VAR = "EA_OVERLAND_FLOW_URL"
DIRECTION_SERVICE = "Overland_Flow_Direction_Grids"
MAX_W, MAX_H = 15000, 4000  # server limit is 15000 x 4100 pixels per request
MIN_INTERVAL_S = 10.0
EA_LIDAR_ATTRIBUTION = "© Environment Agency copyright and/or database right. All rights reserved."

# ESRI D8 value -> hydrology direction code
_ESRI_TO_CODE = np.full(256, NODATA, dtype=np.uint8)
for _k in range(8):
    _ESRI_TO_CODE[1 << _k] = _k


def base_url() -> str:
    """The private service folder, from the environment variable; an error says how to set it."""
    url = os.environ.get(ENV_VAR, "").rstrip("/")
    if not url:
        raise RuntimeError(
            f"Set {ENV_VAR} to the EA Overland_Flow_Products services folder. "
            "The endpoint is shared privately and must not be committed or published."
        )
    return url


class Client:
    """A deliberately slow, caching client for the overland flow ImageServer."""

    def __init__(self, cache_dir: Path, max_requests: int = 30,
                 min_interval: float = MIN_INTERVAL_S):
        """A client that caches rasters in ``cache_dir``, waits ``min_interval`` seconds between requests and
        refuses to make more than ``max_requests``."""
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.max_requests = max_requests
        self.min_interval = min_interval
        self.requests = 0
        self._last = 0.0
        self._session = requests.Session()
        self._session.headers["User-Agent"] = "protected-area-watersheds (research; low volume)"

    def _fetch(self, service: str, bbox: tuple[int, int, int, int], dest: Path) -> None:
        """Download one window of an image service as a GeoTIFF, within the request budget."""
        if self.requests >= self.max_requests:
            raise RuntimeError(f"request budget of {self.max_requests} used up; not fetching more")
        x0, y0, x1, y1 = bbox
        params = {
            "bbox": f"{x0},{y0},{x1},{y1}", "bboxSR": 27700, "imageSR": 27700,
            "size": f"{x1 - x0},{y1 - y0}", "format": "tiff", "compression": "LZW",
            "pixelType": "U8", "interpolation": "RSP_NearestNeighbor", "f": "image",
        }
        url = f"{base_url()}/{service}/ImageServer/exportImage"
        for attempt in range(3):
            wait = self._last + self.min_interval - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            self.requests += 1
            try:
                r = self._session.get(url, params=params, timeout=300)
                if r.status_code == 200 and r.headers.get("content-type", "").startswith("image/"):
                    tmp = dest.with_suffix(".part")
                    tmp.write_bytes(r.content)
                    tmp.rename(dest)
                    return
                log.warning("HTTP %s for %s window %s", r.status_code, service, bbox)
                if r.status_code < 500 and r.status_code != 429:
                    break
            except requests.RequestException as e:
                log.warning("request failed (%s) for %s window %s", e.__class__.__name__, service, bbox)
            time.sleep(60 * (attempt + 1))  # back off generously
        raise RuntimeError(f"could not fetch {service} window {bbox}")

    def window(self, service: str, bbox: tuple[int, int, int, int]) -> np.ndarray:
        """Raw pixels of ``bbox`` (integer metres, BNG), fetched in strips and cached."""
        x0, y0, x1, y1 = bbox
        out = np.zeros((y1 - y0, x1 - x0), dtype=np.uint8)
        for sx in range(x0, x1, MAX_W):
            for sy in range(y1, y0, -MAX_H):  # north to south
                b = (sx, max(y0, sy - MAX_H), min(x1, sx + MAX_W), sy)
                key = hashlib.sha1(f"{service}{b}".encode()).hexdigest()[:16]
                dest = self.cache_dir / f"{service}_{b[0]}_{b[1]}_{b[2]}_{b[3]}_{key}.tif"
                if not dest.exists():
                    log.info("fetching %s %s (request %d)", service, b, self.requests + 1)
                    self._fetch(service, b, dest)
                with rasterio.open(dest) as src:
                    a = src.read(1)
                r0, c0 = y1 - b[3], b[0] - x0
                out[r0:r0 + a.shape[0], c0:c0 + a.shape[1]] = a
        return out


def window_directions(raw: np.ndarray) -> np.ndarray:
    """Hydrology direction codes for a window; cells draining out of it become outlets."""
    d = _ESRI_TO_CODE[raw]
    nr, nc = d.shape
    for k in range(8):
        dr, dc = DROW[k], DCOL[k]
        if dr == -1:
            d[0][d[0] == k] = OUTLET
        if dr == 1:
            d[-1][d[-1] == k] = OUTLET
        if dc == -1:
            d[:, 0][d[:, 0] == k] = OUTLET
        if dc == 1:
            d[:, -1][d[:, -1] == k] = OUTLET
    return d


def window_for(geom, pad: float) -> tuple[int, int, int, int]:
    """A geometry's bounding box grown by ``pad`` metres, in whole metres."""
    x0, y0, x1, y1 = geom.bounds
    return (int(np.floor(x0 - pad)), int(np.floor(y0 - pad)),
            int(np.ceil(x1 + pad)), int(np.ceil(y1 + pad)))


def watershed_1m(client: Client, site, window: tuple[int, int, int, int]):
    """Trace the 1 m watershed of every cell of ``site`` within ``window``.

    Returns ``(cells_mask, touches_edge, n_nodata)``: the boolean watershed
    raster of the window (site cells included), whether it reaches the window
    edge (i.e. it may be truncated), and the number of no-data cells.
    """
    raw = client.window(DIRECTION_SERVICE, window)
    dirs = window_directions(raw)
    nrows, ncols = dirs.shape
    x0, y0, x1, y1 = window
    tr = from_origin(x0, y1, 1.0, 1.0)
    site_mask = features.rasterize([(site, 1)], out_shape=dirs.shape, transform=tr,
                                   dtype=np.uint8).astype(bool)
    seeds = np.flatnonzero(site_mask).astype(np.int64)
    d = dirs.ravel()
    # Seeds on no-data (e.g. water surfaces) are kept as targets: treat them as outlets.
    d_seed = d.copy()
    d_seed[seeds[d[seeds] == NODATA]] = OUTLET
    visited = np.zeros(d.size, np.uint8)
    queue = np.empty(d.size, np.int32)
    block = np.zeros(d.size, np.uint8)
    n = upstream_cells(d_seed, nrows, ncols, seeds, visited, queue, block)
    mask = np.zeros(d.size, bool)
    mask[queue[:n]] = True
    mask = mask.reshape(dirs.shape) | site_mask
    edge = bool(mask[0].any() or mask[-1].any() or mask[:, 0].any() or mask[:, -1].any())
    return mask, tr, edge, int((dirs == NODATA).sum())


def mask_to_polygon(mask: np.ndarray, transform):
    """The cells of a mask as one (multi)polygon."""
    polys = [shapely.geometry.shape(g) for g, v in
             features.shapes(mask.astype(np.uint8), mask=mask, transform=transform, connectivity=8)
             if v == 1]
    return shapely.union_all(polys)
