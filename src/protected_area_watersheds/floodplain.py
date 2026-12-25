"""Rivers beside or inside a floodplain or wetland site that flood it.

At 1 m a river counts as entering a site only if its mapped channel runs inside the polygon
(method, step 9).  That is right for a wood on the bank or a cliff above the river, but a
floodplain meadow, marsh or reedbed beside a river is flooded by it.  This module finds those
sites and writes the stretches of river that flood each one to
``refine/floodplain_rivers.parquet``; :func:`refine.plan_floodplain` then adds the rivers'
catchments, seeding the site's watershed from those stretches as well as from the site.
``refine/floodplain_sites.parquet`` keeps the rivers' names and each site's watershed without
them, for the fields ``flood_rivers`` and ``watershed_area_local_km2``.

Each separate area of a site (parts under :data:`GAP_M` apart) is tested, as a river inside any
part of a site counts too.  A river within :data:`RIVER_M` of an area, or inside it, is
connected to it if

* the site's watershed does not hold it (it leaves out most of the banks at the site, or is
  under half the size of the river's catchment), the catchment is at least :data:`MIN_KM2`,
  and the river has not just run through the area (as the burn leaving a loch has).  A side
  arm has the catchment of the river that feeds it (:func:`feeder`), and a twin channel
  close beside the river counts with it (:func:`twins`);
* at least :data:`NEW_SHARE` of its catchment, and :data:`MIN_KM2`, is land the watershed does
  not hold (a block cut off from the site, see :mod:`.stranded`, does not count as held);
* at least :data:`FLOOD_SHARE` of the area lies in the 1 in 100 year flood zone (1 in 200 in
  Scotland), in a part of the zone that touches the river within :data:`LOCAL_M`;
* the area is floodplain or wetland habitat: at least :data:`WET_SHARE` of it is mapped as
  such, or, if at least :data:`WOOD_FLOOD_SHARE` of it floods, as wet habitat or woodland; and
* it is not a river itself (:func:`river_site`), nor one of :data:`LEAVE`.

A river's catchment is traced on the grid of the freshwater-route rule, which follows river
water down through tidal reaches and never up them, so a marsh beside a tidal river gets the
land upstream of it and nothing from the estuary below; such a site is then ``via_sea``.  Sites
that were ``via_sea`` already keep that rule's answer and are not tested.

Flood zones: Environment Agency *Flood Map for Planning - Flood Zones* (zone 3,
without what only the sea floods), Natural Resources Wales *Flood Zones - Rivers* (zone 3) and SEPA *River Flooding - Medium
Likelihood*.  They ignore flood defences and pumps.  Habitats: Natural England *Priority
Habitats Inventory*, NRW's priority habitat layers and NatureScot *Habitat Map of Scotland*.

    python -m protected_area_watersheds.floodplain --workdir W --outdir OUT --table sites.csv
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor
from multiprocessing import get_context
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import requests
import shapely
from rasterio.features import rasterize
from rasterio.transform import from_origin

from .hydrology import NODATA, upstream_cells
from .stranded import Rivers, _grid, read_rivers, scan

log = logging.getLogger(__name__)

LAYERS = ("spa", "sac", "ramsar", "sssi")
RIVER_M = 100.0  # m: how close a river beside a site must pass
LOCAL_M = 3000.0  # m: flood zone further than this from the passing stretch is not counted
MIN_KM2 = 1.0  # km2: smaller catchments are left to the 1 m terrain
GAP_M = 100.0  # m: parts of a site closer than this are one area
MIN_HA = 0.5  # ha: smaller areas of a site are not tested (unless it has no larger one)
FLOOD_SHARE = 0.5  # share of an area that the river must flood
WET_SHARE = 0.25  # share of an area that must be floodplain or wetland habitat
WOOD_FLOOD_SHARE = 0.75  # above this share flooded, woodland counts as wet woodland
UP_LINKS = 5  # river links followed upstream, to the site a river has left or an arm's feeder
FEED_RATIO = 2.0  # an arm's feeder has at least this many times its catchment
NEW_SHARE = 0.1  # share of the river's catchment that must be new to the watershed
THROUGH_SHARE = 0.5  # share of the river's flow that must not have come through the site
CHANNEL_M, CHANNEL_SHARE = 30.0, 0.5  # a site mostly this close to its own river is a river
STEP_M = 10.0  # m: spacing of the points that test where a river runs
TWIN_M, TWIN_MIN_M = 30.0, 50.0  # m: a second channel this close to the river, for at least this far
JOIN_M = 3.0  # m: gaps bridged in the flood zone (tile lines, narrow banks)

# Sites that pass the tests but are designated for something a river does not feed.
LEAVE = {
    ("sssi", "1006181"): "bat roost",  # Iford Manor
    ("sssi", "1001404"): "bat roost",  # Old Ironstone Works, Mells
    ("sssi", "1627"): "bat roost",  # Dolorgan Barn
    ("sssi", "1647"): "loch that drains into the river",  # Woodhall Loch
    ("sssi", "301"): "loch that drains into the river",  # Cam Loch, 5 m above it
    ("spa", "UK9001511"): "loch that drains into the river",  # Inverpolly lochs (Cam Loch)
    ("sssi", "640"): "wooded islands in a loch",  # Fionn Loch Islands
    ("sssi", "1362"): "dry woodland on the bank",  # River Lyon Bank
    ("sssi", "1533"): "dry woodland on the bank",  # Thistle Brig
    ("sssi", "1002099"): "rock exposure",  # Temeside
    ("sssi", "1002881"): "geological site",  # Adventurers' Land
    ("sssi", "1002935"): "the 50 m grid sends the Welland down its drains",  # Baston and Thurlby Fens
}
# Wetlands that the habitat inventories map only in part.
WETLAND = {
    ("sssi", "1042"): "fen in a former loch",  # Loch of Winless
    ("sssi", "1002867"): "gravel pits",  # Attenborough
    ("sssi", "1000509"): "gravel pits",  # Wraysbury and Hythe End
    ("spa", "UK9012171"): "gravel pits",  # South West London Waterbodies
    ("ramsar", "UK11065"): "gravel pits",
    ("sssi", "1002026"): "gravel pits",  # Cotswold Water Park
    ("sssi", "1002943"): "gravel pits",  # Deeping
    ("sssi", "1003229"): "flood meadow",  # Fulford Ings
    ("sssi", "1003308"): "flood meadow",  # Naburn Marsh
    ("sssi", "1007188"): "flood meadow",  # Racecourse Meadow
    ("sssi", "1002778"): "wet woodland",  # Alder Carr
    ("sssi", "1002847"): "wet woodland",  # Thriplow Peat Holes
    ("sac", "UK0012789"): "inland salt marsh",  # Pasturefields
    ("sssi", "1002313"): "inland salt marsh",
    ("sac", "UK0012816"): "river gravels",  # Tyne and Allen
    ("sssi", "1003670"): "river gravels",  # Wharmley Riverside
}

# What counts as floodplain or wetland habitat, and as woodland, in each country's inventory:
# words in the main habitat (England), Phase 1 codes (Wales), EUNIS codes (Scotland).  Blanket and
# raised bogs are left out: rain feeds them, not rivers.
HABITATS = {
    "england": (("grazing marsh", "lowland meadow", "fen", "reedbed", "purple moor", "hay meadow",
                 "saltmarsh"), ("woodland",)),
    "wales": (("B.2.1", "B.5", "D.5", "E.2", "E.3", "F.", "G.1", "H.2"), ("A.1", "A.2")),
    "scotland": (("A2.5", "C1", "C3", "D2", "D4", "D5", "E2.1", "E3", "F9", "G1.1", "G1.2", "G1.4", "G1.51"), ("G1", "F3")),
}
PHI = ("https://environment.data.gov.uk/spatialdata/priority-habitat-inventory-england/wfs",
       "dataset-92b43165-0dd0-4e69-a712-1e49bb5aa0d0:Priority_Habitat_Inventory_England")
# The Phase 1 survey is in two layers; the second has most lowland sites.
NRW_PHASE1 = [("https://datamap.gov.wales/geoserver/ows", "geonode:nrw_phase1_" + k)
              for k in ("habitat", "vegetation_voronoi")]
NRW_MARSH = ("https://datamap.gov.wales/geoserver/ows",
             "geonode:nrw_prty_hab_coast_grzng_marsh_and_floodpln_grsslnd")
HABMOS = ("https://services1.arcgis.com/LM9GyVFsughzHdbO/arcgis/rest/services/Habitat_Map_of_Scotland"
          "/FeatureServer/0/query")

EA_ZONES = ("https://environment.data.gov.uk/spatialdata/flood-map-for-planning-flood-zones/wfs",
            "dataset-04532375-a198-476e-985e-0579a0a11b47:Flood_Zones_2_3_Rivers_and_Sea")
NRW_ZONES = ("https://datamap.gov.wales/geoserver/ows", "inspire-nrw:NRW_FLOODZONE_RIVERS")
SEPA_ZONES = ("https://map.sepa.org.uk/server/rest/services/Open/River_Flooding_Medium_Likelihood"
              "/FeatureServer/1/query")


def _get(session, source, box, page: int = 1000) -> gpd.GeoDataFrame:
    """Features of ``source`` (a WFS ``(url, type)`` or an ArcGIS query URL) that touch
    ``box`` (whole metres), clipped to it."""
    out, start = [], 0
    while True:
        if isinstance(source, str):
            url, par = source, dict(
                where="1=1", geometry=",".join(map(str, box)), geometryType="esriGeometryEnvelope", inSR=27700,
                outSR=27700, spatialRel="esriSpatialRelIntersects", outFields="*", f="geojson",
                resultOffset=start, resultRecordCount=page)
        else:
            url, par = source[0], dict(
                service="WFS", version="2.0.0", request="GetFeature", typeNames=source[1], srsName="EPSG:27700",
                outputFormat="application/json", bbox=",".join(map(str, box)) + ",EPSG:27700",
                count=page, startIndex=start)
        for k in range(5):
            try:
                r = session.get(url, params=par, timeout=90)
                r.raise_for_status()
                got = r.json()["features"]
                break
            except (requests.RequestException, ValueError, KeyError):
                if k == 4:
                    raise
                time.sleep(4 * 2 ** k)
        if got:
            out.append(gpd.GeoDataFrame.from_features(got, crs=27700))
        if len(got) < page:
            break
        start += page
    if not out:
        return gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs=27700)
    d = pd.concat(out, ignore_index=True)
    d = d.set_geometry(gpd.GeoSeries(shapely.clip_by_rect(shapely.make_valid(d.geometry.values), *box), crs=27700))
    return d[~d.geometry.is_empty].reset_index(drop=True)


def _zones(session, region: str, box) -> gpd.GeoDataFrame:
    """River flood zones inside ``box``: Flood Zone 3 in England and Wales, the medium likelihood extent in
    Scotland, without those flooded from the sea alone."""
    d = _get(session, {"england": EA_ZONES, "wales": NRW_ZONES, "scotland": SEPA_ZONES}[region], box)
    zone = d["flood_zone"] if "flood_zone" in d else d["risk"] if "risk" in d else pd.Series("3", index=d.index)
    keep = zone.astype(str).str.contains("3")
    if "flood_source" in d:  # flooding from the sea alone is tidal inflow, not the river's
        keep &= d["flood_source"] != "sea"
    return d.loc[keep, ["geometry"]].reset_index(drop=True)


def _habitats(session, region: str, box) -> gpd.GeoDataFrame:
    """Habitat polygons as ``wet`` or ``wood``, with the share of the polygon they cover."""
    if region == "wales":
        d = pd.concat([_get(session, k, box) for k in NRW_PHASE1], ignore_index=True)
        marsh = _get(session, NRW_MARSH, box)
        kind = d["phase1_code"] if "phase1_code" in d else pd.Series("", index=d.index)
        extra = marsh[["geometry"]].assign(wet=True, wood=False, share=1.0)
    elif region == "scotland":
        d, extra = _get(session, HABMOS, box), None
        kind = d["HABITAT_CODE"] if "HABITAT_CODE" in d else pd.Series("", index=d.index)
    else:
        d, extra = _get(session, PHI, box), None
        kind = d["mainhabs"].str.lower() if "mainhabs" in d else pd.Series("", index=d.index)
    kind = kind.fillna("").astype(str)
    wet, wood = HABITATS[region]
    hit = (lambda words: kind.map(lambda v: any(w in v for w in words))) if region == "england" else (
        lambda codes: kind.map(lambda v: v.startswith(codes)))
    share = pd.to_numeric(d["HAB_PROP"], errors="coerce").fillna(1.0) if "HAB_PROP" in d else 1.0
    out = d[["geometry"]].assign(wet=hit(wet).astype(bool), wood=hit(wood).astype(bool), share=share)
    if extra is not None:
        out = pd.concat([out, extra], ignore_index=True)
    return gpd.GeoDataFrame(out[out.wet | out.wood], geometry="geometry", crs=27700).reset_index(drop=True)


def _split(b, size: int = 5000) -> list[tuple]:
    """A box (whole metres) in pieces of at most ``size``: servers time out on large ones."""
    xs, ys = ([*range(b[k], b[k + 2], size), b[k + 2]] for k in (0, 1))
    return [(x0, y0, x1, y1) for x0, x1 in zip(xs, xs[1:]) for y0, y1 in zip(ys, ys[1:])]


def _around(what, region: str, sites: np.ndarray, margin: float, cache: Path, near=None) -> gpd.GeoDataFrame:
    """``what(session, region, box)`` around each part of ``sites``; each box is cached, so a
    run cut short resumes.  Of a large site, only the pieces within :data:`LOCAL_M` of the
    lines ``near`` are read."""
    cache.mkdir(parents=True, exist_ok=True)
    m = margin
    boxes = shapely.box(*(shapely.bounds(shapely.get_parts(sites)) + [-m, -m, m, m]).T)
    boxes = [tuple(int(round(v)) for v in b) for b in shapely.bounds(shapely.get_parts(shapely.union_all(boxes)))]
    boxes = [q for b in boxes for q in _split(b)]
    if near is not None:
        tiles = shapely.box(*np.array(boxes).T)
        ok = np.zeros(len(tiles), bool)
        ok[shapely.STRtree(tiles).query(near, predicate="dwithin", distance=LOCAL_M + margin)[1]] = True
        ground = np.zeros(len(tiles), bool)
        ground[shapely.STRtree(tiles).query(shapely.get_parts(sites), predicate="dwithin", distance=margin)[1]] = True
        boxes = [b for b, k in zip(boxes, ok & ground) if k]
    session = requests.Session()

    def one(b):
        """The features of one box, read from the cache or downloaded into it."""
        f = cache / ("_".join(map(str, b)) + ".parquet")
        if not f.exists():
            what(session, region, b).to_parquet(f.with_suffix(".part"))
            os.replace(f.with_suffix(".part"), f)
            time.sleep(0.2)
        return gpd.read_parquet(f)

    with ThreadPoolExecutor(2) as ex:
        got = list(ex.map(one, boxes))
    log.info("%s: %d boxes, %d features", cache.name, len(boxes), sum(map(len, got)))
    # the columns are there even if there is no box to read
    none = gpd.GeoDataFrame({"wet": np.zeros(0, bool), "wood": np.zeros(0, bool)}, geometry=[], crs=27700)
    d = pd.concat(got, ignore_index=True) if got else none
    return gpd.GeoDataFrame(d, geometry="geometry", crs=27700)


def _flow(line, grid: dict) -> float:
    """Median 50 m catchment (km2) along a river link."""
    n = max(int(line.length // 25), 1)
    xy = shapely.get_coordinates(shapely.line_interpolate_point(line, (np.arange(n) + 0.5) / n, normalized=True))
    c = ((xy[:, 0] - grid["x0"]) // 50).astype(np.int64)
    r = ((grid["y1"] - xy[:, 1]) // 50).astype(np.int64)
    ok = (r >= 0) & (r < grid["nr"]) & (c >= 0) & (c < grid["nc"])
    return float(np.median(grid["acc"][r[ok] * grid["nc"] + c[ok]])) * 0.0025 if ok.any() else 0.0


def _points(lines) -> tuple[np.ndarray, np.ndarray]:
    """Points every :data:`STEP_M` along ``lines``, and the line each belongs to."""
    n = np.maximum((shapely.length(lines) // STEP_M).astype(int), 1)
    at = np.concatenate([(np.arange(k) + 0.5) / k for k in n]) if len(n) else np.zeros(0)
    which = np.repeat(np.arange(len(lines)), n)
    return shapely.line_interpolate_point(np.asarray(lines)[which], at, normalized=True), which


def areas(site) -> list:
    """The separate areas of a site: its parts, grouped where under :data:`GAP_M` apart."""
    parts = shapely.get_parts(site)
    if len(parts) == 1:
        return [site]
    near = shapely.get_parts(shapely.union_all(shapely.buffer(shapely.simplify(parts, 5.0), GAP_M / 2 + 5, quad_segs=2)))
    at, group = shapely.STRtree(near).query(shapely.point_on_surface(parts), predicate="intersects")
    out = [shapely.multipolygons(parts[at[group == g]]) for g in np.unique(group)]
    big = [a for a in out if a.area >= MIN_HA * 1e4]
    return big or [max(out, key=lambda a: a.area)]


def feeder(k: int, rivers: Rivers, grid: dict) -> tuple[int, float]:
    """The link that sets the catchment (km2) of link ``k``: itself, or for a side arm, which
    the 50 m flow grid leaves dry, the river upstream that feeds it."""
    up = rivers.upstream(k, UP_LINKS)
    up = up[~rivers.canal[up]]
    flow = np.array([_flow(rivers.geom[j], grid) for j in up])
    own = _flow(rivers.geom[k], grid)
    if len(up) and flow.max() >= FEED_RATIO * max(own, 0.0025):
        return int(up[flow.argmax()]), float(flow.max())
    return k, own


def passing(site, watershed, rivers: Rivers, grid: dict) -> list[int]:
    """The links beside or inside ``site`` that its ``watershed`` does not hold: it covers under
    half of the points beside the site, or is itself under half the size of the link's
    catchment (then it holds the banks at the site, not the river)."""
    shapely.prepare(site)
    k = rivers.tree.query(site, predicate="dwithin", distance=RIVER_M)
    k = k[~rivers.canal[k]]
    if not len(k):
        return []
    pts, which = _points(rivers.geom[k])
    inside = np.bincount(which[shapely.contains(site, pts)], minlength=len(k)) > 0
    near = shapely.dwithin(site, pts, RIVER_M)
    if not near.any():
        return []
    shapely.prepare(watershed)
    held = np.bincount(which[near][shapely.contains(watershed, pts[near])], minlength=len(k))
    beside = np.bincount(which[near], minlength=len(k))
    out = []
    for j, h, n in zip(map(int, k), np.where(inside, beside, held), beside):
        km2 = feeder(j, rivers, grid)[1] if n else 0.0
        if km2 >= MIN_KM2 and (h < 0.5 * n or watershed.area / 1e6 < 0.5 * km2):
            out.append(j)
    return sorted(out)


def through(area, k: int, rivers: Rivers, grid: dict) -> bool:
    """Whether most of the water of link ``k`` has just run through ``area`` in the links
    upstream of it."""
    up = rivers.upstream(k, UP_LINKS)
    up = up[(up != k) & shapely.intersects(area, rivers.geom[up])]
    if not len(up):
        return False
    q, w = _points(rivers.geom[up])
    up = up[np.unique(w[shapely.contains(area, q)])]
    return bool(len(up)) and max(_flow(rivers.geom[m], grid) for m in up) >= THROUGH_SHARE * feeder(k, rivers, grid)[1]


def river_site(site, rivers: Rivers) -> bool:
    """Whether an area is mostly the channel of a river mapped inside it."""
    k = rivers.tree.query(site, predicate="intersects")
    k = k[~rivers.canal[k]]
    if not len(k):
        return False
    b = shapely.box(*site.bounds).buffer(CHANNEL_M).bounds
    reach = shapely.union_all(shapely.buffer(shapely.clip_by_rect(rivers.geom[k], *b), CHANNEL_M, quad_segs=2))
    return shapely.intersection(site, reach).area >= CHANNEL_SHARE * site.area


def flooded(area, links, rivers: Rivers, zones: gpd.GeoSeries) -> tuple[list[int], float]:
    """Those of ``links`` whose flood zone reaches ``area``, and the share of it they flood
    (or, where the whole flood zone covers under :data:`FLOOD_SHARE`, no links and that
    larger share)."""
    k = zones.sindex.query(area, predicate="dwithin", distance=JOIN_M)
    z = shapely.clip_by_rect(zones.values[k], *(np.array(area.bounds) + [-10, -10, 10, 10]))
    z = shapely.make_valid(shapely.simplify(z, 1.0))
    most = shapely.area(shapely.intersection(shapely.buffer(z, JOIN_M, quad_segs=2), area)).sum()
    if most < FLOOD_SHARE * area.area:
        return [], float(most / area.area)
    m = RIVER_M + 40
    b = np.array(area.bounds) + [-m, -m, m, m]
    z = shapely.clip_by_rect(zones.values[zones.sindex.query(shapely.box(*b))], *b)
    z = shapely.make_valid(shapely.simplify(z[~shapely.is_empty(z)], 1.0))
    comps = shapely.get_parts(shapely.union_all(shapely.buffer(z, JOIN_M, quad_segs=2)))
    comps = comps[shapely.intersects(comps, area)]
    wet, used = [], []
    for k in links:
        hit = comps[shapely.intersects(comps, rivers.geom[k])]
        if len(hit) and shapely.dwithin(rivers.geom[k], area, RIVER_M):
            used.append(int(k))
            reach = shapely.buffer(shapely.clip_by_rect(rivers.geom[k], *b), LOCAL_M, quad_segs=4)
            wet.append(shapely.intersection(shapely.union_all(hit), reach))
    share = shapely.intersection(shapely.union_all(wet), area).area / area.area if wet else 0.0
    return used, float(share)


def _cover(d: gpd.GeoDataFrame, site) -> float:
    """Share of ``site`` under the polygons ``d`` (mosaic polygons count by their share)."""
    k = d.sindex.query(site, predicate="intersects")
    if not len(k):
        return 0.0
    d = d.iloc[k]
    whole = d[d.share >= 0.999].geometry.values
    whole = shapely.union_all(shapely.make_valid(whole)) if len(whole) else shapely.Polygon()
    mixed = d[d.share < 0.999]
    a = shapely.intersection(whole, site).area + (
        shapely.area(shapely.intersection(shapely.make_valid(mixed.geometry.values), site)) * mixed.share.values).sum()
    return min(float(a / site.area), 1.0)


def _cells(pts, grid: dict) -> np.ndarray:
    """The 50 m cell of each point, or -1 outside the grid."""
    c = ((shapely.get_x(pts) - grid["x0"]) // 50).astype(np.int64)
    r = ((grid["y1"] - shapely.get_y(pts)) // 50).astype(np.int64)
    ok = (r >= 0) & (r < grid["nr"]) & (c >= 0) & (c < grid["nc"])
    return np.where(ok, r * grid["nc"] + c, -1)


def stretch(line, link, grid: dict):
    """The part of ``line``, a piece of river ``link``, that runs on the link's own 50 m cells:
    where it meets a much larger river, it can touch that river's cells."""
    cells = _cells(_points(np.atleast_1d(link))[0], grid)
    limit = max(FEED_RATIO * np.quantile(grid["acc"][cells[cells >= 0]], 0.75) * 0.0025, MIN_KM2) if (
        cells >= 0).any() else MIN_KM2
    out = []
    for part in shapely.get_parts(line):
        if shapely.get_type_id(part) != 1 or part.length == 0:
            continue
        xy = shapely.get_coordinates(shapely.segmentize(part, STEP_M))
        # every cell the line crosses holds a corner of the 10 m box round one of its points
        ok = np.ones(len(xy), bool)
        for dx, dy in ((-1, -1), (-1, 1), (1, -1), (1, 1)):
            cells = _cells(shapely.points(xy + np.array([dx, dy]) * STEP_M / 2), grid)
            ok &= (cells >= 0) & (grid["acc"][np.maximum(cells, 0)] * 0.0025 <= limit)
        edge = np.flatnonzero(np.diff(np.r_[False, ok, False].astype(int)))
        out += [shapely.linestrings(xy[a:b]) for a, b in zip(edge[::2], edge[1::2]) if b - a > 1]
    return shapely.multilinestrings(out) if out else shapely.MultiLineString()


