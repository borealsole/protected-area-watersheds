"""End-to-end pipeline: download -> DEM conditioning -> watersheds -> GeoParquet."""

from __future__ import annotations

import hashlib
import json
import logging
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import pyarrow.parquet as pq
import pyogrio
import shapely
from rasterio import features

from . import __version__, marine
from . import estuaries as est
from . import plume as seaward
from .dem import Grid, build_mosaic, burn_streams, river_mask
from .hydrology import NODATA, condition_and_route, flow_accumulation, open_sea_mask
from .regions import REGIONS, write_region
from .sites import load_sites
from .sources import (
    NATURESCOT_ATTRIBUTION,
    NE_ATTRIBUTION,
    NRW_ATTRIBUTION,
    OGL,
    OPEN_RIVERS,
    OS_ATTRIBUTION,
    REGION_SITE_DATASETS,
    SITE_DATASETS,
    TERRAIN50,
    download_os_product,
    download_sites,
)
from .watersheds import delineate_all

log = logging.getLogger(__name__)

# Minimum size of a constant-elevation flat touching the open-sea edge of the
# DEM for it to be treated as open sea (100 cells = 25 ha).
SEA_MIN_CELLS = 100


SITE_ATTRIBUTION = {"england": NE_ATTRIBUTION, "wales": NRW_ATTRIBUTION, "scotland": NATURESCOT_ATTRIBUTION}


@dataclass
class Config:
    """The settings of a 50 m run: which country and layers, where to work and write, and the options of the
    method (river burning, simplification and the rule for water beyond a river mouth)."""

    workdir: Path
    outdir: Path
    designations: list[str] = field(default_factory=lambda: list(SITE_DATASETS))
    # Domain (BNG m); None takes the region's extent (see regions.py): for England,
    # all of England plus every Welsh and Scottish catchment that drains into England
    # (the Tweed basin ends near northing 670 km), E 0-700 km and N 0-700 km.
    bounds: tuple[float, float, float, float] | None = None
    # only the sites inside this box (BNG m); None takes every site inside the domain
    sites_in: tuple[float, float, float, float] | None = None
    # england, wales or scotland: whose protected sites (and, for Scotland, SEPA's water bodies)
    region: str = "england"
    burn_rivers: bool = True
    burn_depth: float = 10.0
    simplify: float = 0.0
    workers: int = 4
    # River water is followed through estuaries and the near-shore sea, to
    # plume_m beyond the coastal zone; a site receives the rivers whose seaward
    # path passes within reach_m of the water it covers. See plume.py.
    plume: bool = True
    plume_m: float = seaward.PLUME_M
    reach_m: float = seaward.REACH_M


def flow_directions(cfg: Config) -> tuple[dict[str, Path], Grid]:
    """Build (or reuse) the D8 flow-direction, accumulation and open-sea grids."""
    if cfg.bounds is None:
        cfg.bounds = tuple(float(v) for v in REGIONS[cfg.region].bounds)
    grid = Grid(*cfg.bounds)
    raw = cfg.workdir / "raw"
    terrain = download_os_product(TERRAIN50, raw)
    rivers_zip = download_os_product(OPEN_RIVERS, raw) if cfg.burn_rivers else None

    params = json.dumps(
        {"bounds": cfg.bounds, "burn": cfg.burn_rivers, "depth": cfg.burn_depth,
         "sea_min": SEA_MIN_CELLS,
         "terrain": terrain.stat().st_size,
         "rivers": rivers_zip.stat().st_size if rivers_zip else 0},
        sort_keys=True,
    )
    tag = hashlib.sha1(params.encode()).hexdigest()[:10]
    paths = {name: cfg.workdir / f"{name}_{tag}.npy" for name in ("d8", "acc", "sea")}
    if all(p.exists() for p in paths.values()):
        log.info("Reusing flow grids %s", tag)
        return paths, grid

    t = time.perf_counter()
    z = build_mosaic(terrain, grid, cfg.workers)
    sea = open_sea_mask(z.reshape(-1), *grid.shape, SEA_MIN_CELLS)
    log.info("Open sea inside DEM tiles: %d cells", int(sea.sum()))
    np.save(paths["sea"], sea.reshape(grid.shape))
    del sea
    if cfg.burn_rivers:
        import zipfile

        gpkg = cfg.workdir / "raw" / "oprvrs_gb.gpkg"
        if not gpkg.exists():
            with zipfile.ZipFile(rivers_zip) as zf:
                member = next(n for n in zf.namelist() if n.endswith(".gpkg"))
                gpkg.write_bytes(zf.read(member))
        burn_streams(z, river_mask(gpkg, grid), cfg.burn_depth)
    log.info("Conditioning DEM and computing D8 directions ...")
    dirs = condition_and_route(z, grid.cellsize)
    del z
    acc, unreleased = flow_accumulation(dirs.reshape(-1), *dirs.shape)
    if unreleased:
        raise RuntimeError(f"flow direction grid has cycles ({unreleased} cells)")
    log.info("Flow directions ready (acyclic) in %.0f s", time.perf_counter() - t)
    np.save(paths["d8"], dirs)
    np.save(paths["acc"], acc.reshape(dirs.shape))
    return paths, grid


