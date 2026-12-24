# protected-area-watersheds

The land that drains into **every Special Protection Area (SPA), Special Area of Conservation (SAC),
Ramsar site and Site of Special Scientific Interest (SSSI) in England, Wales and Scotland**: 7,652
watersheds, with the open data pipeline that makes them.

**[Explore the watersheds on the interactive map →](https://borealsole.github.io/protected-area-watersheds/)**

![Overview of the four English output layers](docs/overview.png)

* **What a watershed is here:** all the land that drains, by overland flow, into any part of the
  site, together with the site itself.
* **How detailed it is:** boundaries are drawn at 1 m from open LIDAR wherever it exists: nearly
  everywhere in England and Wales, and in parts of Scotland. Elsewhere they follow 50 m cells.
* **What it is for:** finding which land could affect a site, for example through diffuse pollution. These are
  modelled catchments, not official boundaries. Read the [main limitations](#main-limitations) first.

**Contents:** [Use the data](#use-the-data) · [How it works](#how-it-works) · [Reproduce it](#reproduce-it) ·
[Main limitations](#main-limitations) · [Documentation](#documentation) · [Licence](#licence)

## Use the data

The layers are in [`outputs/`](outputs/), one row per site, in British National Grid (EPSG:27700), as GeoParquet.
The [map](https://borealsole.github.io/protected-area-watersheds/) also offers each one as a GeoPackage.

| Layer | England<br>`outputs/` | Wales<br>`outputs/wales/` | Scotland<br>`outputs/scotland/` |
|---|---|---|---|
| `spa_watersheds.parquet` | 88 | 21 | 164 |
| `sac_watersheds.parquet` | 260 | 95 | 253 |
| `ramsar_watersheds.parquet` | 73 | 10 | 51 |
| `sssi_watersheds.parquet` | 4,128 | 1,087 | 1,422 |
| **All sites** | **4,549** | **1,213** | **1,890** |
| with a 1 m boundary, at least in part | 4,524 | 1,211 | 1,225 |

```python
import geopandas as gpd

sac = gpd.read_parquet("outputs/sac_watersheds.parquet")
sac.loc[sac.site_name == "River Wye", ["site_name", "watershed_area_km2"]]
```

The fields you are most likely to need:

| Field | Meaning |
|---|---|
| `site_code`, `site_name` | the site, as its agency publishes it |
| `watershed_area_km2` | area of the watershed |
| `via_sea` | some of the land reaches the site only across an estuary or the sea |
| `floodplain_river`, `flood_rivers` | the site is joined to a river beside it that floods it, and which |
| `watershed_area_local_km2` | the area without the catchments of those rivers |
| `lidar_1m` | the boundary is drawn at 1 m, at least in part |

The [data dictionary](docs/data_dictionary.md) describes every field, and which to use for which question.

## How it works

A 50 m model of the whole country decides *which* land drains to each site. A 1 m model then decides *where
exactly* the boundary runs, reading detailed terrain only where there is a boundary.

```text
 open data                        pipeline                                      result
 ─────────────────────────        ─────────────────────────────────────         ──────────────────
 protected sites          ─┐
 OS Terrain 50, rivers     ├──►  1. Watersheds at 50 m                   ──►  50 m layers
 estuaries, coastal waters ┘                      │
                                                  ▼
 1 m LIDAR terrain        ─┐
 culverts, bridges, roads ─┴──►  2. Boundaries at 1 m
                                                  │
                                                  ▼
 flood maps, habitats     ────►  3. Rivers beside floodplain sites added,
                                    land cut off from its site removed
                                                  │
                                                  ▼
                                 4. Layers written and checked           ──►  outputs/, web map
```

1. **Watersheds at 50 m.** Water is routed downhill over OS Terrain 50, with mapped rivers cut into it, and each
   site's watershed is traced upstream. River water leaves through its estuary and straight out to sea, so a coastal
   site receives a river only if the river's way out passes it. Tides and coastal currents are left out.
2. **Boundaries at 1 m.** Each boundary is redrawn by following the flow of water over 1 m LIDAR terrain,
   after opening culverts and bridges that the terrain shows as dams. A river counts as
   entering a site if its channel runs inside it.
3. **Rivers beside floodplain sites.** A floodplain or wetland site is also joined to a river beside it if the national flood
   maps show that the river floods at least half of it. Land that turns out to be cut off from its site is
   removed.
4. **Layers.** The layers are written with their sources and licence, and checked.

The [method](docs/method.md) explains every rule, with examples and validation.

## Reproduce it

Everything is made from open data with open source software: no accounts or keys are needed. You need Linux, 4 cores,
16 GB of memory, about 20 GB of disk and [pixi](https://pixi.sh), which installs the exact software versions
in `pixi.lock`.

```bash
git clone https://github.com/borealsole/protected-area-watersheds
cd protected-area-watersheds
pixi run test                                     # install everything and run the unit tests

# try every step on a small area first: the 30 sites of west Cornwall
pixi run pipeline england --workdir work_cornwall --sites-in 0 20000 165000 45000 --bounds 0 0 250000 100000

# then a whole country
pixi run pipeline england                         # about two to four days
pixi run pipeline wales --share work              # about a day; --share reuses downloads
pixi run pipeline scotland --share work           # about a day

pixi run check compare outputs work/final         # compare with the published layers
pixi run web                                      # build the web map and open it locally
```

A run can be stopped at any time: the same command carries on from where it stopped. The new layers go to
`<work directory>/final`, never over the published ones, together with `provenance.json`, a record of every input
and software version.

**[Running the pipeline](docs/reproducing.md)** covers installation without pixi, the hosts to allow through a firewall,
each step and its options, checks, common problems, and how close a rerun comes to the published layers.

## Main limitations

* **Overland flow only.** Groundwater, sewers, field drains, pumps and water transfers are not modelled. This matters most
  on chalk and limestone, and in pumped fens and levels.
* **Scotland is less detailed.** About three-quarters of the length of its redrawn boundaries still follows 50 m cells,
  because open LIDAR covers only part of the country.
* **Some basins are huge for the site.** Severn Ham SSSI at Tewkesbury covers 72 ha and has 9,854 km² of the Severn
  and Avon, which reach it in floods. `watershed_area_local_km2` leaves such rivers out.
* **Roads and flat ground can mislead the 1 m model.** Water passing under a road through an unmapped culvert is
  missed, and some boundaries have short straight edges where 5 km tiles meet.

The [limitations](docs/limitations.md) page has the figures and examples.

## Documentation

| Page | What it covers |
|---|---|
| [Data dictionary](docs/data_dictionary.md) | files, fields, and which field answers which question |
| [Method](docs/method.md) | every step and rule, differences between countries, validation |
| [Limitations](docs/limitations.md) | what the watersheds can and cannot tell you |
| [Running the pipeline](docs/reproducing.md) | set-up, commands, checks, troubleshooting |
| [Code guide](docs/code_guide.md) | modules, commands, files, settings, how to make a change |
| [History](docs/history.md) | how the published layers were made, and what was learnt |
| [Test notes](docs/lidar_exploration.md) | the tests of 1 m terrain and culvert data behind the method |
| [Licence and sources](outputs/LICENCE.md) | every dataset used, its publisher and licence |

The **web map** in [`web/`](web/) is a static site: MapLibre GL JS with vector tiles, and no server. It shows the
layers of each country, finds sites by name or code, and lists every site that a clicked place drains into.
GitHub Actions rebuilds it from `main`. The background map is from [OpenFreeMap](https://openfreemap.org/)
(© OpenMapTiles, data © OpenStreetMap contributors), and MapLibre GL JS is included in `web/vendor/` (BSD-3-Clause).

## Licence

* **Code:** MIT, see [`LICENSE`](LICENSE).
* **Data in `outputs/`:** derived from Natural England, Natural Resources Wales, NatureScot,
  Ordnance Survey, Environment Agency, Scottish Environment Protection Agency (SEPA), Welsh
  Government and Scottish Government data under the
  [Open Government Licence v3.0](https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/).
  The 1 m boundaries also used culverts, bridges, canals, aqueducts, roads, railways and waterways from OpenStreetMap
  ([ODbL v1.0](https://opendatacommons.org/licenses/odbl/1-0/)), read from the Overture Maps
  release. No OpenStreetMap data is included in the outputs, so they are a *Produced Work* under
  the ODbL: they carry its notice, and share-alike does not apply to them.
  When using the data, you must include this attribution:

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

  See [`outputs/LICENCE.md`](outputs/LICENCE.md) for the full source list. The watersheds are
  a modelled product: they are not an official boundary, and no endorsement by Natural
  England, Natural Resources Wales, NatureScot, Ordnance Survey, the Environment Agency, the
  Scottish Environment Protection Agency, the Welsh Government, the Scottish Government, the
  Rivers Trust, OpenStreetMap or the Overture Maps Foundation is implied.