def twins(line, k: int, rivers: Rivers, grid: dict):
    """The parts of other mapped channels that run beside ``line``, a stretch of river ``k``.

    Some fen and mill rivers have two channels a few metres apart (the Little Wilbraham River
    and New Cut), and the 1 m terrain can put the river in either, while the 50 m grid sees
    one.  A channel with a catchment of its own, much larger than the river's, is another
    river, not a twin."""
    near = shapely.buffer(line, TWIN_M, cap_style="flat")
    at = rivers.tree.query(near, predicate="intersects")
    limit = FEED_RATIO * max(feeder(k, rivers, grid)[1], MIN_KM2)
    out = []
    for j in map(int, at):
        if j == k or rivers.canal[j]:
            continue
        part = shapely.difference(shapely.intersection(rivers.geom[j], near), shapely.buffer(line, 2.0))
        part = shapely.get_parts(shapely.line_merge(part))
        part = part[shapely.length(part) >= TWIN_MIN_M]  # a stream that only crosses leaves short stubs
        if len(part) and _flow(rivers.geom[j], grid) <= limit:
            out += list(part)
    return shapely.multilinestrings(out) if out else shapely.MultiLineString()


def new_land(line, watershed, grid: dict, work: dict) -> tuple[float, float, bool]:
    """The 50 m catchment (km2) of a stretch of river, the part ``watershed`` lacks, and
    whether over :data:`MIN_KM2` of it comes down through tidal water."""
    if "visited" not in work:
        n = grid["d8"].size
        work.update(visited=np.zeros(n, np.uint8), queue=np.zeros(n, np.int32), open=np.zeros(n, np.uint8),
                    water=(np.asarray(grid["water"]) != 0).astype(np.uint8) if grid["water"] is not None else None)
    seeds = np.unique(_cells(_points(shapely.get_parts(line))[0], grid))
    seeds = seeds[seeds >= 0]

    def trace(block):
        """Land cells upstream of ``seeds`` on the 50 m routing grid, stopping at ``block``."""
        n = upstream_cells(grid["route"], grid["nr"], grid["nc"], seeds, work["visited"], work["queue"], block)
        cells = work["queue"][:n].astype(np.int64)
        return cells[(grid["sea"][cells] == 0) & (grid["d8"][cells] != NODATA)]

    direct = trace(work["water"]).size if work["water"] is not None else None
    cells = trace(work["open"])
    if not cells.size:
        return 0.0, 0.0, False
    r, c = np.divmod(cells, grid["nc"])
    r0, c0 = r.min(), c.min()
    held = rasterize([watershed], out_shape=(int(r.max() - r0 + 1), int(c.max() - c0 + 1)),
                     transform=from_origin(grid["x0"] + c0 * 50, grid["y1"] - r0 * 50, 50, 50), dtype="uint8")
    return (cells.size * 0.0025, float((held[r - r0, c - c0] == 0).sum()) * 0.0025,
            direct is not None and (cells.size - direct) * 0.0025 >= MIN_KM2)


