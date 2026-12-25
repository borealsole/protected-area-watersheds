"""Write the 1 m-refined watershed layers (see :mod:`.refine`)."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import pyarrow.parquet as pq
import shapely

from . import __version__
from .culverts import OVERTURE_RELEASE, SEPA_ATTRIBUTION, SEPA_OBSTACLES
from .lidar_dtm import DTM_ATTRIBUTION, DTM_PAGE, DTM_TITLE
from .pipeline import _write_geopackage, _write_geoparquet
from .refine import (
    BAND_M,
    BURN_DEPTH,
    FALLBACK_SEAM_M,
    FALLBACK_SEAM_SHARE,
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
SEPA_SOURCE = (f"Obstacles to fish passage (culverts), Scottish Environment Protection Agency, "
               f"{SEPA_OBSTACLES} (OGL v3.0)")
OSM_SOURCE = ("OpenStreetMap culverted waterways, bridges, waterways under bridges, roads, "
              "railways and waterways, read from the "
              f"Overture Maps release {OVERTURE_RELEASE} (https://overturemaps.org/), ODbL v1.0")
ODBL_NOTICE = ("Contains information from OpenStreetMap, which is made available here under the "
               "Open Database Licence (ODbL), https://opendatacommons.org/licenses/odbl/1-0/ "
               "(the watersheds are a Produced Work; no OpenStreetMap data is included).")


REFINE_DESCRIPTION = (" Boundaries redrawn at 1 m from open LIDAR DTMs of England, Wales and "
                      "Scotland, with culverts, bridges and road and rail crossings of watercourses "
                      "opened (lidar_1m = True), except where neighbouring 1 m tiles disagree.")
DTM_SOURCES = "; ".join([
    f"{DTM_TITLE}, Environment Agency, {DTM_PAGE} (OGL v3.0)",
    "National LIDAR Programme DTM and LIDAR survey DTMs (1 m, 2016 on), Environment Agency, "
    "https://environment.data.gov.uk/survey (OGL v3.0), filling gaps in the composite",
    "Welsh Government LiDAR DTM 2020-2023, "
    "https://datamap.gov.wales/layers/geonode:welsh_government_lidar_tile_catalogue_2020_2023 (OGL v3.0)",
    "Scottish Public Sector LiDAR DTM, Scottish Remote Sensing Portal, "
    "https://remotesensingdata.gov.scot/ (OGL v3.0)",
])
REFINE_ATTRIBUTIONS = (
    DTM_ATTRIBUTION[:-1] + " (LIDAR Composite DTM).",
    "Contains Environment Agency information © Environment Agency and/or database right (National LIDAR Programme and LIDAR survey DTMs).",
    "Welsh Government LiDAR 2020–2023 © Welsh Government, licensed under the Open Government Licence v3.0.",
    "Scottish Public Sector LiDAR © Scottish Government and its partners, licensed under the Open Government Licence v3.0.",
    "River Obstacles © Environment Agency copyright and/or database right 2021.",
    "© OpenStreetMap contributors. © Overture Maps Foundation.",
    "Contains information from OpenStreetMap, which is made available here under the Open Database Licence (ODbL).",
)


# Data that decide which rivers flood a floodplain site from beside it (see :mod:`.floodplain`).
FLOODPLAIN = {
    "england": ("Flood Map for Planning - Flood Zones, Environment Agency, "
                "https://environment.data.gov.uk/dataset/04532375-a198-476e-985e-0579a0a11b47 (OGL v3.0); "
                "Priority Habitats Inventory (England), Natural England, "
                "https://environment.data.gov.uk/dataset/92b43165-0dd0-4e69-a712-1e49bb5aa0d0 (OGL v3.0)",
                "Flood Zones © Environment Agency copyright and/or database right. "
                "Priority Habitats Inventory © Natural England copyright. Contains Ordnance Survey data "
                "© Crown copyright and database right 2026."),
    # the habitat maps of Wales and Scotland state no licence; they only help choose sites
    "wales": ("Flood Map for Planning Flood Zones - Rivers, Natural Resources Wales, "
              "https://datamap.gov.wales/ (OGL v3.0); Phase 1 and priority habitat layers, "
              "Natural Resources Wales, https://datamap.gov.wales/ (used to select sites only)",
              "Contains Natural Resources Wales information © Natural Resources Wales and database right."),
    "scotland": ("River Flooding - Medium Likelihood, Scottish Environment Protection Agency, "
                 "https://map.sepa.org.uk/ (OGL v3.0); Habitat Map of Scotland, NatureScot (used to select "
                 "sites only)",
                 "River flood map © Scottish Environment Protection Agency. "
                 "Habitat Map of Scotland © NatureScot."),
}


FLOODPLAIN_FIELDS = ("floodplain_river", "flood_rivers", "watershed_area_local_km2")


def _own_metadata(path: Path) -> dict:
    """The key-value metadata of a layer, less what the GeoParquet writer adds."""
    return {k.decode(): v.decode() for k, v in (pq.read_metadata(path).metadata or {}).items()
            if k not in (b"geo", b"ARROW:schema", b"pandas")}


def _floodplain_md(workdir: Path, md: dict) -> None:
    """Name the flood and habitat maps in the metadata of layers that used them."""
    from .regions import region_of

    if (Path(workdir) / "refine" / "floodplain_rivers.parquet").exists():
        source, credit = FLOODPLAIN[region_of(workdir).key]
        md["source_floodplain"] = source
        if credit not in md["attribution"]:
            md["attribution"] += " " + credit


def _tidal(workdir: Path, layer: str) -> set:
    """Codes of the ``layer`` sites that a river floods from beside them through a tidal
    reach (:mod:`.floodplain`): their water comes through tidal water, so ``via_sea``."""
    f = Path(workdir) / "refine" / "floodplain_rivers.parquet"
    if not f.exists():
        return set()
    t = pq.read_table(f).to_pandas()
    sites = pq.read_table(f.with_name("sites.parquet"), columns=["layer", "site_code"]).to_pandas()
    s = sites.loc[t.site[t.tidal].unique()] if "tidal" in t else sites[:0]
    return set(s.site_code[s.layer == layer])


def floodplain_fields(workdir: Path, layer: str, g: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Set the fields of a published ``layer`` that tell of rivers connected to a floodplain
    or wetland site by the flood maps (:mod:`.floodplain`):

    * ``floodplain_river``: whether the site has such a river;
    * ``flood_rivers``: the rivers' names, largest first, ``; `` between them;
    * ``watershed_area_local_km2``: the area of the watershed without the catchment they
      added; the same as ``watershed_area_km2`` at every other site.
    """
    names, local = {}, {}
    f = Path(workdir) / "refine" / "floodplain_sites.parquet"
    if f.exists():
        t = gpd.read_parquet(f)
        sites = pq.read_table(f.with_name("sites.parquet"), columns=["layer", "site_code"]).to_pandas()
        t = t[(sites.layer[t.site] == layer).values]
        code = sites.site_code[t.site].values
        names, local = dict(zip(code, t.rivers)), dict(zip(code, t.geometry.values))
    g = g.drop(columns=[c for c in FLOODPLAIN_FIELDS if c in g])
    area = g.watershed_area_km2.values.astype(float).copy()
    for n in np.flatnonzero(g.site_code.isin(local).values):
        both = shapely.intersection(local[g.site_code.iloc[n]], g.geometry.iloc[n])
        area[n] = min(round(both.area / 1e6, 4), area[n])
    at = g.columns.get_loc("via_sea") + 1
    g.insert(at, "floodplain_river", g.site_code.isin(names).values)
    g.insert(at + 1, "flood_rivers", g.site_code.map(names).fillna("").astype(str).values)
    g.insert(g.columns.get_loc("watershed_area_km2") + 1, "watershed_area_local_km2", area)
    return g


