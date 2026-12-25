"""The 1 m stage: redraw the 50 m watersheds from open 1 m LIDAR terrain.

The 50 m stage (:mod:`.pipeline`) decides *which* land drains to each site, including
the rule for estuaries and the near-shore sea.  This stage redraws the boundaries of those
watersheds at 1 m.  It reads the 1 m terrain only in the 5 km tiles that a boundary crosses,
and labels each tile once for all the sites that share it.

**The steps of a run** (:mod:`.workflow` calls them in this order):

``start``
    Fetches the culverts, bridges, waterways and roads (:mod:`.culverts`), finds the LIDAR
    source of every tile (:mod:`.dtm_sources`) and plans a *window* (a 5 km tile and a 500 m
    margin) wherever a 50 m boundary crosses a tile or a site reaches into it
    (:func:`plan_start`).
``exact-run``
    Carries out the latest plan (:func:`run_exact`).  For each window it reads the terrain,
    opens culverts, burns in OS Open Rivers, breaches and fills what still blocks water, and
    follows every 1 m cell downhill (:func:`exact_window`).  A cell is labelled with the sites
    its path meets and the place where the path leaves the tile.  Tiles are downloaded one at
    a time and deleted once no window needs them.
``exact-join``
    Follows the paths from tile to tile until each one reaches a site or ends, and writes each
    site's part of every tile to ``refine/pieces`` (:func:`join_exact`).
``start-rebase``
    At 1 m a river counts as entering a site only if its mapped channel runs inside the
    polygon, so many riverside sites lose or gain a whole river basin.  This step re-traces
    their 50 m outline from the 1 m answer and plans the windows that the new outline crosses
    (:func:`plan_rebase`).
``exact-plan``
    Catch-up: plans the tiles that a 1 m boundary has moved into, where the neighbouring tile
    still holds the 50 m answer (:func:`plan_exact`).
``exact-floodplain``
    Adds the catchments of the rivers that flood a site from beside it
    (:func:`plan_floodplain`; the rivers come from :mod:`.floodplain`).
``assemble``
    A site's watershed is its 50 m watershed outside the redrawn tiles, its 1 m pieces inside
    them, and the site itself (:func:`assemble`).  Street blocks that the watershed encloses are
    filled in, and a watershed whose pieces still disagree by more than
    :data:`FALLBACK_SEAM_M` along tile edges keeps its 50 m boundary.

**Where there is no LIDAR** the 50 m boundary stays, and a 1 m path that ends at a gap in the
survey, at the sea or in tidal water takes the 50 m answer of the cell where it ends.

**Files.**  Everything is kept under ``<workdir>/refine``: ``windows.pkl`` (the index of tiles
and their sources), ``sites.parquet``, ``base50/`` (the 50 m layers), ``rebase.parquet`` (the
outlines re-traced since), ``exact/plan<N>.pkl`` (the plans), ``exact/*.npz`` (the labelled
windows), ``exact/done<N>/`` (a marker for each finished window) and ``pieces/``.  Every step
can be stopped and run again.

**The first method.**  England's first 1 m layers were made by labelling only a band of
:data:`BAND_M` either side of each 50 m boundary and repeating tiles until neighbours agreed
(``run``, ``stitch``, ``rebase``, ``reseat`` and ``pass``), then brought up to the method above
with ``exact-followup``, ``exact-coverage``, ``exact-index`` and ``exact-culverts``.  A new run
needs none of these commands.  They are kept because England's published layers came from them
(``docs/history.md``).
"""

from __future__ import annotations

import gc
import hashlib
import json
import logging
import os
import pickle
import shutil
import threading
import time
import zipfile
from collections import deque
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from functools import lru_cache
from multiprocessing import get_context
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pyogrio
import rasterio
import requests
import shapely
import shapely.geometry
from numba import njit
from pyproj import Transformer
from rasterio import features
from rasterio.transform import from_origin

from . import culverts
from .hydrology import DCOL, DROW, NODATA
from .lidar_bands import label_paths_core
from .lidar_bands import refine as band_refine
from .lidar_dtm import PRODUCT, RESOLUTION, SEARCH_URL, YEAR, condition

log = logging.getLogger(__name__)

TILE = 5000  # m, DTM tile
MARGIN = 500  # m, read around each tile
CELL = 50  # m, coarse grid
# The coarse (50 m) grid of the run: its top edge (northing, m), rows and columns (from
# easting 0).  England's is 700 x 700 km; set_grid() reads the run's region (regions.py).
GRID_TOP = 700_000
GRID_R = 14000
GRID_C = 14000
GRID_TOPC = GRID_TOP // 50  # row offset: coarse row of a northing y is GRID_TOPC - y // CELL
BAND_M = 100  # m, band around 50 m label changes
SEA_LEVEL = 4.0  # m OD: 50 m sea cells at or below this are sea at 1 m
BURN_DEPTH = 5.0  # m, OS Open Rivers
RIVER_TEST_CELLS = 8  # 400 m: how far along a river the edge-river test looks
UNDER_M = 15.0  # m: reach of a mapped culvert or aqueduct around its line or point
UNDER_FRAC = 0.8  # share of a river stretch crossing a site that structures must cover
CANAL_FRAC = 0.6  # the same for canal sites, which rivers often pass under at an angle
CANAL_M = 25.0  # m: reach of an OSM canal's centreline when testing for a canal site
CANAL_SHARE = 0.5  # share of a site's area that must lie along a canal for a canal site
PIPED_MIN_M = 50.0  # m: shortest piped stretch that passes under a site other than a canal
PIPED_MAX_M = 1000.0  # m: longer OSM culverts are transfer tunnels or mis-tagged rivers
EDGE_RIVER_M = 10.0  # m: river cells this close to a site's edge do not seed it
LAYERS = ("spa", "sac", "ramsar", "sssi")
WIN = (TILE + 2 * MARGIN) // CELL  # 120 coarse cells
F = CELL  # 1 m cells per coarse cell


