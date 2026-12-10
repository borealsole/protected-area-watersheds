"""Build the web map's data: a vector-tile directory per designation plus a search index.

Usage::

    python web/build_data.py --outputs outputs --workdir work --dest web/data

Tiles are written as plain ``tiles/<designation>/{z}/{x}/{y}.mvt`` files
(uncompressed Mapbox Vector Tiles), the most widely supported way to serve
vector tiles: no HTTP range requests are needed, and the ``.mvt`` extension is
served as ``application/vnd.mapbox-vector-tile``.  (A single PMTiles archive
read with range requests was blocked by some corporate web filters.)

Each tile holds two layers, ``ws`` (watersheds, from the GeoParquet outputs)
and ``site`` (site boundaries, from the same Natural England datasets the
watersheds were made from; downloaded into ``--workdir`` unless already
there).  Requires ``tippecanoe`` on the PATH.
"""

from __future__ import annotations

import argparse
import json
import logging
import subprocess
import shutil
import tempfile
from pathlib import Path

import geopandas as gpd
import numpy as np
import pyarrow.parquet as pq

from protected_area_watersheds.sites import load_sites
from protected_area_watersheds.sources import NE_SITE_URL, SITE_DATASETS, download_sites

log = logging.getLogger("build_data")

ORDER = ["spa", "sac", "ramsar", "sssi"]
SHORT = {"spa": "SPA", "sac": "SAC", "ramsar": "Ramsar", "sssi": "SSSI"}


MINZOOM, MAXZOOM = 4, 12


def _tiles(ws_path: Path, site_path: Path, out: Path, name: str) -> int:
    """Write a z/x/y tile directory; returns the number of tiles."""
    if out.exists():
        shutil.rmtree(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "tippecanoe", "-e", str(out), "--force", "--quiet", "--no-progress-indicator",
        "-n", name, "-A", ("© Natural England copyright. Contains OS data © Crown copyright and database right 2026. "
               "Contains Environment Agency and Natural Resources Wales information. OSPAR assessment units. "
               "Culverts and bridges © OpenStreetMap contributors (ODbL)."),
        f"-Z{MINZOOM}", f"-z{MAXZOOM}",
        "--no-tile-compression",
        "--no-feature-limit", "--no-tile-size-limit",
        "--simplification=4", "--detect-shared-borders",
        "--no-tiny-polygon-reduction",
        "-L", json.dumps({"file": str(ws_path), "layer": "ws"}),
        "-L", json.dumps({"file": str(site_path), "layer": "site"}),
    ]
    subprocess.run(cmd, check=True)
    (out / "metadata.json").unlink(missing_ok=True)
    n = 0
    for f in out.rglob("*.pbf"):
        f.rename(f.with_suffix(".mvt"))
        n += 1
    return n


def build(outputs: Path, workdir: Path, dest: Path, downloads: Path | None = None) -> None:
    downloads = downloads or outputs
    dest.mkdir(parents=True, exist_ok=True)
    index: dict = {"designations": [], "attribution": None, "ne_url": NE_SITE_URL}
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        for key in ORDER:
            ds = SITE_DATASETS[key]
            pq_path = outputs / f"{key}_watersheds.parquet"
            meta = {k.decode(): v.decode() for k, v in pq.read_schema(pq_path).metadata.items()
                    if k not in (b"geo", b"pandas", b"ARROW:schema")}
            index["attribution"] = meta.get("attribution")
            ws = gpd.read_parquet(pq_path)
            sites = load_sites(download_sites(ds, workdir / "raw" / "sites"), ds)
            sites = sites[sites.site_code.isin(ws.site_code)]

            # compact attributes in the tiles; full details live in the index
            ws_t = gpd.GeoDataFrame({"c": ws.site_code}, geometry=ws.geometry, crs=ws.crs)
            site_t = gpd.GeoDataFrame({"c": sites.site_code}, geometry=sites.geometry, crs=sites.crs)
            # draw larger watersheds first so smaller ones sit on top
            ws_t = ws_t.iloc[np.argsort(-ws.watershed_area_km2.values)]
            ws_path, site_path = tmp / f"{key}_ws.geojsonl", tmp / f"{key}_site.geojsonl"
            ws_t.to_crs(4326).to_file(ws_path, driver="GeoJSONSeq")
            site_t.to_crs(4326).to_file(site_path, driver="GeoJSONSeq")
            out = dest / "tiles" / key
            log.info("Tiling %s (%d watersheds)", key, len(ws))
            n = _tiles(ws_path, site_path, out, ds.plural)
            size = sum(f.stat().st_size for f in out.rglob("*.mvt"))
            log.info("  %s: %d tiles, %.1f MB", key, n, size / 1e6)

            ws_ll = ws.to_crs(4326)
            site_bounds = dict(zip(sites.site_code, sites.to_crs(4326).bounds.values.round(5).tolist()))
            rows = []
            for r, b in zip(ws.itertuples(), ws_ll.bounds.values.round(5).tolist()):
                rows.append([
                    r.site_code, r.site_name, round(float(r.site_area_ha), 2),
                    round(float(r.watershed_area_km2), 3), bool(r.via_sea),
                    int(r.clipped_cells), b, site_bounds.get(r.site_code),
                    # Designated Sites View code; differs from site_code for SSSIs
                    r.ne_url.removeprefix(NE_SITE_URL),
                    r.estuaries,
                    getattr(r, "coastal_waters", ""),
                    getattr(r, "marine_areas", ""),
                ])
            index["designations"].append({
                "key": key, "short": SHORT[key], "label": ds.plural, "singular": ds.designation,
                "source": meta.get("source_sites"), "tiles": f"tiles/{key}/{{z}}/{{x}}/{{y}}.mvt",
                "minzoom": MINZOOM, "maxzoom": MAXZOOM,
                "fields": ["code", "name", "site_ha", "ws_km2", "via_sea", "clipped",
                           "ws_bbox", "site_bbox", "ne_code", "estuaries",
                           "coastal_waters", "marine_areas"],
                "downloads": [
                    {"format": fmt, "href": f"downloads/{f.name}", "bytes": f.stat().st_size}
                    for fmt, f in (("GeoParquet", downloads / pq_path.name),
                                   ("GeoPackage", downloads / pq_path.with_suffix(".gpkg").name))
                ],
                "sites": rows,
            })
            index["processing"] = json.loads(meta.get("processing", "{}"))
    (dest / "index.json").write_text(json.dumps(index, separators=(",", ":"), ensure_ascii=False))
    log.info("Wrote %s", dest / "index.json")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--outputs", type=Path, default=Path("outputs"))
    p.add_argument("--workdir", type=Path, default=Path("work"))
    p.add_argument("--dest", type=Path, default=Path("web/data"))
    p.add_argument("--downloads", type=Path, help="directory holding the download files (default: --outputs)")
    a = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    build(a.outputs, a.workdir, a.dest, a.downloads)


if __name__ == "__main__":
    main()
