"""1 m DTM sources beyond the EA LIDAR Composite DTM, used to fill its gaps and to cover
Wales and Scotland (all under the Open Government Licence v3.0).

* EA National LIDAR Programme DTM and EA survey DTM tiles (1 m, 2016 onwards), from the
  same EA tile service as the composite: they fill gaps in the composite in England.
* Welsh Government LiDAR DTM 2020–2023 (1 m, 1 km tiles), via the DataMapWales tile
  catalogue.
* Scottish Public Sector LiDAR DTM (national programme and phases 1–6; 1 m or 50 cm,
  1, 5 or 10 km tiles), from the Scottish Remote Sensing Portal's open S3 bucket.

Each source gives, for a 5 km tile key, a list of ``(name, url)`` in priority order;
:func:`tile_sources` merges them after the composite.
"""
from __future__ import annotations

import json
import logging
import re
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import pandas as pd
import requests

from .sources import save_parquet

log = logging.getLogger(__name__)

TILE = 5000
WALES_WFS = ("https://datamap.gov.wales/geoserver/ows?service=WFS&version=2.0.0&request=GetFeature"
             "&typeNames=geonode:welsh_government_lidar_tile_catalogue_2020_2023"
             "&outputFormat=application/json&propertyName=british_gr,dtm_link,year,date"
             "&sortBy=british_gr&count={count}&startIndex={start}")
SCOT_BUCKET = "https://srsp-open-data.s3.eu-west-2.amazonaws.com"
# newest first
SCOT_PREFIXES = ("national-lidar-programme", "phase-6", "phase-5", "phase-4", "phase-3", "phase-2", "phase-1")
EA_FILL_MIN_YEAR = 2016

_UA = {"User-Agent": "protected-area-watersheds (research; sequential downloads)"}


def _get(url, pause=0.5, tries=6, **kw):
    """GET ``url`` with a pause before each try, trying again when the server is busy or does not answer."""
    for a in range(tries):
        time.sleep(pause)
        try:
            r = requests.get(url, headers=_UA, timeout=300, **kw)
            if r.status_code == 200:
                return r
            log.warning("HTTP %s for %s", r.status_code, url)
        except requests.RequestException as e:
            log.warning("%s for %s", e.__class__.__name__, url)
        time.sleep(30 * (a + 1))
    raise RuntimeError(f"could not fetch {url}")


# --- grid references -------------------------------------------------------

