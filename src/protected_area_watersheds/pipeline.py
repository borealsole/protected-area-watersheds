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
import pyarrow.parquet as pq
import pyogrio
import shapely

from . import __version__
from . import estuaries as est
from .dem import Grid, build_mosaic, burn_streams, river_mask
from .hydrology import condition_and_route, flow_accumulation, offshore_mask, open_sea_mask
from .sites import load_sites
from .sources import (
    NE_ATTRIBUTION,
    OGL,
    OPEN_RIVERS,
    OS_ATTRIBUTION,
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


@dataclass
class Config:
    workdir: Path
    outdir: Path
    designations: list[str] = field(default_factory=lambda: list(SITE_DATASETS))
    # Domain: all of England plus every Welsh and Scottish catchment that
    # drains into England (the Tweed basin ends near northing 670 km).
    bounds: tuple[float, float, float, float] = (0.0, 0.0, 700_000.0, 700_000.0)
    burn_rivers: bool = True
    burn_depth: float = 10.0
    # Open sea further than this from land is not crossed when tracing upstream.
    nearshore_m: float = 500.0
    simplify: float = 0.0
    workers: int = 4
    # Sites covering at least this much of an estuary (in parts at least a
    # DEM cell wide) get the whole estuary's catchment; see estuaries.py.
    estuaries: bool = True
    estuary_min_ha: float = est.MIN_HA


def flow_directions(cfg: Config) -> tuple[dict[str, Path], Grid]:
    """Build (or reuse) the D8 flow-direction, accumulation and open-sea grids."""
    grid = Grid(*cfg.bounds)
    raw = cfg.workdir / "raw"
    terrain = download_os_product(TERRAIN50, raw)
    rivers_zip = download_os_product(OPEN_RIVERS, raw) if cfg.burn_rivers else None

    params = json.dumps(
        {"bounds": cfg.bounds, "burn": cfg.burn_rivers, "depth": cfg.burn_depth,
         "nearshore": cfg.nearshore_m, "sea_min": SEA_MIN_CELLS,
         "terrain": terrain.stat().st_size,
         "rivers": rivers_zip.stat().st_size if rivers_zip else 0},
        sort_keys=True,
    )
    tag = hashlib.sha1(params.encode()).hexdigest()[:10]
    paths = {name: cfg.workdir / f"{name}_{tag}.npy" for name in ("d8", "acc", "sea", "offshore")}
    if all(p.exists() for p in paths.values()):
        log.info("Reusing flow grids %s", tag)
        return paths, grid

    t = time.perf_counter()
    z = build_mosaic(terrain, grid, cfg.workers)
    sea = open_sea_mask(z.reshape(-1), *grid.shape, SEA_MIN_CELLS)
    log.info("Open sea inside DEM tiles: %d cells", int(sea.sum()))
    np.save(paths["sea"], sea.reshape(grid.shape))
    off = offshore_mask(sea, np.isfinite(z).reshape(-1), *grid.shape,
                        int(round(cfg.nearshore_m / grid.cellsize)))
    log.info("Offshore cells (blocked for upstream tracing): %d", int(off.sum()))
    np.save(paths["offshore"], off.reshape(grid.shape))
    del sea, off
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
    gdf.to_parquet(path, compression="zstd", schema_version="1.1.0", write_covering_bbox=True)
    table = pq.read_table(path)
    md = dict(table.schema.metadata or {})
    md.update({k.encode(): v.encode() for k, v in meta.items()})
    pq.write_table(table.replace_schema_metadata(md), path, compression="zstd")


def _names(estuaries, col: str, idx) -> str:
    """'; '-joined values of ``col`` for the estuaries at row positions ``idx``."""
    if estuaries is None or not idx:
        return ""
    return "; ".join(str(v) for v in estuaries[col].values[list(idx)])


def _write_geopackage(gdf: gpd.GeoDataFrame, path: Path, layer: str, meta: dict) -> None:
    """Write a GeoPackage copy; ``meta`` goes into the layer's GDAL metadata."""
    path.unlink(missing_ok=True)
    pyogrio.write_dataframe(
        gdf, path, layer=layer, driver="GPKG", promote_to_multi=True,
        layer_metadata=meta,
        layer_options={"IDENTIFIER": meta["title"], "DESCRIPTION": meta["attribution"]},
    )


def run(cfg: Config) -> dict[str, Path]:
    cfg.workdir.mkdir(parents=True, exist_ok=True)
    cfg.outdir.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()

    site_files = {k: download_sites(SITE_DATASETS[k], cfg.workdir / "raw" / "sites")
                  for k in cfg.designations}
    retrieved = {k: json.loads(p.read_text())["retrieved"] for k, p in site_files.items()}
    sites = {k: load_sites(p, SITE_DATASETS[k]) for k, p in site_files.items()}

    estuaries = None
    if cfg.estuaries:
        est_files = est.download_estuaries(cfg.workdir / "raw" / "estuaries")
        estuaries = est.load_estuaries(est_files)
        log.info("%d estuaries (WFD transitional water bodies, lagoons excluded)", len(estuaries))

    grids, grid = flow_directions(cfg)

    tasks = []
    for k, gdf in sites.items():
        covers = (est.covered_estuaries(gdf.geometry, estuaries, cfg.estuary_min_ha)
                  if estuaries is not None else [[] for _ in range(len(gdf))])
        for code, name, geom, e in zip(gdf.site_code, gdf.site_name, gdf.geometry, covers):
            tasks.append((k, code, name, shapely.to_wkb(geom), tuple(e), geom.area))
    if estuaries is not None:
        log.info("%d sites cover part of an estuary", sum(bool(t[4]) for t in tasks))
    # Large sites first: they tend to have the largest watersheds.
    tasks.sort(key=lambda t: -t[5])
    tasks = [t[:5] for t in tasks]
    log.info("Delineating %d site watersheds with %d workers", len(tasks), cfg.workers)

    results: dict[str, list] = {k: [] for k in sites}
    t1 = time.perf_counter()
    for i, res in enumerate(delineate_all(
            tasks, grids, grid, cfg.workers, cfg.simplify,
            est.as_wkb(estuaries) if estuaries is not None else ()), 1):
        results[res["key"]].append(res)
        if i % 250 == 0 or i == len(tasks):
            log.info("  %d / %d done (%.0f s)", i, len(tasks), time.perf_counter() - t1)

    year = time.strftime("%Y")
    outputs = {}
    for k, rows in results.items():
        ds = SITE_DATASETS[k]
        site_geom = dict(zip(sites[k].site_code, sites[k].geometry))
        site_url = dict(zip(sites[k].site_code, sites[k].ne_url))
        geoms = shapely.from_wkb([r["wkb"] for r in rows])
        gdf = gpd.GeoDataFrame(
            {
                "designation": ds.designation,
                "site_code": [r["site_code"] for r in rows],
                "site_name": [r["site_name"] for r in rows],
                "ne_url": [site_url[r["site_code"]] for r in rows],
                "site_area_ha": [round(site_geom[r["site_code"]].area / 1e4, 2) for r in rows],
                "site_cells": [r["site_cells"] for r in rows],
                "clipped_cells": [r["clipped_cells"] for r in rows],
                "estuaries": [_names(estuaries, "name", r["estuaries"]) for r in rows],
                "estuary_ids": [_names(estuaries, "wb_id", r["estuaries"]) for r in rows],
                "watershed_cells": [r["watershed_cells"] for r in rows],
                "via_sea": [r["via_sea"] for r in rows],
                "watershed_area_km2": np.round(shapely.area(geoms) / 1e6, 4),
            },
            geometry=geoms,
            crs=27700,
        ).sort_values("site_code").reset_index(drop=True)
        meta = {
            "title": f"Watersheds of {ds.plural} in England",
            "description": (
                "Land area draining (by D8 overland flow on OS Terrain 50) into any part "
                f"of each {ds.designation} polygon, unioned with the site polygon itself."
            ),
            "licence": OGL,
            "attribution": " ".join(a.format(year=year) for a in (
                NE_ATTRIBUTION, OS_ATTRIBUTION, *(est.ATTRIBUTIONS if estuaries is not None else ()))),
            "source_sites": f"{ds.landing_page} (retrieved {retrieved[k]})",
            "source_dem": "OS Terrain 50 (ASCII grid), https://www.ordnancesurvey.co.uk/products/os-terrain-50",
            "source_rivers": (
                "OS Open Rivers, https://www.ordnancesurvey.co.uk/products/os-open-rivers"
                if cfg.burn_rivers else "not used"
            ),
            "source_estuaries": (
                est.sources_text(est_files) if estuaries is not None else "not used"),
            "processing": json.dumps(
                {"package": f"protected-area-watersheds {__version__}",
                 "cellsize_m": grid.cellsize, "bounds": cfg.bounds,
                 "burn_rivers": cfg.burn_rivers, "burn_depth_m": cfg.burn_depth,
                 "nearshore_m": cfg.nearshore_m,
                 "estuaries": cfg.estuaries, "estuary_min_ha": cfg.estuary_min_ha,
                 "estuary_open_m": est.OPEN_M,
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


def config_dict(cfg: Config) -> dict:
    d = asdict(cfg)
    return {k: str(v) if isinstance(v, Path) else v for k, v in d.items()}
