"""Experimental: open culvert data for 1 m DTM conditioning.

Two sources:

* **EA River Obstacles** (Open Government Licence; "© Environment Agency
  copyright and/or database right 2021"): an inventory of weirs, culverts,
  sluices and other structures, compiled from OS maps and the EA's Detailed
  River Network (DRN) and extended through the River Obstacles app.  The DRN
  itself is licensed, not open, and is being replaced by OS MasterMap Water
  Network, so River Obstacles is the open route to its culverts.  Culverts
  are points.
* **OpenStreetMap** (ODbL; "© OpenStreetMap contributors"), read from the
  Overture Maps release: waterways tagged ``tunnel=culvert`` (or
  ``tunnel=yes``/``flooded``), as lines through the structure.  Roads and
  railways (with bridge flags) are read too, to test which watercourse
  crossings are explained.

Both are fetched per window, one request at a time, and cached.
"""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import requests
import shapely
from pyproj import Transformer
from rasterio import features

log = logging.getLogger(__name__)

RO_URL = ("https://services3.arcgis.com/Bb8lfThdhugyc4G3/arcgis/rest/services/"
          "River_Obstacles_Hub_-_Obstacles_Data_Public_View/FeatureServer/0/query")
RO_ATTRIBUTION = "River Obstacles: © Environment Agency copyright and/or database right 2021 (OGL)."
OVERTURE_BUCKET = "overturemaps-us-west-2"
OVERTURE_RELEASE = "2026-11-18.0"
OSM_ATTRIBUTION = "© OpenStreetMap contributors (ODbL), via Overture Maps."
TUNNEL_VALUES = ("culvert", "yes", "flooded")
ROAD_CLASSES = ("motorway", "trunk", "primary", "secondary", "tertiary", "unclassified",
                "residential", "living_street", "service", "unknown")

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


def _wgs84_box(bbox):
    x0, y0, x1, y1 = bbox
    t = Transformer.from_crs(27700, 4326, always_xy=True)
    xs, ys = t.transform([x0, x0, x1, x1], [y0, y1, y0, y1])
    return min(xs), min(ys), max(xs), max(ys)


def _overture(kind: str, bbox, columns, extra=None):
    """Read one Overture type for a BNG ``bbox`` (row groups pruned on bbox)."""
    import pyarrow.compute as pc
    import pyarrow.dataset as ds
    import pyarrow.fs as pafs

    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    fs = pafs.S3FileSystem(anonymous=True, region="us-west-2", proxy_options=proxy or None)
    w, s, e, n = _wgs84_box(bbox)
    d = ds.dataset(f"{OVERTURE_BUCKET}/release/{OVERTURE_RELEASE}/{kind}/", filesystem=fs, format="parquet")
    f = ((pc.field("bbox", "xmin") <= e) & (pc.field("bbox", "xmax") >= w)
         & (pc.field("bbox", "ymin") <= n) & (pc.field("bbox", "ymax") >= s))
    if extra is not None:
        f = f & extra
    return d.to_table(filter=f, columns=columns + ["geometry"])


def _to_bng(table, cols):
    g = gpd.GeoDataFrame(table.drop(["geometry"]).to_pandas()[cols] if cols else None,
                         geometry=gpd.GeoSeries.from_wkb(table.column("geometry").to_pylist(), crs=4326))
    return g.to_crs(27700)