_F: dict = {}


def _passing_site(i: int):
    """Pool task: the rivers that pass site ``i`` (see :func:`passing`)."""
    return i, passing(_F["sites"][i], _F["sheds"][i], _F["rivers"], _F["grid"])


def _flooded_site(i: int) -> list[dict]:
    """The areas of a site that rivers beside them flood, with those that bring new land."""
    rivers, grid, out = _F["rivers"], _F["grid"], []
    links = np.asarray(_F["links"][i])
    for area in areas(_F["sites"][i]):
        near = [int(k) for k in links[shapely.dwithin(rivers.geom[links], area, RIVER_M)]]
        if not near or river_site(area, rivers):
            continue
        shapely.prepare(area)
        near = [k for k in near if not through(area, k, rivers, grid)]
        used, share = flooded(area, near, rivers, _F["zones"]) if near else ([], 0.0)
        if share < FLOOD_SHARE:
            continue
        reach, new = shapely.buffer(area, RIVER_M), []
        for k in used:
            f, _ = feeder(k, rivers, grid)
            line = stretch(shapely.intersection(rivers.geom[k], reach), rivers.geom[k], grid)
            if f != k:
                line = shapely.union(line, stretch(rivers.geom[f], rivers.geom[f], grid))
            if line.is_empty:
                continue
            km2, extra, tidal = new_land(line, _F["sheds"][i], grid, _F["work"])
            if extra >= max(MIN_KM2, NEW_SHARE * km2):
                new.append((k, shapely.union(line, twins(line, k, rivers, grid)), km2, extra, tidal, f))
        if new:
            out.append(dict(site=i, area=area, flooded=share, new=new))
    return out


