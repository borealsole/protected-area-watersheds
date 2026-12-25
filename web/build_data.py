"""Build the web map's data: a vector-tile directory per country and designation plus a
search index.

Usage::

    python web/build_data.py --outputs outputs --workdir work --dest web/data

England's layers are read from ``outputs``, Wales' and Scotland's from ``outputs/wales``
and ``outputs/scotland`` (a country without layers is left out).  Tiles are written as
plain ``tiles/<country>/<designation>/{z}/{x}/{y}.mvt`` files
(uncompressed Mapbox Vector Tiles), the most widely supported way to serve
vector tiles: no HTTP range requests are needed, and the ``.mvt`` extension is
served as ``application/vnd.mapbox-vector-tile``.  (A single PMTiles archive
read with range requests was blocked by some corporate web filters.)

Each tile holds two layers, ``ws`` (watersheds, from the GeoParquet outputs)
and ``site`` (site boundaries, from the same Natural England, Natural Resources
Wales and NatureScot datasets the watersheds were made from; downloaded into
``--workdir`` unless already there).  Requires ``tippecanoe`` on the PATH.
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
from protected_area_watersheds.regions import REGIONS
from protected_area_watersheds.sources import NE_SITE_URL, REGION_SITE_DATASETS, download_sites

log = logging.getLogger("build_data")

ORDER = ["spa", "sac", "ramsar", "sssi"]
SHORT = {"spa": "SPA", "sac": "SAC", "ramsar": "Ramsar", "sssi": "SSSI"}
COUNTRIES = ["england", "wales", "scotland"]
LINK_TEXT = {"england": "Natural England record", "scotland": "NatureScot SiteLink",
             "wales": "JNCC site page"}
TILE_ATTRIBUTION = (
    "© Natural England copyright. Contains Natural Resources Wales information © Natural Resources "
    "Wales and Database Right. Contains NatureScot information (OGL). Contains OS data © Crown "
    "copyright and database right 2026. Contains Environment Agency, Natural Resources Wales and "
    "SEPA information. Culverts, bridges, roads, railways and waterways © OpenStreetMap "
    "contributors (ODbL).")


def layer_dir(outputs: Path, country: str) -> Path:
    """Where a country's GeoParquet layers are: England's in ``outputs`` itself."""
    return outputs if country == "england" else outputs / country


def download_name(country: str, key: str, suffix: str = ".parquet") -> str:
    """Download file name of a layer: England's keep their names, the others get a prefix."""
    return f"{key}_watersheds{suffix}" if country == "england" else f"{country}_{key}_watersheds{suffix}"


MINZOOM, MAXZOOM = 4, 12


