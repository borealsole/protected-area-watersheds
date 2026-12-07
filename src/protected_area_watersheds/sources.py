"""Definitions of the open datasets used and how to download them."""

from __future__ import annotations

import hashlib
import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path

import requests

log = logging.getLogger(__name__)

DSP = "https://environment.data.gov.uk/geoservices/datasets"
BNG = "http://www.opengis.net/def/crs/EPSG/0/27700"
NE_SITE_URL = "https://designatedsites.naturalengland.org.uk/SiteDetail.aspx?SiteCode="

NE_ATTRIBUTION = (
    "© Natural England copyright. Contains Ordnance Survey data "
    "© Crown copyright and database right {year}."
)
OS_ATTRIBUTION = "Contains OS data © Crown copyright and database right {year}."
EA_ATTRIBUTION = "Contains Environment Agency information © Environment Agency and/or database right {year}."
NRW_ATTRIBUTION = (
    "Contains Natural Resources Wales information © Natural Resources Wales and Database Right. "
    "All rights Reserved. Contains Ordnance Survey Data. Ordnance Survey Licence number "
    "AC0000849444. Crown Copyright and Database Right."
)
OGL = "Open Government Licence v3.0 (https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/)"


@dataclass(frozen=True)
class SiteDataset:
    """A Natural England protected-site layer on the Defra Data Services Platform."""

    key: str
    designation: str
    uuid: str
    collection: str
    code_field: str
    name_field: str
    plural: str = ""
    # Field and prefix that Natural England's Designated Sites View pages use as
    # their SiteCode.  For SSSIs this is the "hyperlink" field, *not* ref_code
    # (checked against the live pages: ref_code points to the wrong site or none).
    link_field: str = ""
    link_prefix: str = ""

    def ne_url(self, link_code: str) -> str:
        """Natural England Designated Sites View page for a site."""
        return f"{NE_SITE_URL}{self.link_prefix}{link_code}"

    @property
    def items_url(self) -> str:
        return f"{DSP}/{self.uuid}/ogc/features/v1/collections/{self.collection}/items"

    @property
    def landing_page(self) -> str:
        return f"https://environment.data.gov.uk/dataset/{self.uuid}"


SITE_DATASETS: dict[str, SiteDataset] = {
    d.key: d
    for d in [
        SiteDataset(
            "spa",
            "Special Protection Area",
            "4c660eee-887e-4c8b-91e5-d84b4c1078ac",
            "Special_Protection_Areas_England",
            "spa_code",
            "spa_name",
            "Special Protection Areas",
            "spa_code",
        ),
        SiteDataset(
            "sac",
            "Special Area of Conservation",
            "6ecea2a1-5d2e-4f53-ba1f-690f4046ed1c",
            "Special_Areas_of_Conservation_England",
            "sac_code",
            "sac_name",
            "Special Areas of Conservation",
            "sac_code",
        ),
        SiteDataset(
            "ramsar",
            "Ramsar site",
            "c626e031-e561-4861-8219-b04cd1002806",
            "Ramsar_England",
            "code",
            "name",
            "Ramsar sites",
            "code",
        ),
        SiteDataset(
            "sssi",
            "Site of Special Scientific Interest",
            "ba8dc201-66ef-4983-9d46-7378af21027e",
            "Sites_of_Special_Scientific_Interest_England",
            "ref_code",
            "name",
            "Sites of Special Scientific Interest",
            "hyperlink",
            "S",
        ),
    ]
}


@dataclass(frozen=True)
class OSProduct:
    product: str
    fmt: str
    filename: str

    @property
    def list_url(self) -> str:
        return f"https://api.os.uk/downloads/v1/products/{self.product}/downloads"


TERRAIN50 = OSProduct("Terrain50", "ASCII Grid and GML (Grid)", "terr50_gagg_gb.zip")
OPEN_RIVERS = OSProduct("OpenRivers", "GeoPackage", "oprvrs_gpkg_gb.zip")

_session = requests.Session()
_session.headers["User-Agent"] = "protected-area-watersheds (python-requests)"