def osm_features(bbox, cache_dir: Path) -> dict[str, gpd.GeoDataFrame]:
    """OSM culverts, roads and railways (BNG) in ``bbox``, via Overture Maps.

    OSM's own servers (Overpass, Geofabrik) are not reachable from the cloud
    environment this was developed in, so OSM data is read from the Overture
    Maps release on AWS, which republishes OSM waterways with their original
    tags (``source_tags``) under the ODbL.

    * ``culverts``: waterway lines tagged ``tunnel=culvert`` (or ``yes`` /
      ``flooded``), plus Overture infrastructure features of class ``culvert``.
    * ``roads`` / ``rails``: transportation segments, with a ``bridge`` flag
      where any part of the segment is flagged ``is_bridge``.
    """
    import pyarrow.compute as pc

    x0, y0, x1, y1 = bbox
    cache = Path(cache_dir) / f"overture_{x0}_{y0}_{x1}_{y1}.gpkg"
    if not cache.exists():
        box = shapely.box(*bbox)
        out = {}
        water = _overture("theme=base/type=water", bbox, ["subtype", "class", "source_tags"],
                          pc.field("subtype").isin(["stream", "river", "canal", "water"]))
        wd = water.to_pandas()
        tags = wd["source_tags"].map(lambda t: dict(t) if t is not None else {})
        keep = tags.map(lambda t: t.get("tunnel") in TUNNEL_VALUES and "waterway" in t).to_numpy()
        culv = gpd.GeoDataFrame({"waterway": tags[keep].map(lambda t: t.get("waterway")).to_numpy(),
                                 "tunnel": tags[keep].map(lambda t: t.get("tunnel")).to_numpy(),
                                 "source": "water"},
                                geometry=gpd.GeoSeries.from_wkb(wd["geometry"][keep].to_numpy(), crs=4326)).to_crs(27700)
        infra = _overture("theme=base/type=infrastructure", bbox, ["class"], pc.field("class") == "culvert")
        if infra.num_rows:
            ic = _to_bng(infra, ["class"]).rename(columns={"class": "waterway"}).assign(tunnel="culvert", source="infrastructure")
            culv = pd.concat([culv, ic], ignore_index=True)
        out["culverts"] = culv
        seg = _overture("theme=transportation/type=segment", bbox, ["subtype", "class", "road_flags", "rail_flags"],
                        pc.field("subtype").isin(["road", "rail"]))
        sd = seg.to_pandas()

        def bridged(flags):
            return flags is not None and any(fl["values"] is not None and "is_bridge" in list(fl["values"]) for fl in flags)

        sd["bridge"] = [bridged(r if s == "road" else q) for s, r, q in zip(sd["subtype"], sd["road_flags"], sd["rail_flags"])]
        sg = gpd.GeoDataFrame(sd[["subtype", "class", "bridge"]],
                              geometry=gpd.GeoSeries.from_wkb(sd["geometry"].to_numpy(), crs=4326)).to_crs(27700)
        out["roads"] = sg[(sg.subtype == "road") & sg["class"].isin(ROAD_CLASSES)].rename(columns={"class": "kind"})
        out["rails"] = sg[sg.subtype == "rail"].rename(columns={"class": "kind"})
        for k, g in out.items():
            g = g[g.intersects(box)].reset_index(drop=True)
            g.to_file(cache, layer=k, driver="GPKG")
    return {k: gpd.read_file(cache, layer=k) for k in ("culverts", "roads", "rails")}


