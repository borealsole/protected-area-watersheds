"""Record which inputs and software a run used, and compare two such records.

    python -m protected_area_watersheds.provenance record --workdir work --out provenance.json
    python -m protected_area_watersheds.provenance compare outputs/provenance.json work/final/provenance.json

Most inputs are living datasets served without a version number, so a later run can differ from
the published one only because a source has changed.  A record holds, for every file a run
downloaded, its size, a SHA-256 checksum and when it was retrieved; :func:`compare` lists the
inputs that differ.  Layers downloaded feature by feature are compared by their features, not
their bytes, as servers return them in any order and stamp the time on them.  The records of the
published runs are ``outputs/provenance.json`` and ``outputs/<country>/provenance.json``.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import logging
import pickle
import platform
import subprocess
import time
import zipfile
from collections import Counter
from pathlib import Path

import pyarrow.parquet as pq

from . import __version__, estuaries, marine
from .culverts import OVERTURE_RELEASE, RO_URL, SEPA_OBSTACLES
from .lidar_dtm import DTM_PAGE
from .regions import region_of
from .sources import OPEN_RIVERS, REGION_SITE_DATASETS, TERRAIN50

log = logging.getLogger(__name__)

PACKAGES = ("numpy", "numba", "rasterio", "shapely", "geopandas", "pandas", "pyogrio", "pyproj", "pyarrow", "requests")
OVERTURE = f"Overture Maps release {OVERTURE_RELEASE}, s3://overturemaps-us-west-2/release/{OVERTURE_RELEASE}/"
EXTRACTS = {
    "ro_culverts": "culverts: EA River Obstacles, or SEPA obstacles to fish passage in Scotland",
    "osm_culverts": f"OpenStreetMap culverted waterways ({OVERTURE})",
    "osm_bridge_waterways": f"OpenStreetMap waterways under bridges ({OVERTURE})",
    "roads": f"OpenStreetMap roads and railways ({OVERTURE})",
    "waterways": f"OpenStreetMap waterways ({OVERTURE})",
    "crossing_culverts": "crossings of watercourses with roads and railways (derived from the files above "
                         "and OS Open Rivers)",
}


def _sha256(path: Path) -> str:
    """SHA-256 of a file's bytes."""
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _features_sha256(features: list) -> str:
    """SHA-256 of GeoJSON features whatever their order, leaving out server-made ``id``s."""
    each = sorted(hashlib.sha256(json.dumps([f.get("properties"), f.get("geometry")], sort_keys=True)
                                 .encode()).hexdigest() for f in features)
    return hashlib.sha256("".join(each).encode()).hexdigest()


def _describe(path: Path, source: str) -> dict:
    """The record of one downloaded file: a zip archive, a GeoJSON or a GeoParquet file."""
    out = {"source": source, "bytes": path.stat().st_size}
    side = path.with_name(path.name + ".retrieved")
    if path.suffix == ".geojson":
        d = json.loads(path.read_text())
        out.update(features=len(d["features"]), sha256_features=_features_sha256(d["features"]))
        if "retrieved" in d:
            out["retrieved"] = d["retrieved"]
    elif path.suffix == ".parquet":
        out.update(rows=pq.read_metadata(path).num_rows, sha256=_sha256(path))
    else:
        out["sha256"] = _sha256(path)
        with zipfile.ZipFile(path) as z:  # OS products carry no version, but their files are dated
            out["newest_member"] = "%04d-%02d-%02d" % max(i.date_time for i in z.infolist())[:3]
    if side.exists():
        out["retrieved"] = side.read_text().strip()
    out.setdefault("retrieved", time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(path.stat().st_mtime)))
    return out


def inputs(workdir: Path) -> dict[str, dict]:
    """A record of every input file of the run in ``workdir``, by its path there."""
    workdir = Path(workdir)
    region = region_of(workdir)
    want = {
        "raw/" + TERRAIN50.filename: f"OS Terrain 50, {TERRAIN50.list_url}",
        "raw/" + OPEN_RIVERS.filename: f"OS Open Rivers, {OPEN_RIVERS.list_url}",
        f"raw/estuaries/{estuaries.EA_TRAC_FILE}.zip": f"{estuaries.EA_TRAC_TITLE}, {estuaries.EA_TRAC_PAGE}",
        f"raw/estuaries/{estuaries.NRW_TRANSITIONAL.key}.geojson":
            f"{estuaries.NRW_TRANSITIONAL.title}, {estuaries.NRW_TRANSITIONAL.landing_page}",
        f"raw/estuaries/{estuaries.SEPA_ESTUARIES.key}.geojson":
            f"{estuaries.SEPA_ESTUARIES.title}, {estuaries.SEPA_ESTUARIES.url}",
        "raw/marine/nrw_wfd_coastal.geojson": f"{marine.NRW_COASTAL_TITLE}, {marine.NRW_COASTAL_PAGE}",
        "raw/marine/sepa_wfd_coastal.geojson": f"{marine.SEPA_COASTAL_TITLE}, {marine.SEPA_COASTAL_URL}",
        "refine/osm_canals_gb.parquet": f"OpenStreetMap canals and waterways on bridges ({OVERTURE})",
    }
    for k, d in REGION_SITE_DATASETS[region.key].items():
        want[f"raw/sites/{k}.geojson"] = f"{d.plural} ({region.name}), {d.publisher}, {d.landing_page}"
    for e in region.extracts:
        for k, text in EXTRACTS.items():
            if k == "ro_culverts":
                text += f", {SEPA_OBSTACLES if e.points == 'sepa' else RO_URL.removesuffix('/query')}"
            want[f"refine/{k}_{e.name}.parquet"] = text
    for f in sorted((workdir / "dtm_sources").glob("*_dtm_tiles*.parquet")):
        country = f.name.split("_")[0].capitalize()
        want[f"dtm_sources/{f.name}"] = f"Catalogue of the 1 m LIDAR tiles of {country} (dtm_sources.py)"
    out = {}
    for name, source in want.items():
        if (workdir / name).exists():
            out[name] = _describe(workdir / name, source)
    return out