def add_floodplain_fields(workdir: Path, outdir: Path) -> None:
    """Bring :func:`floodplain_fields` up to date in the layers of ``outdir``, changing
    nothing else."""
    for k in LAYERS:
        path = Path(outdir) / f"{k}_watersheds.parquet"
        g = floodplain_fields(workdir, k, gpd.read_parquet(path))
        _write_geoparquet(g, path, _own_metadata(path))
        log.info("%s: %d of %d sites have a river that floods them", path.name,
                 int(g.floodplain_river.sum()), len(g))


def write_refined(workdir: Path, outdir: Path, simplify: float = SIMPLIFY_M,
                  workers: int = 4) -> dict[str, Path]:
    """Assemble the 1 m layers: join each site's pieces to its 50 m base (:func:`.refine.assemble`), simplify, add
    the fields and metadata and write one GeoParquet file per designation to ``outdir``."""
    from .regions import region_of

    workdir, outdir = Path(workdir), Path(outdir)
    # Scotland's culverts are SEPA's (River Obstacles only reaches its English margin)
    scotland = region_of(workdir).key == "scotland"
    culvert_source = "; ".join([RO_SOURCE, *([SEPA_SOURCE] if scotland else []), OSM_SOURCE])
    attributions = list(REFINE_ATTRIBUTIONS)
    if scotland:
        attributions.insert(attributions.index(
            "River Obstacles © Environment Agency copyright and/or database right 2021.") + 1,
            SEPA_ATTRIBUTION)
    b50 = base50_dir(workdir, outdir)
    gdf = assemble(workdir, b50, workers=workers, simplify=simplify, fallback=True)
    out = {}
    for k in LAYERS:
        src = b50 / f"{k}_watersheds.parquet"
        md = _own_metadata(src)
        g = gdf[gdf.layer == k].drop(columns=["layer"]).reset_index(drop=True)
        g.attrs = {}  # assemble() keeps each site's windows there; not for the file
        g["watershed_area_50m_km2"] = g["watershed_area_km2"]
        g["watershed_area_km2"] = np.round(shapely.area(g.geometry.values) / 1e6, 4)
        g["lidar_1m"] = (g.pop("refined_windows") > 0) & ~g.pop("seam_fallback")
        g = g.drop(columns=["seam_m"])
        cols = [c for c in g.columns if c != "geometry"]
        cols.insert(cols.index("watershed_area_km2") + 1, cols.pop(cols.index("watershed_area_50m_km2")))
        g = g[cols + ["geometry"]]
        g["via_sea"] = g.via_sea.astype(bool) | g.site_code.isin(_tidal(workdir, k))
        g = floodplain_fields(workdir, k, g)
        proc = json.loads(md["processing"])
        proc.update({"package": f"protected-area-watersheds {__version__}",
                     "refine_1m": {"tile_m": TILE, "margin_m": MARGIN, "band_m": BAND_M,
                                   "sea_level_m": SEA_LEVEL, "burn_depth_m": BURN_DEPTH,
                                   "breach": True, "simplify_m": simplify,
                                   "fallback_seam_m": list(FALLBACK_SEAM_M),
                                   "fallback_seam_share": FALLBACK_SEAM_SHARE}})
        md.update({
            "description": md["description"] + REFINE_DESCRIPTION,
            "licence": md["licence"] + ". " + ODBL_NOTICE,
            "attribution": " ".join([md["attribution"], *attributions]),
            "source_dtm_1m": DTM_SOURCES,
            "source_culverts": culvert_source,
            "processing": json.dumps(proc),
        })
        _floodplain_md(workdir, md)
        path = outdir / f"{k}_watersheds.parquet"
        _write_geoparquet(g, path, md)
        path.with_suffix(".gpkg").unlink(missing_ok=True)  # stale 50 m copy; see write_geopackages
        out[k] = path
        log.info("wrote %s: %d watersheds, %d refined; %.1f MB", path.name, len(g),
                 int(g.lidar_1m.sum()), path.stat().st_size / 1e6)
    return out


