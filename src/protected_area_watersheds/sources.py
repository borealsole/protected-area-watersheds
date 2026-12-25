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
NATURESCOT_ATTRIBUTION = (
    "Contains NatureScot information licensed under the Open Government Licence v3.0. "
    "Contains Ordnance Survey data © Crown copyright and database right {year}."
)
SEPA_ATTRIBUTION = (
    "Contains SEPA data © Scottish Environment Protection Agency and database right {year}. "
    "All rights reserved. Contains OS data © Crown copyright and database right {year}."
)
OGL = "Open Government Licence v3.0 (https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/)"


@dataclass(frozen=True)
class SiteDataset:
    """A protected-site layer: Natural England's on the Defra Data Services Platform (OGC
    API), Natural Resources Wales' on DataMapWales (WFS) or NatureScot's on ArcGIS Online
    (feature service)."""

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
    # Wales and Scotland: where the layer is served from, and the site page template
    service: str = "ogc"  # ogc (Defra DSP), wfs or arcgis
    url: str = ""  # WFS endpoint, or ArcGIS feature layer
    type_name: str = ""  # WFS type name
    page: str = ""  # landing page of the dataset
    link_template: str = ""  # site page, with {code}
    publisher: str = "Natural England"

    def ne_url(self, link_code: str) -> str:
        """The site's page: Natural England's Designated Sites View in England, NatureScot's
        SiteLink in Scotland, JNCC's SAC pages for Welsh SACs."""
        if self.link_template:
            return self.link_template.format(code=link_code)
        return f"{NE_SITE_URL}{self.link_prefix}{link_code}"

    @property
    def items_url(self) -> str:
        """The dataset's OGC API Features address on the Defra Data Services Platform."""
        return f"{DSP}/{self.uuid}/ogc/features/v1/collections/{self.collection}/items"

    @property
    def landing_page(self) -> str:
        """The page that describes the dataset and its licence."""
        return self.page or f"https://environment.data.gov.uk/dataset/{self.uuid}"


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


DATAMAP_WALES = "https://datamap.gov.wales/geoserver/ows"
JNCC_SAC_URL = "https://sac.jncc.gov.uk/site/{code}"


def _nrw(key, designation, plural, layer, code, name, link=""):
    """A layer of Welsh protected sites, from Natural Resources Wales (DataMapWales WFS)."""
    return SiteDataset(key, designation, "", "", code, name, plural, link, service="wfs",
                       url=DATAMAP_WALES, type_name=f"inspire-nrw:{layer}",
                       page=f"https://datamap.gov.wales/layers/inspire-nrw:{layer}",
                       link_template=JNCC_SAC_URL if link else "", publisher="Natural Resources Wales")


WALES_SITE_DATASETS: dict[str, SiteDataset] = {d.key: d for d in [
    _nrw("spa", "Special Protection Area", "Special Protection Areas", "NRW_SPA", "SPA_code", "SPA_Name"),
    _nrw("sac", "Special Area of Conservation", "Special Areas of Conservation", "NRW_SAC",
         "Site_code", "SAC_name", "Site_code"),
    _nrw("ramsar", "Ramsar site", "Ramsar sites", "NRW_RAMSAR", "RAM_code", "RAM_name"),
    _nrw("sssi", "Site of Special Scientific Interest", "Sites of Special Scientific Interest",
         "NRW_SSSI", "sssi_id", "sssi_name"),
]}

NATURESCOT_FS = "https://services1.arcgis.com/LM9GyVFsughzHdbO/arcgis/rest/services"
SITELINK_URL = "https://sitelink.nature.scot/site/{code}"


def _ns(key, designation, plural, service, code, item):
    """A layer of Scottish protected sites, from NatureScot (ArcGIS feature service)."""
    return SiteDataset(key, designation, "", "", code, "NAME", plural, "PA_CODE", service="arcgis",
                       url=f"{NATURESCOT_FS}/{service}/FeatureServer/0",
                       page=f"https://opendata.nature.scot/datasets/{item}",
                       link_template=SITELINK_URL, publisher="NatureScot")


