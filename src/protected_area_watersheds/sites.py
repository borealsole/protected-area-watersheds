"""Loading protected-site polygons and converting them to grid cells."""

from __future__ import annotations

import logging
from pathlib import Path

import geopandas as gpd
import numpy as np
import shapely
from rasterio import features
from rasterio.windows import Window

from .dem import Grid
from .sources import SiteDataset

log = logging.getLogger(__name__)


def _polygonal(geom):
    """Keep only the polygonal part of a (repaired) geometry."""
    if geom is None or geom.is_empty:
        return None
    if geom.geom_type in ("Polygon", "MultiPolygon"):
        return geom
    if geom.geom_type == "GeometryCollection":
        polys = [g for g in geom.geoms if g.geom_type in ("Polygon", "MultiPolygon")]
        return shapely.union_all(polys) if polys else None
    return None


def load_sites(path: Path, ds: SiteDataset) -> gpd.GeoDataFrame:
    """Read a downloaded site layer and dissolve it to one row per site.

    Invalid geometries are repaired with ``make_valid`` and the parts of
    each site are unioned.  Returns columns ``site_code``, ``site_name``,
    ``ne_url`` (the site's Natural England Designated Sites View page) and
    ``geometry`` (EPSG:27700), sorted by ``site_code``.
    """
    gdf = gpd.read_file(path)
    gdf = gdf.set_crs(27700, allow_override=True)
    geoms = shapely.make_valid(gdf.geometry.values)
    gdf = gdf.set_geometry(list(map(_polygonal, geoms)), crs=27700)
    gdf = gdf[~gdf.geometry.isna()]
    gdf["ne_url"] = (
        [ds.ne_url(str(v).strip()) for v in gdf[ds.link_field]] if ds.link_field else None
    )
    gdf = gdf.rename(columns={ds.code_field: "site_code", ds.name_field: "site_name"})
    gdf["site_code"] = gdf["site_code"].astype(str).str.strip()
    gdf["site_name"] = gdf["site_name"].astype(str).str.strip()
    out = gdf[["site_code", "site_name", "ne_url", "geometry"]].dissolve(
        by="site_code", aggfunc="first", as_index=False
    )
    out["geometry"] = shapely.make_valid(out.geometry.values)
    out = out.sort_values("site_code").reset_index(drop=True)
    log.info("%s: %d features dissolved into %d sites", ds.key, len(gdf), len(out))
    return out


def site_cells(geom, grid: Grid) -> tuple[np.ndarray, np.ndarray]:
    """Flat indices of the grid cells that represent ``geom``.

    A cell belongs to the site if its centre lies inside the polygon.  Parts
    of the polygon narrower than about one cell (e.g. river corridors,
    ditches, very small sites) would be missed or fragmented by that rule,
    so for those parts every cell they touch is used instead.  The narrow
    parts are found with a morphological opening of the polygon by half a
    cell.

    Returns ``(cells, touched_only)`` where ``touched_only`` flags the cells
    added only by the all-touched rule.
    """
    empty = (np.empty(0, dtype=np.int64), np.empty(0, dtype=bool))
    if geom is None or geom.is_empty:
        return empty
    cs = grid.cellsize
    xmin, ymin, xmax, ymax = geom.bounds
    c0 = max(int(np.floor((xmin - grid.xmin) / cs)) - 1, 0)
    c1 = min(int(np.ceil((xmax - grid.xmin) / cs)) + 1, grid.ncols)
    r0 = max(int(np.floor((grid.ymax - ymax) / cs)) - 1, 0)
    r1 = min(int(np.ceil((grid.ymax - ymin) / cs)) + 1, grid.nrows)
    if c0 >= c1 or r0 >= r1:
        return empty
    win = Window(c0, r0, c1 - c0, r1 - r0)
    tr = grid.transform @ grid.transform.translation(c0, r0)
    shape = (r1 - r0, c1 - c0)

    mask = features.rasterize([(geom, 1)], out_shape=shape, transform=tr, dtype="uint8")
    h = cs / 2.0
    core = shapely.buffer(shapely.buffer(geom, -h, quad_segs=4), h, quad_segs=4)
    narrow = geom if core.is_empty else geom.difference(shapely.buffer(core, 0.3 * cs, quad_segs=4))
    if not narrow.is_empty:
        touched = features.rasterize(
            [(narrow, 1)], out_shape=shape, transform=tr, dtype="uint8", all_touched=True
        )
        mask[(touched == 1) & (mask == 0)] = 2
    rr, cc = np.nonzero(mask)
    cells = (rr + win.row_off).astype(np.int64) * grid.ncols + (cc + win.col_off)
    return cells, mask[rr, cc] == 2
