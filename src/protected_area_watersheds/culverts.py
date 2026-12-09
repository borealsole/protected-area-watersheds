"""Experimental: open culvert data for 1 m DTM conditioning.

Two sources:

* **EA River Obstacles** (Open Government Licence; "© Environment Agency
  copyright and/or database right 2021"): an inventory of weirs, culverts,
  sluices and other structures, compiled from OS maps and the EA's Detailed
  River Network (DRN) and extended through the River Obstacles app.  The DRN
  itself is licensed, not open, and is being replaced by OS MasterMap Water
  Network, so River Obstacles is the open route to its culverts.  Culverts
  are points.
* **OpenStreetMap** (ODbL; "© OpenStreetMap contributors"): waterways tagged
  ``tunnel=culvert`` (or ``tunnel=yes``/``flooded``), as lines through the
  structure.  Roads and railways (with their ``bridge`` tags) are fetched in
  the same query to test which watercourse crossings are explained.

Both are fetched per window, one request at a time, and cached.
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path

import geopandas as gpd
import numpy as np
import requests
import shapely
from pyproj import Transformer
from rasterio import features

log = logging.getLogger(__name__)

RO_URL = ("https://services3.arcgis.com/Bb8lfThdhugyc4G3/arcgis/rest/services/"
          "River_Obstacles_Hub_-_Obstacles_Data_Public_View/FeatureServer/0/query")
RO_ATTRIBUTION = "River Obstacles: © Environment Agency copyright and/or database right 2021 (OGL)."
OVERPASS_URL = "https://overpass-api.de/api/interpreter"
OSM_ATTRIBUTION = "© OpenStreetMap contributors (ODbL)."
ROAD_TYPES = ("motorway|trunk|primary|secondary|tertiary|unclassified|residential|service|"
              "motorway_link|trunk_link|primary_link|secondary_link|tertiary_link|living_street")
RAIL_TYPES = "rail|light_rail|narrow_gauge|preserved|disused|abandoned"

_session = requests.Session()
_session.headers["User-Agent"] = "protected-area-watersheds (research; low volume)"
_last = [0.0]


def _polite_get(url: str, min_interval: float = 10.0, method: str = "GET", **kw) -> requests.Response:
    for attempt in range(4):
        wait = _last[0] + min_interval - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _last[0] = time.monotonic()
        try:
            r = _session.request(method, url, timeout=300, **kw)
        except requests.RequestException as e:
            log.warning("request failed (%s); backing off", e.__class__.__name__)
            time.sleep(60 * (attempt + 1))
            continue
        if r.status_code == 200:
            return r
        log.warning("HTTP %s from %s; backing off", r.status_code, url)
        time.sleep(60 * (attempt + 1))
    raise RuntimeError(f"could not fetch {url}")


def river_obstacle_culverts(bbox, cache_dir: Path) -> gpd.GeoDataFrame:
    """EA River Obstacles culverts (points, BNG) in ``bbox``."""
    x0, y0, x1, y1 = bbox
    cache = Path(cache_dir) / f"ro_culverts_{x0}_{y0}_{x1}_{y1}.geojson"
    if not cache.exists():
        feats, offset = [], 0
        while True:
            r = _polite_get(RO_URL, params={
                "where": "obstacle_type='Culvert'", "geometry": f"{x0},{y0},{x1},{y1}",
                "geometryType": "esriGeometryEnvelope", "inSR": 27700, "outSR": 27700,
                "spatialRel": "esriSpatialRelIntersects", "outFields": "*", "f": "geojson",
                "resultOffset": offset, "resultRecordCount": 1000})
            page = r.json().get("features", [])
            feats += page
            if len(page) < 1000:
                break
            offset += 1000
        cache.write_text(json.dumps({"type": "FeatureCollection", "features": feats}))
    g = gpd.read_file(cache)
    return g.set_crs(27700, allow_override=True) if len(g) else gpd.GeoDataFrame(geometry=[], crs=27700)


def osm_features(bbox, cache_dir: Path) -> dict[str, gpd.GeoDataFrame]:
    """OSM culverted waterways, roads and railways (lines, BNG) in ``bbox``."""
    x0, y0, x1, y1 = bbox
    cache = Path(cache_dir) / f"osm_{x0}_{y0}_{x1}_{y1}.json"
    if not cache.exists():
        t = Transformer.from_crs(27700, 4326, always_xy=True)
        lon0, lat0 = t.transform(x0, y0)
        lon1, lat1 = t.transform(x1, y1)
        lon0b, lat1b = t.transform(x0, y1)
        lon1b, lat0b = t.transform(x1, y0)
        s, w = min(lat0, lat0b), min(lon0, lon0b)
        n, e = max(lat1, lat1b), max(lon1, lon1b)
        bb = f"{s:.6f},{w:.6f},{n:.6f},{e:.6f}"
        q = (f'[out:json][timeout:180];('
             f'way["waterway"]["tunnel"~"^(culvert|yes|flooded)$"]({bb});'
             f'way["highway"~"^({ROAD_TYPES})$"]({bb});'
             f'way["railway"~"^({RAIL_TYPES})$"]({bb});'
             f');out tags geom;')
        r = _polite_get(OVERPASS_URL, data={"data": q}, method="POST")
        cache.write_text(r.text)
    els = json.loads(cache.read_text())["elements"]
    t = Transformer.from_crs(4326, 27700, always_xy=True)
    rows = {"culverts": [], "roads": [], "rails": []}
    for el in els:
        if el.get("type") != "way" or "geometry" not in el:
            continue
        xs, ys = t.transform([p["lon"] for p in el["geometry"]], [p["lat"] for p in el["geometry"]])
        if len(xs) < 2:
            continue
        line = shapely.LineString(np.column_stack([xs, ys]))
        tags = el.get("tags", {})
        bridge = tags.get("bridge", "no") not in ("no", "")
        if "waterway" in tags:
            rows["culverts"].append({"waterway": tags["waterway"], "tunnel": tags.get("tunnel"), "geometry": line})
        elif "highway" in tags:
            rows["roads"].append({"kind": tags["highway"], "bridge": bridge, "geometry": line})
        elif "railway" in tags:
            rows["rails"].append({"kind": tags["railway"], "bridge": bridge, "geometry": line})
    return {k: gpd.GeoDataFrame(v, geometry="geometry", crs=27700) if v
            else gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs=27700)
            for k, v in rows.items()}


def burn_culverts(z: np.ndarray, transform, lines=None, points=None, radius: float = 15.0) -> int:
    """Open culverts in a DTM window (in place).  Returns the cells lowered.

    *Lines* (OSM culverted waterways) are lowered to the lower of their two
    end elevations, so water can pass along them under the embankment.
    *Points* (River Obstacles culverts, which lie on the watercourse but carry
    no direction) open a pass: every cell within ``radius`` is lowered to the
    lowest elevation in that disc, which spans a typical road or railway
    embankment.
    """
    nrows, ncols = z.shape
    lowered = 0
    inv = ~transform

    def cell(x, y):
        c, r = inv * (x, y)
        return int(r), int(c)

    if lines is not None:
        for g in lines:
            parts = getattr(g, "geoms", [g])
            for ln in parts:
                m = features.rasterize([(ln, 1)], out_shape=(nrows, ncols), transform=transform,
                                       all_touched=True, dtype=np.uint8).astype(bool)
                if not m.any():
                    continue
                ends = []
                for x, y in (ln.coords[0], ln.coords[-1]):
                    r, c = cell(x, y)
                    if 0 <= r < nrows and 0 <= c < ncols and np.isfinite(z[r, c]):
                        ends.append(z[r, c])
                if not ends:
                    continue
                level = np.float32(min(ends))
                sel = m & (z > level)
                z[sel] = level
                lowered += int(sel.sum())
    if points is not None:
        rad = int(np.ceil(radius))
        yy, xx = np.mgrid[-rad:rad + 1, -rad:rad + 1]
        disc = (xx ** 2 + yy ** 2) <= radius ** 2
        for p in points:
            r, c = cell(p.x, p.y)
            r0, r1, c0, c1 = r - rad, r + rad + 1, c - rad, c + rad + 1
            if r0 < 0 or c0 < 0 or r1 > nrows or c1 > ncols:
                continue
            win = z[r0:r1, c0:c1]
            vals = win[disc]
            if not np.isfinite(vals).any():
                continue
            level = np.float32(np.nanmin(vals))
            sel = disc & (win > level)
            win[sel] = level
            lowered += int(sel.sum())
    return lowered
