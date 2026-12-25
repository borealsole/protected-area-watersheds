"""WFD coastal water bodies, used by the plume rule (see plume.py).

The coastal water bodies of the Water Framework Directive extend about one
nautical mile out from the coast in England and Wales: the Environment Agency's
Cycle 4 layer (England) and Natural Resources Wales' Cycle 3 layer (Wales),
excluding coastal lagoons.  With the estuaries they form the coastal zone
through which river water is followed out to sea.  Scotland's (SEPA's) extend
three nautical miles out; for the Scottish run they are used only within one
nautical mile of land (``clip_m``), as in England and Wales.
"""

from __future__ import annotations

import logging
from pathlib import Path

import geopandas as gpd
import pandas as pd
import shapely

from .plume import NEAR_M
from .sources import NRW_ATTRIBUTION, SEPA_ATTRIBUTION, download_arcgis, download_wfs

log = logging.getLogger(__name__)

NRW_COASTAL_TITLE = "Water Framework Directive (WFD) Coastal Waterbodies Cycle 3"
NRW_COASTAL_TYPE = "geonode:nrw_wfd_coastal_c3_baseline_classification"
NRW_COASTAL_PAGE = "https://datamap.gov.wales/layers/geonode:nrw_wfd_coastal_c3_baseline_classification"


SEPA_COASTAL_TITLE = "Water Framework Directive coastal water bodies"
SEPA_COASTAL_URL = "https://map.sepa.org.uk/server/rest/services/Open/Hydrography/MapServer/2"


def download_marine(dest_dir: Path, region: str = "england") -> dict[str, Path]:
    """The region's coastal water bodies that need their own download: SEPA's in Scotland, else NRW's (England's
    come with the EA's estuaries)."""
    if region == "scotland":
        return {"sepa_coastal": download_arcgis(SEPA_COASTAL_URL, dest_dir / "sepa_wfd_coastal.geojson")}
    return {
        "nrw_coastal": download_wfs("https://datamap.gov.wales/geoserver/ows", NRW_COASTAL_TYPE,
                                    dest_dir / "nrw_wfd_coastal.geojson"),
    }


def load_coastal_waters(ea_gpkg_zip: Path, ea_file: str, nrw_coastal: Path | None = None,
                        sepa_coastal: Path | None = None) -> gpd.GeoDataFrame:
    """WFD coastal water bodies of England and Wales (or England and Scotland), lagoons
    excluded.  Column ``clip_m``: use only within this distance of land (NaN: all of it)."""
    ea = gpd.read_file(f"/vsizip/{Path(ea_gpkg_zip).resolve()}/{ea_file}").set_crs(27700, allow_override=True)
    ea = ea[ea["water_body_type"].str.lower().str.startswith("coast")
            & ~ea["water_body_typology"].str.contains("lagoon", case=False, na=False)]
    ea = ea.rename(columns={"water_body_id": "wb_id", "water_body_name": "name"})[["wb_id", "name", "geometry"]]
    parts = [ea]
    if nrw_coastal is not None:
        nrw = gpd.read_file(nrw_coastal).set_crs(27700, allow_override=True)
        nrw = nrw[nrw["wb_type"].str.lower().str.startswith("coast")
                  & ~nrw["wb_name"].str.contains("lagoon", case=False, na=False)]
        nrw = nrw.rename(columns={"wbid": "wb_id", "wb_name": "name"})[["wb_id", "name", "geometry"]]
        parts.append(nrw[~nrw.wb_id.isin(ea.wb_id)])
    if sepa_coastal is not None:
        sc = gpd.read_file(sepa_coastal).set_crs(27700, allow_override=True)
        sc = sc[~sc["water_body_name"].str.contains("lagoon", case=False, na=False)]
        sc = sc.assign(wb_id="SEPA" + sc["wb_id"].astype(str), name=sc["water_body_name"],
                       clip_m=NEAR_M)[["wb_id", "name", "clip_m", "geometry"]]
        parts.append(sc)
    out = gpd.GeoDataFrame(pd.concat(parts, ignore_index=True), crs=27700)
    out["name"] = [str(n).strip() for n in out["name"]]
    out["geometry"] = shapely.make_valid(out.geometry.values)
    return out.sort_values("wb_id").reset_index(drop=True)


def sources_text(files: dict[str, Path], retrieved) -> str:
    """The coastal water bodies' entry in the output metadata; ``retrieved`` gives a file's date."""
    if "sepa_coastal" in files:
        return (f"Coastal water bodies (Scotland): {SEPA_COASTAL_TITLE}, Scottish Environment "
                f"Protection Agency, {SEPA_COASTAL_URL} (retrieved {retrieved(files['sepa_coastal'])}), "
                f"used within {NEAR_M:.0f} m of land")
    return (f"Coastal water bodies (Wales): {NRW_COASTAL_TITLE}, Natural Resources Wales, "
            f"{NRW_COASTAL_PAGE} (retrieved {retrieved(files['nrw_coastal'])})")


ATTRIBUTIONS = (NRW_ATTRIBUTION,)
SCOTLAND_ATTRIBUTIONS = (SEPA_ATTRIBUTION,)
