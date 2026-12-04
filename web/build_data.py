"""Build the web map's data: one PMTiles archive per designation plus a search index.

Usage::

    python web/build_data.py --outputs outputs --workdir work --dest web/data

Each archive holds two vector-tile layers, ``ws`` (watersheds, from the
GeoParquet outputs) and ``site`` (site boundaries, from the same Natural England
datasets the watersheds were made from; downloaded into ``--workdir`` unless
already there).  Requires ``tippecanoe`` (>= 2.17) on the PATH.
"""

from __future__ import annotations

import argparse
import json
import logging
import subprocess
import tempfile
from pathlib import Path

import geopandas as gpd
import numpy as np
import pyarrow.parquet as pq

from protected_area_watersheds.sites import load_sites
from protected_area_watersheds.sources import SITE_DATASETS, download_sites

log = logging.getLogger("build_data")

ORDER = ["spa", "sac", "ramsar", "sssi"]
SHORT = {"spa": "SPA", "sac": "SAC", "ramsar": "Ramsar", "sssi": "SSSI"}


def _tiles(ws_path: Path, site_path: Path, out: Path, name: str) -> None:
    cmd = [
        "tippecanoe", "-o", str(out), "--force", "--quiet",
        "-n", name, "-A", "© Natural England copyright. Contains OS data © Crown copyright and database right 2026.",
        "-Z4", "-z12",
        "--no-feature-limit", "--no-tile-size-limit",
        "--simplification=4", "--detect-shared-borders",
        "--no-tiny-polygon-reduction",
        "-L", json.dumps({"file": str(ws_path), "layer": "ws"}),
        "-L", json.dumps({"file": str(site_path), "layer": "site"}),
    ]
    subprocess.run(cmd, check=True)


def build(outputs: Path, workdir: Path, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    index: dict = {"designations": [], "attribution": None, "built": None}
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
            out = dest / f"{key}.pmtiles"
            log.info("Tiling %s (%d watersheds)", key, len(ws))
            _tiles(ws_path, site_path, out, ds.plural)
            log.info("  %s: %.1f MB", out.name, out.stat().st_size / 1e6)

            ws_ll = ws.to_crs(4326)
            site_bounds = dict(zip(sites.site_code, sites.to_crs(4326).bounds.values.round(5).tolist()))
            rows = []
            for r, b in zip(ws.itertuples(), ws_ll.bounds.values.round(5).tolist()):
                rows.append([
                    r.site_code, r.site_name, round(float(r.site_area_ha), 2),
                    round(float(r.watershed_area_km2), 3), bool(r.via_sea),
                    int(r.clipped_cells), b, site_bounds.get(r.site_code),
                ])
            index["designations"].append({
                "key": key, "short": SHORT[key], "label": ds.plural, "singular": ds.designation,
                "source": meta.get("source_sites"), "tiles": f"{key}.pmtiles",
                "fields": ["code", "name", "site_ha", "ws_km2", "via_sea", "clipped",
                           "ws_bbox", "site_bbox"],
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
    a = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    build(a.outputs, a.workdir, a.dest)


if __name__ == "__main__":
    main()
