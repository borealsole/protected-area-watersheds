"""Estuaries: sites that cover part of an estuary receive its whole catchment.

The D8 model sends the water of a river into its estuary and then along one
arbitrary path across the tidal flats and open water to the sea.  A site
that covers only part of the estuary (a stretch of saltmarsh, one shore, the
mouth) may not lie on that path, so tracing upstream from the site misses
rivers whose water nevertheless mixes through the estuary and reaches it by
tides.  Where a site covers part of an estuary, the cells of the whole
estuary are therefore added to the site's seeds, so the watershed includes
every catchment draining into that estuary.

Estuaries are the Water Framework Directive transitional water bodies
(estuaries and tidal rivers) of the Environment Agency (England) and Natural
Resources Wales (for cross-border and Welsh estuaries such as the Dee and the
Severn), excluding saline lagoons, which are not estuaries.  Rivers that only
meet a site at a non-tidal confluence (for example the Trent below the River
Mease) are unaffected.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely

from .sources import EA_ATTRIBUTION, NRW_ATTRIBUTION, SiteDataset, download_sites, download_wfs

# Environment Agency: WFD Transitional and Coastal Water Bodies Cycle 2
# (2019 classification), via the same OGC API Features endpoint as the
# site layers.  Open Government Licence.
EA_TRAC = SiteDataset(
    "ea_wfd_trac",
    "WFD transitional or coastal water body",
    "fdedb957-380d-4051-8a8e-284bb9815029",
    "WFD_Transitional_And_Coastal_Water_Bodies_Cycle_2_2019",
    "wb_id",
    "wb_name",
    "WFD Transitional and Coastal Water Bodies Cycle 2",
)


@dataclass(frozen=True)
class WfsLayer:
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

ATTRIBUTIONS = (EA_ATTRIBUTION, NRW_ATTRIBUTION)

# A site covers part of an estuary if their overlap, after a morphological
# opening by OPEN_M (half a DEM cell), still has at least ``min_ha``.  The
# opening removes the thin slivers left where a site boundary and an
# estuary boundary trace the same shoreline or tidal limit slightly
# differently; real coverage is at least a cell wide.
OPEN_M = 25.0
MIN_HA = 1.0


def download_estuaries(dest_dir: Path) -> dict[str, Path]:
    """Download both estuary layers (cached in ``dest_dir``)."""
    return {
        "ea": download_sites(EA_TRAC, dest_dir),
        "nrw": download_wfs(NRW_TRANSITIONAL.url, NRW_TRANSITIONAL.type_name,
                            dest_dir / f"{NRW_TRANSITIONAL.key}.geojson"),
    }


def sources_text(files: dict[str, Path]) -> str:
    """Source description, with retrieval times, for output metadata."""
    return (
        f"{EA_TRAC.plural}, Environment Agency, {EA_TRAC.landing_page} "
        f"(retrieved {_retrieved(files['ea'])}); {NRW_TRANSITIONAL.title}, Natural Resources "
        f"Wales, {NRW_TRANSITIONAL.landing_page} (retrieved {_retrieved(files['nrw'])}). "
        "Transitional water bodies other than lagoons."
    )


def _retrieved(path: Path) -> str:
    return json.loads(Path(path).read_text())["retrieved"]


def load_estuaries(files: dict[str, Path]) -> gpd.GeoDataFrame:
    """Estuary polygons: transitional water bodies other than lagoons.

    Environment Agency water bodies are used where both agencies publish one
    (the cross-border Severn); Natural Resources Wales adds the rest of the
    Welsh estuaries, including the Dee, Wye, Usk and Severn Lower.

    Returns columns ``wb_id``, ``name`` (title case) and ``geometry``
    (EPSG:27700), sorted by ``wb_id``.
    """
    ea = gpd.read_file(files["ea"]).set_crs(27700, allow_override=True)
    ea = ea[ea["wb_cat"].str.lower().str.startswith("transi")
            & ~ea["typology"].str.contains("lagoon", case=False, na=False)]
    ea = ea.rename(columns={"wb_name": "name"})[["wb_id", "name", "geometry"]]
    parts = [ea]
    if "nrw" in files:
        nrw = gpd.read_file(files["nrw"]).set_crs(27700, allow_override=True)
        nrw = nrw[nrw["wb_type"].str.lower().str.startswith("transi")
                  & ~nrw["wb_name"].str.contains("lagoon", case=False, na=False)]
        nrw = nrw.rename(columns={"wbid": "wb_id", "wb_name": "name"})[["wb_id", "name", "geometry"]]
        parts.append(nrw[~nrw.wb_id.isin(ea.wb_id)])
    out = gpd.GeoDataFrame(pd.concat(parts, ignore_index=True), crs=27700)
    out["name"] = [str(n).strip().title() for n in out["name"]]
    out["geometry"] = shapely.make_valid(out.geometry.values)
    return out.sort_values("wb_id").reset_index(drop=True)


def covered_estuaries(sites: gpd.GeoSeries, estuaries: gpd.GeoDataFrame,
                      min_ha: float = MIN_HA, open_m: float = OPEN_M) -> list[list[int]]:
    """For each site geometry, the row positions of the estuaries it covers part of."""
    out: list[list[int]] = [[] for _ in range(len(sites))]
    site_geoms = np.asarray(sites.values)
    est_geoms = np.asarray(estuaries.geometry.values)
    si, ei = estuaries.sindex.query(site_geoms, predicate="intersects")
    for s, e in zip(si, ei):
        ov = shapely.intersection(site_geoms[s], est_geoms[e])
        if ov.is_empty or ov.area < min_ha * 1e4:
            continue
        opened = shapely.buffer(shapely.buffer(ov, -open_m, quad_segs=4), open_m, quad_segs=4)
        if opened.area >= min_ha * 1e4:
            out[s].append(int(e))
    return [sorted(v) for v in out]


def as_wkb(estuaries: gpd.GeoDataFrame) -> list[bytes]:
    return list(shapely.to_wkb(np.asarray(estuaries.geometry.values)))