def burn_culverts(z: np.ndarray, transform, lines=None, points=None, radius: float = 15.0) -> int:
    """Open culverts in a DTM window (in place).  Returns the cells lowered.

    *Lines* (OSM culverted waterways, and waterways under OSM bridges) are lowered to the lower of their two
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
                if ln.is_empty or ln.geom_type != "LineString":
                    continue
                # rasterize in the line's own bounding box, clipped to the window
                bx0, by0, bx1, by1 = ln.bounds
                c0, r1 = inv * (bx0, by0)
                c1, r0 = inv * (bx1, by1)
                r0, c0 = max(int(np.floor(r0)) - 1, 0), max(int(np.floor(c0)) - 1, 0)
                r1, c1 = min(int(np.ceil(r1)) + 1, nrows), min(int(np.ceil(c1)) + 1, ncols)
                if r0 >= r1 or c0 >= c1:
                    continue
                sub = z[r0:r1, c0:c1]
                m = features.rasterize([(ln, 1)], out_shape=sub.shape,
                                       transform=transform * transform.translation(c0, r0),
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
                sel = m & (sub > level)
                sub[sel] = level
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


# --- England-wide extracts for the full 1 m run ---------------------------

ENGLAND_BBOX = (82000, 5000, 656000, 658000)
# the rest of the area that basins draining to English sites reach (southern Scotland)
NORTH_BBOX = (82000, 658000, 656000, 700000)
BRIDGE_BUFFER_M = 15.0


def _scan(kind: str, bbox, columns, extra=None):
    """Batches of one Overture type for a BNG ``bbox`` (row groups pruned on bbox)."""
    import pyarrow.compute as pc
    import pyarrow.dataset as ds
    import pyarrow.fs as pafs

    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    fs = pafs.S3FileSystem(anonymous=True, region="us-west-2", proxy_options=proxy or None)
    w, s, e, n = _wgs84_box(bbox)
    d = ds.dataset(f"{OVERTURE_BUCKET}/release/{OVERTURE_RELEASE}/{kind}/", filesystem=fs, format="parquet")
    f = ((pc.field("bbox", "xmin") <= e) & (pc.field("bbox", "xmax") >= w)
         & (pc.field("bbox", "ymin") <= n) & (pc.field("bbox", "ymax") >= s))
    if extra is not None:
        f = f & extra
    yield from d.scanner(filter=f, columns=columns + ["geometry"], batch_size=65536).to_batches()


def _bridge_parts(geom, flags):
    """The parts of a segment line flagged ``is_bridge`` (``between`` is a fraction range)."""
    out = []
    for fl in flags if flags is not None else ():
        vals = fl["values"]
        if vals is None or "is_bridge" not in list(vals):
            continue
        b = fl["between"]
        if b is None or len(b) != 2:
            out.append(geom)
        else:
            out.append(shapely.ops.substring(geom, float(b[0]), float(b[1]), normalized=True))
    return out


def england_extracts(cache_dir: Path) -> dict[str, Path]:
    """Fetch (once) the culvert and bridge data for England and Wales (``ENGLAND_BBOX``);
    see :func:`extracts`."""
    return extracts(cache_dir)


def all_extracts(cache_dir: Path) -> list[dict[str, Path]]:
    """The extracts for ``ENGLAND_BBOX`` and ``NORTH_BBOX``."""
    return [extracts(cache_dir), extracts(cache_dir, NORTH_BBOX, "north")]


def extracts(cache_dir: Path, bbox=ENGLAND_BBOX, name: str = "england") -> dict[str, Path]:
    """Fetch (once) the culvert and bridge data for ``bbox``.

    Writes three GeoParquet files (BNG) and returns their paths:

    * ``ro_culverts``: EA River Obstacles culverts (points; OGL).
    * ``osm_culverts``: OSM waterways tagged as culverted (lines; ODbL).
    * ``osm_bridge_waterways``: OSM waterways (canals excluded) where they pass
      under a road or railway bridge, clipped to ``BRIDGE_BUFFER_M`` around
      the bridge (lines; ODbL).  The DTM may keep a bridge deck or its
      abutments; these lines are opened like culverts.
    """
    import pyarrow.compute as pc
    import shapely.ops

    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    paths = {k: cache_dir / f"{k}_{name}.parquet"
             for k in ("ro_culverts", "osm_culverts", "osm_bridge_waterways")}
    if all(p.exists() for p in paths.values()):
        return paths
    to_bng = Transformer.from_crs(4326, 27700, always_xy=True).transform

    if not paths["ro_culverts"].exists():
        g = river_obstacle_culverts(bbox, cache_dir)
        keep = [c for c in ("objectid", "ea_obstructid", "watercourse", "verification_status") if c in g]
        g[keep + ["geometry"]].to_parquet(paths["ro_culverts"])
        log.info("River Obstacles: %d culverts", len(g))

    if not (paths["osm_culverts"].exists() and paths["osm_bridge_waterways"].exists()):
        culv, ways = [], []
        t = time.time()
        for b in _scan("theme=base/type=water", bbox, ["subtype", "class", "source_tags"],
                       pc.field("subtype").isin(["stream", "river", "canal", "water"])):
            geoms = shapely.from_wkb(b.column("geometry").to_numpy(zero_copy_only=False))
            lines = np.isin(shapely.get_type_id(geoms), [1, 5])  # (Multi)LineString
            tags = b.column("source_tags").to_pylist()
            for g, tg, ok in zip(geoms, tags, lines):
                if not ok:
                    continue
                tg = dict(tg) if tg else {}
                ww = tg.get("waterway")
                if ww is None:
                    continue
                if tg.get("tunnel") in TUNNEL_VALUES:
                    culv.append((ww, tg.get("tunnel"), g))
                elif ww != "canal":
                    ways.append(g)
        log.info("Overture water: %d culverted, %d other waterway lines (%.0f s)",
                 len(culv), len(ways), time.time() - t)
        cg = gpd.GeoDataFrame({"waterway": [c[0] for c in culv], "tunnel": [c[1] for c in culv]},
                              geometry=shapely.transform(np.array([c[2] for c in culv]), lambda xy: np.column_stack(to_bng(xy[:, 0], xy[:, 1]))),
                              crs=27700)
        cg[cg.intersects(shapely.box(*bbox))].to_parquet(paths["osm_culverts"])
        del culv
        bridges = []
        t = time.time()
        for b in _scan("theme=transportation/type=segment", bbox,
                       ["subtype", "road_flags", "rail_flags"], pc.field("subtype").isin(["road", "rail"])):
            geoms = shapely.from_wkb(b.column("geometry").to_numpy(zero_copy_only=False))
            sub = b.column("subtype").to_pylist()
            rf = b.column("road_flags").to_pylist()
            qf = b.column("rail_flags").to_pylist()
            for g, s_, r_, q_ in zip(geoms, sub, rf, qf):
                fl = r_ if s_ == "road" else q_
                if fl:
                    bridges += _bridge_parts(g, fl)
        log.info("Overture segments: %d bridge parts (%.0f s)", len(bridges), time.time() - t)
        tr = lambda xy: np.column_stack(to_bng(xy[:, 0], xy[:, 1]))
        bg = shapely.transform(np.array(bridges), tr)
        wg = gpd.GeoSeries(shapely.transform(np.array(ways), tr), crs=27700)
        del ways
        zones = shapely.buffer(bg, BRIDGE_BUFFER_M)
        ib, iw = wg.sindex.query(bg, predicate="intersects")
        parts = shapely.intersection(np.asarray(wg.values)[iw], zones[ib])
        parts = [p for p in shapely.get_parts(parts) if p.geom_type == "LineString" and p.length > 0]
        gpd.GeoDataFrame(geometry=parts, crs=27700).to_parquet(paths["osm_bridge_waterways"])
        log.info("OSM waterways under bridges: %d pieces", len(parts))
    return paths