def _letters(a: str, b: str) -> tuple[int, int]:
    """Easting and northing (m) of the south-west corner of a 100 km grid square, from its two letters."""

    def idx(ch):
        """Position of a letter in the 5 x 5 lettering of the National Grid, which has no I."""
        i = ord(ch.upper()) - 65
        return i - 1 if i > 7 else i  # no I

    i1, i2 = idx(a), idx(b)
    e = ((i1 - 2) % 5) * 5 + (i2 % 5)
    n = (19 - (i1 // 5) * 5) - (i2 // 5)
    return e * 100000, n * 100000


def gridref_bounds(ref: str) -> tuple[int, int, int, int]:
    """Bounds of an OS grid reference square: ``NT20`` (10 km), ``NT20NE`` (5 km),
    ``NT2004`` (1 km)."""
    m = re.fullmatch(r"([A-Za-z]{2})(\d+)(NE|NW|SE|SW)?", ref)
    if not m:
        raise ValueError(ref)
    x, y = _letters(*m.group(1))
    d = m.group(2)
    n = len(d) // 2
    size = 10 ** (5 - n)
    x += int(d[:n]) * size
    y += int(d[n:]) * size
    if m.group(3):
        size //= 2
        x += size if m.group(3)[1] == "E" else 0
        y += size if m.group(3)[0] == "N" else 0
    return x, y, x + size, y + size


def _keys(b) -> list[tuple[int, int]]:
    """The 5 km tiles that a bounding box overlaps, as ``(easting, northing)`` tile numbers."""
    x0, y0, x1, y1 = b
    return [(tx, ty) for tx in range(x0 // TILE, (x1 - 1) // TILE + 1)
            for ty in range(y0 // TILE, (y1 - 1) // TILE + 1)]


# --- Wales -----------------------------------------------------------------

def wales_catalogue(cache_dir: Path) -> pd.DataFrame:
    """Welsh Government LiDAR 2020–2023 DTM tiles: ``ref, year, date, url``."""
    path = Path(cache_dir) / "wales_dtm_tiles.parquet"
    if path.exists():
        return pd.read_parquet(path)
    rows, start, count = [], 0, 5000
    while True:
        js = _get(WALES_WFS.format(count=count, start=start), pause=2.0).json()
        for f in js["features"]:
            p = f["properties"]
            if p.get("dtm_link"):
                url = p["dtm_link"]
                rows.append((p["british_gr"], int(p.get("year") or 0), p.get("date") or "",
                             url if url.startswith("http") else "https://" + url))
        start += len(js["features"])
        if not js["features"] or start >= js.get("numberMatched", start):
            break
    df = pd.DataFrame(rows, columns=["ref", "year", "date", "url"])
    save_parquet(df, path)
    log.info("Wales: %d DTM tiles", len(df))
    return df


# --- Scotland --------------------------------------------------------------

def _s3_list(prefix: str):
    """Yield the key and size of every object under ``prefix`` in the Scottish LiDAR bucket."""
    token = None
    ns = {"s3": "http://s3.amazonaws.com/doc/2006-03-01/"}
    while True:
        params = {"list-type": "2", "prefix": prefix, "max-keys": "1000"}
        if token:
            params["continuation-token"] = token
        root = ET.fromstring(_get(SCOT_BUCKET + "/", pause=0.2, params=params).content)
        for c in root.findall("s3:Contents", ns):
            yield c.find("s3:Key", ns).text, int(c.find("s3:Size", ns).text)
        if root.findtext("s3:IsTruncated", namespaces=ns) != "true":
            break
        token = root.findtext("s3:NextContinuationToken", namespaces=ns)


def scotland_catalogue(cache_dir: Path, squares: list[str]) -> pd.DataFrame:
    """Scottish LiDAR DTM tiles in the given 100 km squares (e.g. ``["NT", "NY"]``):
    ``ref, source, rank, url`` (rank 0 is newest)."""
    path = Path(cache_dir) / f"scotland_dtm_tiles_{'_'.join(sorted(squares))}.parquet"
    if path.exists():
        return pd.read_parquet(path)
    rows = []
    for rank, src in enumerate(SCOT_PREFIXES):
        for sq in squares:
            for key, size in _s3_list(f"lidar/{src}/dtm/27700/gridded/{sq}"):
                name = key.rsplit("/", 1)[-1]
                if not name.lower().endswith(".tif") or size == 0:
                    continue
                rows.append((name.split("_")[0], src, rank, f"{SCOT_BUCKET}/{key}"))
    df = pd.DataFrame(rows, columns=["ref", "source", "rank", "url"])
    save_parquet(df, path)
    log.info("Scotland: %d DTM tiles in %s", len(df), squares)
    return df


# --- EA fill ---------------------------------------------------------------

def ea_fill(search_dir: Path, tile_origin) -> dict[tuple[int, int], list[tuple[str, str]]]:
    """EA National LIDAR Programme and survey DTM tiles (1 m, 2016 on), newest first,
    from the cached tile-service searches: ``{key: [(name, uri, bounds), ...]}``."""
    found: dict = {}
    for f in Path(search_dir).glob("search_*.json"):
        for r in json.loads(f.read_text()).get("results", []):
            prod, year, res = r["product"]["id"], r["year"]["id"], r["resolution"]["id"]
            if res != "1" or prod not in ("national_lidar_programme_dtm", "lidar_tiles_dtm"):
                continue
            if not year.isdigit() or int(year) < EA_FILL_MIN_YEAR:
                continue
            x, y = tile_origin(r["tile"]["id"])
            key = (x // TILE, y // TILE)
            name = f"ea_{prod}_{year}_{r['tile']['id']}.zip"
            found.setdefault(key, {})[name] = (int(year), prod == "national_lidar_programme_dtm", r["uri"],
                                               (x, y, x + TILE, y + TILE))
    return {k: [(n, u, b) for n, (_, _, u, b) in sorted(v.items(), key=lambda kv: (-kv[1][0], not kv[1][1]))]
            for k, v in found.items()}


def tile_sources(keys, cache_dir: Path, search_dir: Path, tile_origin, squares=None) -> dict:
    """Fill sources for each 5 km tile key, as ``(name, url, bounds)`` in priority order:
    Wales, Scotland, EA fill.  ``squares``: the Scottish 100 km squares to list (default:
    those of the keys)."""
    keys = set(keys)
    out: dict = {k: [] for k in keys}
    wal = wales_catalogue(cache_dir)
    wal = wal.assign(tile=wal.url.str.extract(r"_(\d{6})_\d{8}dtm\.tif$", expand=False),
                     d=pd.to_datetime(wal.date, format="%d-%m-%Y", errors="coerce"))
    wal = wal.sort_values("d", ascending=False).drop_duplicates("tile")
    for url in wal.url:
        m = re.search(r"_(\d{3})(\d{3})_\d{8}dtm\.tif$", url)
        if not m:
            continue
        x, y = int(m.group(1)) * 1000, int(m.group(2)) * 1000
        for k in _keys((x, y, x + 1000, y + 1000)):
            if k in keys:
                out[k].append((f"wg_{x // 1000}_{y // 1000}.tif", url, (x, y, x + 1000, y + 1000)))
    squares = squares or sorted({_sq(k) for k in keys} - {None})
    sc = scotland_catalogue(cache_dir, squares)
    sc = sc.sort_values("rank")
    for ref, src, url in zip(sc.ref, sc.source, sc.url):
        try:
            b = gridref_bounds(ref)
        except ValueError:
            continue
        for k in _keys(b):
            if k in keys:
                out[k].append((f"sc_{src}_{ref}.tif", url, b))
    for k, v in ea_fill(search_dir, tile_origin).items():
        if k in keys:
            out[k] += v
    return out


def _sq(key):
    """100 km square letters of a 5 km tile key north of 500 km (Scotland), else None."""
    x, y = key[0] * TILE, key[1] * TILE
    if y < 520000:
        return None
    for a in "HNOST":
        for b in "ABCDEFGHJKLMNOPQRSTUVWXYZ":
            ox, oy = _letters(a, b)
            if ox <= x < ox + 100000 and oy <= y < oy + 100000:
                return a + b
    return None