SCOTLAND_SITE_DATASETS: dict[str, SiteDataset] = {d.key: d for d in [
    _ns("spa", "Special Protection Area", "Special Protection Areas", "Special_Protection_Areas",
        "EUROPEAN_CODE", "snh::special-protection-areas"),
    _ns("sac", "Special Area of Conservation", "Special Areas of Conservation",
        "Special_Areas_of_Conservation", "EUROPEAN_CODE", "snh::special-areas-of-conservation"),
    _ns("ramsar", "Ramsar site", "Ramsar sites", "RAMSAR_Wetlands_of_International_Importance",
        "EUROPEAN_CODE", "snh::ramsar-wetlands-of-international-importance"),
    _ns("sssi", "Site of Special Scientific Interest", "Sites of Special Scientific Interest",
        "Sites_of_Special_Scientific_Interest", "PA_CODE", "snh::sites-of-special-scientific-interest"),
]}

REGION_SITE_DATASETS: dict[str, dict[str, SiteDataset]] = {
    "england": SITE_DATASETS, "wales": WALES_SITE_DATASETS, "scotland": SCOTLAND_SITE_DATASETS}


@dataclass(frozen=True)
class OSProduct:
    """An OS OpenData product: its name and format in the OS Downloads API, and the file to take."""

    product: str
    fmt: str
    filename: str

    @property
    def list_url(self) -> str:
        """The OS Downloads API listing of the product's files."""
        return f"https://api.os.uk/downloads/v1/products/{self.product}/downloads"


TERRAIN50 = OSProduct("Terrain50", "ASCII Grid and GML (Grid)", "terr50_gagg_gb.zip")
OPEN_RIVERS = OSProduct("OpenRivers", "GeoPackage", "oprvrs_gpkg_gb.zip")

_session = requests.Session()
_session.headers["User-Agent"] = "protected-area-watersheds (python-requests)"


def save_parquet(df, path: Path) -> None:
    """Write a table to ``path`` (making its folder) in one move: an interrupted run never
    leaves half a file that the next one would take for a finished download."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    df.to_parquet(tmp)
    tmp.replace(path)


def _get(url: str, **kw) -> requests.Response:
    """GET ``url``, trying again up to four times with growing pauses."""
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
    """MD5 checksum of a file, to compare with the OS listing."""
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

    Pages through the OGC API Features endpoint (or the WFS or ArcGIS feature service)
    and writes one FeatureCollection.  Returns the path of the GeoJSON file.
    """
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"{ds.key}.geojson"
    if dest.exists():
        log.info("%s already downloaded", dest.name)
        return dest
    if ds.service == "wfs":
        return download_wfs(ds.url, ds.type_name, dest)
    if ds.service == "arcgis":
        return download_arcgis(ds.url, dest)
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


def download_arcgis(layer_url: str, dest: Path, where: str = "1=1", page_size: int = 1000) -> Path:
    """Download all features of an ArcGIS feature or map service layer as GeoJSON in
    British National Grid, paging by record offset.

    A page the server fails to return (as SEPA's coastal waters do at 1,000 detailed
    polygons) is asked for again at half the size, down to one feature."""
    if dest.exists():
        log.info("%s already downloaded", dest.name)
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    total = _get(f"{layer_url}/query", params={"where": where, "returnCountOnly": "true",
                                                "f": "json"}).json()["count"]
    features: list = []
    while len(features) < total:
        params = {"where": where, "outFields": "*", "outSR": "27700", "f": "geojson",
                  "orderByFields": "OBJECTID", "resultOffset": len(features),
                  "resultRecordCount": page_size}
        try:
            page = (_session.get(f"{layer_url}/query", params=params, timeout=600) if page_size > 1
                    else _get(f"{layer_url}/query", params=params))
            page.raise_for_status()
            page = page.json()
        except (requests.RequestException, ValueError) as e:  # pragma: no cover - network
            page_size = max(1, page_size // 2)
            log.warning("%s: page failed (%s); asking for %d features", dest.stem, e, page_size)
            time.sleep(2.0)
            continue
        got = page.get("features") or []
        if not got:
            break
        features.extend(got)
        log.info("%s: %d / %d features", dest.stem, len(features), total)
        time.sleep(1.0)
    if len(features) != total:
        raise IOError(f"{layer_url}: expected {total} features, got {len(features)}")
    fc = {"type": "FeatureCollection",
          "crs": {"type": "name", "properties": {"name": "urn:ogc:def:crs:EPSG::27700"}},
          "features": features, "retrieved": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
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