def _names(new, rivers: Rivers) -> str:
    """The names of the rivers in ``new`` (see :func:`_flooded_site`) and of those that feed
    its side arms, largest catchment first; ``; `` between them, empty if none is named."""
    km2: dict = {}
    for v in new:
        for k in (v[0], v[5]):
            if rivers.name[k]:
                km2[rivers.name[k]] = max(v[2], km2.get(rivers.name[k], 0.0))
    return "; ".join(sorted(km2, key=lambda n: (-km2[n], n)))


def find(workdir: Path, outdir: Path, workers: int = 4) -> pd.DataFrame:
    """Write ``refine/floodplain_rivers.parquet`` (site index, river stretch) and
    ``refine/floodplain_sites.parquet`` (site index, river names, watershed without them), and
    return a table of every area of a site that a river beside it floods, with the decision."""
    workdir, outdir = Path(workdir), Path(outdir)
    rdir = workdir / "refine"
    rj = workdir / "region.json"
    region = json.loads(rj.read_text()).get("key", "england") if rj.exists() else "england"
    sites = gpd.read_parquet(rdir / "sites.parquet")
    pub = pd.concat([gpd.read_parquet(outdir / f"{k}_watersheds.parquet",
                                      columns=["site_code", "watershed_area_km2", "via_sea", "geometry"]).assign(layer=k)
                     for k in LAYERS]).set_index(["layer", "site_code"]).loc[list(zip(sites.layer, sites.site_code))]
    geoms = sites.geometry.values
    _F.update(sites=geoms, sheds=pub.geometry.values.copy(), rivers=read_rivers(workdir), grid=_grid(workdir))
    todo = np.flatnonzero(~pub.via_sea.fillna(False).values.astype(bool))
    blocks = scan(workdir, outdir, workers=workers)
    for i, b in blocks[blocks.site.isin(todo)].groupby("site"):
        _F["sheds"][i] = shapely.difference(_F["sheds"][i], shapely.union_all(shapely.buffer(b.geometry.values, 1)))
    with get_context("fork").Pool(workers) as pool:
        links = {i: k for i, k in pool.imap_unordered(_passing_site, todo, chunksize=2) if k}
    log.info("%d sites have a river beside them that their watershed does not hold", len(links))
    cand = sorted(links)
    _F.update(links=links, work={},
              zones=_around(_zones, region, geoms[cand], RIVER_M + 50, workdir / "floodzones",
                             _F["rivers"].geom[sorted({k for v in links.values() for k in v})]).geometry)
    _F["zones"].sindex
    with get_context("fork").Pool(min(workers, 3)) as pool:  # each holds its own work grids
        found = [a for got in pool.imap_unordered(_flooded_site, cand, chunksize=1) for a in got]
    found.sort(key=lambda a: (a["site"], -a["area"].area))
    log.info("%d areas of %d sites are flooded by a river that brings new land", len(found),
             len({a["site"] for a in found}))
    where = np.array([a["area"] for a in found], object)
    hab = _around(_habitats, region, where, 0, workdir / "habitats")
    marsh, wood = hab[hab.wet], hab[hab.wood]
    rows, out, names = [], [], {}
    rivers = _F["rivers"]
    for f in found:
        i, share, new = f["site"], f["flooded"], f["new"]
        key = (sites.layer[i], sites.site_code[i])
        a, b = _cover(marsh, f["area"]), _cover(wood, f["area"])
        habitat = a >= WET_SHARE or key in WETLAND or (share >= WOOD_FLOOD_SHARE and a + b >= WET_SHARE)
        why = LEAVE.get(key, "") or ("" if habitat else "not wetland habitat")
        rows.append(dict(site=i, layer=key[0], site_code=key[1], site_name=sites.site_name[i],
                         watershed_km2=pub.watershed_area_km2.iloc[i], river_km2=max(v[2] for v in new),
                         new_km2=max(v[3] for v in new), area_ha=f["area"].area / 1e4,
                         site_ha=geoms[i].area / 1e4, flooded=share, wet_habitat=a, woodland=b,
                         tidal=any(v[4] for v in new), connect=not why, reason=why,
                         rivers=_names(new, rivers)))
        if not why:
            out += [dict(site=i, tidal=v[4], geometry=v[1]) for v in new]
            names.setdefault(i, []).extend(new)
    local = gpd.GeoDataFrame([dict(site=i, rivers=_names(new, rivers), geometry=_F["sheds"][i])
                              for i, new in sorted(names.items())],
                             columns=["site", "rivers", "geometry"], geometry="geometry", crs=27700
                             ).astype({"site": "int64", "rivers": str})
    local.to_parquet(rdir / "floodplain_sites.part")
    os.replace(rdir / "floodplain_sites.part", rdir / "floodplain_sites.parquet")
    _F.clear()
    t = gpd.GeoDataFrame(out, columns=["site", "tidal", "geometry"], geometry="geometry", crs=27700
                         ).astype({"site": "int64", "tidal": bool})
    t.to_parquet(rdir / "floodplain_rivers.part")
    os.replace(rdir / "floodplain_rivers.part", rdir / "floodplain_rivers.parquet")
    log.info("%d floodplain or wetland sites are flooded by a river beside them", t.site.nunique())
    return pd.DataFrame(rows)


def main(argv=None) -> None:
    """Command line: ``python -m protected_area_watersheds.floodplain`` finds the rivers that flood sites from
    beside them."""
    ap = argparse.ArgumentParser(prog="python -m protected_area_watersheds.floodplain",
                                 description="Find the rivers beside floodplain sites that flood them.")
    ap.add_argument("--workdir", type=Path, default=Path("work"), help="work directory of the run (default: work)")
    ap.add_argument("--outdir", type=Path, default=Path("outputs"), help="the assembled layers")
    ap.add_argument("--table", type=Path, help="write the table of candidates to this CSV")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    t = find(a.workdir, a.outdir)
    if a.table:
        t.to_csv(a.table, index=False)
    if len(t):
        print(t.sort_values("flooded", ascending=False).round(2).to_string(index=False))


if __name__ == "__main__":
    main()