def _write_geoparquet(gdf: gpd.GeoDataFrame, path: Path, meta: dict) -> None:
    """Write a layer as GeoParquet 1.1 with a bounding box per feature, and ``meta`` as file metadata."""
    gdf.to_parquet(path, compression="zstd", schema_version="1.1.0", write_covering_bbox=True)
    table = pq.read_table(path)
    md = dict(table.schema.metadata or {})
    md.update({k.encode(): v.encode() for k, v in meta.items()})
    pq.write_table(table.replace_schema_metadata(md), path, compression="zstd")


def water_bodies(est_files: dict, m_files: dict) -> gpd.GeoDataFrame:
    """Estuaries (WFD transitional) then coastal water bodies: wb_id, name, kind, geometry
    (and ``clip_m`` where a layer is used only near land)."""
    e = est.load_estuaries(est_files).assign(kind="estuary")
    c = marine.load_coastal_waters(est_files["ea"], est.EA_TRAC_FILE, m_files.get("nrw_coastal"),
                                   m_files.get("sepa_coastal"))
    return gpd.GeoDataFrame(pd.concat([e, c.assign(kind="coastal")], ignore_index=True), crs=27700)


def seaward_routing(cfg: Config, grids: dict, grid: Grid, wbs: gpd.GeoDataFrame) -> dict:
    """Build (or reuse) the combined land/water routing grid of the plume rule."""
    clip = (wbs["clip_m"].to_numpy(dtype=float) if "clip_m" in wbs
            else np.full(len(wbs), np.nan))
    key = json.dumps([str(grids["d8"]), list(wbs.wb_id), [round(g.area) for g in wbs.geometry],
                      cfg.plume_m, seaward.NEAR_M]
                     + ([[None if np.isnan(c) else c for c in clip]] if np.isfinite(clip).any() else []))
    tag = hashlib.sha1(key.encode()).hexdigest()[:10]
    paths = {name: cfg.workdir / f"{name}_{tag}.npy" for name in ("route", "water", "wb", "wet")}
    if all(p.exists() for p in paths.values()):
        log.info("Reusing seaward routing %s", tag)
        return paths
    t = time.perf_counter()
    # all_touched keeps estuaries connected where the channel is narrower than a cell
    wb = features.rasterize([(g, i + 1) for i, g in enumerate(wbs.geometry)],
                            out_shape=grid.shape, transform=grid.transform, dtype="int16",
                            all_touched=True).reshape(-1)
    # A site covers water where a cell's centre is in a water body or the sea (the
    # touched cells above only keep the routing connected).
    wet = features.rasterize([(g, i + 1) for i, g in enumerate(wbs.geometry)], out_shape=grid.shape,
                             transform=grid.transform, dtype="int16").reshape(-1)
    dirs = np.load(grids["d8"]).reshape(-1)
    sea = np.load(grids["sea"], mmap_mode="r").reshape(-1)
    if np.isfinite(clip).any():
        # water bodies used only near land (SEPA's reach 3 nautical miles out)
        dist = seaward.chamfer_distance(((dirs != NODATA) & (np.asarray(sea) == 0)), *grid.shape)
        far = dist > 5 * np.nanmax(clip) / grid.cellsize
        del dist
        ids = np.flatnonzero(np.isfinite(clip)) + 1
        for a in (wb, wet):
            a[far & np.isin(a, ids)] = 0
        del far
    np.save(paths["wb"], wb)
    wet = (wet > 0).astype(np.uint8)
    water, d = seaward.seaward_grid(dirs, np.asarray(sea), (wb > 0).astype(np.uint8), *grid.shape,
                                  grid.cellsize, cfg.plume_m)
    del wb
    np.save(paths["wet"], (((wet == 1) | (sea == 1) | (dirs == NODATA)) & (water == 1)).astype(np.uint8))
    del wet
    np.save(paths["water"], water)
    np.save(paths["route"], seaward.seaward_directions(dirs, water, d, *grid.shape))
    log.info("Seaward routing built in %.0f s (%d water cells, %d followed)",
             time.perf_counter() - t, int(water.sum()), int((np.isfinite(d) & (d > 0)).sum()))
    return paths