def _get(url: str, **kw) -> requests.Response:
    for attempt in range(5):
        try:
            r = _session.get(url, timeout=600, **kw)
            r.raise_for_status()
            return r
        except requests.RequestException as e:  # pragma: no cover - network
            if attempt == 4:
                raise
            wait = 2 ** (attempt + 1)
            log.warning("GET %s failed (%s); retrying in %ss", url, e, wait)
            time.sleep(wait)
    raise RuntimeError("unreachable")


def _md5(path: Path) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 22), b""):
            h.update(chunk)
    return h.hexdigest()


def download_os_product(prod: OSProduct, dest_dir: Path) -> Path:
    """Download a GB-wide OS OpenData product, verifying its MD5 checksum."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    listing = _get(prod.list_url).json()
    entry = next(e for e in listing if e["format"] == prod.fmt and e["area"] == "GB")
    dest = dest_dir / entry["fileName"]
    if dest.exists() and _md5(dest) == entry["md5"]:
        log.info("%s already downloaded", dest.name)
        return dest
    log.info("Downloading %s (%.0f MB)", entry["fileName"], entry["size"] / 1e6)
    tmp = dest.with_suffix(".part")
    with _session.get(entry["url"], stream=True, timeout=600) as r:
        r.raise_for_status()
        with open(tmp, "wb") as f:
            for chunk in r.iter_content(1 << 22):
                f.write(chunk)
    if _md5(tmp) != entry["md5"]:
        raise IOError(f"MD5 mismatch for {entry['fileName']}")
    tmp.replace(dest)
    return dest


def download_sites(ds: SiteDataset, dest_dir: Path, page_size: int = 1000) -> Path:
    """Download all features of a site layer as GeoJSON in British National Grid.

    Pages through the OGC API Features endpoint and writes one
    FeatureCollection.  Returns the path of the GeoJSON file.
    """
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"{ds.key}.geojson"
    if dest.exists():
        log.info("%s already downloaded", dest.name)
        return dest
    features: list = []
    start = 0
    total = None
    while total is None or start < total:
        params = {
            "f": "application/json",
            "limit": page_size,
            "startIndex": start,
            "crs": BNG,
        }
        page = _get(ds.items_url, params=params).json()
        total = page["numberMatched"]
        got = page["features"]
        if not got:
            break
        features.extend(got)
        start += len(got)
        log.info("%s: %d / %d features", ds.key, len(features), total)
    if len(features) != total:
        raise IOError(f"{ds.key}: expected {total} features, got {len(features)}")
    fc = {
        "type": "FeatureCollection",
        "crs": {"type": "name", "properties": {"name": "urn:ogc:def:crs:EPSG::27700"}},
        "features": features,
        "retrieved": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    tmp = dest.with_suffix(".part")
    tmp.write_text(json.dumps(fc))
    tmp.replace(dest)
    return dest


def download_wfs(url: str, type_name: str, dest: Path) -> Path:
    """Download all features of a WFS 2.0 layer as GeoJSON in British National Grid."""
    if dest.exists():
        log.info("%s already downloaded", dest.name)
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    params = {
        "service": "WFS",
        "version": "2.0.0",
        "request": "GetFeature",
        "typeNames": type_name,
        "outputFormat": "application/json",
        "srsName": "EPSG:27700",
    }
    fc = _get(url, params=params).json()
    if not fc.get("features"):
        raise IOError(f"{type_name}: no features returned")
    fc["retrieved"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    tmp = dest.with_suffix(".part")
    tmp.write_text(json.dumps(fc))
    tmp.replace(dest)
    return dest


def download_file(url: str, dest: Path) -> Path:
    """Download ``url`` to ``dest`` (cached), recording the retrieval time.

    The time is written to ``<dest>.retrieved``.
    """
    if dest.exists():
        log.info("%s already downloaded", dest.name)
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    with _session.get(url, stream=True, timeout=600) as r:
        r.raise_for_status()
        with open(tmp, "wb") as f:
            for chunk in r.iter_content(1 << 22):
                f.write(chunk)
    tmp.replace(dest)
    dest.with_suffix(dest.suffix + ".retrieved").write_text(
        time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
    return dest