def set_grid(workdir: Path) -> None:
    """Use the coarse grid of the run in ``workdir`` (its region's extent, or the part of it
    that the run covers), which must start at easting 0 and end on 5 km tile lines."""
    from .regions import region_of

    global GRID_TOP, GRID_R, GRID_C, GRID_TOPC
    x0, y0, x1, y1 = region_of(Path(workdir)).bounds
    if x0 != 0:
        raise ValueError("the coarse grid must start at easting 0")
    if x1 % TILE or y0 % TILE or y1 % TILE:
        raise ValueError("the extent of a run must be in whole 5 km tiles")
    GRID_TOP, GRID_R, GRID_C = int(y1), int((y1 - y0) // CELL), int(x1 // CELL)
    GRID_TOPC = GRID_TOP // CELL


def _gridded(fn):
    """Decorator: set the coarse grid from the work directory (first argument) first."""
    import functools

    @functools.wraps(fn)
    def wrapper(workdir, *a, **kw):
        """Set the grid of ``workdir``, then call the function."""
        set_grid(workdir)
        return fn(workdir, *a, **kw)

    return wrapper


def _grid():
    """The coarse grid as a :class:`.dem.Grid`."""
    from .dem import Grid

    return Grid(0.0, float(GRID_TOP - GRID_R * CELL), float(GRID_C * CELL), float(GRID_TOP), CELL)


# --- tiles -----------------------------------------------------------------

def _letters_origin(a: str, b: str) -> tuple[int, int]:
    """Easting and northing (m) of the south-west corner of a 100 km grid square, from its two letters."""

    def idx(ch):
        """Position of a letter in the 5 x 5 lettering of the National Grid, which has no I."""
        i = ord(ch) - 65
        return i - 1 if i > 7 else i  # no I

    i1, i2 = idx(a), idx(b)
    e = ((i1 - 2) % 5) * 5 + (i2 % 5)
    n = (19 - (i1 // 5) * 5) - (i2 // 5)
    return e * 100000, n * 100000


def tile_origin(tile_id: str) -> tuple[int, int]:
    """South-west corner (BNG m) of a 5 km tile id such as ``SD4570``."""
    x, y = _letters_origin(tile_id[0], tile_id[1])
    return x + int(tile_id[2:4]) * 1000, y + int(tile_id[4:6]) * 1000


def tile_key(x: int, y: int) -> tuple[int, int]:
    """The 5 km tile that holds a point: its easting and northing divided by 5,000."""
    return x // TILE, y // TILE


# 50 km squares from this northing hold no EA tiles (England ends near 660 km)
EA_NORTH_LIMIT = 700_000


class TileNotReady(Exception):
    """The service is still preparing the tile (HTTP 404); try again later."""


class Downloads:
    """Polite, sequential access to the EA survey tile service (cached)."""

    def __init__(self, cache_dir: Path, pause: float = 2.0):
        """Keep tiles in ``cache_dir`` and wait ``pause`` seconds between requests."""
        self.dir = Path(cache_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.pause = pause
        self._last = 0.0
        self._s = requests.Session()
        self._s.headers["User-Agent"] = "protected-area-watersheds (research; sequential downloads)"

    def _request(self, method, url, pause=None, **kw):
        """One request after the pause, backing off for minutes at a time while the service is busy."""
        pause = self.pause if pause is None else pause
        for attempt in range(8):
            wait_s = self._last + pause - time.monotonic()
            if wait_s > 0:
                time.sleep(wait_s)
            self._last = time.monotonic()
            try:
                r = self._s.request(method, url, timeout=900, **kw)
            except requests.RequestException as e:
                log.warning("%s failed (%s); backing off", url, e.__class__.__name__)
                time.sleep(60 * (attempt + 1))
                continue
            if r.status_code == 200:
                return r
            if r.status_code == 404 and method == "GET":
                raise TileNotReady(url)
            if r.status_code in (404, 429) or r.status_code >= 500:
                log.warning("HTTP %s for %s; backing off", r.status_code, url)
                time.sleep(120 * (attempt + 1))
                continue
            r.raise_for_status()
        raise RuntimeError(f"could not fetch {url}")

    def index(self, squares) -> dict[tuple[int, int], str]:
        """Tile key -> download URI for the 50 km squares (x0, y0) given."""
        t = Transformer.from_crs(27700, 4326, always_xy=True)
        out = {}
        for x0, y0 in squares:
            if y0 >= EA_NORTH_LIMIT:
                continue  # the EA services cover England only
            cache = self.dir / f"search_{x0}_{y0}.json"
            if not cache.exists():
                x1, y1 = x0 + 50000, y0 + 50000
                ring = [list(t.transform(x, y)) for x, y in
                        ((x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0))]
                r = self._request("POST", SEARCH_URL, json={"type": "Polygon", "coordinates": [ring]},
                                  headers={"Content-Type": "application/geo+json"})
                cache.with_suffix(".part").write_text(r.text)
                cache.with_suffix(".part").replace(cache)
            for res in json.loads(cache.read_text()).get("results", []):
                if (res["product"]["id"], res["year"]["id"], res["resolution"]["id"]) != (PRODUCT, YEAR, RESOLUTION):
                    continue
                out[tile_key(*tile_origin(res["tile"]["id"]))] = res["uri"]
        return out

    def path(self, key) -> Path:
        """Where a tile is, or would be, on disk: the folder of a mosaic of sources, else a zip archive."""
        z = self.dir / f"{key[0]}_{key[1]}.zip"
        d = self.dir / f"{key[0]}_{key[1]}"
        return d if d.exists() else z

    def remove(self, key) -> None:
        """Delete a tile once no window needs it."""
        p = self.path(key)
        if p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
        else:
            p.unlink(missing_ok=True)

    def fetch(self, key, uri, land=None) -> Path:
        """Fetch a tile: ``uri`` is the composite zip's URI, or a list of
        ``(name, url, bounds)`` sources in priority order (see :mod:`dtm_sources`), of
        which those still needed to cover the tile's land (``land``: the 50 m land mask of
        the tile, row 0 north) are downloaded into a directory."""
        if not isinstance(uri, str):
            return self._fetch_sources(key, uri, land)
        dest = self.dir / f"{key[0]}_{key[1]}.zip"
        if not dest.exists():
            r = self._request("GET", uri)
            tmp = dest.with_suffix(".part")
            tmp.write_bytes(r.content)
            tmp.rename(dest)
        return dest

    def _fetch_sources(self, key, items, land) -> Path:
        """Download the sources of a tile in order of preference, skipping any whose area is already covered, into
        a folder with a manifest that says which file to read first."""
        d = self.dir / f"{key[0]}_{key[1]}"
        if (d / "manifest.json").exists():
            return d
        part = self.dir / f"{key[0]}_{key[1]}.parts"
        part.mkdir(exist_ok=True)
        tx, ty = key
        n = TILE // CELL
        cov = np.zeros((n, n), bool)
        need = np.ones((n, n), bool) if land is None else np.asarray(land, bool)
        used = []
        for name, url, b in items:
            # skip a source whose footprint in the tile is already covered
            c0 = max((b[0] - tx * TILE) // CELL, 0)
            c1 = min((b[2] - tx * TILE + CELL - 1) // CELL, n)
            r0 = max((ty * TILE + TILE - b[3]) // CELL, 0)
            r1 = min((ty * TILE + TILE - b[1] + CELL - 1) // CELL, n)
            if c0 >= c1 or r0 >= r1 or not (need[r0:r1, c0:c1] & ~cov[r0:r1, c0:c1]).any():
                continue
            f = part / name
            if not f.exists():
                ea = "environment.data.gov.uk" in url
                try:
                    r = self._request("GET", url, pause=None if ea else min(self.pause, 0.3))
                except TileNotReady:
                    if ea:
                        raise
                    log.warning("%s not found; skipped", url)
                    continue
                tmp = f.with_suffix(".part")
                tmp.write_bytes(r.content)
                _to_1m(tmp)
                tmp.rename(f)
            cov |= _coverage50(f, key)
            used.append(name)
            if not (need & ~cov).any():
                break
        (part / "manifest.json").write_text(json.dumps(used))
        for x in part.iterdir():
            if x.name != "manifest.json" and x.name not in used:
                x.unlink()
        part.rename(d)
        return d


def _to_1m(path: Path) -> None:
    """Store a source GeoTIFF finer than 1 m at 1 m, in place, averaged as :func:`_read_into`
    reads it (a 5 km tile of 50 cm Scottish rasters is about 400 MB; at 1 m it is a tenth),
    so the cache holds the rows of tiles a run needs.  Other files are left as they are."""
    from rasterio.enums import Resampling

    if zipfile.is_zipfile(path):
        return
    try:
        src = rasterio.open(path)
    except rasterio.errors.RasterioError:
        return
    with src:
        b = src.bounds
        if src.res[0] >= 1 or src.res[1] >= 1 or src.crs is None:
            return
        x0, y0 = int(np.ceil(b.left)), int(np.ceil(b.bottom))
        x1, y1 = int(np.floor(b.right)), int(np.floor(b.top))
        if x0 >= x1 or y0 >= y1:
            return
        w = rasterio.windows.from_bounds(x0, y0, x1, y1, src.transform)
        try:
            a = src.read(1, window=w, masked=True, out_shape=(y1 - y0, x1 - x0),
                         resampling=Resampling.average).astype(np.float32).filled(np.nan)
        except rasterio.errors.RasterioError:
            return
        crs = src.crs
    prof = dict(driver="GTiff", width=x1 - x0, height=y1 - y0, count=1, dtype="float32", crs=crs,
                transform=from_origin(x0, y1, 1, 1), nodata=np.nan, compress="deflate",
                predictor=3, tiled=True, blockxsize=256, blockysize=256)
    tmp = path.with_name(path.name + ".1m")
    with rasterio.open(tmp, "w", **prof) as dst:
        dst.write(a, 1)
    tmp.replace(path)


def _rasters(p: Path) -> list[str]:
    """GDAL paths of the rasters in a tile zip, a single GeoTIFF, or a tile directory
    (in its manifest's priority order)."""
    p = Path(p)
    if p.is_dir():
        names = json.loads((p / "manifest.json").read_text())
        return [r for n in names for r in _rasters(p / n)]
    if p.suffix.lower() == ".zip":
        with zipfile.ZipFile(p) as zf:
            return [f"/vsizip/{p}/{n}" for n in zf.namelist() if n.lower().endswith((".tif", ".tiff"))]
    return [str(p)]


def _read_into(out: np.ndarray, path: str, bbox) -> None:
    """Fill the NaN cells of ``out`` (1 m over ``bbox``) from one raster, resampled to
    1 m (averaged where finer)."""
    from rasterio.enums import Resampling

    x0, y0, x1, y1 = bbox
    try:
        src = rasterio.open(path)
    except rasterio.errors.RasterioError as e:
        # a damaged file at source: leave its cells to later sources (or 50 m)
        log.warning("skipping unreadable %s: %s", path, e)
        return
    with src:
        b = src.bounds
        ix0, iy0 = max(x0, int(np.ceil(b.left))), max(y0, int(np.ceil(b.bottom)))
        ix1, iy1 = min(x1, int(np.floor(b.right))), min(y1, int(np.floor(b.top)))
        if ix0 >= ix1 or iy0 >= iy1:
            return
        view = out[y1 - iy1:y1 - iy0, ix0 - x0:ix1 - x0]
        if not np.isnan(view).any():
            return
        w = rasterio.windows.from_bounds(ix0, iy0, ix1, iy1, src.transform)
        try:
            a = src.read(1, window=w, masked=True, out_shape=view.shape,
                         resampling=Resampling.average).astype(np.float32).filled(np.nan)
        except rasterio.errors.RasterioError as e:
            # a damaged file at source: leave its cells to later sources (or 50 m)
            log.warning("skipping unreadable %s: %s", path, e)
            return
        m = np.isnan(view)
        view[m] = a[m]


def _coverage50(path: Path, key) -> np.ndarray:
    """Which 50 m cells of tile ``key`` the rasters at ``path`` cover (99% of 1 m cells)."""
    tx, ty = key
    bbox = (tx * TILE, ty * TILE, tx * TILE + TILE, ty * TILE + TILE)
    z = np.full((TILE, TILE), np.nan, np.float32)
    for r in _rasters(path):
        _read_into(z, r, bbox)
    n = TILE // CELL
    return (~np.isnan(z)).reshape(n, CELL, n, CELL).mean(axis=(1, 3)) >= 0.99


def read_dtm(zips: list[Path], bbox) -> np.ndarray:
    """float32 elevations of ``bbox`` (BNG m, 1 m cells) from tile zips or source
    directories, earlier sources first; NaN where none."""
    x0, y0, x1, y1 = bbox
    out = np.full((y1 - y0, x1 - x0), np.nan, np.float32)
    for z in zips:
        for r in _rasters(z):
            _read_into(out, r, bbox)
    return out


# --- prepare ---------------------------------------------------------------

def _water50(workdir: Path) -> np.ndarray | None:
    """The 50 m water grid of the freshwater-route rule (estuaries, coastal waters, sea),
    as a (GRID_R, GRID_C) memory map, or None for runs without it."""
    water = sorted(workdir.glob("water_*.npy"), key=lambda p: p.stat().st_mtime)
    return np.load(water[-1], mmap_mode="r").reshape(GRID_R, GRID_C) if water else None


def _coarse(workdir: Path):
    """The 50 m flow directions and sea mask of a run."""
    d8 = next(workdir.glob("d8_*.npy"))
    tag = d8.stem.split("_", 1)[1]
    return (np.load(d8, mmap_mode="r"), np.load(workdir / f"sea_{tag}.npy", mmap_mode="r"))


_LAND: dict = {}


def _tile_land(workdir: Path, key) -> np.ndarray:
    """The 50 m land mask (not sea, routed) of 5 km tile ``key``, row 0 north."""
    if "d8" not in _LAND:
        _LAND["d8"], _LAND["sea"] = _coarse(Path(workdir))
    tx, ty = key
    n = TILE // CELL
    r0, c0 = GRID_TOPC - (ty + 1) * n, tx * n
    if r0 < 0 or c0 < 0 or r0 + n > GRID_R or c0 + n > GRID_C:
        return np.zeros((n, n), bool)
    return (np.asarray(_LAND["d8"][r0:r0 + n, c0:c0 + n]) < 8) & (np.asarray(_LAND["sea"][r0:r0 + n, c0:c0 + n]) == 0)


def load_published(outdir: Path) -> gpd.GeoDataFrame:
    """The four layers of ``outdir`` in one table, with a ``layer`` column."""
    return pd.concat([gpd.read_parquet(outdir / f"{k}_watersheds.parquet").assign(layer=k) for k in LAYERS],
                     ignore_index=True)


def base_layer(workdir: Path, b50: Path) -> gpd.GeoDataFrame:
    """The 50 m layers, with the watersheds re-traced by :func:`rebase` swapped in."""
    pub = load_published(Path(b50))
    path = Path(workdir) / "refine" / "rebase.parquet"
    if path.exists():
        rb = pq.read_table(path, columns=["site", "wkb"]).to_pydict()
        geoms = pub.geometry.values.copy()
        geoms[np.asarray(rb["site"], dtype=np.int64)] = shapely.from_wkb(rb["wkb"])
        pub = pub.set_geometry(gpd.GeoSeries(geoms, crs=pub.crs))
    return pub


def _wet(pub) -> np.ndarray:
    """Sites whose 50 m watershed reaches them across tidal water or sea: ``via_sea``, or
    a route through an estuary or coastal water.  Their bases are never re-traced: the
    50 m trace cannot follow those routes, so it would drop every river that reaches the
    site through an estuary (the Wye and Usk for the Bristol Channel Approaches)."""
    return (pub.via_sea.fillna(False).values.astype(bool)
            | (pub.estuaries.fillna("") != "").values | (pub.coastal_waters.fillna("") != "").values)


def base50_dir(workdir: Path, outdir: Path) -> Path:
    """A copy of the 50 m layers, kept as the fixed input of the refinement."""
    d = Path(workdir) / "refine" / "base50"
    if not d.exists():
        part = d.with_name("base50.part")
        part.mkdir(parents=True, exist_ok=True)
        for k in LAYERS:
            src = Path(outdir) / f"{k}_watersheds.parquet"
            md = pq.read_metadata(src).metadata or {}
            if b"source_dtm_1m" in md:
                raise RuntimeError(f"{src} is already refined; restore the 50 m layers first")
            shutil.copy2(src, part / src.name)
        part.replace(d)
    return d


@_gridded
def prepare(workdir: Path, outdir: Path, dl: Downloads) -> Path:
    """Find the windows to refine and the 50 m membership in each."""
    from .regions import region_of
    from .sites import load_sites
    from .sources import REGION_SITE_DATASETS

    rdir = workdir / "refine"
    rdir.mkdir(exist_ok=True)
    path = rdir / "windows.pkl"
    if path.exists():
        return path
    t0 = time.time()
    pub = load_published(outdir)
    d8, sea = _coarse(workdir)
    land = (np.asarray(d8) < 8) & (np.asarray(sea) == 0)
    # site polygons, in the same row order as the published layers
    polys = []
    datasets = REGION_SITE_DATASETS[region_of(workdir).key]
    for k in LAYERS:
        s = load_sites(workdir / "raw" / "sites" / f"{k}.geojson", datasets[k])
        g = dict(zip(s.site_code, s.geometry))
        polys += [g[c] for c in pub.site_code[pub.layer == k]]
    sites = gpd.GeoDataFrame(pub[["layer", "site_code", "site_name"]].copy(),
                             geometry=polys, crs=27700)
    sites.to_parquet(rdir / "sites.parquet")

    windows: dict[tuple[int, int], list] = {}
    for i, geom in enumerate(pub.geometry.values):
        x0, y0, x1, y1 = geom.bounds
        tx0, tx1 = int((x0 - MARGIN) // TILE), int((x1 + MARGIN) // TILE)
        ty0, ty1 = int((y0 - MARGIN) // TILE), int((y1 + MARGIN) // TILE)
        # coarse region covering all those windows
        gx0 = max(tx0 * TILE - MARGIN, 0) // CELL
        gx1 = min((tx1 + 1) * TILE + MARGIN, GRID_C * CELL) // CELL
        gy0 = max(ty0 * TILE - MARGIN, GRID_TOP - GRID_R * CELL) // CELL
        gy1 = min((ty1 + 1) * TILE + MARGIN, GRID_TOP) // CELL
        if gx0 >= gx1 or gy0 >= gy1:
            continue
        m = features.rasterize([(geom, 1)], out_shape=(gy1 - gy0, gx1 - gx0),
                               transform=from_origin(gx0 * CELL, gy1 * CELL, CELL, CELL),
                               dtype=np.uint8).astype(bool)
        lm = land[GRID_TOPC - gy1:GRID_TOPC - gy0, gx0:gx1]
        for ty in range(max(ty0, (GRID_TOP - GRID_R * CELL) // TILE), min(ty1, GRID_TOP // TILE - 1) + 1):
            for tx in range(max(tx0, 0), min(tx1, GRID_C * CELL // TILE - 1) + 1):
                wx0 = (tx * TILE - MARGIN) // CELL
                wy1 = (ty * TILE + TILE + MARGIN) // CELL
                sub = np.zeros((WIN, WIN), bool)
                lsub = np.zeros((WIN, WIN), bool)
                r0, c0 = gy1 - wy1, wx0 - gx0  # window origin in region coords
                rr0, rr1 = max(r0, 0), min(r0 + WIN, m.shape[0])
                cc0, cc1 = max(c0, 0), min(c0 + WIN, m.shape[1])
                if rr0 >= rr1 or cc0 >= cc1:
                    continue
                sub[rr0 - r0:rr1 - r0, cc0 - c0:cc1 - c0] = m[rr0:rr1, cc0:cc1]
                lsub[rr0 - r0:rr1 - r0, cc0 - c0:cc1 - c0] = lm[rr0:rr1, cc0:cc1]
                a, n = int((sub & lsub).sum()), int(lsub.sum())
                if 0 < a < n:
                    windows.setdefault((tx, ty), []).append((i, np.packbits(sub)))
        if i % 500 == 0:
            log.info("prepare: %d / %d watersheds, %d windows (%.0f s)", i, len(pub), len(windows),
                     time.time() - t0)
    squares = sorted({(tx * TILE // 50000 * 50000, ty * TILE // 50000 * 50000) for tx, ty in windows})
    index = dl.index(squares)
    have = {k: v for k, v in windows.items() if k in index}
    log.info("%d windows need refining; %d have DTM tiles (%d 50 km searches)",
             len(windows), len(have), len(squares))
    with open(path.with_suffix(".part"), "wb") as f:
        pickle.dump({"windows": windows, "index": index}, f)
    path.with_suffix(".part").replace(path)
    return path


# --- process one window ----------------------------------------------------

def _shifts(a: np.ndarray, fill):
    """Yield ``a`` moved by one cell in each of the eight directions, padded with ``fill``."""
    p = np.pad(a, 1, constant_values=fill)
    h, w = a.shape
    for dr in (-1, 0, 1):
        for dc in (-1, 0, 1):
            if dr or dc:
                yield p[1 + dr:1 + dr + h, 1 + dc:1 + dc + w]


def dilate(mask: np.ndarray, iterations: int) -> np.ndarray:
    """8-connected binary dilation."""
    out = mask.copy()
    for _ in range(iterations):
        grown = out.copy()
        for s in _shifts(out, False):
            grown |= s
        out = grown
    return out


def fill_from_nearest(values: np.ndarray, known: np.ndarray) -> np.ndarray:
    """Give each unknown cell the value of a nearby known cell (grown 8-connected)."""
    vals, have = values.copy(), known.copy()
    while not have.all():
        nv, nh = vals.copy(), have.copy()
        for sv, sh in zip(_shifts(vals, 0), _shifts(have, False)):
            take = ~nh & sh
            nv[take] = sv[take]
            nh |= take
        if (nh == have).all():
            break
        vals, have = nv, nh
    return vals


_W: dict = {}


def _init(workdir: str, outdir: str, overrides: str | None = None, exact: str | None = None):
    """Pool initialiser: load what every window needs (the window index, the sites, rivers, culverts, bridges and
    50 m grids). ``overrides`` and ``exact`` are plan files that replace the 50 m labels of some windows, or name
    the sites of exact windows."""
    wd = Path(workdir)
    set_grid(wd)
    rdir = wd / "refine"
    with open(rdir / "windows.pkl", "rb") as f:
        _W["prep"] = pickle.load(f)
    _W["over"] = {}
    if overrides:
        with open(overrides, "rb") as f:
            _W["over"] = pickle.load(f)
    _W["exact"] = None
    if exact:
        with open(exact, "rb") as f:
            _W["exact"] = pickle.load(f)
    _W["sites"] = gpd.read_parquet(rdir / "sites.parquet")
    _W["d8"], _W["sea"] = _coarse(wd)
    _W["water"] = _water50(wd)
    exs = [e for e in culverts.all_extracts(rdir) if all(p.exists() for p in e.values())]

    def cat(k):
        """One kind of extract, joined over the region's extracts."""
        return gpd.GeoSeries(pd.concat([gpd.read_parquet(e[k]).geometry for e in exs], ignore_index=True),
                             crs=27700)

    _W["ro"], _W["osm"], _W["bridge"] = cat("ro_culverts"), cat("osm_culverts"), cat("osm_bridge_waterways")
    _W["rivers_gpkg"] = next(wd.glob("raw/**/oprvrs_gb.gpkg"))
    cx = [f for f in culverts.crossing_files(rdir) if f.exists()]
    _W["cross"] = (gpd.GeoSeries(pd.concat([gpd.read_parquet(f).geometry for f in cx], ignore_index=True), crs=27700)
                   if cx else gpd.GeoSeries([], crs=27700))
    cn = [gpd.read_parquet(f) for f in sorted(rdir.glob("osm_canals_*.parquet"))]
    cn = gpd.GeoDataFrame(pd.concat(cn, ignore_index=True), crs=27700) if cn else None
    none = gpd.GeoSeries([], crs=27700)
    _W["aqueduct"] = none if cn is None else cn.geometry[cn.bridge.notna()].reset_index(drop=True)
    _W["canal_site"] = _canal_sites(_W["sites"].geometry,
                                    none if cn is None else cn.geometry[cn.waterway == "canal"])
    _W["piped"] = _W["osm"][_W["osm"].length <= PIPED_MAX_M].reset_index(drop=True)
    _W["flood"] = _floodplain_rivers(rdir)
    _W["rdir"] = rdir


def _floodplain_rivers(rdir: Path) -> dict:
    """``{site: river stretches beside it that flood it}`` (see :mod:`.floodplain`)."""
    f = Path(rdir) / "floodplain_rivers.parquet"
    if not f.exists():
        return {}
    d = gpd.read_parquet(f)
    return {int(i): g.geometry.values for i, g in d.groupby("site")}


def _canal_sites(sites: gpd.GeoSeries, canals: gpd.GeoSeries) -> np.ndarray:
    """Sites that are a canal: at least ``CANAL_SHARE`` of their area lies within
    ``CANAL_M`` of an OSM canal's centreline."""
    out = np.zeros(len(sites), bool)
    if not len(canals):
        return out
    reach = shapely.buffer(np.asarray(canals.values), CANAL_M)
    ci, si = sites.sindex.query(reach, predicate="intersects")
    for i in np.unique(si):
        g, r = sites.values[i], shapely.union_all(reach[ci[si == i]])
        out[i] = shapely.clip_by_rect(g, *r.bounds).intersection(r).area >= CANAL_SHARE * g.area
    return out


def _under_rasters(bbox) -> tuple[np.ndarray, np.ndarray]:
    """1 m cells of a window where a mapped river passes under a site: for canal sites,
    within ``UNDER_M`` of an OSM aqueduct, an OSM culvert or a River Obstacles / SEPA
    culvert; for any other site, within ``UNDER_M`` to either side of an OSM culvert (not
    past its ends).  Bridges over a river do not count: the river still flows through the
    site there."""
    box = shapely.box(*bbox).buffer(UNDER_M).bounds
    near = {k: np.asarray(_in_bbox(_W[k], box), dtype=object) for k in ("aqueduct", "piped", "ro") if len(_W[k])}
    canal = [g for v in near.values() for g in shapely.buffer(v, UNDER_M)]
    piped = list(shapely.buffer(near["piped"], UNDER_M, cap_style="flat")) if "piped" in near else []
    return _raster(canal, bbox), _raster(piped, bbox)


def _in_bbox(series: gpd.GeoSeries, bbox):
    """The geometries of an indexed series that meet ``bbox``, in their original order."""
    idx = series.sindex.query(shapely.box(*bbox))
    return series.values[np.sort(idx)]


def _raster(geoms, bbox, all_touched=False) -> np.ndarray:
    """Geometries as a 1 m mask of ``bbox``."""
    x0, y0, x1, y1 = bbox
    geoms = [g for g in geoms if g is not None and not g.is_empty]
    if not geoms:
        return np.zeros((y1 - y0, x1 - x0), bool)
    return features.rasterize([(g, 1) for g in geoms], out_shape=(y1 - y0, x1 - x0),
                              transform=from_origin(x0, y1, 1, 1), all_touched=all_touched,
                              dtype=np.uint8).astype(bool)


@njit(cache=True)
def components(mask):
    """8-connected components of a 2-D bool array: (labels int32, count)."""
    h, w = mask.shape
    lab = np.zeros((h, w), np.int32)
    stack = np.empty(h * w, np.int64)
    n = 0
    for i in range(h):
        for j in range(w):
            if not mask[i, j] or lab[i, j]:
                continue
            n += 1
            lab[i, j] = n
            top = 0
            stack[top] = i * w + j
            top += 1
            while top:
                top -= 1
                r = stack[top] // w
                c = stack[top] - r * w
                for dr in range(-1, 2):
                    for dc in range(-1, 2):
                        rr = r + dr
                        cc = c + dc
                        if 0 <= rr < h and 0 <= cc < w and mask[rr, cc] and not lab[rr, cc]:
                            lab[rr, cc] = n
                            stack[top] = rr * w + cc
                            top += 1
    return lab, n


def _site_seeds(geom, bbox, rivers: np.ndarray, site50: np.ndarray,
                river50: np.ndarray | None = None, under: np.ndarray | None = None,
                under_min: float = 0.0, under_frac: float = UNDER_FRAC) -> np.ndarray:
    """1 m cells of a site polygon that seed its watershed (flat window indices).

    A mapped river that crosses the polygon (in on one side, out on another) inside
    mapped structures (``under``, see :func:`_under_rasters`: at least ``under_frac`` of
    the stretch, and at least ``under_min`` m long) passes under the site without
    reaching it, as a river under a canal aqueduct does, so its cells, and the site's
    cells over the structure, never seed the site.  Any other river through a site (a
    floodplain meadow, a wetland, a lake) seeds it.

    A mapped river inside the polygon only near its edge (within ``EDGE_RIVER_M``) may
    just clip the site.  Such a stretch seeds the site only if the 50 m model agrees
    that the river drains to the site (``site50``: the site's 50 m membership in the
    window): at least a quarter of the river's 50 m cells 100-400 m from the stretch
    must be in the 50 m watershed.  Otherwise its cells are left out, so the river's own
    catchment is not added.  ``river50`` marks 50 m cells holding river (computed from
    ``rivers`` if not given).
    """
    x0, y0, x1, y1 = bbox
    g = shapely.intersection(geom, shapely.box(*bbox).buffer(EDGE_RIVER_M + 2))
    if g.is_empty:
        return np.zeros(0, np.int64)
    gx0, gy0, gx1, gy1 = g.bounds
    sx0, sy0 = max(int(np.floor(gx0)) - 1, x0), max(int(np.floor(gy0)) - 1, y0)
    sx1, sy1 = min(int(np.ceil(gx1)) + 1, x1), min(int(np.ceil(gy1)) + 1, y1)
    if sx0 >= sx1 or sy0 >= sy1:
        return np.zeros(0, np.int64)
    sb = (sx0, sy0, sx1, sy1)
    m = _raster([g], sb)
    ro, co = y1 - sy1, sx0 - x0  # local origin in window cells
    riv = rivers[ro:ro + m.shape[0], co:co + m.shape[1]] & m
    if riv.any():
        inner = _raster([g.buffer(-EDGE_RIVER_M)], sb)
        lab, n = components(riv)
        if n:
            keep_inner = np.zeros(n + 1, bool)
            keep_inner[np.unique(lab[inner & riv])] = True
            outside = rivers[ro:ro + m.shape[0], co:co + m.shape[1]] & ~m
            # coarse cells outside the polygon near each edge-only stretch
            poly50 = np.zeros_like(site50)
            pr, pc = np.nonzero(m)
            poly50[(pr + ro) // F, (pc + co) // F] = True
            if river50 is None:
                river50 = rivers.reshape(WIN, F, WIN, F).any(axis=(1, 3))
            und = (under[ro:ro + m.shape[0], co:co + m.shape[1]] if under is not None else None)
            # the cells of each stretch, in one pass over the window
            allr, allc = np.nonzero(lab)
            order = np.argsort(lab[allr, allc], kind="stable")
            ends = np.cumsum(np.bincount(lab[allr, allc], minlength=n + 1))
            for k in range(1, n + 1):
                sel = order[ends[k - 1]:ends[k]]
                rr, cc = allr[sel], allc[sel]
                if (und is not None and und[rr, cc].mean() >= under_frac
                        and np.hypot(np.ptp(rr) + 1, np.ptp(cc) + 1) >= under_min):
                    d = int(UNDER_M)
                    w = (slice(max(rr.min() - d, 0), rr.max() + d + 1),
                         slice(max(cc.min() - d, 0), cc.max() + d + 1))
                    comp = lab[w] == k
                    if _crosses(comp, outside[w]):
                        m[w] &= ~(dilate(comp, d) & (und[w] | comp))
                        continue  # passes under the site
                if keep_inner[k]:
                    continue
                cr, cc_ = (rr + ro) // F, (cc + co) // F
                stretch = np.zeros_like(site50)
                stretch[cr, cc_] = True
                close = dilate(stretch, 2)
                # Does the 50 m model put the river itself, away from the site, in the
                # watershed?  Test the river 100-400 m from the stretch; only where no
                # river is there, fall back to the ground next to it.  (The ground next
                # to a tiny site is always in its 50 m watershed, so it proves nothing
                # where a river is available.)
                far = dilate(stretch, RIVER_TEST_CELLS) & ~close & ~poly50 & river50
                if far.any():
                    if site50[far].mean() >= 0.25:
                        continue
                else:
                    near = close & ~poly50
                    if near.any() and site50[near].mean() >= 0.5:
                        continue
                m[rr, cc] = False
    r, c = np.nonzero(m)
    return (r + ro) * (x1 - x0) + (c + co)


def _window_seeds(i: int, bbox, rivers, site50, river50, under) -> np.ndarray:
    """:func:`_site_seeds` of site ``i``, with the structures that count for it."""
    canal = _W["canal_site"][i]
    kw = (dict(under=under[0], under_frac=CANAL_FRAC) if canal
          else dict(under=under[1], under_min=PIPED_MIN_M))
    seeds = _site_seeds(_W["sites"].geometry.values[i], bbox, rivers, site50, river50, **kw)
    beside = _W.get("flood", {}).get(i)
    if beside is not None:  # the river beside a floodplain site that floods it
        line = _raster([g for g in shapely.clip_by_rect(beside, *bbox) if not g.is_empty], bbox, all_touched=True)
        seeds = np.union1d(seeds, np.flatnonzero(line.reshape(-1)))
    return seeds


def _crosses(comp: np.ndarray, outside: np.ndarray) -> bool:
    """Whether a river stretch inside a site (``comp``) continues outside the site at two
    or more places (``outside``: river cells outside the polygon)."""
    rr, cc = np.nonzero(comp)
    r0, r1 = max(rr.min() - 3, 0), rr.max() + 4
    c0, c1 = max(cc.min() - 3, 0), cc.max() + 4
    ring = dilate(comp[r0:r1, c0:c1], 2) & outside[r0:r1, c0:c1]
    return components(ring)[1] >= 2


def window_dirs(key, zips: list[str]) -> dict | None:
    """Read, condition and route the 1 m DTM of a window (core tile plus margin)."""
    tx, ty = key
    core = (tx * TILE, ty * TILE, tx * TILE + TILE, ty * TILE + TILE)
    bbox = (core[0] - MARGIN, core[1] - MARGIN, core[2] + MARGIN, core[3] + MARGIN)
    out = {"core": core, "bbox": bbox, "stats": {}}
    z = read_dtm([Path(p) for p in zips], bbox)
    nocov = np.isnan(z)
    if nocov[MARGIN:-MARGIN, MARGIN:-MARGIN].all():
        return None

    # coarse (50 m) land for the window
    r0 = GRID_TOPC - (bbox[3] // CELL)
    c0 = bbox[0] // CELL
    land50 = np.zeros((WIN, WIN), bool)
    rr0, cc0 = max(r0, 0), max(c0, 0)
    rr1, cc1 = min(r0 + WIN, GRID_R), min(c0 + WIN, GRID_C)
    land50[rr0 - r0:rr1 - r0, cc0 - c0:cc1 - c0] = (
        (np.asarray(_W["d8"][rr0:rr1, cc0:cc1]) < 8) & (np.asarray(_W["sea"][rr0:rr1, cc0:cc1]) == 0))

    # open sea at 1 m: coarse sea whose ground is low (or unsurveyed)
    sea1 = _up(~land50) & (nocov | (z <= SEA_LEVEL))
    nocov &= ~sea1

    # culverts and bridges, then rivers
    transform = from_origin(bbox[0], bbox[3], 1, 1)
    lowered = culverts.burn_culverts(z, transform, lines=_in_bbox(_W["osm"], bbox))
    lowered += culverts.burn_culverts(z, transform, lines=_in_bbox(_W["bridge"], bbox))
    lowered += culverts.burn_culverts(z, transform, points=_in_bbox(_W["ro"], bbox))
    if len(_W["cross"]):
        lowered += culverts.burn_culverts(z, transform, lines=_in_bbox(_W["cross"], bbox))
    out["stats"]["culvert_cells_lowered"] = int(lowered)
    rv = pyogrio.read_dataframe(_W["rivers_gpkg"], layer="watercourse_link", columns=["form"],
                                where="form <> 'canal'", bbox=bbox)
    rivers = _raster(rv.geometry.values, bbox, all_touched=True)
    dirs, cst = condition(z, rivers, BURN_DEPTH, breach=True, sea_mask=sea1)
    out["stats"].update({k: v for k, v in cst.items() if k in ("breached", "depressions")})
    out.update(dirs=dirs.reshape(-1), rivers=rivers, nocov=nocov, land50=land50, z=z)
    return out


def _up(a: np.ndarray) -> np.ndarray:
    """A 50 m array repeated onto the 1 m grid."""
    return np.repeat(np.repeat(a, F, axis=0), F, axis=1)


def process_window(key, zips: list[str]) -> dict:
    """Redraw the boundaries in one window by the band method: relabel the 1 m cells near a 50 m divide, follow
    leaks until the labels agree, and write each site's part of the 5 km core. ``zips`` are the DTM tiles it
    needs."""
    t0 = time.time()
    entries = list(_W["prep"]["windows"].get(key, []))
    over = _W["over"].get(key, {})
    if over:
        entries = [(i, over.get(i, m)) for i, m in entries]
        known = {i for i, _ in entries}
        entries += [(i, m) for i, m in over.items() if i not in known]
        entries = [(i, m) for i, m in entries if m is not None]  # None: site dropped (rebase)
    stats = {"window": list(key), "sites": len(entries), "overrides": len(over)}
    w = window_dirs(key, zips)
    if w is None:
        stats["skipped"] = "no DTM in core"
        return _finish(key, stats, [])
    stats.update(w["stats"])
    core, bbox, dirs, rivers, nocov, land50 = (w[k] for k in ("core", "bbox", "dirs", "rivers", "nocov", "land50"))
    del w
    n1 = TILE + 2 * MARGIN
    valid = dirs != NODATA
    up = _up
    sites = _W["sites"]
    river50 = rivers.reshape(WIN, F, WIN, F).any(axis=(1, 3))
    under = _under_rasters(bbox)
    pieces = []
    for g0 in range(0, len(entries), 64):
        group = entries[g0:g0 + 64]
        base50 = np.zeros((WIN, WIN), np.uint64)
        for b, (_, packed) in enumerate(group):
            m = np.unpackbits(packed)[:WIN * WIN].reshape(WIN, WIN).astype(bool)
            base50[m] |= np.uint64(1 << b)
        if land50.any():
            # coarse sea takes the label of the nearest coarse land
            base50 = np.where(land50, base50, base50 | fill_from_nearest(base50, land50))
        # band: coarse cells next to a change of label, widened by BAND_M
        p = np.pad(base50, 1, mode="edge")
        change = np.zeros((WIN, WIN), bool)
        for dr in (-1, 0, 1):
            for dc in (-1, 0, 1):
                change |= p[1 + dr:1 + dr + WIN, 1 + dc:1 + dc + WIN] != base50
        band50 = dilate(change, max(1, BAND_M // CELL))
        active = up(band50).reshape(-1).astype(np.uint8)
        active[~(dirs < 8)] = 0
        base = up(base50).reshape(-1)
        bits = np.zeros(n1 * n1, np.uint64)
        for b, (i, _) in enumerate(group):
            site50 = (base50 >> np.uint64(b)) & np.uint64(1) == 1
            seeds = _window_seeds(i, bbox, rivers, site50, river50, under)
            if seeds.size:
                bits[seeds] |= np.uint64(1 << b)
        labels, _, rounds, expanded = band_refine(dirs, n1, n1, active, base, bits)
        stats.setdefault("rounds", []).append(int(rounds))
        stats.setdefault("expanded_cells", []).append(int(expanded))
        del bits, active
        labels = np.where(valid, labels, np.where(nocov.reshape(-1), base, np.uint64(0)))
        del base
        core_l = labels.reshape(n1, n1)[MARGIN:-MARGIN, MARGIN:-MARGIN]
        del labels
        pieces += _polygonise(core_l, core, [i for i, _ in group])
    stats["seconds"] = round(time.time() - t0, 1)
    return _finish(key, stats, pieces)


XBITS = 21  # global 1 m cell code: x << XBITS | y


def exact_window(key, zips: list[str]) -> dict:
    """Label every core cell of a window from its full 1 m flow path (no band, no margin
    labels): the sites met before the path leaves the core, and where it leaves.

    ``_W["exact"]`` is an exact plan (see :func:`plan_exact`): its ``windows`` map the
    window to ``{"sites": [...], "masks": [...]}`` (packed 50 m membership over the window,
    used for the river clip filter of the seeds and for cells without DTM).  Writes
    ``refine/exact/<tx>_<ty>_<tag>_<group>.npz`` per group of up to 64 sites:
    ``out`` (sites met, as bits) and ``exit`` (global code of the cell where the path
    leaves the core, -1 if it ends inside) for every core cell, row-major from the north.
    """
    t0 = time.time()
    job = _W["exact"]["windows"][key]
    tag = _W["exact"]["tag"]
    stats = {"window": list(key), "sites": len(job["sites"])}
    w = window_dirs(key, zips)
    odir = _W["rdir"] / "exact"
    odir.mkdir(exist_ok=True)
    if w is None:
        stats["skipped"] = "no DTM in core"
        return stats
    core, bbox, dirs, rivers, nocov = (w[k] for k in ("core", "bbox", "dirs", "rivers", "nocov"))
    del w
    n1 = TILE + 2 * MARGIN
    valid = dirs != NODATA
    active = valid.astype(np.uint8)
    if _W.get("water") is not None:
        # Tidal and sea water follows the freshwater-route rule of the 50 m model, not
        # the 1 m terrain of the flats: a path reaching it takes the site's 50 m
        # membership of that water cell.
        r0, c0 = GRID_TOPC - (bbox[3] // CELL), bbox[0] // CELL
        w50 = np.zeros((WIN, WIN), bool)
        rr0, cc0 = max(r0, 0), max(c0, 0)
        rr1, cc1 = min(r0 + WIN, GRID_R), min(c0 + WIN, GRID_C)
        w50[rr0 - r0:rr1 - r0, cc0 - c0:cc1 - c0] = np.asarray(_W["water"][rr0:rr1, cc0:cc1]) != 0
        if w50.any():
            active[_up(w50).reshape(-1)] = 0
            stats["water_cells"] = int(w50.sum())
    gap_ends = _gap_ends(dirs, valid, nocov, n1)
    active[gap_ends] = 0
    stats["gap_ends"] = int(gap_ends.sum())
    river50 = rivers.reshape(WIN, F, WIN, F).any(axis=(1, 3))
    under = _under_rasters(bbox)
    sites = _W["sites"]
    for g0 in range(0, len(job["sites"]), 64):
        ids = job["sites"][g0:g0 + 64]
        base50 = np.zeros((WIN, WIN), np.uint64)
        bits = np.zeros(n1 * n1, np.uint64)
        for b, (i, packed) in enumerate(zip(ids, job["masks"][g0:g0 + 64])):
            m = np.unpackbits(packed)[:WIN * WIN].reshape(WIN, WIN).astype(bool)
            base50[m] |= np.uint64(1 << b)
            seeds = _window_seeds(i, bbox, rivers, m, river50, under)
            if seeds.size:
                bits[seeds] |= np.uint64(1 << b)
        base = _up(base50).reshape(-1)
        out = np.zeros(n1 * n1, np.uint64)
        exits = np.full(n1 * n1, -1, np.int64)
        label_paths_core(dirs, n1, n1, active, base, bits, MARGIN, MARGIN + TILE, MARGIN, MARGIN + TILE,
                         out, exits, np.zeros(n1 * n1, np.uint8), np.empty(n1 * n1, np.int32))
        del bits
        sl = (slice(MARGIN, MARGIN + TILE), slice(MARGIN, MARGIN + TILE))
        out = np.where(active != 0, out, base)
        out = out.reshape(n1, n1)[sl].copy()
        del base
        ex = exits.reshape(n1, n1)[sl].copy()
        del exits
        hit = ex >= 0  # window index -> global cell code
        ex[hit] = ((bbox[0] + ex[hit] % n1) << XBITS) | (bbox[3] - 1 - ex[hit] // n1)
        np.savez_compressed(odir / f"{key[0]}_{key[1]}_{tag}_{g0 // 64}.npz", sites=np.asarray(ids),
                            out=out, exit=ex)
        del out, ex
    stats["seconds"] = round(time.time() - t0, 1)
    return stats


def _gap_ends(dirs: np.ndarray, valid: np.ndarray, nocov: np.ndarray, n: int) -> np.ndarray:
    """Flat index mask of cells whose 1 m path ends against a gap in the DTM or the sea.

    Priority flooding drains every cell to the edge of the data, so a path that reaches
    a hole in the survey, or the open sea (an estuary head or the coast), stops there
    with no direction.  It takes the 50 m membership of the cell where it stops: at a
    gap, as the path has not left the catchment; at the sea, as the 50 m model decides
    where water entering the sea there goes (the freshwater-route rule), so land
    draining into an estuary or along the coast keeps the sites that route reaches.
    """
    ends = (valid & (dirs >= 8)).reshape(n, n)
    gap = nocov.reshape(n, n) | ~valid.reshape(n, n)
    near = np.zeros_like(gap)
    near[1:, :] |= gap[:-1, :]
    near[:-1, :] |= gap[1:, :]
    near[:, 1:] |= gap[:, :-1]
    near[:, :-1] |= gap[:, 1:]
    near[1:, 1:] |= gap[:-1, :-1]
    near[1:, :-1] |= gap[:-1, 1:]
    near[:-1, 1:] |= gap[1:, :-1]
    near[:-1, :-1] |= gap[1:, 1:]
    return (ends & near).reshape(-1)


def _polygonise(core_l: np.ndarray, core, site_idx: list[int]) -> list:
    """Each site's part of a labelled core, as ``(site, WKB)``: the shared units are polygonised once and joined
    per site."""
    uniq, inv = np.unique(core_l, return_inverse=True)
    inv = inv.reshape(core_l.shape).astype(np.int32)
    tr = from_origin(core[0], core[3], 1, 1)
    by_unit: dict[int, list] = {}
    for geom, v in features.shapes(inv, mask=core_l != 0, transform=tr, connectivity=4):
        by_unit.setdefault(int(v), []).append(shapely.geometry.shape(geom))
    out = []
    for b, i in enumerate(site_idx):
        units = [u for u in by_unit if int(uniq[u]) >> b & 1]
        polys = [g for u in units for g in by_unit[u]]
        out.append((i, shapely.to_wkb(shapely.union_all(polys) if polys else shapely.Polygon())))
    return out


def _finish(key, stats, pieces) -> dict:
    """Save a window's pieces, then its statistics; the second file marks the window as done."""
    rdir = _W["rdir"] / "pieces"
    rdir.mkdir(exist_ok=True)
    name = f"{key[0]}_{key[1]}"
    if pieces:
        t = pa.table({"site": pa.array([p[0] for p in pieces], pa.int32()),
                      "wkb": pa.array([p[1] for p in pieces], pa.binary())})
        pq.write_table(t, rdir / f"{name}.parquet.part", compression="zstd")
        os.replace(rdir / f"{name}.parquet.part", rdir / f"{name}.parquet")
    (rdir / f"{name}.json").write_text(json.dumps(stats))
    return stats


# --- scheduler -------------------------------------------------------------

@_gridded
def run(workdir: Path, outdir: Path, workers: int = 3, pause: float = 2.0,
        max_cached: int = 400, limit: int | None = None, only=None,
        overrides: Path | None = None, done_dir: Path | None = None, exact: Path | None = None) -> None:
    """Refine every window (resumable: finished windows are skipped).

    With ``overrides`` (a stitching pass), ``only`` lists the windows to (re)process,
    including windows outside the first pass, and ``done_dir`` holds that pass's
    progress markers; pieces are always written to ``refine/pieces``.
    """
    workdir, outdir = Path(workdir), Path(outdir)
    dl = Downloads(workdir / "refine" / "tiles", pause=pause)
    culverts.all_extracts(workdir / "refine")
    culverts.canals(workdir / "refine")
    prep_path = prepare(workdir, base50_dir(workdir, outdir), dl)
    with open(prep_path, "rb") as f:
        prep = pickle.load(f)
    index = prep["index"]
    done_dir = Path(done_dir) if done_dir else workdir / "refine" / "pieces"
    done_dir.mkdir(parents=True, exist_ok=True)
    keys = [k for k in prep["windows"] if k in index]
    if exact is not None:
        with open(exact, "rb") as f:
            only = list(pickle.load(f)["windows"])
    if only is not None:
        keys = ([k for k in set(only) if k in index] if overrides or exact
                else [k for k in keys if k in set(only)])
    keys.sort(key=lambda k: (k[1], k[0]))
    keys = [k for k in keys if not (done_dir / f"{k[0]}_{k[1]}.json").exists()]
    if limit:
        keys = keys[:limit]
    wanted = set(index)  # margins are read from every tile with DTM
    need = {}
    for k in keys:
        need[k] = [k] + [(k[0] + dx, k[1] + dy) for dy in (-1, 0, 1) for dx in (-1, 0, 1)
                         if (dx or dy) and (k[0] + dx, k[1] + dy) in wanted]
    order, first = [], {}
    for pos, k in enumerate(keys):
        for t in need[k]:
            if t not in first:
                first[t] = pos
                order.append(t)
    refs = {t: 0 for t in order}
    for k in keys:
        for t in need[k]:
            refs[t] += 1
    log.info("%d windows to process, %d tiles to fetch (%d cached)", len(keys), len(order),
             sum(dl.path(t).exists() for t in order))

    state = {"head": 0, "stop": False, "failed": set()}
    ready: set = set()
    lock = threading.Lock()

    def downloader():
        """Thread that fetches tiles in order, one at a time, keeps at most ``max_cached`` of them, and comes back
        later to those that the service is still preparing."""
        queue = deque(order)
        later: list = []  # (time, tile, attempts) of tiles not ready yet
        attempts: dict = {}
        while (queue or later) and not state["stop"]:
            now = time.monotonic()
            due = [x for x in later if x[0] <= now]
            if due:
                later.remove(due[0])
                t = due[0][1]
            elif queue:
                t = queue.popleft()
            else:
                time.sleep(5)
                continue
            deferred = False
            while not state["stop"]:
                with lock:
                    cached = sum(1 for x in os.scandir(dl.dir) if x.name.endswith(".zip") or x.is_dir())
                    head = state["head"]
                if cached < max_cached or first[t] <= head + 2 * workers or t in attempts:
                    break
                # a retry is due: the windows at the head may be waiting for it, and they
                # free the cache this tile waits for, so do it first (else neither moves)
                if any(x[0] <= time.monotonic() for x in later):
                    queue.appendleft(t)
                    deferred = True
                    break
                time.sleep(2)
            if deferred or state["stop"]:
                continue
            try:
                dl.fetch(t, index[t], land=None if isinstance(index[t], str) else _tile_land(workdir, t))
                with lock:
                    ready.add(t)
            except TileNotReady:
                attempts[t] = attempts.get(t, 0) + 1
                if attempts[t] <= 12:
                    log.info("tile %s not ready yet (attempt %d); retrying later", t, attempts[t])
                    later.append((time.monotonic() + 150, t, attempts[t]))
                else:
                    log.error("tile %s never became available", t)
                    with lock:
                        state["failed"].add(t)
            except Exception as e:  # noqa: BLE001
                log.error("tile %s failed: %s", t, e)
                with lock:
                    state["failed"].add(t)

    th = threading.Thread(target=downloader, daemon=True)
    th.start()
    pending = deque(keys)
    inflight = {}
    n_done = 0
    t0 = time.time()
    # forkserver: the downloader thread is running, so do not fork this process
    ctx = get_context("forkserver")
    with ProcessPoolExecutor(workers, mp_context=ctx, initializer=_init,
                             initargs=(str(workdir), str(outdir), str(overrides) if overrides else None,
                                       str(exact) if exact else None),
                             max_tasks_per_child=25) as pool:
        while pending or inflight:
            if len(inflight) < workers + 1 and pending:
                with lock:
                    look = list(pending)[:8 * workers]
                    for k in look:
                        if len(inflight) >= workers + 1:
                            break
                        tiles = need[k]
                        if any(t not in ready and t not in state["failed"] for t in tiles):
                            continue
                        pending.remove(k)
                        if k in state["failed"]:
                            continue
                        zips = [str(dl.path(t)) for t in tiles if t in ready]
                        inflight[pool.submit(exact_window if exact else process_window, k, zips)] = k
                    state["head"] = len(keys) - len(pending)
            if not inflight:
                time.sleep(2)
                continue
            fin, _ = wait(list(inflight), timeout=10, return_when=FIRST_COMPLETED)
            for fut in fin:
                k = inflight.pop(fut)
                try:
                    st = fut.result()
                    if overrides or exact:
                        (done_dir / f"{k[0]}_{k[1]}.json").write_text(json.dumps(st))
                    n_done += 1
                    if n_done % 10 == 0 or st.get("skipped"):
                        el = time.time() - t0
                        log.info("%d / %d windows (last %s: %s s, %d sites%s); %.1f h elapsed, ~%.1f h left",
                                 n_done, len(keys), k, st.get("seconds"), st["sites"],
                                 f", {st['skipped']}" if st.get("skipped") else "",
                                 el / 3600, el / n_done * (len(keys) - n_done) / 3600)
                except Exception:
                    log.exception("window %s failed", k)
                for t in need[k]:
                    refs[t] -= 1
                    if refs[t] == 0:
                        dl.remove(t)
    state["stop"] = True
    log.info("refinement finished: %d windows in %.1f h", n_done, (time.time() - t0) / 3600)


# --- assemble --------------------------------------------------------------

_A: dict = {}


def _seam_length(g, p50, windows) -> float:
    """Length of the boundary of ``g`` lying along edges of the given tiles but not on the
    boundary of the 50 m watershed ``p50``: where neighbouring 1 m windows disagree."""
    b = shapely.difference(shapely.boundary(g), shapely.buffer(shapely.boundary(p50), 0.1))
    if b.is_empty:
        return 0.0
    edges, _ = _tile_edges(windows)
    lengths = shapely.length(shapely.intersection(b, edges))
    return float(lengths[lengths > SEAM_MIN_M].sum())


def _assemble_site(i: int) -> tuple[int, bytes, float, bool]:
    """Worker: 50 m watershed outside the refined cores, plus the 1 m pieces and the site.

    With ``_A["fallback"]``, a watershed whose 1 m pieces still disagree along tile edges
    (see :data:`FALLBACK_SEAM_M`) keeps its 50 m geometry instead.
    """
    p50, site, windows, wkbs = _A["p50"][i], _A["sites"][i], *_A["parts"][i]
    cores = shapely.union_all([shapely.box(tx * TILE, ty * TILE, tx * TILE + TILE, ty * TILE + TILE)
                               for tx, ty in windows])
    pieces = shapely.union_all([g for g in shapely.from_wkb(wkbs) if not g.is_empty])
    # Open sea is a route, not watershed (as at 50 m): undrawn water is left out
    wet = [_A["undrawn"][w] for w in set(windows) if w in _A.get("undrawn", {})]
    wet = shapely.union_all(wet) if wet else None
    if wet is not None:
        pieces = shapely.difference(pieces, wet)
    g = shapely.union_all([shapely.difference(p50, cores), pieces, site])
    seam, fell_back = 0.0, False
    if _A.get("fallback"):
        seam = _seam_length(g, p50, set(windows))
        if seam > FALLBACK_SEAM_M[1] or (seam > FALLBACK_SEAM_M[0]
                                         and seam > FALLBACK_SEAM_SHARE * shapely.length(shapely.boundary(g))):
            g, fell_back = shapely.union(p50, site), True
    if not fell_back and _A.get("density") is not None:
        g = _fill_urban(g, p50)
        if wet is not None:  # a tidal channel through a town is not an urban block
            g = shapely.union(shapely.difference(g, wet), site)
    if _A["simplify"] > 0:
        # simplifying can cut corners off a small site; add it back
        g = shapely.union(shapely.simplify(g, _A["simplify"], preserve_topology=True), site)
    return i, shapely.to_wkb(shapely.make_valid(g)), seam, fell_back


# --- dense urban land enclosed by a watershed ---------------------------------
#
# In dense street grids the 1 m divide follows kerbs, walls and road cambers while
# the water goes into sewers, so the 1 m answer can cut a block of town out of a
# catchment that surrounds it.  Such a block is put back.

DENSITY_CELL = 100          # m, cells of the road density grid
DENSITY_RADIUS_CELLS = 2    # density is averaged over 5 x 5 cells (500 m)
URBAN_KM_PER_KM2 = 15.0     # road length per area above which land counts as dense urban
URBAN_ENCLOSED_SHARE = 0.8  # share of a cut-off block's edge that must border the watershed
URBAN_MIN_M2 = 2500.0


@_gridded
def road_density(workdir: Path) -> Path:
    """Build (once) ``refine/road_density_100m.npy``: km of road per km² on a 100 m grid over
    the 700 km extent (row 0 at the north), averaged over 500 m, from the roads of
    :func:`culverts.network_extracts` (railways and tracks excluded).  Only the region's own
    extracts count: the files of a larger one they were clipped from would double the roads."""
    from .regions import region_of

    rdir = Path(workdir) / "refine"
    out = rdir / "road_density_100m.npy"
    if out.exists():
        return out
    nr, nc = GRID_R * CELL // DENSITY_CELL, GRID_C * CELL // DENSITY_CELL
    acc = np.zeros(nr * nc, np.float64)
    for f in [rdir / f"roads_{e.name}.parquet" for e in region_of(workdir).extracts]:
        r = gpd.read_parquet(f)
        g = r.geometry.values[(r.subtype.values == "road") & (r["class"].values != "track")]
        del r
        for k in range(0, len(g), 500_000):
            part = shapely.segmentize(g[k:k + 500_000], 10.0)
            xy, idx = shapely.get_coordinates(part, return_index=True)
            w = shapely.length(part)[idx] / np.bincount(idx, minlength=len(part))[idx]
            col = (xy[:, 0] // DENSITY_CELL).astype(np.int64)
            row = ((GRID_TOP - xy[:, 1]) // DENSITY_CELL).astype(np.int64)
            ok = (col >= 0) & (col < nc) & (row >= 0) & (row < nr)
            acc += np.bincount(row[ok] * nc + col[ok], weights=w[ok], minlength=nr * nc)
    a = acc.reshape(nr, nc)
    k = DENSITY_RADIUS_CELLS
    c = np.pad(a, k).cumsum(0).cumsum(1)
    c = np.pad(c, ((1, 0), (1, 0)))
    s = c[2 * k + 1:, 2 * k + 1:] - c[:-2 * k - 1, 2 * k + 1:] - c[2 * k + 1:, :-2 * k - 1] + c[:-2 * k - 1, :-2 * k - 1]
    dens = (s / 1000.0) / ((2 * k + 1) ** 2 * (DENSITY_CELL / 1000.0) ** 2)
    np.save(out, dens.astype(np.float32))
    return out


def _density_of(poly, dens) -> float:
    """Mean road density (km/km²) over the 100 m cells whose centres lie in ``poly``."""
    x0, y0, x1, y1 = poly.bounds
    c0, c1 = int(x0 // DENSITY_CELL), int(x1 // DENSITY_CELL) + 1
    r0, r1 = int((GRID_TOP - y1) // DENSITY_CELL), int((GRID_TOP - y0) // DENSITY_CELL) + 1
    cc, rr = np.meshgrid(np.arange(c0, c1), np.arange(r0, r1))
    xs, ys = cc * DENSITY_CELL + DENSITY_CELL / 2, GRID_TOP - rr * DENSITY_CELL - DENSITY_CELL / 2
    inside = (shapely.contains_xy(poly, xs, ys) & (rr >= 0) & (rr < dens.shape[0])
              & (cc >= 0) & (cc < dens.shape[1]))
    if not inside.any():
        p = poly.representative_point()
        r, c = int((GRID_TOP - p.y) // DENSITY_CELL), int(p.x // DENSITY_CELL)
        if not (0 <= r < dens.shape[0] and 0 <= c < dens.shape[1]):
            return 0.0
        return float(dens[r, c])
    return float(dens[rr[inside], cc[inside]].mean())


def _fill_urban(g, p50):
    """``g`` with dense urban blocks that it (nearly) encloses added back: holes in it, and
    land the 50 m watershed has but ``g`` lacks, where at least
    :data:`URBAN_ENCLOSED_SHARE` of the block's edge borders ``g`` and the road density
    over it is at least :data:`URBAN_KM_PER_KM2`."""
    dens = _A["density"]
    cands = [shapely.Polygon(r) for p in shapely.get_parts(g) for r in p.interiors]
    cands += list(shapely.get_parts(shapely.difference(p50, g)))
    add = []
    for c in cands:
        if c.area < URBAN_MIN_M2 or _density_of(c, dens) < URBAN_KM_PER_KM2:
            continue
        x0, y0, x1, y1 = c.bounds
        local = shapely.clip_by_rect(g, x0 - 5, y0 - 5, x1 + 5, y1 + 5)
        shared = shapely.intersection(shapely.boundary(c), shapely.buffer(local, 1.0)).length
        if shared >= URBAN_ENCLOSED_SHARE * c.length:
            add.append(c)
    return shapely.union_all([g] + add) if add else g


# A refined watershed keeps its 50 m geometry if its seams total more than the second
# length, or more than the first and FALLBACK_SEAM_SHARE of its perimeter.
FALLBACK_SEAM_M = (250.0, 2000.0)
FALLBACK_SEAM_SHARE = 0.01


@_gridded
def assemble(workdir: Path, outdir: Path, workers: int = 4, simplify: float = 0.0,
             fallback: bool = False, only=None) -> gpd.GeoDataFrame:
    """Combine the 50 m watersheds with the 1 m pieces, one site per task in parallel.

    Outside the cores of the windows that refined a site, its watershed keeps the 50 m
    geometry; inside them it is replaced by the 1 m pieces. ``simplify`` (metres) is applied
    to each assembled geometry. With ``fallback``, watersheds whose 1 m pieces still
    disagree along tile edges keep their 50 m geometry (columns ``seam_m``, ``seam_fallback``).
    ``only`` assembles just those sites (indices); the other rows are left as their base.
    """
    rdir = Path(workdir) / "refine"
    pub = base_layer(workdir, outdir)
    sites = gpd.read_parquet(rdir / "sites.parquet")
    parts: dict[int, tuple[list, list]] = {}
    files = sorted((rdir / "pieces").glob("*.parquet"))
    for f in files:
        tx, ty = map(int, f.stem.split("_"))
        t = pq.read_table(f, columns=["site", "wkb"]).to_pydict()
        for s, w in zip(t["site"], t["wkb"]):
            if only is not None and s not in only:
                continue
            ws, wk = parts.setdefault(int(s), ([], []))
            ws.append((tx, ty))
            wk.append(w)
    log.info("%d pieces from %d windows for %d sites", sum(len(v[0]) for v in parts.values()),
             len(files), len(parts))
    dpath = rdir / "road_density_100m.npy"
    wins = {w for ws, _ in parts.values() for w in ws}
    _A.update(p50=pub.geometry.values, sites=sites.geometry.values, parts=parts, simplify=simplify,
              fallback=fallback, density=np.load(dpath, mmap_mode="r") if dpath.exists() else None,
              undrawn=undrawn_cores(workdir, wins))
    geoms = list(pub.geometry.values)
    if simplify > 0:
        rest = [i for i in (range(len(pub)) if only is None else sorted(only)) if i not in parts]
        geoms_rest = shapely.make_valid(shapely.union(
            shapely.simplify(pub.geometry.values[rest], simplify, preserve_topology=True),
            sites.geometry.values[rest]))
        for i, g in zip(rest, geoms_rest):
            geoms[i] = g
    order = sorted(parts, key=lambda i: -sum(len(w) for w in parts[i][1]))
    seam = np.zeros(len(pub))
    fell_back = np.zeros(len(pub), bool)
    t0 = time.time()
    # fork: workers read the pieces from the parent's memory instead of receiving copies
    with ProcessPoolExecutor(workers, mp_context=get_context("fork")) as ex:
        for n, (i, wkb, sm, fb) in enumerate(ex.map(_assemble_site, order, chunksize=1), 1):
            geoms[i] = shapely.from_wkb(wkb)
            seam[i], fell_back[i] = sm, fb
            if n % 250 == 0 or n == len(order):
                log.info("assembled %d / %d refined sites (%.0f s)", n, len(order), time.time() - t0)
    _A.clear()
    out = pub.copy()
    out["refined_windows"] = [len(parts[i][0]) if i in parts else 0 for i in range(len(pub))]
    if fallback:
        out["seam_m"] = np.round(seam, 1)
        out["seam_fallback"] = fell_back
        log.info("%d watersheds kept their 50 m geometry (seams); %d have shorter seams",
                 int(fell_back.sum()), int(((seam > 0) & ~fell_back).sum()))
    out = out.set_geometry(gpd.GeoSeries(geoms, crs=27700))
    out.attrs["windows"] = {i: set(v[0]) for i, v in parts.items()}
    return out


# --- stitching passes --------------------------------------------------------
#
# A window sees 1 m flow only within its 6 km; beyond its 5 km core it relies on
# the 50 m labels of its margin.  Where 1 m drainage differs from 50 m across a
# tile edge, neighbouring windows disagree and the assembled watershed has a
# straight "seam" along the tile line: a watershed cut off where its 1 m growth
# runs into a tile not refined for the site, or kept where the next tile showed
# the water goes elsewhere.  Each stitching pass finds the seams, gives the
# windows on both sides the neighbours' 1 m result as the labels of their
# margin, and reprocesses them; passes repeat until no seam is left.

SEAM_MIN_M = 10.0
STITCH_SIMPLIFY_M = 1.0  # keeps tile-line edges straight, saves memory
STITCH_PASSES = 8


def _tile_edges(tiles) -> tuple[list, list]:
    """The edges of ``tiles`` as thin polygons, and the two tiles either side of each."""
    edges = {}
    for tx, ty in tiles:
        edges[("v", tx, ty)] = ((tx - 1, ty), (tx, ty))
        edges[("v", tx + 1, ty)] = ((tx, ty), (tx + 1, ty))
        edges[("h", tx, ty)] = ((tx, ty - 1), (tx, ty))
        edges[("h", tx, ty + 1)] = ((tx, ty), (tx, ty + 1))
    geoms, sides = [], []
    for (o, x, y), pair in edges.items():
        a = (x * TILE, y * TILE)
        b = (x * TILE, y * TILE + TILE) if o == "v" else (x * TILE + TILE, y * TILE)
        geoms.append(shapely.buffer(shapely.LineString([a, b]), 0.05, cap_style="flat"))
        sides.append(pair)
    return geoms, sides


def _seams_site(args) -> list:
    """Windows on either side of each seam of one site: boundary of its assembled
    watershed along an edge of a tile refined for it, not shared with the 50 m one."""
    i, geom, p50, tiles, index = args
    b = shapely.difference(shapely.boundary(shapely.from_wkb(geom)),
                           shapely.buffer(shapely.boundary(shapely.from_wkb(p50)), 0.1))
    if b.is_empty:
        return []
    geoms, sides = _tile_edges(tiles)
    tree = shapely.STRtree(geoms)
    out = set()
    for j in tree.query(b):
        if shapely.length(shapely.intersection(b, geoms[j])) > SEAM_MIN_M:
            out.update(t for t in sides[j] if t in index)
    return [(t, i) for t in out]


def seam_windows(assembled: gpd.GeoDataFrame, p50: gpd.GeoDataFrame, index, workers: int = 4) -> dict:
    """``{window: {site, ...}}`` for every seam of the assembled watersheds."""
    wins = assembled.attrs["windows"]
    g, p = assembled.geometry.values, p50.geometry.values

    def tasks():
        """Yield one site at a time with the tiles near its windows, for the pool."""
        for i, tiles in wins.items():
            near = {(tx + dx, ty + dy) for tx, ty in tiles for dx in (-1, 0, 1) for dy in (-1, 0, 1)}
            yield i, shapely.to_wkb(g[i]), shapely.to_wkb(p[i]), tiles, near & index

    index = set(index)
    out: dict = {}
    # forkserver and per-site arguments: the parent holds every geometry
    with ProcessPoolExecutor(workers, mp_context=get_context("forkserver")) as ex:
        for pairs in ex.map(_seams_site, tasks(), chunksize=8):
            for t, i in pairs:
                out.setdefault(t, set()).add(i)
    return out


def _margin_mask(key, p50_geom, geom) -> np.ndarray:
    """50 m membership for a window: the 50 m watershed in the core, the current
    (partly 1 m) watershed in the margin."""
    tx, ty = key
    tr = from_origin(tx * TILE - MARGIN, ty * TILE + TILE + MARGIN, CELL, CELL)
    core = features.rasterize([(p50_geom, 1)], out_shape=(WIN, WIN), transform=tr, dtype=np.uint8)
    cur = features.rasterize([(geom, 1)], out_shape=(WIN, WIN), transform=tr, dtype=np.uint8)
    m = cur.astype(bool)
    k = MARGIN // CELL
    m[k:WIN - k, k:WIN - k] = core[k:WIN - k, k:WIN - k].astype(bool)
    return np.packbits(m)


def _next_mask(m: np.ndarray, old, seen: list) -> np.ndarray | None:
    """The margin mask to use next for one site in one window, or None to keep ``old``.

    Neighbouring windows can depend on each other (each includes ground because the
    other's margin does) and then flip between two states from pass to pass.  A mask
    that was already used before is the sign of such a cycle: use the union of every
    mask seen instead, which only grows and so ends the cycle (erring towards inclusion).
    """
    if old is not None and np.array_equal(old, m):
        return None
    if any(np.array_equal(m, x) for x in seen):
        m = np.bitwise_or.reduce([m, *seen])
        if old is not None and np.array_equal(old, m):
            return None
    return m


@_gridded
def stitch(workdir: Path, outdir: Path, workers: int = 4, pause: float = 2.0,
           max_cached: int = 400, passes: int = STITCH_PASSES, redo=(), step: bool = False) -> bool:
    """Run stitching passes until no seam is left (resumable); True when finished.

    ``redo`` lists further windows to reprocess in the first pass, for example
    after a rule change.  With ``step``, return after planning or running one pass,
    so that each runs in a fresh process (planning holds every assembled watershed,
    and that memory is not given back before the window workers start).
    """
    workdir, outdir = Path(workdir), Path(outdir)
    rdir = workdir / "refine"
    b50 = base50_dir(workdir, outdir)
    with open(rdir / "windows.pkl", "rb") as f:
        prep = pickle.load(f)
    p50 = base_layer(workdir, b50)
    sdir = rdir / "stitch"
    sdir.mkdir(exist_ok=True)
    overrides: dict = {}
    seen: dict = {}  # (window, site) -> every margin mask used so far
    rebased: set = set()  # sites whose 50 m watershed was re-traced (older masks are void)

    def remember(over):
        """Note the labels already tried in each window, to stop a site switching back and forth."""
        for key, v in over.items():
            for i, m in v.items():
                if m is None:
                    continue
                lst = seen.setdefault((key, i), [])
                if not any(np.array_equal(m, x) for x in lst):
                    lst.append(m)

    for k in range(1, passes + 1):
        pdir = sdir / f"pass{k}"
        opath = pdir / "overrides.pkl"
        if not opath.exists():
            g = assemble(workdir, b50, workers, simplify=STITCH_SIMPLIFY_M)
            seams = seam_windows(g, p50, prep["index"], workers)
            todo: dict = {}
            damped = 0
            for key, sites in seams.items():
                first = dict(prep["windows"].get(key, []))
                for i in sites:
                    m = _margin_mask(key, p50.geometry.values[i], g.geometry.values[i])
                    old = overrides.get(key, {}).get(i, first.get(i))
                    hist = seen.get((key, i), [])
                    if first.get(i) is not None and i not in rebased:
                        hist = hist + [first[i]]
                    new = _next_mask(m, old, hist)
                    if new is not None:
                        damped += new is not m
                        todo.setdefault(key, {})[i] = new
            log.info("stitch pass %d: seams for %d sites in %d windows; %d windows with new margins "
                     "(%d cycling masks merged)", k, len({i for v in seams.values() for i in v}),
                     len(seams), len(todo), damped)
            if k == 1:
                for key in redo:
                    todo.setdefault(tuple(key), {})
            if not todo:
                break
            for key, v in todo.items():
                overrides.setdefault(key, {}).update(v)
            remember(overrides)
            del g, seams  # the assembled layers take ~11 GB; free them before the workers start
            gc.collect()
            pdir.mkdir(exist_ok=True)
            with open(pdir / "todo.pkl", "wb") as f:
                pickle.dump(sorted(todo), f)
            with open(opath.with_suffix(".part"), "wb") as f:
                pickle.dump(overrides, f)
            os.replace(opath.with_suffix(".part"), opath)
            if step:
                return False
        else:
            with open(opath, "rb") as f:
                overrides = pickle.load(f)
            if (pdir / "rebased.pkl").exists():
                with open(pdir / "rebased.pkl", "rb") as f:
                    rebased |= set(pickle.load(f))
                seen = {k: v for k, v in seen.items() if k[1] not in rebased}
            remember(overrides)
        with open(pdir / "todo.pkl", "rb") as f:
            todo_keys = pickle.load(f)
        if (pdir / "done").exists():
            continue
        run(workdir, outdir, workers, pause, max_cached, only=todo_keys, overrides=opath, done_dir=pdir)
        (pdir / "done").touch()
        if step:
            return False
    log.info("stitching finished")
    return True


# --- re-tracing the 50 m watersheds from the 1 m answer at the site -----------
#
# Stitching passes carry a change across one tile edge per pass.  Where the 1 m
# answer at the site itself differs from the 50 m one, the whole catchment
# upstream changes: a river that the 50 m cells joined to a site may at 1 m flow
# past it (a meadow beside a river, not crossed by it), and every tile upstream
# then leaves the watershed, one ring of tiles per pass.  Instead, rebase
# re-traces the 50 m watershed from what the 1 m refinement of the site's own
# windows says: upstream on the 50 m flow directions from the 50 m cells that
# drain to the site at 1 m, never entering cells of those windows that at 1 m
# do not.  The re-traced watershed replaces the 50 m one as the base of the
# refinement; one pass over the windows on its edge then redraws it at 1 m.

REBASE_MIN_KM2 = 0.5
REBASE_MIN_FRAC = 0.05


def _fraction50(geom, key) -> np.ndarray:
    """Share of each 50 m cell of a window core covered by ``geom`` (100 x 100)."""
    tx, ty = key
    n = TILE // 10
    tr = from_origin(tx * TILE, ty * TILE + TILE, 10, 10)
    m = features.rasterize([(geom, 1)], out_shape=(n, n), transform=tr, dtype=np.uint8)
    k = TILE // CELL
    return m.reshape(k, n // k, k, n // k).mean(axis=(1, 3))


def _core_cells(key) -> np.ndarray:
    """Flat 50 m grid indices of a window core (row-major, north first)."""
    tx, ty = key
    k = TILE // CELL
    r0, c0 = GRID_TOPC - (ty + 1) * k, tx * k
    rr, cc = np.mgrid[r0:r0 + k, c0:c0 + k]
    return (rr * GRID_C + cc).reshape(-1)


def _window_mask(key, geom, rt=None) -> np.ndarray:
    """Packed 50 m membership of ``geom`` over a whole window (core and margin); with the
    route grids ``rt`` (:func:`route_grids`), undrawn water takes its routed membership."""
    tx, ty = key
    tr = from_origin(tx * TILE - MARGIN, ty * TILE + TILE + MARGIN, CELL, CELL)
    m = features.rasterize([(geom, 1)], out_shape=(WIN, WIN), transform=tr, dtype=np.uint8).astype(bool)
    if rt is not None:
        m = _routed_mask(key, geom, m, rt)
    return np.packbits(m)


# --- membership of water the 50 m watersheds do not draw ----------------------
#
# The 50 m watersheds never draw open sea (step 6), and the sea rule also classes some
# tidal channels as sea, for example the Ribble through Preston.  Water there still
# follows the freshwater route (step 7) into the sites downstream, so a 1 m path that
# reaches it must take the membership of that route, not the drawn outline's "outside".

ROUTE_MAX_STEPS = 4000  # 50 m cells (200 km)
_RT: dict = {}


@_gridded
def route_grids(workdir: Path) -> dict | None:
    """Memory maps of the 50 m route, water, sea and D8 grids, or None for runs without
    the freshwater-route rule."""
    if "route" not in _RT:
        r = sorted(Path(workdir).glob("route_*.npy"), key=lambda p: p.stat().st_mtime)
        _RT["route"] = None
        if r:
            tag = r[-1].stem.split("_", 1)[1]
            d8, sea = _coarse(Path(workdir))
            _RT.update(route=np.load(r[-1], mmap_mode="r").reshape(-1),
                       water=np.load(Path(workdir) / f"water_{tag}.npy", mmap_mode="r").reshape(-1),
                       d8=np.asarray(d8).reshape(-1), sea=np.asarray(sea).reshape(-1))
    return _RT if _RT["route"] is not None else None


@_gridded
def undrawn_cores(workdir: Path, windows) -> dict:
    """``{window: polygon}`` of the undrawn 50 m water cells in each window's core."""
    rt = route_grids(Path(workdir))
    out: dict = {}
    if rt is None:
        return out
    for tx, ty in windows:
        r0, c0 = GRID_TOPC - (ty * TILE + TILE) // CELL, tx * TILE // CELL
        n = TILE // CELL
        if r0 < 0 or c0 < 0 or r0 + n > GRID_R or c0 + n > GRID_C:
            continue
        idx = ((np.arange(n)[:, None] + r0) * GRID_C + (np.arange(n)[None, :] + c0)).reshape(-1)
        m = _undrawn(rt, idx).reshape(n, n)
        if m.any():
            tr = from_origin(tx * TILE, ty * TILE + TILE, CELL, CELL)
            out[(tx, ty)] = shapely.union_all([shapely.geometry.shape(g) for g, v in features.shapes(
                m.astype(np.uint8), mask=m, transform=tr) if v == 1])
    return out


def _undrawn(rt: dict, idx: np.ndarray) -> np.ndarray:
    """Whether 50 m cells ``idx`` are water that no 50 m watershed draws (sea, or no DEM)."""
    return (rt["water"][idx] != 0) & ((rt["sea"][idx] == 1) | (rt["d8"][idx] == NODATA))


def _routed_mask(key, geom, m: np.ndarray, rt: dict) -> np.ndarray:
    """``m`` (bool, WIN x WIN) plus the window's undrawn water cells whose 50 m route
    enters ``geom`` (a cell whose centre lies in it) before reaching drawn ground or an
    outlet."""
    tx, ty = key
    r0 = GRID_TOPC - (ty * TILE + TILE + MARGIN) // CELL
    c0 = (tx * TILE - MARGIN) // CELL
    rr, cc = np.meshgrid(np.arange(WIN) + r0, np.arange(WIN) + c0, indexing="ij")
    ok = ((rr >= 0) & (rr < GRID_R) & (cc >= 0) & (cc < GRID_C) & ~m).reshape(-1)
    idx = (rr * GRID_C + cc).reshape(-1)[ok]
    und = _undrawn(rt, idx)
    if not und.any():
        return m
    pos = np.flatnonzero(ok)[und]
    cur = idx[und].astype(np.int64)
    res = np.zeros(cur.size, bool)
    act = np.arange(cur.size)
    shapely.prepare(geom)
    for _ in range(ROUTE_MAX_STEPS):
        if act.size == 0:
            break
        r, c = cur // GRID_C, cur % GRID_C
        inside = shapely.contains_xy(geom, c * CELL + CELL / 2, GRID_TOP - r * CELL - CELL / 2)
        res[act[inside]] = True
        d = rt["route"][cur].astype(np.int64)
        go = ~inside & _undrawn(rt, cur) & (d < 8)
        d = d[go]
        nr, nc = r[go] + DROW[d], c[go] + DCOL[d]
        inb = (nr >= 0) & (nr < GRID_R) & (nc >= 0) & (nc < GRID_C)
        act, cur = act[go][inb], (nr * GRID_C + nc)[inb]
    out = m.reshape(-1).copy()
    out[pos] = res
    return out.reshape(WIN, WIN)


@_gridded
def rebase(workdir: Path, outdir: Path) -> int:
    """Re-trace the 50 m watersheds from the 1 m answer at each site and plan the
    stitching pass that redraws them (see above); returns the number of sites changed."""
    from .hydrology import upstream_cells
    from .watersheds import cells_to_polygon

    workdir, outdir = Path(workdir), Path(outdir)
    rdir = workdir / "refine"
    sdir = rdir / "stitch"
    b50 = base50_dir(workdir, outdir)
    with open(rdir / "windows.pkl", "rb") as f:
        prep = pickle.load(f)
    index = set(prep["index"])
    pub = base_layer(workdir, b50)
    sites = gpd.read_parquet(rdir / "sites.parquet")
    k = 1
    while (sdir / f"pass{k}" / "overrides.pkl").exists():
        k += 1
    last = sdir / f"pass{k - 1}"
    if k > 1 and not (last / "done").exists():
        raise RuntimeError(f"{last} has not been run")
    overrides: dict = {}
    if k > 1:
        with open(last / "overrides.pkl", "rb") as f:
            overrides = pickle.load(f)

    # the site's own windows: cores the site polygon reaches
    # only sites whose watershed drains into them directly over land (no estuary or sea path)
    plain = ~_wet(pub)
    own: dict = {}
    for i, g in enumerate(sites.geometry.values):
        if not plain[i]:
            continue
        x0, y0, x1, y1 = g.bounds
        for tx in range(int(x0 // TILE), int(x1 // TILE) + 1):
            for ty in range(int(y0 // TILE), int(y1 // TILE) + 1):
                key = (tx, ty)
                if key in index and g.intersects(shapely.box(tx * TILE, ty * TILE, tx * TILE + TILE, ty * TILE + TILE)):
                    own.setdefault(key, []).append(i)
    # 1 m answer in those windows, as 50 m cells that drain to the site and cells that do not
    drain: dict = {}
    block_cells: dict = {}
    missing: set = set()
    for key, ids in own.items():
        f = rdir / "pieces" / f"{key[0]}_{key[1]}.parquet"
        t = pq.read_table(f, columns=["site", "wkb"]).to_pydict() if f.exists() else {"site": [], "wkb": []}
        got = dict(zip(t["site"], t["wkb"]))
        cells = _core_cells(key)
        for i in ids:
            if i not in got:
                missing.add(i)  # the site's own window was not refined for it
                continue
            g = shapely.from_wkb(got[i])
            fr = _fraction50(g, key).reshape(-1) if not g.is_empty else np.zeros(cells.size)
            drain.setdefault(i, []).append(cells[fr >= 0.5])
            block_cells.setdefault(i, []).append(cells[fr < 0.5])
    d8 = np.load(next(workdir.glob("d8_*.npy")), mmap_mode="r").reshape(-1)
    # re-traced watersheds of these sites never cross water
    water = sorted(workdir.glob("water_*.npy"), key=lambda p: p.stat().st_mtime)
    block = (np.load(water[-1]) if water else np.load(next(workdir.glob("offshore_*.npy"))))
    block = block.reshape(-1).astype(np.uint8)
    visited = np.zeros(GRID_R * GRID_C, np.uint8)
    queue = np.zeros(GRID_R * GRID_C, np.int32)
    grid = _grid()
    new: dict = {}
    for i in sorted(set(drain) - missing):
        seeds = np.concatenate(drain[i])
        cut = np.concatenate(block_cells[i])
        cut = cut[block[cut] == 0]
        block[cut] = 1
        n = upstream_cells(d8, GRID_R, GRID_C, seeds, visited, queue, block) if seeds.size else 0
        block[cut] = 0
        site = sites.geometry.values[i]
        geom = shapely.union(cells_to_polygon(queue[:n], grid), site) if n else site
        a0, a1 = pub.geometry.values[i].area / 1e6, geom.area / 1e6
        if abs(a1 - a0) > max(REBASE_MIN_KM2, REBASE_MIN_FRAC * a0):
            new[i] = shapely.make_valid(geom)
    log.info("rebase: %d sites with own windows, %d without a refined own window, %d re-traced",
             len(drain), len(missing), len(new))
    if not new:
        return 0

    # plan: windows on the edge of a re-traced watershed are redrawn with it as the
    # base; elsewhere its old pieces are dropped (the base itself is then used)
    first = {key: dict(v) for key, v in prep["windows"].items()}
    had: dict = {}
    for f in (rdir / "pieces").glob("*.parquet"):
        key = tuple(map(int, f.stem.split("_")))
        for i in pq.read_table(f, columns=["site"]).column("site").to_pylist():
            if i in new:
                had.setdefault(i, set()).add(key)
    todo: dict = {}
    for i, geom in new.items():
        x0, y0, x1, y1 = geom.buffer(MARGIN).bounds
        cand = {(tx, ty) for tx in range(int(x0 // TILE), int(x1 // TILE) + 1)
                for ty in range(int(y0 // TILE), int(y1 // TILE) + 1) if (tx, ty) in index}
        cand |= had.get(i, set()) | {key for key, v in first.items() if i in v}
        mine = {key for key, ids in own.items() if i in ids}
        for key in cand:
            m = _window_mask(key, geom)
            bits = np.unpackbits(m)[:WIN * WIN]
            if key in mine or 0 < bits.sum() < bits.size:
                todo.setdefault(key, {})[i] = m
            elif key in had.get(i, set()) or i in first.get(key, {}) or i in overrides.get(key, {}):
                overrides.setdefault(key, {})[i] = None  # drop the site here
    for key, v in todo.items():
        overrides.setdefault(key, {}).update(v)
    # stale pieces of re-traced sites in windows not redrawn
    drop: dict = {}
    for i in new:
        for key in had.get(i, set()):
            if i not in todo.get(key, {}):
                drop.setdefault(key, set()).add(i)
    for key, ids in drop.items():
        f = rdir / "pieces" / f"{key[0]}_{key[1]}.parquet"
        t = pq.read_table(f)
        keep = ~np.isin(t.column("site").to_numpy(), list(ids))
        pq.write_table(t.filter(pa.array(keep)), f.with_suffix(".part"))
        os.replace(f.with_suffix(".part"), f)
    # the new base, then the pass
    rb = rdir / "rebase.parquet"
    old = pq.read_table(rb).to_pydict() if rb.exists() else {"site": [], "wkb": []}
    merged = dict(zip(old["site"], old["wkb"]))
    merged.update({i: shapely.to_wkb(g) for i, g in new.items()})
    pq.write_table(pa.table({"site": list(merged), "wkb": list(merged.values())}), rb.with_suffix(".part"))
    os.replace(rb.with_suffix(".part"), rb)
    pdir = sdir / f"pass{k}"
    pdir.mkdir(parents=True, exist_ok=True)
    with open(pdir / "rebased.pkl", "wb") as f:
        pickle.dump(sorted(new), f)
    with open(pdir / "todo.pkl", "wb") as f:
        pickle.dump(sorted(todo), f)
    with open(pdir / "overrides.part", "wb") as f:
        pickle.dump(overrides, f)
    os.replace(pdir / "overrides.part", pdir / "overrides.pkl")
    log.info("rebase: pass %d redraws %d windows; pieces dropped in %d windows", k, len(todo), len(drop))
    return len(new)




# --- carrying the refinement over to a new 50 m run ----------------------------
#
# When the 50 m watersheds change (for example a new rule for estuaries and the
# sea), most boundaries do not move. reseat swaps the new 50 m layers in as the
# base and redraws only the windows where a changed watershed's 50 m membership
# differs from the old base; pieces elsewhere stay valid, or are dropped where
# the window now lies wholly inside or outside the watershed.

class _SiteRaster:
    """A geometry rasterised once on the 50 m grid; window masks are then slices of it."""

    def __init__(self, geom):
        """Rasterise one watershed on the 50 m grid, over its own extent."""
        x0, y0, x1, y1 = geom.bounds
        self.c0 = int(x0 // CELL) - 1
        self.r0 = int((GRID_TOP - y1) // CELL) - 1
        nc = int(x1 // CELL) + 2 - self.c0
        nr = int((GRID_TOP - y0) // CELL) + 2 - self.r0
        tr = from_origin(self.c0 * CELL, GRID_TOP - self.r0 * CELL, CELL, CELL)
        self.a = features.rasterize([(geom, 1)], out_shape=(nr, nc), transform=tr, dtype=np.uint8)

    def window(self, key) -> np.ndarray:
        """The part of the raster under a window, as packed bits."""
        tx, ty = key
        wc0 = (tx * TILE - MARGIN) // CELL
        wr0 = GRID_TOPC - (ty * TILE + TILE + MARGIN) // CELL
        m = np.zeros((WIN, WIN), np.uint8)
        r0, c0 = max(wr0, self.r0), max(wc0, self.c0)
        r1 = min(wr0 + WIN, self.r0 + self.a.shape[0])
        c1 = min(wc0 + WIN, self.c0 + self.a.shape[1])
        if r1 > r0 and c1 > c0:
            m[r0 - wr0:r1 - wr0, c0 - wc0:c1 - wc0] = self.a[r0 - self.r0:r1 - self.r0, c0 - self.c0:c1 - self.c0]
        return np.packbits(m.astype(bool))


def _differs(a, b) -> bool:
    """Whether two geometries differ by more than 1 m2."""
    return shapely.area(shapely.symmetric_difference(a, b)) > 1.0


@_gridded
def reseat(workdir: Path, newdir: Path) -> int:
    """Use the 50 m layers in ``newdir`` as the new base and plan the pass that
    redraws the windows they change; returns the number of sites changed."""
    workdir, newdir = Path(workdir), Path(newdir)
    rdir = workdir / "refine"
    sdir = rdir / "stitch"
    b50 = rdir / "base50"
    prev = rdir / "base50_prev"
    with open(rdir / "windows.pkl", "rb") as f:
        prep = pickle.load(f)
    index = set(prep["index"])
    old = base_layer(workdir, b50)  # what the existing pieces were drawn against
    old50 = load_published(b50)
    new50 = load_published(newdir)
    if len(new50) != len(old50) or (new50.site_code.values != old50.site_code.values).any():
        raise RuntimeError("the new 50 m layers do not hold the same sites in the same order")
    k = 1
    while (sdir / f"pass{k}" / "overrides.pkl").exists():
        k += 1
    overrides: dict = {}
    if k > 1:
        with open(sdir / f"pass{k - 1}" / "overrides.pkl", "rb") as f:
            overrides = pickle.load(f)
    changed = {i: shapely.make_valid(g) for i, (g, g0) in
               enumerate(zip(new50.geometry.values, old50.geometry.values)) if _differs(g, g0)}
    log.info("reseat: %d of %d 50 m watersheds changed", len(changed), len(new50))

    had: dict = {}
    for f in (rdir / "pieces").glob("*.parquet"):
        key = tuple(map(int, f.stem.split("_")))
        for i in pq.read_table(f, columns=["site"]).column("site").to_pylist():
            if i in changed:
                had.setdefault(i, set()).add(key)
    first = {key: dict(v) for key, v in prep["windows"].items()}
    todo: dict = {}
    drop: dict = {}
    for i, geom in changed.items():
        x0, y0, x1, y1 = shapely.union(geom, old.geometry.values[i]).buffer(MARGIN).bounds
        cand = {(tx, ty) for tx in range(int(x0 // TILE), int(x1 // TILE) + 1)
                for ty in range(int(y0 // TILE), int(y1 // TILE) + 1) if (tx, ty) in index}
        cand |= had.get(i, set()) | {key for key, v in first.items() if i in v}
        rn, ro = _SiteRaster(geom), _SiteRaster(old.geometry.values[i])
        for key in cand:
            m = rn.window(key)
            bits = np.unpackbits(m)[:WIN * WIN]
            mixed = 0 < bits.sum() < bits.size
            same = np.array_equal(m, ro.window(key))
            if mixed and not (same and key in had.get(i, set())):
                todo.setdefault(key, {})[i] = m
            elif not mixed and (key in had.get(i, set()) or i in first.get(key, {})
                                or i in overrides.get(key, {})):
                overrides.setdefault(key, {})[i] = None  # wholly in or out: the base is used
                if key in had.get(i, set()):
                    drop.setdefault(key, set()).add(i)
    for key, v in todo.items():
        overrides.setdefault(key, {}).update(v)
    for key, ids in drop.items():
        f = rdir / "pieces" / f"{key[0]}_{key[1]}.parquet"
        t = pq.read_table(f)
        keep = ~np.isin(t.column("site").to_numpy(), list(ids))
        pq.write_table(t.filter(pa.array(keep)), f.with_suffix(".part"))
        os.replace(f.with_suffix(".part"), f)
    # the new base: the new layers, with the changed sites' geometries replacing any
    # re-traced ones (unchanged sites keep theirs)
    if not prev.exists():
        shutil.copytree(b50, prev)
    for src in sorted(Path(newdir).glob("*_watersheds.parquet")):
        shutil.copy2(src, b50 / src.name)
    rb = rdir / "rebase.parquet"
    cur = pq.read_table(rb).to_pydict() if rb.exists() else {"site": [], "wkb": []}
    merged = dict(zip(cur["site"], cur["wkb"]))
    for i in changed:
        merged.pop(i, None)
    pq.write_table(pa.table({"site": pa.array(list(merged), pa.int64()),
                             "wkb": pa.array(list(merged.values()), pa.binary())}), rb.with_suffix(".part"))
    os.replace(rb.with_suffix(".part"), rb)
    pdir = sdir / f"pass{k}"
    pdir.mkdir(parents=True, exist_ok=True)
    with open(pdir / "rebased.pkl", "wb") as f:
        pickle.dump(sorted(changed), f)
    with open(pdir / "todo.pkl", "wb") as f:
        pickle.dump(sorted(todo), f)
    with open(pdir / "overrides.part", "wb") as f:
        pickle.dump(overrides, f)
    os.replace(pdir / "overrides.part", pdir / "overrides.pkl")
    log.info("reseat: pass %d redraws %d windows; pieces dropped in %d windows", k, len(todo), len(drop))
    return len(changed)


@_gridded
def run_pass(workdir: Path, outdir: Path, workers: int = 4, pause: float = 2.0,
             max_cached: int = 400) -> None:
    """Run the latest planned stitching pass, if not already done (no new pass is planned)."""
    sdir = Path(workdir) / "refine" / "stitch"
    k = 1
    while (sdir / f"pass{k + 1}" / "overrides.pkl").exists():
        k += 1
    pdir = sdir / f"pass{k}"
    if (pdir / "done").exists():
        log.info("pass %d already done", k)
        return
    with open(pdir / "todo.pkl", "rb") as f:
        todo_keys = pickle.load(f)
    run(workdir, outdir, workers, pause, max_cached, only=todo_keys, overrides=pdir / "overrides.pkl",
        done_dir=pdir)
    (pdir / "done").touch()

# --- exact joins across windows ------------------------------------------------
#
# Stitching passes hand 50 m margins from window to window, so a change crosses one
# tile edge per pass, and two windows can keep each other's mistaken area alive.
# Instead, exact_window labels every core cell from its own 1 m path until the path
# leaves the core, and records the cell where it leaves; that cell lies on the outer
# ring of a neighbouring core.  join_exact then follows these exits from window to
# window, so each cell's sites come from its whole 1 m path, whatever the tiles.
# Exits into windows outside the plan take the site's base (50 m) membership there.

EXACT_PASSES = 3


def _exact_tag(rdir: Path) -> int:
    """The number of the next exact plan."""
    k = 1
    while (rdir / "exact" / f"plan{k}.pkl").exists():
        k += 1
    return k


@_gridded
def plan_exact(workdir: Path, outdir: Path, workers: int = 4, sites=None) -> int:
    """Plan an exact pass for every watershed with seams (or ``sites``): all windows it
    has 1 m pieces in, and the windows on both sides of each seam.  Returns the tag."""
    workdir, outdir = Path(workdir), Path(outdir)
    rdir = workdir / "refine"
    (rdir / "exact").mkdir(exist_ok=True)
    b50 = base50_dir(workdir, outdir)
    with open(rdir / "windows.pkl", "rb") as f:
        index = set(pickle.load(f)["index"])
    p50 = base_layer(workdir, b50)
    tag = _exact_tag(rdir)
    rt = route_grids(workdir)
    g = assemble(workdir, b50, workers, simplify=STITCH_SIMPLIFY_M, only=set(sites) if sites is not None else None)
    seams = seam_windows(g, p50, index, workers)
    del g
    gc.collect()
    want: dict = {}
    for key, ids in seams.items():
        for i in ids:
            if sites is None or i in sites:
                want.setdefault(i, set()).add(key)
    if tag > 1:  # later passes: only the windows a site does not have yet
        prev = _exact_done(rdir)
        want = {i: {k for k in keys if (k, i) not in prev} for i, keys in want.items()}
        if sites is not None:  # away from the site, share the paths other sites' passes stored
            away = _away(rdir, want)
            left = _borrow(rdir, tag, away, workers)
            for k in set(away) - set(left):
                for i in away[k]:
                    want[i].discard(k)
            log.info("exact pass %d: %d windows share stored paths", tag, len(away) - len(left))
        want = {i: keys for i, keys in want.items() if keys}
    else:
        for f in (rdir / "pieces").glob("*.parquet"):
            key = tuple(map(int, f.stem.split("_")))
            for i in pq.read_table(f, columns=["site"]).column("site").to_pylist():
                if i in want:
                    want[i].add(key)
    windows: dict = {}
    for i, keys in want.items():
        geom = p50.geometry.values[i]
        for key in keys & index:
            e = windows.setdefault(key, {"sites": [], "masks": []})
            e["sites"].append(int(i))
            e["masks"].append(_window_mask(key, geom, rt))
    log.info("exact pass %d: %d watersheds with seams, %d windows, %d site-windows", tag, len(want),
             len(windows), sum(len(v["sites"]) for v in windows.values()))
    with open(rdir / "exact" / f"plan{tag}.part", "wb") as f:
        pickle.dump({"tag": tag, "windows": windows}, f)
    os.replace(rdir / "exact" / f"plan{tag}.part", rdir / "exact" / f"plan{tag}.pkl")
    return tag


def _load_exact(f: Path) -> dict:
    """``sites``, ``out`` and ``exit`` of an exact labelling.  One written by
    :func:`_borrow` holds no arrays but the name of the labelling (of other sites) whose
    paths it shares: where a path leaves the window does not depend on the site, and the
    path meets none of these sites on the way."""
    z = np.load(f)
    if "ref" not in z:
        return {k: z[k] for k in ("sites", "out", "exit")}
    ex = np.load(Path(f).with_name(str(z["ref"])))["exit"]
    return {"sites": z["sites"], "out": np.zeros(ex.shape, np.uint64), "exit": ex}


def _all_leave(f: Path) -> bool:
    """Whether every 1 m path stored in a labelling leaves its window, so that other sites can use the paths too
    (see :func:`_borrow`)."""
    return bool((np.load(f)["exit"] >= 0).all())


def _borrow(rdir: Path, tag: int, wanted: dict, workers: int = 4) -> dict:
    """Give the sites of ``wanted`` (``{window: sites}``) the stored paths of the window's
    latest labelling, where every path leaves the window (one that ends inside, at a gap or
    the sea, takes the 50 m answer of its own site).  Returns what could not be borrowed."""
    latest: dict = {}
    for f in (rdir / "exact").glob("*_*_*_*.npz"):
        tx, ty, k, g = map(int, f.stem.split("_"))
        if (tx, ty) in wanted and (k, -g) > latest.get((tx, ty), ((0, 0), None))[0] and "exit" in np.load(f):
            latest[(tx, ty)] = ((k, -g), f)
    keys = sorted(latest)
    with ProcessPoolExecutor(workers) as ex:
        ok = {k for k, v in zip(keys, ex.map(_all_leave, [latest[k][1] for k in keys], chunksize=8)) if v}
    for k in ok:
        ids = sorted(wanted[k])
        for g in range(0, len(ids), 64):
            np.savez(rdir / "exact" / f"{k[0]}_{k[1]}_{tag}_{900 + g // 64}.npz",
                     sites=np.asarray(ids[g:g + 64]), ref=np.asarray(latest[k][1].name))
    return {k: v for k, v in wanted.items() if k not in ok}


def _away(rdir: Path, want: dict) -> dict:
    """``{window: sites}`` of ``want`` (``{site: windows}``) where neither the site nor a
    river that floods it comes near the window, so its labelling can be borrowed."""
    geoms = gpd.read_parquet(Path(rdir) / "sites.parquet").geometry.values
    beside = _floodplain_rivers(rdir)
    out: dict = {}
    for i, keys in want.items():
        own = [geoms[i], *beside.get(i, ())]
        for g in own:
            shapely.prepare(g)
        for k in keys:
            box = shapely.box(k[0] * TILE, k[1] * TILE, k[0] * TILE + TILE, k[1] * TILE + TILE)
            if not any(shapely.dwithin(g, box, MARGIN) for g in own):
                out.setdefault(k, set()).add(i)
    return out


def _exact_done(rdir: Path) -> dict:
    """``{(window, site): npz path}`` of the latest exact labelling of each pair."""
    out: dict = {}
    for f in sorted((rdir / "exact").glob("*_*_*_*.npz"), key=lambda p: int(p.stem.split("_")[2])):
        tx, ty, _, _ = map(int, f.stem.split("_"))
        for i in np.load(f)["sites"]:
            out[((tx, ty), int(i))] = f
    return out


@_gridded
def rebase_exact(workdir: Path, outdir: Path, sites) -> dict:
    """Re-trace the 50 m base of ``sites`` from their joined 1 m answer (see rebase):
    upstream on the 50 m flow grid from the 50 m cells that the 1 m pieces assign to the
    site (at least half the cell), never entering cells of those windows that they do
    not.  Unlike rebase, every window with 1 m pieces counts, not only the site's own.
    Updates ``rebase.parquet`` and returns ``{site: new geometry}`` for the sites whose
    base changed."""
    from .hydrology import upstream_cells
    from .watersheds import cells_to_polygon

    workdir, outdir = Path(workdir), Path(outdir)
    rdir = workdir / "refine"
    pub = base_layer(workdir, base50_dir(workdir, outdir))
    site_geoms = gpd.read_parquet(rdir / "sites.parquet").geometry.values
    want = set(int(i) for i in sites)
    parts: dict = {}
    for f in (rdir / "pieces").glob("*.parquet"):
        key = tuple(map(int, f.stem.split("_")))
        t = pq.read_table(f, columns=["site", "wkb"]).to_pydict()
        for i, w in zip(t["site"], t["wkb"]):
            if i in want:
                parts.setdefault(i, ([], []))
                parts[i][0].append(key)
                parts[i][1].append(w)
    d8 = np.load(next(workdir.glob("d8_*.npy")), mmap_mode="r").reshape(-1)
    water = _water50(workdir)
    block = (np.asarray(water).reshape(-1) != 0).astype(np.uint8) if water is not None else np.zeros(d8.size, np.uint8)
    visited = np.zeros(GRID_R * GRID_C, np.uint8)
    queue = np.zeros(GRID_R * GRID_C, np.int32)
    grid = _grid()
    _A.update(p50=pub.geometry.values, sites=site_geoms, parts=parts, simplify=0.0, fallback=False)
    new: dict = {}
    for i in sorted(parts):
        _, wkb, _, _ = _assemble_site(i)
        g = shapely.from_wkb(wkb)
        seeds, cut = [], []
        for key in set(parts[i][0]):
            fr = _fraction50(g, key).reshape(-1)
            cells = _core_cells(key)
            seeds.append(cells[fr >= 0.5])
            cut.append(cells[fr < 0.5])
        seeds, cut = np.concatenate(seeds), np.concatenate(cut)
        cut = cut[block[cut] == 0]
        block[cut] = 1
        n = upstream_cells(d8, GRID_R, GRID_C, seeds, visited, queue, block) if seeds.size else 0
        block[cut] = 0
        geom = shapely.make_valid(shapely.union(cells_to_polygon(queue[:n], grid), site_geoms[i])
                                  if n else site_geoms[i])
        a0, a1 = pub.geometry.values[i].area / 1e6, geom.area / 1e6
        if abs(a1 - a0) > max(REBASE_MIN_KM2, REBASE_MIN_FRAC * a0):
            new[i] = geom
            log.info("rebase: %s %.1f -> %.1f km2", pub.site_name.values[i], a0, a1)
    _A.clear()
    if new:
        rb = rdir / "rebase.parquet"
        old = pq.read_table(rb).to_pydict() if rb.exists() else {"site": [], "wkb": []}
        merged = dict(zip(old["site"], old["wkb"]))
        merged.update({i: shapely.to_wkb(g) for i, g in new.items()})
        pq.write_table(pa.table({"site": pa.array(list(merged), pa.int64()),
                                 "wkb": pa.array(list(merged.values()), pa.binary())}), rb.with_suffix(".part"))
        os.replace(rb.with_suffix(".part"), rb)
    log.info("rebase: %d of %d sites re-traced", len(new), len(parts))
    return new


@_gridded
def plan_exact_sites(workdir: Path, outdir: Path, entries: dict) -> int:
    """Write an exact plan for given ``{window: {site, ...}}`` (masks from the current
    base); returns its tag."""
    rdir = Path(workdir) / "refine"
    (rdir / "exact").mkdir(exist_ok=True)
    with open(rdir / "windows.pkl", "rb") as f:
        index = set(pickle.load(f)["index"])
    p50 = base_layer(Path(workdir), base50_dir(Path(workdir), Path(outdir))).geometry.values
    rt = route_grids(Path(workdir))
    tag = _exact_tag(rdir)
    windows: dict = {}
    for key, ids in entries.items():
        if key not in index:
            continue
        e = windows.setdefault(key, {"sites": [], "masks": []})
        for i in sorted(ids):
            e["sites"].append(int(i))
            e["masks"].append(_window_mask(key, p50[i], rt))
    log.info("exact pass %d: %d sites, %d windows, %d site-windows", tag,
             len({i for v in entries.values() for i in v}), len(windows),
             sum(len(v["sites"]) for v in windows.values()))
    with open(rdir / "exact" / f"plan{tag}.part", "wb") as f:
        pickle.dump({"tag": tag, "windows": windows}, f)
    os.replace(rdir / "exact" / f"plan{tag}.part", rdir / "exact" / f"plan{tag}.pkl")
    return tag





BORROW_M = 1000.0  # m: windows this close to a boundary are joined too where paths can be borrowed


@_gridded
def plan_floodplain(workdir: Path, outdir: Path, workers: int = 4) -> int:
    """Add the catchments of the rivers that flood floodplain sites from beside them
    (:mod:`.floodplain`) and plan their 1 m boundaries; returns the exact pass's tag.

    Each site's 50 m base gains the 50 m catchment of its stretches of river.  Windows that
    touch the site or those stretches are labelled anew, with the river as a seed.  The
    others along the new boundary share the stored paths of other sites' labellings
    (:func:`_borrow`), and only those that cannot are labelled."""
    from .hydrology import upstream_cells
    from .watersheds import cells_to_polygon

    workdir, outdir = Path(workdir), Path(outdir)
    rdir = workdir / "refine"
    (rdir / "exact").mkdir(exist_ok=True)
    beside = _floodplain_rivers(rdir)
    with open(rdir / "windows.pkl", "rb") as f:
        index = set(pickle.load(f)["index"])
    p50 = base_layer(workdir, base50_dir(workdir, outdir)).geometry.values.copy()
    sites = gpd.read_parquet(rdir / "sites.parquet").geometry.values
    d8, sea = (np.asarray(a).reshape(-1) for a in _coarse(workdir))
    rt = route_grids(workdir)  # down through tidal reaches, never up them (step 7)
    route = rt["route"] if rt is not None else d8
    block, visited, queue = np.zeros(d8.size, np.uint8), np.zeros(d8.size, np.uint8), np.zeros(d8.size, np.int32)
    grid = _grid()
    for i, lines in beside.items():
        xy = np.concatenate([shapely.get_coordinates(shapely.segmentize(g, 10.0)) for g in lines])
        r, c = GRID_TOPC - 1 - (xy[:, 1] // CELL).astype(np.int64), (xy[:, 0] // CELL).astype(np.int64)
        ok = (r >= 0) & (r < GRID_R) & (c >= 0) & (c < GRID_C)
        n = upstream_cells(route, GRID_R, GRID_C, np.unique(r[ok] * GRID_C + c[ok]), visited, queue, block)
        cells = queue[:n].astype(np.int64)
        cells = cells[(sea[cells] == 0) & (d8[cells] != NODATA)]  # open sea is never drawn
        old = p50[i].area / 1e6
        if cells.size:
            p50[i] = shapely.make_valid(shapely.union(p50[i], cells_to_polygon(cells, grid)))
        log.info("floodplain: site %d %.1f -> %.1f km2", i, old, p50[i].area / 1e6)
    rb = rdir / "rebase.parquet"
    old = pq.read_table(rb).to_pydict() if rb.exists() else {"site": [], "wkb": []}
    base = dict(zip(old["site"], old["wkb"]))
    base.update({i: shapely.to_wkb(p50[i]) for i in beside})
    pq.write_table(pa.table({"site": pa.array(list(base), pa.int64()),
                             "wkb": pa.array(list(base.values()), pa.binary())}), rb.with_suffix(".part"))
    os.replace(rb.with_suffix(".part"), rb)

    keys = sorted(index)
    tree = shapely.STRtree(shapely.box(*np.array([(x * TILE, y * TILE, x * TILE + TILE, y * TILE + TILE)
                                                  for x, y in keys]).T))
    near = lambda g, d: {keys[k] for k in tree.query(g, predicate="dwithin", distance=d)}  # noqa: E731
    label: dict = {}
    share: dict = {}
    spare: dict = {}
    for i, lines in beside.items():
        line = shapely.boundary(p50[i])
        own = near(sites[i], MARGIN) | near(shapely.union_all(lines), MARGIN)
        edge = near(line, 0)
        for k in own:
            label.setdefault(k, set()).add(i)
        for k in edge - own:
            share.setdefault(k, set()).add(i)
        for k in near(line, BORROW_M) - edge - own:
            spare.setdefault(k, set()).add(i)
    for f in (rdir / "pieces").glob("*.parquet"):  # and wherever a site has 1 m pieces already
        k = tuple(map(int, f.stem.split("_")))
        for i in set(pq.read_table(f, columns=["site"]).column("site").to_pylist()) & set(beside):
            if i not in label.get(k, ()):
                share.setdefault(k, set()).add(i)
    tag = _exact_tag(rdir)
    wanted = {k: share.get(k, set()) | spare.get(k, set()) for k in set(share) | set(spare)}
    left = _borrow(rdir, tag, wanted, workers)
    for k in left:
        for i in share.get(k, ()):
            label.setdefault(k, set()).add(i)
    log.info("floodplain: %d sites, %d windows share stored paths, %d to label", len(beside),
             len(wanted) - len(left), len(label))
    return plan_exact_sites(workdir, outdir, label)


@_gridded
def plan_coverage(workdir: Path, outdir: Path, extra_keys=(), source_dir: Path | None = None,
                  every: bool = False, own: bool = False) -> int:
    """Plan an exact pass over windows that the EA LIDAR Composite DTM does not cover
    (Wales, Scotland) and over ``extra_keys`` (windows with gaps in it).

    Each such window, and each of its neighbours (whose tiles give its margin), gets the
    sources of :func:`dtm_sources.tile_sources` after the composite, so that a tile is
    read from the composite first and its gaps filled from the others.  The plan lists,
    for each window, every site whose 50 m boundary crosses its core.  Updates the window
    index in ``windows.pkl`` (the original is kept as ``windows_ea.pkl``); returns the
    exact pass's tag.

    ``every`` plans every window a 50 m boundary crosses, composite or not, and ``own``
    adds, for each site, the windows its polygon reaches (on land): the first pass of a
    new region (see :func:`plan_start`)."""
    from . import dtm_sources

    workdir, outdir = Path(workdir), Path(outdir)
    rdir = workdir / "refine"
    path = rdir / "windows.pkl"
    orig = rdir / "windows_ea.pkl"
    if not orig.exists():
        shutil.copy2(path, orig)
    with open(orig, "rb") as f:
        prep = pickle.load(f)
    ea = prep["index"]
    b50 = base50_dir(workdir, outdir)
    p50 = base_layer(workdir, b50).geometry.values
    lines = shapely.boundary(p50)
    x0, y0, x1, y1 = shapely.total_bounds(lines)
    keys = [(tx, ty) for tx in range(int(x0 // TILE), int(x1 // TILE) + 1)
            for ty in range(int(y0 // TILE), int(y1 // TILE) + 1)]
    boxes = shapely.box(*np.array([(tx * TILE, ty * TILE, tx * TILE + TILE, ty * TILE + TILE)
                                   for tx, ty in keys]).T)
    tree = shapely.STRtree(lines)
    bi, li = tree.query(boxes, predicate="intersects")
    extra = set(map(tuple, extra_keys))
    entries: dict = {}
    for b, i in zip(bi, li):
        k = keys[b]
        if every or k not in ea or k in extra:
            entries.setdefault(k, set()).add(int(i))
    if own:
        sites = gpd.read_parquet(rdir / "sites.parquet").geometry.values
        for i, g in enumerate(sites):
            if g is None or g.is_empty:
                continue
            x0, y0, x1, y1 = g.bounds
            for tx in range(int(x0 // TILE), int(x1 // TILE) + 1):
                for ty in range(int(y0 // TILE), int(y1 // TILE) + 1):
                    box = shapely.box(tx * TILE, ty * TILE, tx * TILE + TILE, ty * TILE + TILE)
                    if g.intersects(box) and _tile_land(workdir, (tx, ty)).any():
                        entries.setdefault((tx, ty), set()).add(i)
    near = {(k[0] + dx, k[1] + dy) for k in entries for dx in (-1, 0, 1) for dy in (-1, 0, 1)}
    src = dtm_sources.tile_sources(near, source_dir or workdir / "dtm_sources", rdir / "tiles", tile_origin)
    index = dict(ea)
    for k in near:
        items = []
        if k in ea:
            if not src.get(k):
                continue
            items.append(("ea_composite.zip", ea[k], (k[0] * TILE, k[1] * TILE, k[0] * TILE + TILE, k[1] * TILE + TILE)))
        items += src.get(k, [])
        if items:
            index[k] = items
    entries = {k: v for k, v in entries.items() if k in index}
    log.info("coverage: %d windows (%d without the composite), %d tiles with extra sources",
             len(entries), sum(k not in ea for k in entries), sum(not isinstance(v, str) for v in index.values()))
    prep["index"] = index
    with open(rdir / "windows.part", "wb") as f:
        pickle.dump(prep, f)
    os.replace(rdir / "windows.part", path)
    return plan_exact_sites(workdir, outdir, entries)

@_gridded
def plan_start(workdir: Path, outdir: Path, pause: float = 2.0) -> int:
    """First exact pass of a region's run (Wales, Scotland), with every correction made in
    England's passes built in: each window that a 50 m boundary crosses or a site polygon
    reaches is labelled from full 1 m flow paths for every such site, from the multi-source
    DTM (:func:`plan_coverage`), with gap and sea ends taking the 50 m answer, undrawn water
    its routed membership, and culverts, bridges and road crossings opened.  Returns the
    pass's tag."""
    workdir, outdir = Path(workdir), Path(outdir)
    prepare(workdir, base50_dir(workdir, outdir), Downloads(workdir / "refine" / "tiles", pause=pause))
    return plan_coverage(workdir, outdir, every=True, own=True)


@_gridded
def plan_rebase(workdir: Path, outdir: Path) -> int:
    """Re-trace each site's 50 m base from the joined 1 m answer in its own windows, and plan
    the windows where a re-traced base is mixed and the site has no labelling yet.

    As in :func:`rebase`: at 1 m a river counts as entering a site only if its mapped
    channel runs inside the polygon, so many riverside sites lose the river basin that the
    50 m model gave them (and some gain one).  A path from far up that basin reaches the
    site's windows only through windows not labelled for the site, which answer from the
    50 m base, so the base is re-traced: upstream on the 50 m grid from the cells of the
    site's own windows (those its polygon reaches) that the 1 m answer assigns to it (at least
    half the cell), not entering the cells there that it does not, nor water.  Sites with a
    route through estuaries, coastal waters or the sea (:func:`_wet`) keep their base.  The sites to join
    afterwards are saved in ``exact/followup<tag>.pkl``.  Returns the plan's tag."""
    from .hydrology import upstream_cells
    from .watersheds import cells_to_polygon

    workdir, outdir = Path(workdir), Path(outdir)
    rdir = workdir / "refine"
    b50 = base50_dir(workdir, outdir)
    pub = base_layer(workdir, b50)
    sites = gpd.read_parquet(rdir / "sites.parquet").geometry.values
    lat = _exact_done(rdir)
    with open(rdir / "windows.pkl", "rb") as f:
        index = set(pickle.load(f)["index"])
    plain = ~_wet(pub) & (pub.watershed_cells.values > 0)
    own: dict = {}
    for i, g in enumerate(sites):
        if not plain[i] or g is None or g.is_empty:
            continue
        x0, y0, x1, y1 = g.bounds
        keys = [(tx, ty) for tx in range(int(x0 // TILE), int(x1 // TILE) + 1)
                for ty in range(int(y0 // TILE), int(y1 // TILE) + 1)
                if g.intersects(shapely.box(tx * TILE, ty * TILE, tx * TILE + TILE, ty * TILE + TILE))
                and _tile_land(workdir, (tx, ty)).any()]
        if keys and all((k, i) in lat for k in keys):
            for k in keys:
                own.setdefault(k, []).append(i)
    drain: dict = {}
    cut_cells: dict = {}
    for key, ids in own.items():
        f = rdir / "pieces" / f"{key[0]}_{key[1]}.parquet"
        t = pq.read_table(f, columns=["site", "wkb"]).to_pydict() if f.exists() else {"site": [], "wkb": []}
        got = dict(zip(t["site"], t["wkb"]))
        cells = _core_cells(key)
        for i in ids:
            g = shapely.from_wkb(got[i]) if i in got else shapely.Polygon()
            fr = _fraction50(g, key).reshape(-1) if not g.is_empty else np.zeros(cells.size)
            drain.setdefault(i, []).append(cells[fr >= 0.5])
            cut_cells.setdefault(i, []).append(cells[fr < 0.5])
    d8 = np.load(next(workdir.glob("d8_*.npy")), mmap_mode="r").reshape(-1)
    water = _water50(workdir)
    block = ((np.asarray(water).reshape(-1) != 0).astype(np.uint8) if water is not None
             else np.zeros(d8.size, np.uint8))
    visited = np.zeros(GRID_R * GRID_C, np.uint8)
    queue = np.zeros(GRID_R * GRID_C, np.int32)
    grid = _grid()
    new: dict = {}
    for i in sorted(drain):
        seeds = np.concatenate(drain[i])
        cut = np.concatenate(cut_cells[i])
        cut = cut[block[cut] == 0]
        block[cut] = 1
        n = upstream_cells(d8, GRID_R, GRID_C, seeds, visited, queue, block) if seeds.size else 0
        block[cut] = 0
        geom = shapely.make_valid(shapely.union(cells_to_polygon(queue[:n], grid), sites[i])
                                  if n else sites[i])
        a0, a1 = pub.geometry.values[i].area / 1e6, geom.area / 1e6
        if abs(a1 - a0) > max(REBASE_MIN_KM2, REBASE_MIN_FRAC * a0):
            new[i] = geom
            log.info("rebase: %s %.1f -> %.1f km2", pub.site_name.values[i], a0, a1)
    log.info("rebase: %d sites with labelled own windows, %d re-traced", len(drain), len(new))
    if new:
        rb = rdir / "rebase.parquet"
        old = pq.read_table(rb).to_pydict() if rb.exists() else {"site": [], "wkb": []}
        merged = dict(zip(old["site"], old["wkb"]))
        merged.update({i: shapely.to_wkb(g) for i, g in new.items()})
        pq.write_table(pa.table({"site": pa.array(list(merged), pa.int64()),
                                 "wkb": pa.array(list(merged.values()), pa.binary())}), rb.with_suffix(".part"))
        os.replace(rb.with_suffix(".part"), rb)
    entries: dict = {}
    for i, geom in new.items():
        x0, y0, x1, y1 = geom.buffer(MARGIN).bounds
        ras = _SiteRaster(geom)
        for tx in range(int(x0 // TILE), int(x1 // TILE) + 1):
            for ty in range(int(y0 // TILE), int(y1 // TILE) + 1):
                key = (tx, ty)
                if key not in index or (key, i) in lat:
                    continue
                bits = np.unpackbits(ras.window(key))[:WIN * WIN]
                if 0 < bits.sum() < bits.size:
                    entries.setdefault(key, set()).add(i)
    tag = plan_exact_sites(workdir, outdir, entries)
    with open(rdir / "exact" / f"followup{tag}.pkl", "wb") as f:
        pickle.dump(sorted(new), f)
    return tag


@_gridded
def extend_index(workdir: Path, outdir: Path, source_dir: Path | None = None, squares=None) -> int:
    """Give DTM sources to every window inside a 50 m watershed that has none yet.

    :func:`plan_coverage` indexes only the windows a 50 m boundary crosses (and their
    neighbours); where the 1 m boundary moves further, :func:`plan_exact` can only
    follow it into indexed windows.  Entries cost nothing until a plan uses them.
    Returns the number of windows added."""
    from . import dtm_sources

    workdir, outdir = Path(workdir), Path(outdir)
    rdir = workdir / "refine"
    path = rdir / "windows.pkl"
    with open(path, "rb") as f:
        prep = pickle.load(f)
    index = prep["index"]
    p50 = base_layer(workdir, base50_dir(workdir, outdir)).geometry.values
    x0, y0, x1, y1 = shapely.total_bounds(p50)
    keys = [(tx, ty) for tx in range(int(x0 // TILE), int(x1 // TILE) + 1)
            for ty in range(int(y0 // TILE), int(y1 // TILE) + 1) if (tx, ty) not in index]
    boxes = shapely.box(*np.array([(tx * TILE, ty * TILE, tx * TILE + TILE, ty * TILE + TILE)
                                   for tx, ty in keys]).T)
    hit = np.unique(shapely.STRtree(p50).query(boxes, predicate="intersects")[0])
    want = {keys[b] for b in hit}
    src = dtm_sources.tile_sources(want, source_dir or workdir / "dtm_sources", rdir / "tiles",
                                   tile_origin, squares=squares)
    added = {k: v for k, v in src.items() if v}
    index.update(added)
    log.info("index: %d windows inside watersheds had no entry, %d now have sources", len(want), len(added))
    with open(rdir / "windows.part", "wb") as f:
        pickle.dump(prep, f)
    os.replace(rdir / "windows.part", path)
    return len(added)


@_gridded
def plan_followup(workdir: Path, outdir: Path) -> int:
    """Plan the follow-up exact pass for watersheds that kept a 50 m boundary.

    Reads ``lidar_1m`` from the assembled layers in ``outdir``. Estuary, coastal and
    ``via_sea`` sites have every window they have 1 m labellings in and that holds 50 m
    water relabelled (tidal and sea cells take the 50 m answer there, see
    :func:`exact_window`); the others first have their 50 m base re-traced from the
    joined 1 m answer (:func:`rebase_exact`), then the windows where the new base is
    mixed and that were not labelled for them.  Sites with no land are skipped.  The
    sites to join afterwards are saved in ``exact/followup{tag}.pkl``; returns the tag.
    """
    workdir, outdir = Path(workdir), Path(outdir)
    rdir = workdir / "refine"
    b50 = base50_dir(workdir, outdir)
    bl = base_layer(workdir, b50).reset_index(drop=True)
    pub = pd.concat([pd.read_parquet(outdir / f"{layer}_watersheds.parquet",
                                     columns=["site_code", "lidar_1m", "via_sea"]).assign(layer=layer)
                     for layer in bl.layer.unique()], ignore_index=True)
    m = bl[["layer", "site_code"]].merge(pub, on=["layer", "site_code"], how="left", validate="one_to_one")
    lid = m.lidar_1m.fillna(True).astype(bool).values
    wet = m.via_sea.fillna(False).astype(bool).values | _wet(bl)
    land = bl.watershed_cells.values > 0
    a = {int(i) for i in np.flatnonzero(~lid & wet & land)}
    b = [int(i) for i in np.flatnonzero(~lid & ~wet & land)]
    log.info("follow-up: %d estuary and coastal sites, %d inland sites", len(a), len(b))
    reb = set(rebase_exact(workdir, b50, b))
    lat = _exact_done(rdir)
    water = _water50(workdir)
    k = TILE // CELL

    def haswater(key):
        """Whether a tile has tidal water on the 50 m grid."""
        if water is None:
            return False
        tx, ty = key
        r0 = GRID_TOPC - (ty + 1) * k
        if r0 < 0 or r0 + k > GRID_R or (tx + 1) * k > GRID_C:
            return False
        return bool(np.asarray(water[r0:r0 + k, tx * k:(tx + 1) * k]).any())

    bywin: dict = {}
    for (key, i) in lat:
        bywin.setdefault(key, set()).add(i)
    entries = {key: set(ids) for key, ids in bywin.items() if ids & a and haswater(key)}
    p50 = base_layer(workdir, b50).geometry.values
    with open(rdir / "windows.pkl", "rb") as f:
        index = set(pickle.load(f)["index"])
    for i in reb:
        x0, y0, x1, y1 = p50[i].buffer(MARGIN).bounds
        ras = _SiteRaster(p50[i])
        for tx in range(int(x0 // TILE), int(x1 // TILE) + 1):
            for ty in range(int(y0 // TILE), int(y1 // TILE) + 1):
                key = (tx, ty)
                if key not in index or (key, i) in lat:
                    continue
                bits = np.unpackbits(ras.window(key))[:WIN * WIN]
                if 0 < bits.sum() < bits.size:
                    entries.setdefault(key, set()).add(i)
    tag = plan_exact_sites(workdir, outdir, entries)
    only = sorted({i for v in entries.values() for i in v} | reb)
    with open(rdir / "exact" / f"followup{tag}.pkl", "wb") as f:
        pickle.dump(only, f)
    return tag


def _latest_only(workdir: Path):
    """Sites of the latest follow-up or later exact plan, to restrict a join to."""
    ed = Path(workdir) / "refine" / "exact"
    tag = _exact_tag(Path(workdir) / "refine") - 1
    f = ed / f"followup{tag}.pkl"
    if f.exists():
        with open(f, "rb") as fh:
            return set(pickle.load(fh))
    with open(ed / f"plan{tag}.pkl", "rb") as fh:
        return {i for v in pickle.load(fh)["windows"].values() for i in v["sites"]}


@_gridded
def run_exact(workdir: Path, outdir: Path, workers: int = 3, pause: float = 2.0,
              max_cached: int = 400) -> None:
    """Run the latest exact plan (resumable)."""
    rdir = Path(workdir) / "refine"
    tag = _exact_tag(rdir) - 1
    plan = rdir / "exact" / f"plan{tag}.pkl"
    run(workdir, outdir, workers, pause, max_cached, done_dir=rdir / "exact" / f"done{tag}", exact=plan)


def _ring(a: np.ndarray) -> np.ndarray:
    """Outer ring of a core array: top row, bottom row, left column, right column."""
    return np.concatenate([a[0], a[-1], a[:, 0], a[:, -1]])


def _ring_pos(r, c):
    """Position on :func:`_ring` of core cell(s) ``(r, c)`` lying on the outer ring."""
    n = TILE
    r, c = np.asarray(r), np.asarray(c)
    return np.where(r == 0, c, np.where(r == n - 1, n + c, np.where(c == 0, 2 * n + r, 3 * n + r)))


MAX_HOPS = 64


def member_codes(i: int, codes: np.ndarray, rings: dict, base_member) -> np.ndarray:
    """Whether the 1 m path from each exit cell (global codes) reaches site ``i``.

    ``rings`` maps ``(window, site)`` to ``(out, exit, bit)`` arrays over that window's core
    ring (see :func:`_ring`); ``base_member(i, x, y)`` (vectorised) gives the membership in
    windows not joined for the site.  A path is followed from ring to ring; one that has
    not ended after :data:`MAX_HOPS` windows (window-local routing can loop across an
    edge) takes the base membership of the cell it has reached.
    """
    codes = np.asarray(codes, np.int64)
    res = np.zeros(codes.size, bool)
    act = np.arange(codes.size)
    cur = codes.copy()
    mask = (1 << XBITS) - 1
    for _ in range(MAX_HOPS):
        if act.size == 0:
            return res
        x, y = cur >> XBITS, cur & mask
        wx, wy = x // TILE, y // TILE
        nxt_act, nxt_cur = [], []
        wkey = wx * 100000 + wy
        for w in np.unique(wkey):
            sel = np.flatnonzero(wkey == w)
            win = (int(wx[sel[0]]), int(wy[sel[0]]))
            d = rings.get((win, i))
            if d is None:
                res[act[sel]] = base_member(i, x[sel], y[sel])
                continue
            out, ex, b = d
            k = _ring_pos((win[1] + 1) * TILE - 1 - y[sel], x[sel] - win[0] * TILE)
            hit = ((out[k] >> np.uint64(b)) & np.uint64(1)) == 1
            res[act[sel[hit]]] = True
            go = ~hit & (ex[k] >= 0)
            nxt_act.append(act[sel[go]])
            nxt_cur.append(ex[k][go])
        act = np.concatenate(nxt_act) if nxt_act else np.zeros(0, np.int64)
        cur = np.concatenate(nxt_cur) if nxt_cur else np.zeros(0, np.int64)
    if act.size:
        res[act] = base_member(i, cur >> XBITS, cur & mask)
    return res


_J: dict = {}


def _join_group(f: str):
    """Pool task: turn one labelled window into the pieces of the sites whose latest labels it holds, now that it
    is known which path exits belong to which site."""
    z = _load_exact(f)
    ids = [int(i) for i in z["sites"]]
    tx, ty = map(int, Path(f).stem.split("_")[:2])
    latest, only = _J["latest"], _J.get("only")
    mine = [b for b, i in enumerate(ids) if latest[((tx, ty), i)] == Path(f) and (only is None or i in only)]
    if not mine:
        return (tx, ty), []
    out, ex = z["out"], z["exit"]
    uniq, inv = np.unique(ex, return_inverse=True)
    add = np.zeros(uniq.size, np.uint64)
    live = uniq >= 0
    for b in mine:
        m = member_codes(ids[b], uniq[live], _J["rings"], _J["base"])
        add[np.flatnonzero(live)[m]] |= np.uint64(1 << b)
    lab = out | add[inv.reshape(ex.shape)]
    core = (tx * TILE, ty * TILE, tx * TILE + TILE, ty * TILE + TILE)
    pieces = _polygonise(lab, core, ids)
    return (tx, ty), [pieces[b] for b in mine]


@_gridded
def plan_relabel(workdir: Path, windows, outdir: Path | None = None, band_only: bool = False) -> int:
    """Write an exact plan that relabels ``windows`` (after a change to the window inputs,
    such as the culverts or the gap rule) for every site with 1 m pieces there: a site
    with an exact labelling there with the 50 m mask of its latest labelling, and (given
    ``outdir``) a site refined there only by the band method with the mask of its current
    base.  ``band_only`` plans only the latter.  Returns the plan's tag."""
    rdir = Path(workdir) / "refine"
    windows = set(windows)
    plans: dict = {}
    out: dict = {}
    done = _exact_done(rdir)
    if outdir is not None:
        p50 = base_layer(Path(workdir), base50_dir(Path(workdir), Path(outdir))).geometry.values
        for w in sorted(windows):
            f = rdir / "pieces" / f"{w[0]}_{w[1]}.parquet"
            if not f.exists():
                continue
            for i in sorted(set(pq.read_table(f, columns=["site"]).column("site").to_pylist())):
                if (w, i) not in done:
                    e = out.setdefault(w, {"sites": [], "masks": []})
                    e["sites"].append(int(i))
                    e["masks"].append(_window_mask(w, p50[i], route_grids(Path(workdir))))
    for (w, i), f in done.items():
        if band_only or w not in windows:
            continue
        tag = int(f.stem.split("_")[2])
        if tag not in plans:
            with open(rdir / "exact" / f"plan{tag}.pkl", "rb") as fh:
                plans[tag] = pickle.load(fh)["windows"]
        job = plans[tag].get(w, {"sites": []})
        e = out.setdefault(w, {"sites": [], "masks": []})
        e["sites"].append(i)
        if i in job["sites"]:
            e["masks"].append(job["masks"][job["sites"].index(i)])
        else:  # borrowed from another site's labelling (see _borrow)
            if outdir is None:
                raise ValueError("relabelling borrowed windows needs outdir")
            e["masks"].append(_window_mask(w, p50[i], route_grids(Path(workdir))))
    tag = _exact_tag(rdir)
    with open(rdir / "exact" / f"plan{tag}.pkl", "wb") as fh:
        pickle.dump({"tag": tag, "windows": out}, fh)
    log.info("relabel plan %d: %d windows, %d site-windows", tag, len(out), sum(len(v["sites"]) for v in out.values()))
    return tag


CULVERT_PLAN_M = 30.0


@_gridded
def plan_culverts(workdir: Path, outdir: Path, band_only: bool = False) -> int:
    """Plan relabelling the windows where a culvert (a crossing culvert, or a mapped culvert
    or bridge, now burned deeper) lies within :data:`CULVERT_PLAN_M` of a refined
    watershed boundary in ``outdir``: where the culverts can move a divide."""
    rdir = Path(workdir) / "refine"
    pub = load_published(Path(outdir))
    pub = pub[pub.lidar_1m]
    feats = [gpd.read_parquet(f).geometry.values for f in culverts.crossing_files(rdir) if f.exists()]
    for e in culverts.all_extracts(rdir):
        feats += [gpd.read_parquet(e[k]).geometry.values for k in ("osm_culverts", "osm_bridge_waterways", "ro_culverts")]
    feats = np.concatenate(feats)
    tree = shapely.STRtree(feats)
    hit = np.zeros(len(feats), bool)
    for b in shapely.boundary(pub.geometry.values):
        hit[tree.query(b, predicate="dwithin", distance=CULVERT_PLAN_M)] = True
    windows = set()
    for x0, y0, x1, y1 in shapely.bounds(shapely.buffer(feats[hit], culverts.CULVERT_EXTEND_M + 5)):
        for tx in range(int(x0 // TILE), int(x1 // TILE) + 1):
            for ty in range(int(y0 // TILE), int(y1 // TILE) + 1):
                windows.add((tx, ty))
    log.info("%d culverts and crossings near refined boundaries, in %d windows", int(hit.sum()), len(windows))
    return plan_relabel(workdir, windows, outdir, band_only=band_only)


def _base_member(pdir: Path, p50, latest: dict):
    """``base_member(i, x, y)`` for :func:`member_codes`: whether 1 m cells ``(x, y)``
    belong to site ``i`` where it has no exact labelling.  A window holding the site's
    1 m pieces from the band method answers from them, any other from its 50 m base."""
    prepared: dict = {}

    @lru_cache(maxsize=64)
    def band(key):
        """A tile's band-method pieces, by site, except those since replaced by exact labels."""
        f = Path(pdir) / f"{key[0]}_{key[1]}.parquet"
        if not f.exists():
            return {}
        t = pq.read_table(f).to_pydict()
        got = {}
        for s, w in zip(t["site"], t["wkb"]):
            if (key, s) not in latest:
                g = shapely.from_wkb(w)
                shapely.prepare(g)
                got[s] = g
        return got

    def base_member(i, x, y):
        """Whether points lie in site ``i``'s boundary as it stood before the exact join: its band-method piece in
        that tile, or else its 50 m watershed."""
        x, y = np.asarray(x), np.asarray(y)
        res = np.zeros(x.size, bool)
        wx, wy = x // TILE, y // TILE
        wk = wx * 100000 + wy
        for k in np.unique(wk):
            sel = np.flatnonzero(wk == k)
            g = band((int(wx[sel[0]]), int(wy[sel[0]]))).get(i)
            if g is None:
                g = prepared.get(i)
                if g is None:
                    g = prepared[i] = p50[i]
                    shapely.prepare(g)
            res[sel] = shapely.contains_xy(g, x[sel] + 0.5, y[sel] + 0.5)
        return res

    return base_member


def _merge_pieces(old: dict, got: dict) -> list:
    """A window's ``(site, wkb)`` pieces after a join: the joined ones replace the site's
    old ones.  An empty joined piece is kept: it records that no 1 m path in the window
    reaches the site, so assembly drops the site's 50 m area there instead of keeping it."""
    keep = [(s, w) for s, w in zip(old["site"], old["wkb"]) if s not in got]
    return keep + list(got.items())


@_gridded
def join_exact(workdir: Path, outdir: Path, workers: int = 4, only=None) -> int:
    """Join every exact labelling and write its pieces (replacing the site's pieces in
    those windows); with ``only``, rewrite only those sites' pieces (following their exits
    through every window labelled for them).  Returns the number of site-windows written."""
    workdir, outdir = Path(workdir), Path(outdir)
    rdir = workdir / "refine"
    p50 = base_layer(workdir, base50_dir(workdir, outdir)).geometry.values
    latest = _exact_done(rdir)
    only = set(only) if only is not None else None
    # an exit is only ever followed for the site it belongs to, so with ``only`` no other
    # site's labellings are read
    files = sorted({f for (_, i), f in latest.items() if only is None or i in only})
    if only is not None:
        log.info("join: rewriting %d sites from %d labellings", len(only), len(files))
    rings: dict = {}
    for n, f in enumerate(files, 1):
        z = _load_exact(f)
        tx, ty = map(int, f.stem.split("_")[:2])
        ro, rx = _ring(z["out"]), _ring(z["exit"])
        for b, i in enumerate(int(i) for i in z["sites"]):
            if latest.get(((tx, ty), i)) == f and (only is None or i in only):
                rings[((tx, ty), i)] = (ro, rx, b)
        if n % 500 == 0:
            log.info("join: read %d / %d labellings", n, len(files))
    log.info("join: %d labellings, %d site-windows", len(files), len(rings))
    base_member = _base_member(rdir / "pieces", p50, latest)

    _J.update(rings=rings, base=base_member, latest=latest, only=only)
    # Each labelling's polygons are checkpointed, so a join cut short resumes where it stopped.
    tag = hashlib.sha1(("\n".join(map(str, files)) + "|" + ",".join(map(str, sorted(only or ()))))
                       .encode()).hexdigest()[:12]
    cdir = rdir / "join_cache" / tag
    cdir.mkdir(parents=True, exist_ok=True)
    todo = [f for f in files if not (cdir / f"{f.name}.pkl").exists()]
    if len(todo) < len(files):
        log.info("join: %d of %d labellings already polygonised", len(files) - len(todo), len(files))
    with ProcessPoolExecutor(workers, mp_context=get_context("fork")) as ex:
        for n, (f, res) in enumerate(zip(todo, ex.map(_join_group, [str(f) for f in todo], chunksize=1)), 1):
            with open(cdir / f"{f.name}.tmp", "wb") as fh:
                pickle.dump(res, fh)
            os.replace(cdir / f"{f.name}.tmp", cdir / f"{f.name}.pkl")
            if n % 500 == 0:
                log.info("join: polygonised %d / %d", n, len(todo))
    _J.clear()
    new: dict = {}
    for f in files:
        with open(cdir / f"{f.name}.pkl", "rb") as fh:
            key, pieces = pickle.load(fh)
        for i, wkb in pieces:
            new.setdefault(key, {})[i] = wkb
    written = 0
    pdir = rdir / "pieces"
    pdir.mkdir(exist_ok=True)  # a new region's first join makes it
    for key, got in new.items():
        f = pdir / f"{key[0]}_{key[1]}.parquet"
        t = pq.read_table(f).to_pydict() if f.exists() else {"site": [], "wkb": []}
        keep = _merge_pieces(t, got)
        written += len(got)
        tbl = pa.table({"site": pa.array([s for s, _ in keep], pa.int32()),
                        "wkb": pa.array([w for _, w in keep], pa.binary())})
        pq.write_table(tbl, f.with_suffix(".part"), compression="zstd")
        os.replace(f.with_suffix(".part"), f)
    log.info("join: wrote %d site-windows in %d windows", written, len(new))
    shutil.rmtree(cdir, ignore_errors=True)
    return written



def main(argv=None) -> None:
    """Command line: ``python -m protected_area_watersheds.refine COMMAND``; :mod:`.workflow` calls the commands
    in order."""
    import argparse

    ap = argparse.ArgumentParser(prog="python -m protected_area_watersheds.refine",
                                 description="Redraw the 50 m watersheds at 1 m. The workflow module runs these "
                                             "commands in order; the module's documentation explains each.")
    ap.add_argument("command", help="start, exact-run, exact-join, start-rebase, exact-plan, exact-floodplain and "
                                    "assemble make up a run; the others belong to the first method", choices=["run", "stitch", "rebase", "reseat", "pass", "assemble",
                                        "exact-plan", "exact-followup", "exact-coverage", "exact-index", "exact-culverts",
                                        "exact-floodplain", "exact-run",
                                        "exact-join", "start", "start-rebase"])
    ap.add_argument("--workdir", type=Path, default=Path("work"), help="work directory of the run (default: work)")
    ap.add_argument("--outdir", type=Path, default=Path("outputs"),
                    help="the 50 m layers until the first assembly; assemble writes the 1 m layers here")
    ap.add_argument("--workers", type=int, default=3, help="parallel processes (default: 3)")
    ap.add_argument("--pause", type=float, default=2.0, help="seconds between tile downloads")
    ap.add_argument("--max-cached", type=int, default=400, help="tiles kept on disk at once")
    ap.add_argument("--limit", type=int, help="run: process at most this many windows")
    ap.add_argument("--windows", nargs="*", help="run, exact-coverage: these windows, as TX_TY")
    ap.add_argument("--new", type=Path, help="reseat: directory of the new 50 m layers")
    ap.add_argument("--sites", nargs="*", help="assemble: update only these sites (layer:site_code) in outdir")
    ap.add_argument("--latest", action="store_true",
                    help="exact-join: only the sites of the latest plan (catch-up and follow-up passes)")
    ap.add_argument("--floodplain", action="store_true",
                    help="exact-plan: only the sites that the flood maps connect to a river")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    set_grid(a.workdir)
    if a.command == "run":
        only = [tuple(map(int, w.split("_"))) for w in a.windows] if a.windows else None
        run(a.workdir, a.outdir, a.workers, a.pause, a.max_cached, a.limit, only)
    elif a.command == "stitch":
        stitch(a.workdir, a.outdir, a.workers, a.pause, a.max_cached)
    elif a.command == "rebase":
        rebase(a.workdir, a.outdir)
    elif a.command == "reseat":
        reseat(a.workdir, a.new)
    elif a.command == "pass":
        run_pass(a.workdir, a.outdir, a.workers, a.pause, a.max_cached)
    elif a.command == "exact-plan":
        plan_exact(a.workdir, a.outdir, a.workers,
                   sites=set(_floodplain_rivers(a.workdir / "refine")) if a.floodplain else None)
    elif a.command == "exact-coverage":
        extra = [tuple(map(int, w.split("_"))) for w in a.windows] if a.windows else ()
        plan_coverage(a.workdir, a.outdir, extra)
    elif a.command == "exact-index":
        extend_index(a.workdir, a.outdir)
    elif a.command == "exact-culverts":
        culverts.all_crossing_culverts(a.workdir / "refine", next(a.workdir.glob("raw/**/oprvrs_gb.gpkg")))
        road_density(a.workdir)
        plan_culverts(a.workdir, a.outdir)
    elif a.command == "exact-floodplain":
        plan_floodplain(a.workdir, a.outdir)
    elif a.command == "exact-followup":
        plan_followup(a.workdir, a.outdir)
    elif a.command == "start":
        culverts.all_crossing_culverts(a.workdir / "refine", next(a.workdir.glob("raw/**/oprvrs_gb.gpkg")))
        road_density(a.workdir)
        plan_start(a.workdir, a.outdir, a.pause)
    elif a.command == "start-rebase":
        plan_rebase(a.workdir, a.outdir)
    elif a.command == "exact-run":
        run_exact(a.workdir, a.outdir, a.workers, a.pause, a.max_cached)
    elif a.command == "exact-join":
        join_exact(a.workdir, a.outdir, a.workers, only=_latest_only(a.workdir) if a.latest else None)
    else:
        from .publish import update_refined, write_refined
        if a.sites:
            sites = pq.read_table(a.workdir / "refine" / "sites.parquet", columns=["layer", "site_code"]).to_pandas()
            at = {f"{k}:{c}": i for i, (k, c) in enumerate(zip(sites.layer, sites.site_code))}
            update_refined(a.workdir, a.outdir, {at[c] for c in a.sites}, workers=a.workers)
        else:
            write_refined(a.workdir, a.outdir, workers=a.workers)


if __name__ == "__main__":
    main()
