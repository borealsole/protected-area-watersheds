"""Write the 1 m-refined watershed layers (see :mod:`.refine`)."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq
import shapely

from . import __version__
from .culverts import OVERTURE_RELEASE
from .lidar_dtm import DTM_ATTRIBUTION, DTM_PAGE, DTM_TITLE
from .pipeline import _write_geopackage, _write_geoparquet
from .refine import (
    BAND_M,
    BURN_DEPTH,
    LAYERS,
    MARGIN,
    SEA_LEVEL,
    TILE,
    assemble,
    base50_dir,
)

log = logging.getLogger(__name__)

SIMPLIFY_M = 2.0
RO_SOURCE = ("River Obstacles (culverts), Environment Agency and the Rivers Trust, "
             "https://river-obstacles-theriverstrust.hub.arcgis.com/ (OGL v3.0)")
OSM_SOURCE = ("OpenStreetMap culverted waterways, bridges and waterways under bridges, read from the "
              f"Overture Maps release {OVERTURE_RELEASE} (https://overturemaps.org/), ODbL v1.0")
ODBL_NOTICE = ("Contains information from OpenStreetMap, which is made available here under the "
               "Open Database Licence (ODbL), https://opendatacommons.org/licenses/odbl/1-0/ "
               "(the watersheds are a Produced Work; no OpenStreetMap data is included).")


REFINE_ATTRIBUTIONS = (
    DTM_ATTRIBUTION[:-1] + " (LIDAR Composite DTM).",
    "River Obstacles © Environment Agency copyright and/or database right 2021.",
    "© OpenStreetMap contributors. © Overture Maps Foundation.",
    "Contains information from OpenStreetMap, which is made available here under the Open Database Licence (ODbL).",
)


def write_refined(workdir: Path, outdir: Path, simplify: float = SIMPLIFY_M) -> dict[str, Path]:
    workdir, outdir = Path(workdir), Path(outdir)
    b50 = base50_dir(workdir, outdir)
    gdf = assemble(workdir, b50)
    if simplify > 0:
        gdf = gdf.set_geometry(shapely.make_valid(
            shapely.simplify(gdf.geometry.values, simplify, preserve_topology=True)))
    out = {}
    for k in LAYERS:
        src = b50 / f"{k}_watersheds.parquet"
        md = {kk.decode(): v.decode() for kk, v in (pq.read_metadata(src).metadata or {}).items()
              if kk not in (b"geo", b"ARROW:schema", b"pandas")}
        g = gdf[gdf.layer == k].drop(columns=["layer"]).reset_index(drop=True)
        g["watershed_area_50m_km2"] = g["watershed_area_km2"]
        g["watershed_area_km2"] = np.round(shapely.area(g.geometry.values) / 1e6, 4)
        g["lidar_1m"] = g.pop("refined_windows") > 0
        cols = [c for c in g.columns if c != "geometry"]
        cols.insert(cols.index("watershed_area_km2") + 1, cols.pop(cols.index("watershed_area_50m_km2")))
        g = g[cols + ["geometry"]]
        proc = json.loads(md["processing"])
        proc.update({"package": f"protected-area-watersheds {__version__}",
                     "refine_1m": {"tile_m": TILE, "margin_m": MARGIN, "band_m": BAND_M,
                                   "sea_level_m": SEA_LEVEL, "burn_depth_m": BURN_DEPTH,
                                   "breach": True, "simplify_m": simplify}})
        md.update({
            "description": (md["description"].replace(
                "(by D8 overland flow on OS Terrain 50)",
                "(by D8 overland flow on OS Terrain 50, with boundaries redrawn at 1 m from the "
                "EA LIDAR Composite DTM, culverts and bridges opened)")),
            "licence": md["licence"] + ". " + ODBL_NOTICE,
            "attribution": " ".join([md["attribution"], *REFINE_ATTRIBUTIONS]),
            "source_dtm_1m": f"{DTM_TITLE}, Environment Agency, {DTM_PAGE} (OGL v3.0)",
            "source_culverts": f"{RO_SOURCE}; {OSM_SOURCE}",
            "processing": json.dumps(proc),
        })
        path = outdir / f"{k}_watersheds.parquet"
        _write_geoparquet(g, path, md)
        _write_geopackage(g, path.with_suffix(".gpkg"), f"{k}_watersheds", md)
        out[k] = path
        log.info("wrote %s: %d watersheds, %d refined; %.1f MB parquet, %.1f MB gpkg", path.name, len(g),
                 int(g.lidar_1m.sum()), path.stat().st_size / 1e6, path.with_suffix(".gpkg").stat().st_size / 1e6)
    return out