def update_refined(workdir: Path, outdir: Path, sites, simplify: float = SIMPLIFY_M,
                   workers: int = 4) -> pd.DataFrame:
    """Assemble only ``sites`` (indices in the refinement) and replace their rows in the
    published layers of ``outdir``; every other row stays as it is.  Returns the sites'
    areas before and after."""
    workdir, outdir = Path(workdir), Path(outdir)
    sites = sorted(int(i) for i in sites)
    b50 = base50_dir(workdir, outdir)
    new = assemble(workdir, b50, workers=workers, simplify=simplify, fallback=True, only=set(sites)).iloc[sites]
    rows = []
    for k in LAYERS:
        g1 = new[new.layer == k].set_index("site_code")
        if g1.empty:
            continue
        path = outdir / f"{k}_watersheds.parquet"
        md = _own_metadata(path)
        g = gpd.read_parquet(path)
        at = g.site_code.isin(g1.index).values
        g1 = g1.loc[g.site_code[at]]
        geoms = g.geometry.values.copy()
        before = g.watershed_area_km2.values.copy()
        geoms[at] = g1.geometry.values
        g = g.set_geometry(gpd.GeoSeries(geoms, crs=g.crs, index=g.index))
        g.loc[at, "watershed_area_km2"] = np.round(shapely.area(g1.geometry.values) / 1e6, 4)
        g.loc[at, "lidar_1m"] = ((g1.refined_windows > 0) & ~g1.seam_fallback).values
        g["via_sea"] = g.via_sea.astype(bool) | (at & g.site_code.isin(_tidal(workdir, k)))
        g = floodplain_fields(workdir, k, g)
        _floodplain_md(workdir, md)
        _write_geoparquet(g, path, md)
        rows.append(pd.DataFrame({"layer": k, "site_code": g.site_code[at], "site_name": g.site_name[at],
                                  "before_km2": before[at], "after_km2": g.watershed_area_km2[at],
                                  "lidar_1m": g.lidar_1m[at], "seam_m": g1.seam_m.values}))
        log.info("updated %s: %d of %d watersheds; %.1f MB", path.name, int(at.sum()), len(g),
                 path.stat().st_size / 1e6)
    return pd.concat(rows, ignore_index=True)


