"""Estuaries: the WFD transitional water bodies, used by the plume rule (see plume.py).

Estuaries are the Water Framework Directive transitional water bodies
(estuaries and tidal rivers) of the Environment Agency (England) and Natural
Resources Wales (for cross-border and Welsh estuaries such as the Dee and the
Severn), or, for the Scottish run, of the Environment Agency and the Scottish
Environment Protection Agency, excluding saline lagoons, which are not
estuaries.  River water is followed down them to the sea.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import geopandas as gpd
import pandas as pd
import shapely

from .sources import (
    EA_ATTRIBUTION,
    NRW_ATTRIBUTION,
    SEPA_ATTRIBUTION,
    download_arcgis,
    download_file,
    download_wfs,
)

# Environment Agency: WFD Transitional and Coastal Water Bodies Cycle 4
# Classification 2025 (Full Resolution), the GeoPackage download listed on
# data.gov.uk.  Open Government Licence.
EA_TRAC_TITLE = "WFD Transitional and Coastal Water Bodies Cycle 4 Classification 2025 (Full Resolution)"
EA_TRAC_PAGE = (
    "https://www.data.gov.uk/dataset/feb8a0c2-e53b-4bde-add2-5d349faffc1f/"
    "wfd-transitional-and-coastal-water-bodies-cycle-4-classification-2025-full-resolution"
)
EA_TRAC_FILE = "WFD_Transitional_and_Coastal_Water_Bodies_Cycle_4_Classification_2025_Full_Resolution.gpkg"
EA_TRAC_URL = (
    "https://environment.data.gov.uk/api/file/download"
    f"?fileDataSetId=f087746c-2c45-4717-aad1-868ca9b1ee90&fileName={EA_TRAC_FILE}.zip"
)


@dataclass(frozen=True)
class WfsLayer:
    """A layer of a Web Feature Service: its short name, title, service URL, type name and catalogue page."""

    key: str
    title: str
    url: str
    type_name: str
    landing_page: str


# Natural Resources Wales: WFD Transitional Waterbodies Cycle 3.  Open
# Government Licence.
NRW_TRANSITIONAL = WfsLayer(
    "nrw_wfd_transitional",
    "Water Framework Directive (WFD) Transitional Waterbodies Cycle 3",
    "https://datamap.gov.wales/geoserver/ows",
    "geonode:nrw_wfd_transitional_c3_baseline_classification",
    "https://datamap.gov.wales/layers/geonode:nrw_wfd_transitional_c3_baseline_classification",
)

# Scottish Environment Protection Agency: WFD estuary (transitional) and coastal water
# bodies, SEPA's open Hydrography map service.  Open Government Licence.
SEPA_HYDROGRAPHY = "https://map.sepa.org.uk/server/rest/services/Open/Hydrography/MapServer"
SEPA_ESTUARIES = WfsLayer("sepa_wfd_estuaries", "Water Framework Directive estuary water bodies",
                          f"{SEPA_HYDROGRAPHY}/1", "", "https://www.sepa.org.uk/environment/environmental-data/")
SEPA_LAGOON_TYPOLOGY = "TW6"

ATTRIBUTIONS = (EA_ATTRIBUTION, NRW_ATTRIBUTION)
SCOTLAND_ATTRIBUTIONS = (EA_ATTRIBUTION, SEPA_ATTRIBUTION)


def download_estuaries(dest_dir: Path, region: str = "england") -> dict[str, Path]:
    """Download the estuary layers of a region's run (cached in ``dest_dir``): the EA's and
    NRW's, or for Scotland the EA's and SEPA's."""
    out = {"ea": download_file(EA_TRAC_URL, dest_dir / f"{EA_TRAC_FILE}.zip")}
    if region == "scotland":
        out["sepa"] = download_arcgis(SEPA_ESTUARIES.url, dest_dir / f"{SEPA_ESTUARIES.key}.geojson")
    else:
        out["nrw"] = download_wfs(NRW_TRANSITIONAL.url, NRW_TRANSITIONAL.type_name,
                                  dest_dir / f"{NRW_TRANSITIONAL.key}.geojson")
    return out


def sources_text(files: dict[str, Path]) -> str:
    """Source description, with retrieval times, for output metadata."""
    other = (f"{SEPA_ESTUARIES.title}, Scottish Environment Protection Agency, "
             f"{SEPA_ESTUARIES.url} (retrieved {_retrieved(files['sepa'])})" if "sepa" in files else
             f"{NRW_TRANSITIONAL.title}, Natural Resources Wales, {NRW_TRANSITIONAL.landing_page} "
             f"(retrieved {_retrieved(files['nrw'])})")
    return (f"{EA_TRAC_TITLE}, Environment Agency, {EA_TRAC_PAGE} "
            f"(retrieved {_retrieved(files['ea'])}); {other}. "
            "Transitional water bodies other than lagoons.")


def _retrieved(path: Path) -> str:
    """When a file was downloaded: from its ``.retrieved`` side file, or the time inside a GeoJSON."""
    path = Path(path)
    side = path.with_suffix(path.suffix + ".retrieved")
    if side.exists():
        return side.read_text().strip()
    return json.loads(path.read_text())["retrieved"]


def load_estuaries(files: dict[str, Path]) -> gpd.GeoDataFrame:
    """Estuary polygons: transitional water bodies other than lagoons.

    Environment Agency water bodies are used where both agencies publish one
    (the cross-border Severn); Natural Resources Wales adds the rest of the
    Welsh estuaries, including the Dee, Wye, Usk and Severn Lower.

    Returns columns ``wb_id``, ``name`` (title case) and ``geometry``
    (EPSG:27700), sorted by ``wb_id``.
    """
    ea = gpd.read_file(f"/vsizip/{Path(files['ea']).resolve()}/{EA_TRAC_FILE}")
    ea = ea.set_crs(27700, allow_override=True)
    ea = ea[ea["water_body_type"].str.lower().str.startswith("transi")
            & ~ea["water_body_typology"].str.contains("lagoon", case=False, na=False)]
    ea = ea.rename(columns={"water_body_id": "wb_id", "water_body_name": "name"})
    ea = ea[["wb_id", "name", "geometry"]]
    parts = [ea]
    if "nrw" in files:
        nrw = gpd.read_file(files["nrw"]).set_crs(27700, allow_override=True)
        nrw = nrw[nrw["wb_type"].str.lower().str.startswith("transi")
                  & ~nrw["wb_name"].str.contains("lagoon", case=False, na=False)]
        nrw = nrw.rename(columns={"wbid": "wb_id", "wb_name": "name"})[["wb_id", "name", "geometry"]]
        parts.append(nrw[~nrw.wb_id.isin(ea.wb_id)])
    if "sepa" in files:
        sepa = gpd.read_file(files["sepa"]).set_crs(27700, allow_override=True)
        sepa = sepa[(sepa["coastal_typology"].fillna("") != SEPA_LAGOON_TYPOLOGY)
                    & ~sepa["water_body_name"].str.contains("lagoon", case=False, na=False)]
        sepa = sepa.assign(wb_id="SEPA" + sepa["wb_id"].astype(str), name=sepa["water_body_name"])
        parts.append(sepa[["wb_id", "name", "geometry"]])
    out = gpd.GeoDataFrame(pd.concat(parts, ignore_index=True), crs=27700)
    out["name"] = [str(n).strip().title() for n in out["name"]]
    out["geometry"] = shapely.make_valid(out.geometry.values)
    return out.sort_values("wb_id").reset_index(drop=True)
