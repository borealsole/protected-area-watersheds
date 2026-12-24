"""Open culvert data for 1 m DTM conditioning.

Three sources:

* **EA River Obstacles** (Open Government Licence; "© Environment Agency
  copyright and/or database right 2021"): an inventory of weirs, culverts,
  sluices and other structures, compiled from OS maps and the EA's Detailed
  River Network (DRN) and extended through the River Obstacles app.  The DRN
  itself is licensed, not open, and is being replaced by OS MasterMap Water
  Network, so River Obstacles is the open route to its culverts.  Culverts
  are points.
* **SEPA obstacles to fish passage** (Open Government Licence), in Scotland:
  the culverts among them, as points, used like River Obstacles.
* **OpenStreetMap** (ODbL; "© OpenStreetMap contributors"), read from the
  Overture Maps release: waterways tagged ``tunnel=culvert`` (or
  ``tunnel=yes``/``flooded``), as lines through the structure, and
  waterways under road and rail bridges.  Roads, tracks, railways and
  waterways are read too: where a watercourse crosses a road or railway and
  no culvert or bridge is mapped near the crossing, a culvert is assumed
  (:func:`crossing_culverts`).  Road length also gives the road density used
  to find dense urban areas (``refine.road_density``).

Culverts are burned along their whole length, extended beyond each end, and
cut below the lowest ground at their ends (:func:`burn_culverts`).  All of
it is read from S3 once per region and cached.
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

from .regions import (  # noqa: F401 (re-exported)
    ENGLAND_BBOX,
    NORTH_BBOX,
    Extract,
    region_of,
)

log = logging.getLogger(__name__)

RO_URL = ("https://services3.arcgis.com/Bb8lfThdhugyc4G3/arcgis/rest/services/"
          "River_Obstacles_Hub_-_Obstacles_Data_Public_View/FeatureServer/0/query")
RO_ATTRIBUTION = "River Obstacles: © Environment Agency copyright and/or database right 2021 (OGL)."
OVERTURE_BUCKET = "overturemaps-us-west-2"
# The release the published watersheds used.  Overture keeps only the latest releases on S3, so
# a later run has to name a current one in the environment variable OVERTURE_RELEASE.
OVERTURE_RELEASE = os.environ.get("OVERTURE_RELEASE", "2026-11-18.0")
OSM_ATTRIBUTION = "© OpenStreetMap contributors (ODbL), via Overture Maps."
TUNNEL_VALUES = ("culvert", "yes", "flooded")
ROAD_CLASSES = ("motorway", "trunk", "primary", "secondary", "tertiary", "unclassified",
                "residential", "living_street", "service", "unknown")

GB_BBOX = (0, 0, 700_000, 1_230_000)  # Great Britain, for the canals

_session = requests.Session()
_session.headers["User-Agent"] = "protected-area-watersheds (research; low volume)"
_last = [0.0]


def _polite_get(url: str, min_interval: float = 10.0, method: str = "GET", **kw) -> requests.Response:
    """Request ``url``, at least ``min_interval`` seconds after the last request, backing off and trying again
    (four times in all) when the server is busy or does not answer."""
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


SEPA_OBSTACLES = "https://map.sepa.org.uk/server/rest/services/Open/Hydrography/MapServer/5"
SEPA_ATTRIBUTION = ("Obstacles to fish passage: © Scottish Environment Protection Agency and "
                    "database right (OGL).")


def sepa_culverts(cache_dir: Path) -> gpd.GeoDataFrame:
    """Culverts among SEPA's obstacles to fish passage (points, BNG), all of Scotland: the
    Scottish counterpart of River Obstacles."""
    from .sources import download_arcgis

    path = download_arcgis(SEPA_OBSTACLES, Path(cache_dir) / "sepa_obstacles_culverts.geojson",
                           where="barrier_type = 'culvert'")
    g = gpd.read_file(path)
    return g.set_crs(27700, allow_override=True) if len(g) else gpd.GeoDataFrame(geometry=[], crs=27700)


def _wgs84_box(bbox):
    """The longitude and latitude box that contains a British National Grid ``bbox``."""
    x0, y0, x1, y1 = bbox
    t = Transformer.from_crs(27700, 4326, always_xy=True)
    xs, ys = t.transform([x0, x0, x1, x1], [y0, y1, y0, y1])
    return min(xs), min(ys), max(xs), max(ys)


def overture_releases(fs=None) -> list[str]:
    """The Overture Maps releases that can be read from S3 now, oldest first."""
    import pyarrow.fs as pafs

    if fs is None:
        proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
        fs = pafs.S3FileSystem(anonymous=True, region="us-west-2", proxy_options=proxy or None)
    return sorted(i.base_name for i in fs.get_file_info(pafs.FileSelector(f"{OVERTURE_BUCKET}/release/")))


def _overture_dataset(kind: str, bbox, extra=None):
    """The files of one Overture type (``kind``, such as ``theme=base/type=water``) in
    :data:`OVERTURE_RELEASE`, and a filter for a BNG ``bbox`` (and ``extra``) that also prunes
    row groups.  Raises, naming the current releases, if that release has been withdrawn."""
    import pyarrow.compute as pc
    import pyarrow.dataset as ds
    import pyarrow.fs as pafs

    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    fs = pafs.S3FileSystem(anonymous=True, region="us-west-2", proxy_options=proxy or None)
    try:
        d = ds.dataset(f"{OVERTURE_BUCKET}/release/{OVERTURE_RELEASE}/{kind}/", filesystem=fs, format="parquet")
    except FileNotFoundError as e:
        raise RuntimeError(f"Overture Maps release {OVERTURE_RELEASE} is no longer on S3; set the environment "
                           f"variable OVERTURE_RELEASE to one of {', '.join(overture_releases(fs))}") from e
    w, s, e, n = _wgs84_box(bbox)
    f = ((pc.field("bbox", "xmin") <= e) & (pc.field("bbox", "xmax") >= w)
         & (pc.field("bbox", "ymin") <= n) & (pc.field("bbox", "ymax") >= s))
    return d, (f if extra is None else f & extra)


def _overture(kind: str, bbox, columns, extra=None):
    """Read one Overture type for a BNG ``bbox`` into a table (see :func:`_overture_dataset`)."""
    d, f = _overture_dataset(kind, bbox, extra)
    return d.to_table(filter=f, columns=columns + ["geometry"])



def _to_bng(table, cols):
    """The columns ``cols`` of an Overture (Arrow, WGS84) table, with its geometry in British National Grid."""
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
            """Whether any part of a road or railway segment carries the ``is_bridge`` flag."""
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


CULVERT_EXTEND_M = 10.0   # lines are extended this far beyond each end
CULVERT_END_RADIUS_M = 5.0  # the channel level at an end is the lowest ground this close to it
CULVERT_DEPTH_M = 0.5     # and the culvert is cut this far below that level


def _extended(ln, ext: float):
    """``ln`` extended by ``ext`` metres straight on beyond both ends."""
    c = np.asarray(ln.coords, float)[:, :2]
    if len(c) < 2 or ext <= 0:
        return ln
    out = [c]
    for end, nxt, front in ((c[0], c[1], True), (c[-1], c[-2], False)):
        v = end - nxt
        n = np.hypot(*v)
        if n == 0:
            continue
        p = end + v / n * ext
        out = [p[None]] + out if front else out + [p[None]]
    return shapely.LineString(np.vstack(out))


def burn_culverts(z: np.ndarray, transform, lines=None, points=None, radius: float = 15.0,
                  extend: float = CULVERT_EXTEND_M, end_radius: float = CULVERT_END_RADIUS_M,
                  depth: float = CULVERT_DEPTH_M) -> int:
    """Open culverts in a DTM window (in place).  Returns the cells lowered.

    *Lines* (OSM culverted waterways, waterways under OSM bridges, and mapped
    watercourses where they cross a road or railway) are extended by ``extend``
    metres beyond both ends, so that they reach past the embankment even where
    the mapped line stops on its slope, and every cell along them is lowered
    to ``depth`` below the lowest ground within ``end_radius`` of either
    (extended) end: the channel on the lower side.
    *Points* (River Obstacles culverts, which lie on the watercourse but carry
    no direction) open a pass: every cell within ``radius`` is lowered to
    ``depth`` below the lowest elevation in that disc, which spans a typical
    road or railway embankment.
    """
    nrows, ncols = z.shape
    lowered = 0
    inv = ~transform
    er = int(np.ceil(end_radius))
    eyy, exx = np.mgrid[-er:er + 1, -er:er + 1]
    edisc = (exx ** 2 + eyy ** 2) <= end_radius ** 2

    def cell(x, y):
        """Row and column of the cell that holds a point."""
        c, r = inv * (x, y)
        return int(np.floor(r)), int(np.floor(c))

    def end_level(x, y):
        """Lowest ground within the search radius of a culvert end, or NaN off the grid."""
        r, c = cell(x, y)
        r0, r1, c0, c1 = r - er, r + er + 1, c - er, c + er + 1
        if r1 <= 0 or c1 <= 0 or r0 >= nrows or c0 >= ncols:
            return np.nan
        rr0, cc0 = max(r0, 0), max(c0, 0)
        win = z[rr0:min(r1, nrows), cc0:min(c1, ncols)]
        d = edisc[rr0 - r0:rr0 - r0 + win.shape[0], cc0 - c0:cc0 - c0 + win.shape[1]]
        v = win[d]
        v = v[np.isfinite(v)]
        return float(v.min()) if v.size else np.nan

    if lines is not None:
        for g in lines:
            parts = getattr(g, "geoms", [g])
            for ln in parts:
                if ln.is_empty or ln.geom_type != "LineString":
                    continue
                ln = _extended(ln, extend)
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
                ends = [end_level(x, y) for x, y in (ln.coords[0], ln.coords[-1])]
                ends = [e for e in ends if np.isfinite(e)]
                if not ends:
                    continue
                level = np.float32(min(ends) - depth)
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
            level = np.float32(np.nanmin(vals) - depth)
            sel = disc & (win > level)
            win[sel] = level
            lowered += int(sel.sum())
    return lowered


# --- extracts for the full 1 m run -----------------------------------------

BRIDGE_BUFFER_M = 15.0


def _scan(kind: str, bbox, columns, extra=None):
    """Batches of one Overture type for a BNG ``bbox`` (see :func:`_overture_dataset`)."""
    d, f = _overture_dataset(kind, bbox, extra)
    yield from d.scanner(filter=f, columns=columns + ["geometry"], batch_size=65536).to_batches()


def osm_canals(dest: Path, bbox) -> Path:
    """Write (once) the OSM canals and the waterways carried on a bridge in BNG ``bbox`` to
    GeoParquet ``dest`` (lines, from the Overture Maps release's ``source_tags``; ODbL):
    ``waterway``, ``bridge`` (``aqueduct``, ``yes``, ...) and ``tunnel`` tags and ``name``."""
    import pyarrow.compute as pc

    dest = Path(dest)
    if dest.exists():
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    for b in _scan("theme=base/type=water", bbox, ["subtype", "class", "source_tags"],
                   pc.field("subtype").isin(["stream", "river", "canal", "water"])):
        geoms = shapely.from_wkb(b.column("geometry").to_numpy(zero_copy_only=False))
        lines = np.isin(shapely.get_type_id(geoms), [1, 5])
        for g, tg, ok in zip(geoms, b.column("source_tags").to_pylist(), lines):
            tg = dict(tg) if tg else {}
            ww, br = tg.get("waterway"), tg.get("bridge")
            if ok and ww and (ww == "canal" or br not in (None, "no", "low_water_crossing")):
                rows.append((ww, br, tg.get("tunnel"), tg.get("name"), g))
    to_bng = Transformer.from_crs(4326, 27700, always_xy=True).transform
    geom = shapely.transform(np.array([r[4] for r in rows], dtype=object),
                             lambda xy: np.column_stack(to_bng(xy[:, 0], xy[:, 1])))
    g = gpd.GeoDataFrame({k: [r[j] for r in rows] for j, k in enumerate(("waterway", "bridge", "tunnel", "name"))},
                         geometry=geom, crs=27700)
    g = g[g.intersects(shapely.box(*bbox))]
    tmp = dest.with_suffix(".part")
    g.to_parquet(tmp)
    tmp.replace(dest)
    log.info("OSM canals: %d lines; waterways on bridges: %d", (g.waterway == "canal").sum(), g.bridge.notna().sum())
    return dest


def canals(cache_dir: Path) -> Path:
    """Fetch (once) :func:`osm_canals` for Great Britain into ``cache_dir`` (``<workdir>/refine``),
    where the refinement's seed rule looks for it. Every region shares the one extent."""
    return osm_canals(Path(cache_dir) / "osm_canals_gb.parquet", GB_BBOX)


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
    """The extracts of the region whose run ``cache_dir`` (``<workdir>/refine``) belongs to:
    for England ``ENGLAND_BBOX`` and ``NORTH_BBOX`` (see :mod:`.regions`)."""
    return [extracts(cache_dir, e.bbox, e.name, e) for e in region_of(Path(cache_dir).parent).extracts]


def _clip(src: Path, dest: Path, bbox) -> Path:
    """Write the features of GeoParquet ``src`` that intersect ``bbox`` to ``dest``."""
    g = gpd.read_parquet(src)
    g[g.intersects(shapely.box(*bbox))].to_parquet(dest)
    return dest


def _clip_parent(paths: dict[str, Path], cache_dir: Path, spec: Extract | None, bbox) -> bool:
    """Make the missing files of ``paths`` by clipping those of the extract's parent, where
    the cache directory holds them (as when Scotland's run reuses England's downloads);
    returns False, having done nothing, if it does not."""
    if spec is None or not spec.parent:
        return False
    src = {k: Path(cache_dir) / f"{k}_{spec.parent}.parquet" for k, p in paths.items() if not p.exists()}
    if not all(p.exists() for p in src.values()):
        return False
    for k, p in src.items():
        _clip(p, paths[k], bbox)
    return True


def extracts(cache_dir: Path, bbox=ENGLAND_BBOX, name: str = "england",
             spec: Extract | None = None) -> dict[str, Path]:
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
    if _clip_parent(paths, cache_dir, spec, bbox):
        return paths
    to_bng = Transformer.from_crs(4326, 27700, always_xy=True).transform

    if not paths["ro_culverts"].exists() and spec is not None and spec.points == "sepa":
        g = sepa_culverts(cache_dir)
        g[["id", "barrier_type", "geometry"]].to_parquet(paths["ro_culverts"])
        log.info("SEPA obstacles: %d culverts", len(g))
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


# --- crossings of mapped watercourses with roads and railways ----------------

NETWORK_ROAD_CLASSES = ROAD_CLASSES + ("track",)
NETWORK_RAIL_CLASSES = ("standard_gauge", "narrow_gauge", "light_rail", "unknown")
CROSSING_HALF_M = 25.0      # a crossing culvert runs this far along the watercourse each side
CROSSING_CLEAR_M = 20.0     # no crossing culvert within this distance of a mapped culvert or bridge


def network_extracts(cache_dir: Path, bbox=ENGLAND_BBOX, name: str = "england",
                     spec: Extract | None = None) -> dict[str, Path]:
    """Fetch (once) roads and railways, and OSM waterway lines that are not culverted, for ``bbox``.

    ``roads_<name>.parquet``: Overture transportation segments (BNG) of the classes in
    :data:`NETWORK_ROAD_CLASSES` and :data:`NETWORK_RAIL_CLASSES`, with ``subtype`` and
    ``class``.  ``waterways_<name>.parquet``: OSM waterway lines (canals and culverted
    stretches excluded), with ``waterway``.
    """
    import pyarrow.compute as pc

    cache_dir = Path(cache_dir)
    paths = {k: cache_dir / f"{k}_{name}.parquet" for k in ("roads", "waterways")}
    if _clip_parent(paths, cache_dir, spec, bbox):
        return paths
    to_bng = Transformer.from_crs(4326, 27700, always_xy=True).transform
    tr = lambda g: shapely.transform(g, lambda xy: np.column_stack(to_bng(xy[:, 0], xy[:, 1])))
    if not paths["roads"].exists():
        sub, cls, geoms = [], [], []
        for b in _scan("theme=transportation/type=segment", bbox, ["subtype", "class"],
                       pc.field("subtype").isin(["road", "rail"])):
            g = shapely.from_wkb(b.column("geometry").to_numpy(zero_copy_only=False))
            s_ = np.array(b.column("subtype").to_pylist(), object)
            c_ = np.array(b.column("class").to_pylist(), object)
            ok = ((s_ == "road") & np.isin(c_, list(NETWORK_ROAD_CLASSES))) | \
                 ((s_ == "rail") & np.isin(c_, list(NETWORK_RAIL_CLASSES)))
            sub.append(s_[ok]); cls.append(c_[ok]); geoms.append(g[ok])
        gpd.GeoDataFrame({"subtype": np.concatenate(sub), "class": np.concatenate(cls)},
                         geometry=tr(np.concatenate(geoms)), crs=27700).to_parquet(paths["roads"])
    if not paths["waterways"].exists():
        ww, geoms = [], []
        for b in _scan("theme=base/type=water", bbox, ["subtype", "class", "source_tags"],
                       pc.field("subtype").isin(["stream", "river", "canal", "water"])):
            g = shapely.from_wkb(b.column("geometry").to_numpy(zero_copy_only=False))
            lines = np.isin(shapely.get_type_id(g), [1, 5])
            for gg, tg, ok in zip(g, b.column("source_tags").to_pylist(), lines):
                tg = dict(tg) if tg else {}
                w = tg.get("waterway")
                if (ok and w in ("river", "stream", "drain", "ditch")
                        and tg.get("tunnel") not in TUNNEL_VALUES):
                    ww.append(w); geoms.append(gg)
        gpd.GeoDataFrame({"waterway": ww}, geometry=tr(np.array(geoms)), crs=27700).to_parquet(paths["waterways"])
    return paths


def crossing_culverts(cache_dir: Path, rivers_gpkg: Path, bbox=ENGLAND_BBOX, name: str = "england",
                      spec: Extract | None = None) -> Path:
    """Fetch (once) culverts where a mapped watercourse crosses a road or railway.

    A watercourse (an OSM waterway from :func:`network_extracts`, or an OS Open Rivers
    link other than a canal) that crosses a road, track or railway must pass under it,
    through a culvert or a bridge.  Where no OSM culvert, River Obstacles culvert or OSM
    bridge is mapped within :data:`CROSSING_CLEAR_M` of the crossing, the watercourse
    within :data:`CROSSING_HALF_M` of it is written to ``crossing_culverts_<name>.parquet``
    (lines, BNG; columns ``source`` and ``crossing``, the road or rail class), to be
    opened like a mapped culvert.
    """
    import pyogrio
    import shapely.ops

    cache_dir = Path(cache_dir)
    out = cache_dir / f"crossing_culverts_{name}.parquet"
    if out.exists():
        return out
    if _clip_parent({"crossing_culverts": out}, cache_dir, spec, bbox):
        return out
    net = network_extracts(cache_dir, bbox, name, spec)
    ex = extracts(cache_dir, bbox, name, spec)
    roads = gpd.read_parquet(net["roads"])
    rcls = np.where(roads.subtype.values == "rail", "rail", roads["class"].values)
    rg = roads.geometry.values
    del roads
    ww = gpd.read_parquet(net["waterways"]).geometry.values
    rv = pyogrio.read_dataframe(rivers_gpkg, layer="watercourse_link", columns=["form"], bbox=bbox)
    rv = rv[rv.form != "canal"].geometry.values
    clear = np.concatenate([gpd.read_parquet(ex[k]).geometry.values
                            for k in ("osm_culverts", "osm_bridge_waterways", "ro_culverts")])
    ctree = shapely.STRtree(clear)
    rtree = shapely.STRtree(rg)
    rows = []
    for source, lines in (("osm", ww), ("os_open_rivers", rv)):
        lines = np.asarray(shapely.line_merge(lines), object)
        li, ri = rtree.query(lines, predicate="intersects")
        pts = shapely.intersection(lines[li], rg[ri])
        for l, r, p in zip(li, ri, pts):
            for q in shapely.get_parts(p):
                if q.geom_type != "Point":
                    q = shapely.centroid(q)
                rows.append((source, rcls[r], l, q))
        log.info("%s: %d watercourse-road crossings", source, len(rows))
    src = np.array([r[0] for r in rows], object)
    kind = np.array([r[1] for r in rows], object)
    li = np.array([r[2] for r in rows])
    pt = np.array([r[3] for r in rows], object)
    near = np.zeros(len(pt), bool)
    near[np.unique(ctree.query(pt, predicate="dwithin", distance=CROSSING_CLEAR_M)[0])] = True
    # one crossing per place (a road can be split into several segments at a crossing)
    key = np.char.add(np.char.add((shapely.get_x(pt) // 5).astype(int).astype(str), "_"),
                      (shapely.get_y(pt) // 5).astype(int).astype(str))
    _, first = np.unique(key, return_index=True)
    keep = np.zeros(len(pt), bool)
    keep[first] = True
    keep &= ~near
    geoms = []
    for s_, l, p in zip(src[keep], li[keep], pt[keep]):
        line = (ww if s_ == "osm" else rv)[l]
        line = shapely.line_merge(line)
        if line.geom_type != "LineString":
            line = min(shapely.get_parts(line), key=lambda g: g.distance(p))
        d = line.project(p)
        geoms.append(shapely.ops.substring(line, max(d - CROSSING_HALF_M, 0), min(d + CROSSING_HALF_M, line.length)))
    gpd.GeoDataFrame({"source": src[keep], "crossing": kind[keep]}, geometry=geoms, crs=27700).to_parquet(out)
    log.info("crossing culverts: %d (of %d crossings; %d already have a culvert or bridge)",
             int(keep.sum()), len(pt), int(near.sum()))
    return out


def crossing_files(cache_dir: Path) -> list[Path]:
    """Where :func:`all_crossing_culverts` writes the crossing culverts of the region whose
    run ``cache_dir`` (``<workdir>/refine``) belongs to."""
    return [Path(cache_dir) / f"crossing_culverts_{e.name}.parquet"
            for e in region_of(Path(cache_dir).parent).extracts]


def all_crossing_culverts(cache_dir: Path, rivers_gpkg: Path) -> list[Path]:
    """:func:`crossing_culverts` for each extract of the region (see :func:`all_extracts`)."""
    out = []
    canals(cache_dir)
    for e in region_of(Path(cache_dir).parent).extracts:
        network_extracts(cache_dir, e.bbox, e.name, e)
        out.append(crossing_culverts(cache_dir, rivers_gpkg, e.bbox, e.name, e))
    return out