def write_geopackages(outdir: Path, dest: Path | None = None, zipped: bool = False,
                      prefix: str = "") -> list[Path]:
    """Write a GeoPackage copy of each GeoParquet layer in ``outdir`` (into ``dest``).

    The 1 m GeoPackages are too large to keep in git (over GitHub's 100 MB file limit), so
    only the GeoParquet files are committed and the web map build makes these copies.  With
    ``zipped`` each is packed into ``<name>.gpkg.zip`` (about a quarter of the size) together
    with ``LICENCE.md`` when ``outdir`` or its parent has one, and the bare ``.gpkg`` is removed.  ``prefix``
    is put before each file name (``wales_`` for ``wales_sac_watersheds.gpkg.zip``).
    """
    import zipfile

    import geopandas as gpd

    outdir = Path(outdir)
    dest = Path(dest) if dest else outdir
    dest.mkdir(parents=True, exist_ok=True)
    written = []
    # outputs/LICENCE.md also covers the Welsh and Scottish layers in outputs/<country>/
    lic = next((d / "LICENCE.md" for d in (outdir, outdir.parent) if (d / "LICENCE.md").exists()), None)
    for src in sorted(outdir.glob("*_watersheds.parquet")):
        md = {k.decode(): v.decode() for k, v in (pq.read_metadata(src).metadata or {}).items()
              if k not in (b"geo", b"ARROW:schema", b"pandas")}
        path = dest / (prefix + src.with_suffix(".gpkg").name)
        _write_geopackage(gpd.read_parquet(src), path, prefix + src.stem, md)
        if zipped:
            zpath = path.with_name(path.name + ".zip")
            with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
                z.write(path, path.name)
                if lic:
                    z.write(lic, "LICENCE.md")
            path.unlink()
            path = zpath
        log.info("wrote %s (%.1f MB)", path, path.stat().st_size / 1e6)
        written.append(path)
    return written


def main(argv=None) -> None:
    """Command line: ``python -m protected_area_watersheds.publish gpkg`` writes GeoPackage copies of the layers;
    ``floodplain-fields`` updates their fields on flooding rivers."""
    import argparse

    ap = argparse.ArgumentParser(prog="python -m protected_area_watersheds.publish",
                                 description="Write GeoPackage copies of the GeoParquet outputs, or "
                                             "update their fields on rivers that flood a site.")
    ap.add_argument("command", choices=["gpkg", "floodplain-fields"],
                    help="gpkg: write GeoPackage copies; floodplain-fields: update the fields on flooding rivers")
    ap.add_argument("--workdir", type=Path, default=Path("work"),
                    help="where floodplain-fields finds the rivers (refine/floodplain_sites.parquet)")
    ap.add_argument("--outdir", type=Path, default=Path("outputs"), help="directory of GeoParquet layers")
    ap.add_argument("--dest", type=Path, help="where to write the GeoPackages (default: --outdir)")
    ap.add_argument("--zip", action="store_true", help="pack each GeoPackage into a .gpkg.zip")
    ap.add_argument("--prefix", default="", help="put this before each file name, e.g. wales_")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if a.command == "gpkg":
        write_geopackages(a.outdir, a.dest, zipped=a.zip, prefix=a.prefix)
    else:
        add_floodplain_fields(a.workdir, a.outdir)


if __name__ == "__main__":
    main()