def _names(wbs, kind: str, col: str, labels) -> str:
    """'; '-joined ``col`` of the water bodies of ``kind`` among 1-based ``labels``."""
    if wbs is None or not labels:
        return ""
    rows = wbs.iloc[[i - 1 for i in labels]]
    return "; ".join(str(v) for v in rows[rows.kind == kind][col])


def _write_geopackage(gdf: gpd.GeoDataFrame, path: Path, layer: str, meta: dict) -> None:
    """Write a GeoPackage copy; ``meta`` goes into the layer's GDAL metadata."""
    path.unlink(missing_ok=True)
    pyogrio.write_dataframe(
        gdf, path, layer=layer, driver="GPKG", promote_to_multi=True,
        layer_metadata=meta,
        layer_options={"IDENTIFIER": meta["title"], "DESCRIPTION": meta["attribution"]},
    )


def run(cfg: Config) -> dict[str, Path]:
    """Run the 50 m stage: download the inputs, condition the terrain and trace every watershed. Returns the layer
    files written, by designation. Grids are cached in the workdir under a tag of the inputs and settings, so a
    rerun repeats only what changed."""
    cfg.workdir.mkdir(parents=True, exist_ok=True)
    cfg.outdir.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()
    region = REGIONS[cfg.region]
    if cfg.bounds is None:
        cfg.bounds = tuple(float(v) for v in region.bounds)
    part = write_region(cfg.workdir, cfg.region, cfg.bounds, cfg.sites_in).box()
    datasets = REGION_SITE_DATASETS[cfg.region]

    site_files = {k: download_sites(datasets[k], cfg.workdir / "raw" / "sites")
                  for k in cfg.designations}
    retrieved = {k: json.loads(p.read_text())["retrieved"] for k, p in site_files.items()}
    sites = {k: load_sites(p, datasets[k]) for k, p in site_files.items()}
    if part is not None:
        box = shapely.box(*part)
        sites = {k: g[shapely.covers(box, g.geometry.values)].reset_index(drop=True) for k, g in sites.items()}
        log.info("%s: %d sites inside", part, sum(map(len, sites.values())))

    grids, grid = flow_directions(cfg)
    wbs = None
    if cfg.plume:
        est_files = est.download_estuaries(cfg.workdir / "raw" / "estuaries", cfg.region)
        m_files = marine.download_marine(cfg.workdir / "raw" / "marine", cfg.region)
        wbs = water_bodies(est_files, m_files)
        log.info("%d estuaries and %d coastal water bodies", int((wbs.kind == "estuary").sum()),
                 int((wbs.kind == "coastal").sum()))
        grids = {**grids, **seaward_routing(cfg, grids, grid, wbs)}

    tasks = []
    for k, gdf in sites.items():
        for code, name, geom in zip(gdf.site_code, gdf.site_name, gdf.geometry):
            tasks.append((k, code, name, shapely.to_wkb(geom), geom.area))
    # Large sites first: they tend to have the largest watersheds.
    tasks.sort(key=lambda t: -t[4])
    tasks = [t[:4] for t in tasks]
    log.info("Delineating %d site watersheds with %d workers", len(tasks), cfg.workers)

    results: dict[str, list] = {k: [] for k in sites}
    t1 = time.perf_counter()
    for i, res in enumerate(delineate_all(tasks, grids, grid, cfg.workers, cfg.simplify,
                                          cfg.reach_m if cfg.plume else 0.0), 1):
        results[res["key"]].append(res)
        if i % 250 == 0 or i == len(tasks):
            log.info("  %d / %d done (%.0f s)", i, len(tasks), time.perf_counter() - t1)

    year = time.strftime("%Y")
    outputs = {}
    url_col = "ne_url" if cfg.region == "england" else "site_url"
    water_attr = ((*est.SCOTLAND_ATTRIBUTIONS, *marine.SCOTLAND_ATTRIBUTIONS) if cfg.region == "scotland"
                  else est.ATTRIBUTIONS)
    for k, rows in results.items():
        ds = datasets[k]
        site_geom = dict(zip(sites[k].site_code, sites[k].geometry))
        site_url = dict(zip(sites[k].site_code, sites[k].ne_url))
        geoms = shapely.from_wkb([r["wkb"] for r in rows])
        gdf = gpd.GeoDataFrame(
            {
                "designation": ds.designation,
                "site_code": [r["site_code"] for r in rows],
                "site_name": [r["site_name"] for r in rows],
                url_col: [site_url[r["site_code"]] for r in rows],
                "site_area_ha": [round(site_geom[r["site_code"]].area / 1e4, 2) for r in rows],
                "site_cells": [r["site_cells"] for r in rows],
                "clipped_cells": [r["clipped_cells"] for r in rows],
                "estuaries": [_names(wbs, "estuary", "name", r["water_bodies"]) for r in rows],
                "estuary_ids": [_names(wbs, "estuary", "wb_id", r["water_bodies"]) for r in rows],
                "coastal_waters": [_names(wbs, "coastal", "name", r["water_bodies"]) for r in rows],
                "coastal_water_ids": [_names(wbs, "coastal", "wb_id", r["water_bodies"]) for r in rows],
                "watershed_cells": [r["watershed_cells"] for r in rows],
                "via_sea": [r["via_sea"] for r in rows],
                "watershed_area_km2": np.round(shapely.area(geoms) / 1e6, 4),
            },
            geometry=geoms,
            crs=27700,
        ).sort_values("site_code").reset_index(drop=True)
        gdf = _typed(gdf)
        meta = {
            "title": f"Watersheds of {ds.plural} in {region.name}",
            "description": (
                "Land area draining (by D8 overland flow on OS Terrain 50, then seaward through "
                "estuaries and near-shore water) into any part "
                f"of each {ds.designation} polygon, unioned with the site polygon itself."
            ),
            "licence": OGL,
            "attribution": " ".join(dict.fromkeys(a.format(year=year) for a in (
                SITE_ATTRIBUTION[cfg.region], OS_ATTRIBUTION,
                *(water_attr if wbs is not None else ())))),
            "source_sites": f"{ds.landing_page} (retrieved {retrieved[k]})",
            "source_dem": "OS Terrain 50 (ASCII grid), https://www.ordnancesurvey.co.uk/products/os-terrain-50",
            "source_rivers": (
                "OS Open Rivers, https://www.ordnancesurvey.co.uk/products/os-open-rivers"
                if cfg.burn_rivers else "not used"
            ),
            "source_water_bodies": (
                est.sources_text(est_files) + "; " + marine.sources_text(m_files, est._retrieved)
                if wbs is not None else "not used"),
            "processing": json.dumps(
                {"package": f"protected-area-watersheds {__version__}",
                 "region": cfg.region, "cellsize_m": grid.cellsize, "bounds": cfg.bounds,
                 **({"sites_in": cfg.sites_in} if cfg.sites_in else {}),
                 "burn_rivers": cfg.burn_rivers, "burn_depth_m": cfg.burn_depth,
                 "plume": cfg.plume, "plume_m": cfg.plume_m, "reach_m": cfg.reach_m,
                 "near_m": seaward.NEAR_M,
                 "simplify_m": cfg.simplify}
            ),
        }
        path = cfg.outdir / f"{k}_watersheds.parquet"
        _write_geoparquet(gdf, path, meta)
        gpkg = path.with_suffix(".gpkg")
        _write_geopackage(gdf, gpkg, f"{k}_watersheds", meta)
        outputs[k] = path
        log.info("Wrote %s (%d watersheds, %.1f MB) and %s (%.1f MB)", path, len(gdf),
                 path.stat().st_size / 1e6, gpkg.name, gpkg.stat().st_size / 1e6)
    log.info("Finished in %.0f s", time.perf_counter() - t0)
    return outputs


def _typed(g: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """``g`` with the types that its fields have in every other layer, if it has no sites.  An
    empty column has no type of its own; joined to the other layers, as the refinement does, it
    would turn their whole numbers into decimals."""
    if len(g):
        return g
    kinds = {"site_cells": np.int64, "clipped_cells": np.int64, "watershed_cells": np.int64, "via_sea": bool,
             "site_area_ha": float, "watershed_area_km2": float}
    return g.astype({c: kinds.get(c, str) for c in g.columns if c != g.geometry.name})


def config_dict(cfg: Config) -> dict:
    """The settings as plain values, for the log."""
    d = asdict(cfg)
    return {k: str(v) if isinstance(v, Path) else v for k, v in d.items()}