def _tiles(ws_path: Path, site_path: Path, out: Path, name: str) -> int:
    """Write a z/x/y tile directory; returns the number of tiles."""
    if out.exists():
        shutil.rmtree(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "tippecanoe", "-e", str(out), "--force", "--quiet", "--no-progress-indicator",
        "-n", name, "-A", TILE_ATTRIBUTION,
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
    """Build the data of the web map from the layers in ``outputs``: vector tiles of the watersheds and sites for
    each country and layer (Tippecanoe) and the index that the page reads. ``downloads`` holds the files offered
    for download."""
    downloads = downloads or outputs
    dest.mkdir(parents=True, exist_ok=True)
    index: dict = {"countries": [], "designations": [], "attribution": {}}
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        for country in COUNTRIES:
            ldir = layer_dir(outputs, country)
            if not (ldir / "sssi_watersheds.parquet").exists():
                log.info("No layers for %s in %s", country, ldir)
                continue
            datasets = REGION_SITE_DATASETS[country]
            site_dir = workdir / "raw" / "sites" if country == "england" else workdir / "raw" / "sites" / country
            index["countries"].append({"key": country, "name": REGIONS[country].name})
            for key in ORDER:
                ds = datasets[key]
                lid = f"{country}-{key}"
                pq_path = ldir / f"{key}_watersheds.parquet"
                meta = {k.decode(): v.decode() for k, v in pq.read_schema(pq_path).metadata.items()
                        if k not in (b"geo", b"pandas", b"ARROW:schema")}
                index["attribution"][lid] = meta.get("attribution")
                ws = gpd.read_parquet(pq_path)
                sites = load_sites(download_sites(ds, site_dir), ds)
                sites = sites[sites.site_code.isin(ws.site_code)]

                # compact attributes in the tiles; full details live in the index
                ws_t = gpd.GeoDataFrame({"c": ws.site_code}, geometry=ws.geometry, crs=ws.crs)
                site_t = gpd.GeoDataFrame({"c": sites.site_code}, geometry=sites.geometry, crs=sites.crs)
                # draw larger watersheds first so smaller ones sit on top
                ws_t = ws_t.iloc[np.argsort(-ws.watershed_area_km2.values)]
                ws_path, site_path = tmp / f"{lid}_ws.geojsonl", tmp / f"{lid}_site.geojsonl"
                ws_t.to_crs(4326).to_file(ws_path, driver="GeoJSONSeq")
                site_t.to_crs(4326).to_file(site_path, driver="GeoJSONSeq")
                out = dest / "tiles" / country / key
                log.info("Tiling %s (%d watersheds)", lid, len(ws))
                n = _tiles(ws_path, site_path, out, f"{ds.plural} ({REGIONS[country].name})")
                size = sum(f.stat().st_size for f in out.rglob("*.mvt"))
                log.info("  %s: %d tiles, %.1f MB", lid, n, size / 1e6)

                # the site's page: a link prefix for the layer, and each site's code in it
                url_col = "ne_url" if "ne_url" in ws else "site_url"
                prefix = NE_SITE_URL if country == "england" else ds.link_template.split("{code}")[0]
                ws_ll = ws.to_crs(4326)
                site_bounds = dict(zip(sites.site_code, sites.to_crs(4326).bounds.values.round(5).tolist()))
                rows = []
                for r, b in zip(ws.itertuples(), ws_ll.bounds.values.round(5).tolist()):
                    url = getattr(r, url_col)
                    rows.append([
                        r.site_code, r.site_name, round(float(r.site_area_ha), 2),
                        round(float(r.watershed_area_km2), 3), bool(r.via_sea),
                        int(r.clipped_cells), b, site_bounds.get(r.site_code),
                        # code in the site's page URL (for SSSIs in England, the Designated
                        # Sites View code, which differs from site_code); None: no page
                        url.removeprefix(prefix) if isinstance(url, str) and url.startswith(prefix) and prefix else None,
                        r.estuaries,
                        getattr(r, "coastal_waters", ""),
                        # rivers connected by the flood maps (None: no such river; "": unnamed)
                        r.flood_rivers if r.floodplain_river else None,
                        round(float(r.watershed_area_local_km2), 3) if r.floodplain_river else None,
                    ])
                index["designations"].append({
                    "id": lid, "country": country, "key": key, "short": SHORT[key], "label": ds.plural,
                    "singular": ds.designation, "source": meta.get("source_sites"),
                    "tiles": f"tiles/{country}/{key}/{{z}}/{{x}}/{{y}}.mvt",
                    "minzoom": MINZOOM, "maxzoom": MAXZOOM,
                    "link": {"prefix": prefix, "text": LINK_TEXT[country]} if prefix else None,
                    "fields": ["code", "name", "site_ha", "ws_km2", "via_sea", "clipped",
                               "ws_bbox", "site_bbox", "link_code", "estuaries",
                               "coastal_waters", "flood_rivers", "local_km2"],
                    "downloads": [
                        {"format": fmt, "href": f"downloads/{name}", "bytes": (downloads / name).stat().st_size}
                        for fmt, name in (("GeoParquet", download_name(country, key)),
                                          ("GeoPackage (zip)", download_name(country, key, ".gpkg.zip")))
                    ],
                    "sites": rows,
                })
                index["processing"] = json.loads(meta.get("processing", "{}"))
    (dest / "index.json").write_text(json.dumps(index, separators=(",", ":"), ensure_ascii=False))
    log.info("Wrote %s", dest / "index.json")


def main() -> None:
    """Command line: ``python web/build_data.py``."""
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
