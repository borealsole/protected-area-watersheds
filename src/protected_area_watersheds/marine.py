"""Marine and coastal sites: land draining to the part of the sea they cover.

Two scales of marine area are used.

* **Coastal water bodies** of the Water Framework Directive, which extend one
  nautical mile out from the coast: the Environment Agency's Cycle 4 layer
  (England) and Natural Resources Wales' Cycle 3 layer (Wales), excluding
  coastal lagoons.
* **OSPAR assessment units** further offshore: the nutrient assessment units
  of OSPAR's eutrophication assessment (Common Procedure, QSR 2023).  They are
  drawn from salinity, river-plume and mixing regimes (for example the Thames
  and Humber plumes) and so describe where river water and nutrient inputs
  spread.

Every land cell is labelled with the coastal water body where its water first
reaches the sea: its D8 path is followed downstream, through any estuary,
until it enters a coastal water body.  Paths that leave the DEM first (where
the coast meets a missing sea tile) are assigned to the coastal water body
within 2 km of their exit, else to the nearest OSPAR unit (through the sea).  Each coastal
water body feeds the OSPAR unit(s) next to it.

A site that covers part of a coastal water body (by the rule used for
estuaries) receives all land draining to that water body.  A site with at
least ``MIN_OFFSHORE_KM2`` beyond coastal and transitional waters receives all
land draining to the OSPAR units it covers there, which includes every
coastal water body feeding those units.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely
from numba import njit
from rasterio import features

from .dem import Grid
from .hydrology import DCOL, DROW, NODATA, OUTLET
from .sources import NRW_ATTRIBUTION, download_file, download_wfs

log = logging.getLogger(__name__)

# OSPAR nutrient assessment units (QSR 2023, version 002), OSPAR Data and
# Information Management System; copyright waived by the OSPAR Secretariat.
OSPAR_TITLE = "OSPAR Concentration of Nutrients Assessment Units (QSR 2023), version 002"
OSPAR_PAGE = "https://odims.ospar.org/en/submissions/ospar_nutrient_concentrations_au_2022_06_002/"
OSPAR_URL = (
    "https://odims.ospar.org/public/submissions/eutrophication-status/"
    "nutrient-concentrations-au/2022-06/002/ospar_nutrient_concentrations_au_2022_06_002-gis.zip"
)
OSPAR_ATTRIBUTION = "OSPAR assessment units © OSPAR Commission (copyright waived)."

NRW_COASTAL_TITLE = "Water Framework Directive (WFD) Coastal Waterbodies Cycle 3"
NRW_COASTAL_TYPE = "geonode:nrw_wfd_coastal_c3_baseline_classification"
NRW_COASTAL_PAGE = "https://datamap.gov.wales/layers/geonode:nrw_wfd_coastal_c3_baseline_classification"

# Exits from the DEM within this distance of a coastal water body drain to it.
EXIT_TO_CW_M = 2000.0
# A site needs this much area beyond coastal and transitional waters inside
# an OSPAR unit to receive that unit's drainage.
MIN_OFFSHORE_KM2 = 1.0
# Resolution of the location -> nearest OSPAR unit lookup grid.
COARSE = 20  # cells (1 km)
UNASSIGNED = np.uint16(65535)


@dataclass
class MarineUnits:
    """Coastal water bodies followed by OSPAR units; label = position + 1."""

    coastal: gpd.GeoDataFrame  # wb_id, name, geometry
    ospar: gpd.GeoDataFrame  # unit_id, name, geometry
    feeds: list[list[int]]  # for each coastal water body, the OSPAR units it feeds

    @property
    def n_coastal(self) -> int:
        return len(self.coastal)

    def coastal_label(self, i: int) -> int:
        return i + 1

    def ospar_label(self, j: int) -> int:
        return self.n_coastal + j + 1


def download_marine(dest_dir: Path) -> dict[str, Path]:
    return {
        "nrw_coastal": download_wfs("https://datamap.gov.wales/geoserver/ows", NRW_COASTAL_TYPE,
                                    dest_dir / "nrw_wfd_coastal.geojson"),
        "ospar": download_file(OSPAR_URL, dest_dir / "ospar_nutrient_assessment_units.zip"),
    }


def load_coastal_waters(ea_gpkg_zip: Path, ea_file: str, nrw_coastal: Path) -> gpd.GeoDataFrame:
    """WFD coastal water bodies of England and Wales, lagoons excluded."""
    ea = gpd.read_file(f"/vsizip/{Path(ea_gpkg_zip).resolve()}/{ea_file}").set_crs(27700, allow_override=True)
    ea = ea[ea["water_body_type"].str.lower().str.startswith("coast")
            & ~ea["water_body_typology"].str.contains("lagoon", case=False, na=False)]
    ea = ea.rename(columns={"water_body_id": "wb_id", "water_body_name": "name"})[["wb_id", "name", "geometry"]]
    nrw = gpd.read_file(nrw_coastal).set_crs(27700, allow_override=True)
    nrw = nrw[nrw["wb_type"].str.lower().str.startswith("coast")
              & ~nrw["wb_name"].str.contains("lagoon", case=False, na=False)]
    nrw = nrw.rename(columns={"wbid": "wb_id", "wb_name": "name"})[["wb_id", "name", "geometry"]]
    out = gpd.GeoDataFrame(pd.concat([ea, nrw[~nrw.wb_id.isin(ea.wb_id)]], ignore_index=True), crs=27700)
    out["name"] = [str(n).strip() for n in out["name"]]
    out["geometry"] = shapely.make_valid(out.geometry.values)
    return out.sort_values("wb_id").reset_index(drop=True)


def load_ospar_units(path: Path, bounds) -> gpd.GeoDataFrame:
    """OSPAR assessment units within 200 km of the processing extent (EPSG:27700)."""
    g = gpd.read_file(f"/vsizip/{Path(path).resolve()}").to_crs(27700)
    area = shapely.box(*bounds).buffer(200_000)
    g = g[g.intersects(area)].copy()
    g["geometry"] = shapely.make_valid(g.geometry.intersection(area).values)
    g = g.rename(columns={"ID": "unit_id", "Name": "name"})[["unit_id", "name", "geometry"]]
    return g.sort_values("unit_id").reset_index(drop=True)


@njit(cache=True)
def _nearest_fill(lab, land):
    """Fill zeros of a 2-D label grid with the label of the nearest labelled
    cell reachable without crossing ``land`` (8-connected breadth-first search)."""
    nr, nc = lab.shape
    n = nr * nc
    flat = lab.reshape(-1)
    barrier = land.reshape(-1)
    queue = np.empty(n, dtype=np.int64)
    head = 0
    tail = 0
    for i in range(n):
        if flat[i] != 0:
            queue[tail] = i
            tail += 1
    while head < tail:
        i = queue[head]
        head += 1
        r = i // nc
        c = i - r * nc
        for k in range(8):
            rr = r + DROW[k]
            cc = c + DCOL[k]
            if rr < 0 or cc < 0 or rr >= nr or cc >= nc:
                continue
            j = rr * nc + cc
            if flat[j] == 0 and not barrier[j]:
                flat[j] = flat[i]
                queue[tail] = j
                tail += 1
    return lab


def coarse_land(dirs: np.ndarray, sea: np.ndarray, grid: Grid) -> np.ndarray:
    """Coarse grid: True where most of a COARSE x COARSE block is land."""
    nr, nc = int(np.ceil(grid.nrows / COARSE)), int(np.ceil(grid.ncols / COARSE))
    land = ((dirs != NODATA) & (sea == 0)).reshape(grid.nrows, grid.ncols)
    pad = np.zeros((nr * COARSE, nc * COARSE), dtype=np.uint8)
    pad[:grid.nrows, :grid.ncols] = land
    frac = pad.reshape(nr, COARSE, nc, COARSE).mean(axis=(1, 3))
    return frac > 0.5


def ospar_lookup(ospar: gpd.GeoDataFrame, grid: Grid, land: np.ndarray) -> np.ndarray:
    """Coarse grid (COARSE cells per side) of the nearest OSPAR unit position + 1.

    "Nearest" is measured through the sea only, so a bay or channel is
    assigned to the unit its water can actually reach.  Land blocks stay 0.
    """
    shape = land.shape
    tr = grid.transform * grid.transform.scale(COARSE, COARSE)
    lab = features.rasterize(
        [(g, i + 1) for i, g in enumerate(ospar.geometry)], out_shape=shape, transform=tr,
        dtype="int32", all_touched=False)
    return _nearest_fill(lab.astype(np.int32), land)


def lookup_at(lookup: np.ndarray, rows: np.ndarray, cols: np.ndarray) -> np.ndarray:
    """OSPAR unit position + 1 at fine-grid cells, from the nearest sea block (0 if none)."""
    r, c = rows // COARSE, cols // COARSE
    out = lookup[r, c].copy()
    for dr in (-1, 0, 1):
        for dc in (-1, 0, 1):
            miss = out == 0
            if not miss.any():
                break
            rr = np.clip(r[miss] + dr, 0, lookup.shape[0] - 1)
            cc = np.clip(c[miss] + dc, 0, lookup.shape[1] - 1)
            out[miss] = lookup[rr, cc]
    return out


@njit(cache=True)
def _label_paths(dirs, out, nrows, ncols, stack):
    """Give every cell the label of the first labelled cell on its D8 path.

    ``out`` holds 0 for cells still to label and a label (or UNASSIGNED) for
    cells that end a path: coastal water body cells and DEM exits.
    """
    n = dirs.size
    for c in range(n):
        if out[c] != 0 or dirs[c] == NODATA:
            continue
        top = 0
        i = c
        lab = UNASSIGNED
        while True:
            if out[i] != 0:
                lab = out[i]
                break
            d = dirs[i]
            if d >= 8:  # an exit not covered by a coastal water body or lookup
                lab = UNASSIGNED
                break
            stack[top] = i
            top += 1
            r = i // ncols
            i = (r + DROW[d]) * ncols + (i - r * ncols) + DCOL[d]
        for t in range(top):
            out[stack[t]] = lab
    return out


def drainage_labels(dirs: np.ndarray, grid: Grid, units: MarineUnits, lookup: np.ndarray) -> np.ndarray:
    """Label every DEM cell with the marine unit its water first reaches.

    Returns a flat uint16 grid holding a coastal water body label, an OSPAR
    unit label, or 0 (no data, or draining off the processing extent inland).
    """
    shape = (grid.nrows, grid.ncols)
    cw_raster = features.rasterize(
        [(g, units.coastal_label(i)) for i, g in enumerate(units.coastal.geometry)],
        out_shape=shape, transform=grid.transform, dtype="uint16").reshape(-1)
    out = cw_raster.copy()
    out[dirs == NODATA] = 0

    # DEM exits outside coastal water bodies: nearby coastal water body, else
    # nearest OSPAR unit.  Exits on the edge of the processing extent inland
    # (not next to a missing sea tile) stay unassigned.
    ex = np.flatnonzero((dirs == OUTLET) & (out == 0))
    r, c = np.divmod(ex, grid.ncols)
    nodata_nb = np.zeros(ex.size, dtype=bool)
    for k in range(8):
        rr, cc = r + DROW[k], c + DCOL[k]
        ok = (rr >= 0) & (cc >= 0) & (rr < grid.nrows) & (cc < grid.ncols)
        j = np.where(ok, rr * grid.ncols + np.clip(cc, 0, grid.ncols - 1), 0)
        nodata_nb |= ok & (dirs[np.clip(j, 0, dirs.size - 1)] == NODATA)
    x = grid.xmin + (c + 0.5) * grid.cellsize
    y = grid.ymax - (r + 0.5) * grid.cellsize
    pts = shapely.points(x, y)
    lab = np.full(ex.size, UNASSIGNED, dtype=np.uint16)
    tree = shapely.STRtree(units.coastal.geometry.values)
    pi, gi = tree.query_nearest(pts, max_distance=EXIT_TO_CW_M, all_matches=False)
    lab[pi] = [units.coastal_label(g) for g in gi]
    rest = np.flatnonzero((lab == UNASSIGNED) & nodata_nb)
    u = lookup_at(lookup, r[rest], c[rest])
    lab[rest[u > 0]] = units.n_coastal + u[u > 0]
    out[ex] = lab
    log.info("DEM exits: %d to coastal waters, %d to OSPAR units, %d unassigned",
             int((lab <= units.n_coastal).sum()), int(((lab > units.n_coastal) & (lab != UNASSIGNED)).sum()),
             int((lab == UNASSIGNED).sum()))

    stack = np.empty(dirs.size, dtype=np.int32)
    _label_paths(dirs, out, grid.nrows, grid.ncols, stack)
    del stack
    out[out == UNASSIGNED] = 0
    return out


def water_zone(geoms, grid: Grid) -> np.ndarray:
    """Flat uint8 grid, 1 where a cell centre lies in any of ``geoms``."""
    return features.rasterize([(g, 1) for g in geoms], out_shape=(grid.nrows, grid.ncols),
                              transform=grid.transform, dtype="uint8").reshape(-1)


@njit(cache=True)
def _bucket(labels, keep, nlab):
    counts = np.zeros(nlab + 1, dtype=np.int64)
    for i in range(labels.size):
        if keep[i]:
            counts[labels[i]] += 1
    offsets = np.zeros(nlab + 2, dtype=np.int64)
    for k in range(nlab + 1):
        offsets[k + 1] = offsets[k] + counts[k]
    pos = offsets[:-1].copy()
    cells = np.empty(offsets[-1], dtype=np.int32)
    for i in range(labels.size):
        if keep[i]:
            k = labels[i]
            cells[pos[k]] = i
            pos[k] += 1
    return cells, offsets


def index_by_label(labels: np.ndarray, sea: np.ndarray, nlab: int):
    """Land cells grouped by label: ``cells[offsets[k]:offsets[k+1]]`` drain to label k."""
    keep = (labels > 0) & (sea == 0)
    return _bucket(labels, keep, nlab)


def feeds(units_coastal: gpd.GeoDataFrame, lookup: np.ndarray, grid: Grid, min_share: float = 0.1):
    """For each coastal water body, the OSPAR units next to it (by the nearest-unit lookup)."""
    shape = lookup.shape
    tr = grid.transform * grid.transform.scale(COARSE, COARSE)
    out = []
    for g in units_coastal.geometry:
        m = features.rasterize([(g, 1)], out_shape=shape, transform=tr, dtype="uint8", all_touched=True)
        vals = lookup[m == 1]
        vals = vals[vals > 0]
        if vals.size == 0:
            out.append([])
            continue
        u, n = np.unique(vals, return_counts=True)
        share = n / n.sum()
        sel = set(u[share >= min_share].tolist()) | {int(u[np.argmax(n)])}
        out.append(sorted(int(v) - 1 for v in sel))
    return out


def sources_text(files: dict[str, Path], ea_text: str, retrieved) -> str:
    return (
        f"Coastal water bodies: {ea_text}; {NRW_COASTAL_TITLE}, Natural Resources Wales, "
        f"{NRW_COASTAL_PAGE} (retrieved {retrieved(files['nrw_coastal'])}). "
        f"Offshore: {OSPAR_TITLE}, {OSPAR_PAGE} (retrieved {retrieved(files['ospar'])})."
    )


ATTRIBUTIONS = (NRW_ATTRIBUTION, OSPAR_ATTRIBUTION)
