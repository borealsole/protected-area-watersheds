# Licence and attribution for the output data

The GeoParquet (`.parquet`) files in this directory and in `wales/` and `scotland/`, and the GeoPackage (`.gpkg`) copies made from them for the web map, are derived from the datasets listed below.
They are published under the **Open Government Licence v3.0**
(<https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/>),
as the source licences require.

The watershed boundaries were redrawn at 1 m using culverts, bridges, roads, railways
and waterways from OpenStreetMap. OpenStreetMap data is licensed under the
[Open Database Licence (ODbL) v1.0](https://opendatacommons.org/licenses/odbl/1-0/).
The files contain no OpenStreetMap data: OpenStreetMap was only used to open
culverts and bridges in the terrain model (mapped ones, and assumed ones where a
watercourse crosses a road or railway), to find where rivers pass under a canal or
other site, and to find dense urban street areas, so the
watersheds are a **Produced Work** under the ODbL and carry its notice (below).
Share-alike does not apply to them.

If you use or redistribute these files, include this attribution:

> © Natural England copyright. Contains Ordnance Survey data © Crown copyright and database right 2026.
> Contains NatureScot information licensed under the Open Government Licence v3.0.
> Contains SEPA data © Scottish Environment Protection Agency and database right 2026. All rights reserved.
> Contains OS data © Crown copyright and database right 2026.
> Contains Environment Agency information © Environment Agency and/or database right 2026.
> Contains Natural Resources Wales information © Natural Resources Wales and Database Right. All rights
> Reserved. Contains Ordnance Survey Data. Ordnance Survey Licence number AC0000849444. Crown Copyright and
> Database Right.
> Contains Environment Agency information © Environment Agency and/or database right 2022 (LIDAR Composite DTM).
> Contains Environment Agency information © Environment Agency and/or database right (National LIDAR Programme and LIDAR survey DTMs).
> Welsh Government LiDAR 2020–2023 © Welsh Government, licensed under the Open Government Licence v3.0.
> Scottish Public Sector LiDAR © Scottish Government and its partners, licensed under the Open Government Licence v3.0.
> River Obstacles © Environment Agency copyright and/or database right 2021.
> Flood Zones © Environment Agency copyright and/or database right.
> Priority Habitats Inventory © Natural England copyright. Contains Ordnance Survey data © Crown copyright and database right 2026.
> River flood map © Scottish Environment Protection Agency. Habitat Map of Scotland © NatureScot.
> Obstacles to fish passage: © Scottish Environment Protection Agency and database right (OGL).
> © OpenStreetMap contributors. © Overture Maps Foundation.
> Contains information from OpenStreetMap, which is made available here under the Open Database Licence (ODbL).

## Sources

| Dataset | Publisher | Licence | Used for |
|---|---|---|---|
| [Special Protection Areas (England)](https://environment.data.gov.uk/dataset/4c660eee-887e-4c8b-91e5-d84b4c1078ac) | Natural England, via the Defra Data Services Platform | OGL v3.0 | site polygons |
| [Special Areas of Conservation (England)](https://environment.data.gov.uk/dataset/6ecea2a1-5d2e-4f53-ba1f-690f4046ed1c) | Natural England, via the Defra Data Services Platform | OGL v3.0 | site polygons |
| [Ramsar (England)](https://environment.data.gov.uk/dataset/c626e031-e561-4861-8219-b04cd1002806) | Natural England, via the Defra Data Services Platform | OGL v3.0 | site polygons |
| [Sites of Special Scientific Interest (England)](https://environment.data.gov.uk/dataset/ba8dc201-66ef-4983-9d46-7378af21027e) | Natural England, via the Defra Data Services Platform | OGL v3.0 | site polygons |
| [Special Protection Areas, Special Areas of Conservation, Ramsar sites and Sites of Special Scientific Interest (Wales)](https://datamap.gov.wales/layers/inspire-nrw:NRW_SSSI) (`NRW_SPA`, `NRW_SAC`, `NRW_RAMSAR`, `NRW_SSSI`) | Natural Resources Wales (DataMapWales) | OGL v3.0 | site polygons in Wales |
| [Special Protection Areas, Special Areas of Conservation, Ramsar sites and Sites of Special Scientific Interest (Scotland)](https://opendata.nature.scot/) | NatureScot (NatureScot Open Data) | OGL v3.0 | site polygons and SiteLink codes in Scotland |
| [OS Terrain 50](https://www.ordnancesurvey.co.uk/products/os-terrain-50) | Ordnance Survey (OS OpenData) | OGL v3.0 | flow directions |
| [OS Open Rivers](https://www.ordnancesurvey.co.uk/products/os-open-rivers) | Ordnance Survey (OS OpenData) | OGL v3.0 | stream burning |
| [WFD Transitional and Coastal Water Bodies Cycle 4 Classification 2025 (Full Resolution)](https://www.data.gov.uk/dataset/feb8a0c2-e53b-4bde-add2-5d349faffc1f/wfd-transitional-and-coastal-water-bodies-cycle-4-classification-2025-full-resolution) | Environment Agency | OGL v3.0 | estuaries and coastal waters (transitional and coastal water bodies) |
| [WFD Transitional Waterbodies Cycle 3](https://datamap.gov.wales/layers/geonode:nrw_wfd_transitional_c3_baseline_classification) | Natural Resources Wales (DataMapWales) | OGL v3.0 | estuaries in Wales and across the border (Dee, Wye, Usk, Severn) |
| [WFD Coastal Waterbodies Cycle 3](https://datamap.gov.wales/layers/geonode:nrw_wfd_coastal_c3_baseline_classification) | Natural Resources Wales (DataMapWales) | OGL v3.0 | coastal water bodies in Wales (Dee, Severn) |
| [Water Framework Directive estuary and coastal water bodies](https://www.sepa.org.uk/environment/environmental-data/) (Hydrography map service, layers 1 and 2) | Scottish Environment Protection Agency | OGL v3.0 | estuaries and coastal waters in Scotland |
| [LIDAR Composite Digital Terrain Model (DTM) – 1m, 2022](https://environment.data.gov.uk/dataset/13787b9a-26a4-4775-8523-806d13af58fc) | Environment Agency (Defra Survey Data Download) | OGL v3.0 | 1 m watershed boundaries |
| [National LIDAR Programme DTM and LIDAR survey DTM tiles – 1m, 2016 onwards](https://environment.data.gov.uk/survey) | Environment Agency (Defra Survey Data Download) | OGL v3.0 | 1 m boundaries where the composite has gaps |
| [Welsh Government LiDAR DTM 2020–2023 – 1m](https://datamap.gov.wales/layers/geonode:welsh_government_lidar_tile_catalogue_2020_2023) | Welsh Government (DataMapWales) | OGL v3.0 | 1 m boundaries in Wales |
| [Scottish Public Sector LiDAR DTM (national programme and phases 1–6) – 1m and 50cm](https://remotesensingdata.gov.scot/) | Scottish Government and partners (Scottish Remote Sensing Portal; [open data on AWS](https://registry.opendata.aws/scottish-lidar/)) | OGL v3.0 | 1 m boundaries in Scotland |
| [River Obstacles](https://river-obstacles-theriverstrust.hub.arcgis.com/) (culverts) | Environment Agency and the Rivers Trust | OGL v3.0 | culverts opened in the 1 m DTM |
| [Obstacles to fish passage](https://www.sepa.org.uk/environment/environmental-data/) (culverts; Hydrography map service, layer 5) | Scottish Environment Protection Agency | OGL v3.0 | culverts opened in the 1 m DTM in Scotland |
| [Flood Map for Planning – Flood Zones](https://environment.data.gov.uk/dataset/04532375-a198-476e-985e-0579a0a11b47) | Environment Agency | OGL v3.0 | which sites a river floods in England |
| [Flood Map for Planning Flood Zones – Rivers](https://datamap.gov.wales/layers/inspire-nrw:NRW_FLOODZONE_RIVERS) | Natural Resources Wales (DataMapWales) | OGL v3.0 | which sites a river floods in Wales |
| [River Flooding – Medium Likelihood](https://www.sepa.org.uk/environment/environmental-data/) (Open map service) | Scottish Environment Protection Agency | OGL v3.0 | which sites a river floods in Scotland |
| [Priority Habitats Inventory (England)](https://environment.data.gov.uk/dataset/92b43165-0dd0-4e69-a712-1e49bb5aa0d0) | Natural England | OGL v3.0 | which sites are floodplain or wetland in England |
| Phase 1 habitat and vegetation survey, and [coastal and floodplain grazing marsh](https://datamap.gov.wales/layers/geonode:nrw_prty_hab_coast_grzng_marsh_and_floodpln_grsslnd) | Natural Resources Wales (DataMapWales) | none stated | which sites are floodplain or wetland in Wales (a test only: no habitat data is in the layers) |
| [Habitat Map of Scotland](https://opendata.nature.scot/) | NatureScot and partners | none stated in the service | which sites are floodplain or wetland in Scotland (a test only: no habitat data is in the layers) |
| [OpenStreetMap](https://www.openstreetmap.org/copyright) culverted waterways, canals, aqueducts, road and rail bridges, waterways under bridges, roads, tracks, railways and waterways, read from the [Overture Maps](https://overturemaps.org/) release 2026-11-18.0 | OpenStreetMap contributors; Overture Maps Foundation | ODbL v1.0 | culverts and bridges opened in the 1 m DTM, assumed culverts where watercourses cross roads and railways, where rivers pass under canals and other sites, and road density for dense urban areas (Produced Work) |

The watersheds are a modelled product. They do not represent an official
designation or boundary of Natural England, Ordnance Survey, the Environment
Agency, Natural Resources Wales, the Welsh Government, NatureScot, the Scottish
Environment Protection Agency, the Scottish Government, the Rivers Trust, OpenStreetMap, the Overture Maps Foundation or any other body,
and no endorsement by them is implied. They are provided as is, with no warranty.
