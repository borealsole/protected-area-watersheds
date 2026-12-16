"""WFD coastal water bodies (England and Wales), used by the plume rule (see plume.py).

The coastal water bodies of the Water Framework Directive extend about one
nautical mile out from the coast: the Environment Agency's Cycle 4 layer
(England) and Natural Resources Wales' Cycle 3 layer (Wales), excluding coastal
lagoons.  With the estuaries they form the coastal zone through which river
water is followed out to sea.
"""

from __future__ import annotations

import logging
from pathlib import Path

import geopandas as gpd
import pandas as pd
import shapely

from .sources import NRW_ATTRIBUTION, download_wfs

log = logging.getLogger(__name__)

NRW_COASTAL_TITLE = "Water Framework Directive (WFD) Coastal Waterbodies Cycle 3"
NRW_COASTAL_TYPE = "geonode:nrw_wfd_coastal_c3_baseline_classification"
NRW_COASTAL_PAGE = "https://datamap.gov.wales/layers/geonode:nrw_wfd_coastal_c3_baseline_classification"


def download_marine(dest_dir: Path) -> dict[str, Path]:
    return {
        "nrw_coastal": download_wfs("https://datamap.gov.wales/geoserver/ows", NRW_COASTAL_TYPE,
                                    dest_dir / "nrw_wfd_coastal.geojson"),
    }


def load_coastal_waters(ea_gpkg_zip: Path, ea_file: str, nrw_coastal: Path) -> gpd.GeoDataFrame:
    """WFD coastal water bodies of England and Wales, lagoons excluded."""
    ea = gpd.read_file(f"/vsizip/{Path(ea_gpkg_zip).resolve()}/{ea_file}").set_crs(27700, allow_override=True)
    ea = ea[ea["water_body_type"].str.lower().str.startswith("coast")
            & ~ea["water_body_typology"].str.contains("lagoon", case=False, na=False)]
    ea = ea.rename(columns={"water_body_id": "wb_id", "water_body_name": "name"})[["wb_id", "name", "geometry"]]
    nrw = gpd.read_file(nrw_coastal).set_crs(27700, allow_override=True)
    nrw = nrw[nrw["wb_type"].str.lower().str.startswith("coast")
              & ~nrw["wb_name"].str.contains("lagoon", case=False, na=False)]
    nrw = nrw.rename(columns={"wbid": "wb_id", "wb_name": "name"})[["wb_id", "name", "geometry"]]
    out = gpd.GeoDataFrame(pd.concat([ea, nrw[~nrw.wb_id.isin(ea.wb_id)]], ignore_index=True), crs=27700)
    out["name"] = [str(n).strip() for n in out["name"]]
    out["geometry"] = shapely.make_valid(out.geometry.values)
    return out.sort_values("wb_id").reset_index(drop=True)


def sources_text(files: dict[str, Path], retrieved) -> str:
    return (f"Coastal water bodies (Wales): {NRW_COASTAL_TITLE}, Natural Resources Wales, "
            f"{NRW_COASTAL_PAGE} (retrieved {retrieved(files['nrw_coastal'])})")


ATTRIBUTIONS = (NRW_ATTRIBUTION,)