def flood_maps(workdir: Path) -> dict:
    """The flood zones and habitats read around the sites (:mod:`.floodplain`): how many boxes
    and features, and when."""
    out = {}
    for name in ("floodzones", "habitats"):
        files = list((Path(workdir) / name).glob("*.parquet"))
        if files:
            day = [time.strftime("%Y-%m-%d", time.gmtime(t(f.stat().st_mtime for f in files))) for t in (min, max)]
            out[name] = {"boxes": len(files), "features": sum(pq.read_metadata(f).num_rows for f in files),
                         "retrieved": " to ".join(dict.fromkeys(day))}
    return out


def dtm_tiles(workdir: Path) -> dict:
    """How many 5 km tiles of the 1 m terrain the refinement has sources for, by the source
    read first.  The tiles themselves are deleted once used."""
    path = Path(workdir) / "refine" / "windows.pkl"
    if not path.exists():
        return {}
    with open(path, "rb") as f:
        index = pickle.load(f)["index"]
    kinds = {"ea_composite": "EA LIDAR Composite DTM 2022", "ea": "EA National LIDAR Programme and survey DTMs",
             "wg": "Welsh Government LiDAR DTM 2020-2023", "sc": "Scottish Public Sector LiDAR DTM"}

    def kind(items):
        """The source that a tile's entry in the index lists first."""
        if isinstance(items, str) or items[0][0].startswith("ea_composite"):
            return kinds["ea_composite"]
        return kinds[items[0][0].split("_")[0]]

    return {"page": DTM_PAGE, "tiles_by_first_source": dict(Counter(map(kind, index.values())))}


def software() -> dict:
    """The versions of this package, Python and the libraries that shape the results."""
    root = Path(__file__).resolve().parents[2]
    git = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True)
    return {"protected-area-watersheds": __version__, "commit": git.stdout.strip() if git.returncode == 0 else None,
            "python": platform.python_version(), "platform": platform.platform(),
            **{p: importlib.metadata.version(p) for p in PACKAGES}}


def record(workdir: Path) -> dict:
    """The full record of the run in ``workdir``."""
    region = region_of(workdir)
    part = {"sites_in": list(region.sites_in)} if region.sites_in else {}
    return {"region": region.key, "bounds": list(region.bounds), **part, "overture_release": OVERTURE_RELEASE,
            "recorded": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "software": software(),
            "inputs": inputs(workdir), "flood_maps": flood_maps(workdir), "lidar_1m": dtm_tiles(workdir)}


def compare(a: dict, b: dict) -> list[tuple[str, str]]:
    """What differs between two records: ``(input or library, how)`` pairs."""
    out = []
    for k in ("region", "bounds", "sites_in", "overture_release"):
        if a.get(k) != b.get(k):
            out.append((k, f"{a.get(k)} -> {b.get(k)}"))
    for name in sorted(set(a["inputs"]) | set(b["inputs"])):
        x, y = a["inputs"].get(name), b["inputs"].get(name)
        if x is None or y is None:
            out.append((name, "only in the second" if x is None else "only in the first"))
            continue
        key = "sha256_features" if "sha256_features" in x and "sha256_features" in y else "sha256"
        if x.get(key) != y.get(key):
            n = "features" if "features" in x else "rows" if "rows" in x else "bytes"
            out.append((name, f"differs: {n} {x.get(n)} -> {y.get(n)}, retrieved "
                              f"{x.get('retrieved', '?')} -> {y.get('retrieved', '?')}"))
    if a["lidar_1m"] != b["lidar_1m"]:
        out.append(("lidar_1m", f"{a['lidar_1m'].get('tiles_by_first_source')} -> "
                                f"{b['lidar_1m'].get('tiles_by_first_source')}"))
    for k in sorted(set(a["software"]) | set(b["software"])):
        if a["software"].get(k) != b["software"].get(k):
            out.append((k, f"{a['software'].get(k)} -> {b['software'].get(k)}"))
    return out


def main(argv=None) -> None:
    """Command line: ``record`` writes a run's record, ``compare`` lists what differs in two."""
    ap = argparse.ArgumentParser(prog="python -m protected_area_watersheds.provenance",
                                 description="Record the inputs and software of a run, or compare two records.")
    sub = ap.add_subparsers(dest="command", required=True)
    r = sub.add_parser("record", help="write the record of a run")
    r.add_argument("--workdir", type=Path, default=Path("work"), help="work directory of the run (default: work)")
    r.add_argument("--out", type=Path, required=True, help="the JSON file to write")
    c = sub.add_parser("compare", help="list the inputs and libraries that differ between two records")
    c.add_argument("first", type=Path, help="a provenance.json")
    c.add_argument("second", type=Path, help="the provenance.json to compare it with")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if a.command == "record":
        d = record(a.workdir)
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(json.dumps(d, indent=1, ensure_ascii=False) + "\n")
        log.info("recorded %d inputs in %s", len(d["inputs"]), a.out)
        return
    diff = compare(json.loads(a.first.read_text()), json.loads(a.second.read_text()))
    for name, how in diff:
        print(f"{name}: {how}")
    print(f"{len(diff)} differences")


if __name__ == "__main__":
    main()
