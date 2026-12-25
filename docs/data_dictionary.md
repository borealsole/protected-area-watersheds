# Data dictionary

## Files

Four layers for each country, one row per site, in British National Grid (EPSG:27700), as GeoParquet 1.1
(zstd compression, with a bounding box per row for fast spatial reading):

| File | Designation | `outputs/` (England) | `outputs/wales/` | `outputs/scotland/` |
|---|---|---|---|---|
| `spa_watersheds.parquet` | Special Protection Areas | 88 | 21 | 164 |
| `sac_watersheds.parquet` | Special Areas of Conservation | 260 | 95 | 253 |
| `ramsar_watersheds.parquet` | Ramsar sites | 73 | 10 | 51 |
| `sssi_watersheds.parquet` | Sites of Special Scientific Interest | 4,128 | 1,087 | 1,422 |
| | **all** | **4,549** | **1,213** | **1,890** |

A site that crosses a border is in both countries' files, with the polygon each country's agency publishes.

**GeoPackage copies** are on the [web map](https://borealsole.github.io/protected-area-watersheds/), for software
that cannot read GeoParquet, such as ArcGIS, or QGIS before 3.30. The contents are identical. To make them locally:
`python -m protected_area_watersheds.publish gpkg` (`--zip` for zipped copies).

**`provenance.json`**, beside the layers, records the inputs that a run used, with their size, checksum
and date, and the software versions.

## Fields

| Field | Type | Meaning |
|---|---|---|
| `designation` | text | designation type |
| `site_code` | text | the publishing agency's code for the site; unique in a layer |
| `site_name` | text | site name |
| `ne_url` (England) | text | the site's page on Natural England's [Designated Sites View](https://designatedsites.naturalengland.org.uk/) |
| `site_url` (Wales, Scotland) | text | the site's page: NatureScot's [SiteLink](https://sitelink.nature.scot/), or JNCC for Welsh SACs; empty for other Welsh sites |
| `site_area_ha` | number | area of the site polygon (ha) |
| `site_cells` | integer | 50 m cells that represent the site (step 4) |
| `clipped_cells` | integer | site cells left out because they only clip a passing river (step 4) |
| `estuaries` | text | estuaries through which water reaches the site (steps 7–8), separated by `; `; empty if none |
| `estuary_ids` | text | Water Framework Directive codes of those estuaries |
| `coastal_waters` | text | coastal water bodies through which water reaches the site |
| `coastal_water_ids` | text | Water Framework Directive codes of those coastal water bodies |
| `watershed_cells` | integer | 50 m land cells in the 50 m watershed, with the site's own |
| `via_sea` | true/false | whether some of the watershed reaches the site only across tidal water or sea outside it: through an estuary, coastal water or the sea (steps 7–8), or down a tidal river that floods the site (step 11). `False`: all of it drains into the site directly |
| `floodplain_river` | true/false | whether the flood maps connect a river to the site because it floods the site from beside it (step 11). A river that runs through a site is not flagged |
| `flood_rivers` | text | names of those rivers, largest catchment first, separated by `; `; empty for other sites, and where OS Open Rivers gives no name (15 sites) |
| `watershed_area_km2` | number | area of the watershed (km²) |
| `watershed_area_local_km2` | number | its area without the catchments added by step 11; the same as `watershed_area_km2` where `floodplain_river` is `False` |
| `watershed_area_50m_km2` | number | area of the 50 m watershed of steps 1–8, before the boundary was redrawn at 1 m |
| `lidar_1m` | true/false | whether any part of the boundary was redrawn at 1 m (step 9). The rest follows 50 m cells |
| `geometry` | multipolygon | the watershed, which always contains the whole site |

The step numbers are those of the [method](method.md).

## Which field for which question

| Question | Use |
|---|---|
| Which land drains straight into the site? | rows with `via_sea = False` |
| Which land drains in without rivers that only reach the site in floods? | `watershed_area_local_km2` for the area; its outline is not in the layers |
| Is the boundary detailed enough for a field-scale question? | `lidar_1m = True`, and look at the boundary: parts without LIDAR look stepped |
| Did the 1 m terrain change this watershed much? | compare `watershed_area_km2` with `watershed_area_50m_km2`; a large change on flat ground deserves a check |

`lidar_1m` is `False` for 25 watersheds in England, 2 in Wales and 665 in Scotland. For 19 in England and 11 in Scotland
the 1 m tiles disagreed (step 9, seam fallback). The others lie outside the LIDAR or are only the site itself.

In England the page of an SSSI is not found with its `site_code`: Abberton Reservoir is 1001673 but its page is
`S1001904`. `ne_url` already has the right address.

## Metadata in each file

Each file carries its title, description, licence, attribution, sources with their dates, and the settings of the run:

```python
import pyarrow.parquet as pq

meta = pq.read_metadata("outputs/sac_watersheds.parquet").metadata
print(meta[b"attribution"].decode())
print(meta[b"processing"].decode())
```

## Reading the layers

```python
import geopandas as gpd

sac = gpd.read_parquet("outputs/sac_watersheds.parquet")
wye = sac.loc[sac.site_name == "River Wye"]

# only the watersheds near a place (reads a fraction of the file)
near = gpd.read_parquet("outputs/sssi_watersheds.parquet", bbox=(340000, 470000, 350000, 480000))
```

In R, read the GeoPackage copies with `sf::st_read("sac_watersheds.gpkg")`.
