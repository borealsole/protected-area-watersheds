# protected-area-watersheds

Watersheds (upslope contributing areas) for **every Special Protection Area (SPA), Special
Area of Conservation (SAC), Ramsar site and Site of Special Scientific Interest (SSSI) in
England**, derived from the Ordnance Survey **Terrain 50** digital terrain model, with every
watershed boundary in England redrawn at **1 m** from the Environment Agency's **LIDAR
Composite DTM** (method, step 9), except 88 watersheds that keep a 50 m boundary.

Each watershed is the land that drains, by overland flow, into **any part of the protected
area polygon**, not only into one outlet point. It is unioned with the site polygon itself.

**[Explore the watersheds on the interactive map →](https://borealsole.github.io/protected-area-watersheds/)**

![Overview of the four output layers](docs/overview.png)

## Outputs

Four layers in [`outputs/`](outputs/), in British National Grid (EPSG:27700), with one row
per site, as **GeoParquet** (v1.1, zstd). The [web map](#web-map) also offers each layer as a
**GeoPackage** (identical content, for software that cannot read GeoParquet, e.g. ArcGIS or
QGIS before 3.30). The GeoPackages are too large to keep in git, so the web map build makes them;
to make them locally, run `python -m protected_area_watersheds.publish gpkg`.

| File | Sites |
|---|---|
| `outputs/spa_watersheds.parquet` | 88 Special Protection Areas |
| `outputs/sac_watersheds.parquet` | 260 Special Areas of Conservation |
| `outputs/ramsar_watersheds.parquet` | 73 Ramsar sites |
| `outputs/sssi_watersheds.parquet` | 4,128 Sites of Special Scientific Interest |

| Column | Meaning |
|---|---|
| `designation` | designation type |
| `site_code` | Natural England site code (`spa_code`, `sac_code`, `code` or `ref_code` in the source) |
| `site_name` | site name |
| `ne_url` | the site's page on Natural England's [Designated Sites View](https://designatedsites.naturalengland.org.uk/) |
| `site_area_ha` | area of the (dissolved) site polygon |
| `site_cells` | number of 50 m DEM cells representing the site (steps 1–8) |
| `clipped_cells` | site cells dropped because they only clip a passing river (see method, step 4) |
| `estuaries` | estuaries the site covers part of, whose whole catchments are included (see method, step 7); `; `-separated, empty if none |
| `estuary_ids` | WFD water body IDs of those estuaries |
| `coastal_waters` | WFD coastal water bodies the site covers part of, whose whole drainage is included (see method, step 8) |
| `coastal_water_ids` | WFD water body IDs of those coastal water bodies |
| `marine_areas` | OSPAR nutrient assessment units the site covers at least 1 km² of beyond the WFD coastal zone, whose whole drainage is included (step 8) |
| `marine_area_ids` | OSPAR IDs of those units |
| `watershed_cells` | number of 50 m land cells in the 50 m watershed (site cells included) |
| `via_sea` | `True` if some of the watershed reaches the site only across tidal water or sea outside the site: through the near-shore sea (step 6), or added by the estuary or marine rules (steps 7–8). `False` means every cell drains into the site directly (see caveats) |
| `watershed_area_km2` | area of the output geometry |
| `watershed_area_50m_km2` | area of the 50 m watershed from steps 1–8, before the 1 m refinement (step 9) |
| `lidar_1m` | `True` if any part of the boundary was redrawn at 1 m (step 9). `False` for 88 watersheds where neighbouring 1 m tiles still disagreed, which keep a 50 m boundary (step 9, *Seam fallback*), and for 7 that lie outside the LIDAR coverage or are the site itself |
| `geometry` | watershed (MultiPolygon), always containing the whole site polygon |

For SPAs, SACs and Ramsar sites the Designated Sites View code is the `site_code`. For
SSSIs it is not: the page is `S` followed by the source's `hyperlink` field, which differs
from `ref_code` (for example, Abberton Reservoir SSSI is `ref_code` 1001673 but page
`S1001904`). `ne_url` already applies this.

The licence, attribution, source URLs with retrieval time, and processing parameters are
also stored in each file's metadata (Parquet key-value metadata; GeoPackage layer metadata).

```python
import geopandas as gpd
ws = gpd.read_parquet("outputs/sac_watersheds.parquet")
ws.loc[ws.site_name == "River Wye", ["site_name", "watershed_area_km2"]]
```

## Method

1. **Sites.** The four Natural England layers are downloaded from the
   [Defra Data Services Platform](https://environment.data.gov.uk/) (environment.data.gov.uk)
   via its OGC API Features endpoint, natively in British National Grid. Invalid geometries
   are repaired (`make_valid`) and features are dissolved to one multipolygon per site code.
2. **DEM.** All 2,066 OS Terrain 50 tiles intersecting the processing extent (E 0–700 km,
   N 0–700 km) are mosaicked into one 14,000 × 14,000 grid of 50 m cells. That extent
   covers England and every Welsh and Scottish catchment that drains into England, for
   example the Wye, Severn, Dee and Tweed. Mapped watercourses from **OS Open Rivers**
   (canals excluded, because they cross natural divides) are burned 10 m into the DEM so
   that the 50 m flow paths follow the real river channels.
3. **Flow directions.** A single
   [Priority-Flood](https://doi.org/10.1016/j.cageo.2013.04.024) pass (Barnes et al. 2014)
   fills depressions and routes flats. Missing tiles (open sea) and the grid edge act as
   outlets. D8 steepest descent is then applied wherever a cell has a lower neighbour. The
   resulting direction grid is verified acyclic by a topological sort.
4. **Site cells.** A cell belongs to a site if its centre is in the polygon. Parts of the
   polygon narrower than about one cell (river corridors, ditches, tiny sites) are found
   with a morphological opening and rasterised with all cells they touch. Touched-only
   cells that merely clip a large river passing the site are dropped. For example, a
   tributary SAC ending at its confluence would otherwise pick up the main river. A cell
   is dropped when the main flow through it stays in the site for at most 3 cells
   upstream and downstream and drains at least 1 km².
5. **Watersheds.** A breadth-first search goes up the D8 tree from **all cells of the
   site at once**, in parallel worker processes. The result is polygonised on exact cell
   edges and unioned with the site polygon, so sea areas of marine sites beyond the DEM
   are kept.
6. **Sea handling.** Terrain 50 represents sea inside coastal tiles as a constant-value
   flat. Flats at or below 2 m that touch the open-sea edge of the data are classed as
   open sea. Open sea is never drawn as watershed. Upstream tracing does not cross open
   sea more than 500 m from land, because flat routing there is arbitrary and would let a
   coastal site inherit catchments whose water only passes it offshore. Harbours, inlets
   and river mouths stay connected.
7. **Estuaries.** In an estuary, D8 sends each river along one arbitrary path across the
   tidal flats to the sea, but tides mix its water through the whole estuary. A site
   covering only part of an estuary (one shore, a saltmarsh, the mouth) would otherwise
   miss rivers whose path happens to bypass it. An example is the Coquet at Amble, which
   leaves through a gap in Northumberland Shore SSSI. So when a site covers part of an
   estuary, every cell of the estuary is traced upstream with the site, and the watershed
   includes **every catchment draining into that estuary**. Estuaries are the Water
   Framework Directive *transitional* water bodies, excluding saline lagoons. In England
   they come from the Environment Agency's Cycle 4 (2025) full-resolution layer; Natural
   Resources Wales' Cycle 3 layer adds the Dee, Wye, Usk and Severn Lower. A site
   "covers part" of an estuary when their overlap has at least 1 ha in parts at least one
   cell (50 m) wide. This ignores boundary slivers where the two datasets trace the same
   shoreline or tidal limit slightly differently. The clip filter of step 4 still applies
   to non-tidal confluences: the River Mease SAC does not receive the Trent. 213 sites
   cover part of at least one of the 122 estuaries.
8. **Marine and coastal sites.** A site that covers part of the sea receives the land
   draining to **that part of the sea**, not only the land whose D8 path crosses it. The
   sea is divided into receiving waters at two scales:
   * **Coastal water bodies**: the WFD *coastal* water bodies, which extend about one
     nautical mile offshore (Environment Agency Cycle 4 layer, plus Natural Resources
     Wales' Cycle 3 layer for the Welsh side of the Dee and Severn; 74 in all). Every land
     cell is labelled with the coastal water body its D8 path first reaches, whether through
     a river, an estuary or overland flow straight off a cliff. Paths that leave the DEM
     coast elsewhere go to the coastal water body within 2 km.
   * **Offshore areas**: the
     [OSPAR](https://www.ospar.org/) eutrophication (nutrient concentration) assessment
     units of the Quality Status Report 2023, which group waters receiving the same
     nutrient inputs, delimited using salinity, modelled river plumes and circulation (for example the Humber and Wash plume, the Thames plume, the Liverpool Bay
     plume). Each coastal water body feeds the unit(s) that hold at least 10% of its area
     or its majority, so the Humber's drainage reaches the Humber plume unit. Land
     draining straight to an unmapped coast goes to the nearest unit by sea.

   A site gets the drainage of every coastal water body it covers part of (same 1 ha / one
   cell rule as estuaries), and the drainage of every OSPAR unit in which at least 1 km² of
   the site lies beyond the coastal and transitional zone, including all coastal water
   bodies that feed that unit. 297 sites cover part of a coastal water body; offshore
   sites such as Liverpool Bay SPA or Southern North Sea SAC receive whole regional seas'
   catchments.
9. **1 m boundaries.** Steps 1–8 give every watershed at 50 m. Its boundary is then
   redrawn at 1 m from the Environment Agency's
   [LIDAR Composite DTM 2022](https://environment.data.gov.uk/dataset/13787b9a-26a4-4775-8523-806d13af58fc),
   while interiors, the estuary and marine rules and the links between distant areas stay
   at 50 m ([`refine.py`](src/protected_area_watersheds/refine.py)):
   * **Windows.** England is split into the 5 km tiles of the DTM. A tile is processed only
     if some 50 m watershed is partly inside and partly outside it: 4,953 tiles, nearly all
     of England's land. Each is processed with a 500 m margin (a 6 × 6 km window, 36
     million cells).
   * **Hydrological conditioning.** In each window, culverts and bridges are opened through
     road and rail embankments: OpenStreetMap culvert lines (121,416 in England) and
     watercourses under OpenStreetMap bridges (74,688 pieces) are lowered to the lower of
     their ends, and EA River Obstacles culverts (27,697 points) are lowered across 15 m.
     OS Open Rivers watercourses (canals excluded) are burned 5 m in. Depressions are then
     breached and filled, and flats are routed by Priority-Flood, as in step 3. Cells at or
     below 4 m on 50 m sea cells are treated as sea.
   * **Shared units.** Every 1 m cell is labelled with the set of sites it drains into, one
     bit per site, so neighbouring sites that share a divide are traced once rather than
     once per site. A site's 1 m seeds are its polygon's cells, except that a watercourse
     which only clips the polygon edge is dropped unless the 50 m model also drains it into
     the site (the 1 m counterpart of step 4).
   * **Bands.** Labels are computed at 1 m only within 100 m of a change in the 50 m
     labels; elsewhere cells keep their 50 m label. Inside the band, a 1 m cell takes the
     label of the place where its flow path leaves the band. Where a path leaves into
     ground whose 50 m label disagrees with the 1 m flow there, the band is widened around
     that point and recomputed ("leak expansion"). In tests this matched a full 1 m
     labelling of the window cell for cell.
   * **Assembly.** Within each tile's 5 km core, a site's watershed is replaced by its 1 m
     cells; outside the cores it keeps the 50 m geometry. The result is unioned with the
     site polygon and simplified with a 2 m tolerance. Land without LIDAR coverage (Wales,
     Scotland, and a few gaps) keeps the 50 m boundary.
   * **Stitching.** A tile's margin uses the 50 m answer, so where the 1 m divide moves the
     watershed across a tile edge, the neighbouring tile disagrees and the boundary shows a
     straight seam along the edge. Such tiles are reprocessed with their margins taken from
     the assembled 1 m answer, and this repeats. A margin that would repeat an earlier one
     (two tiles passing a change back and forth) is replaced by the union of all margins
     tried. Seven passes were run; the eighth was stopped early, as each pass by then
     removed few seams.
   * **Rebase.** At 1 m a river counts as entering a site only if its mapped channel
     runs inside the polygon. Many riverside sites that the 50 m model gave a whole river
     basin (the river's 50 m cells overlapped the site) therefore lose it at 1 m, and some
     small sites with a river through them gain one. Stitching would carry such a change
     upstream only one tile per pass, so after three passes each site's 50 m watershed was
     re-traced: upstream through the 50 m flow grid from the 50 m cells that its own 1 m
     tiles assign to it (at least half the cell), without crossing cells that the 1 m
     answer assigns elsewhere. This changed 634 watersheds, for example Dumsey Meadow SSSI
     on the Thames from 8,216 to 0.3 km² and Rodbed Wood SSSI from 0.2 to 6,689 km². The
     re-traced watersheds replaced the 50 m ones as the base, and one pass redrew the tiles
     they changed.
   * **Seam fallback.** 88 watersheds still had seams after the last pass totalling more
     than 2 km, or more than 250 m and 1% of their perimeter. They keep their (re-traced)
     50 m geometry, unioned with the site, and have `lidar_1m = False`. In the other
     watersheds, seams remain in 378, mostly short: 596 pieces, median 54 m, 99% under
     1.1 km, 122 km in all, and under 0.5% of the perimeter in 90% of these watersheds.

### Validation

Flow accumulation from the same grid, compared with published
[NRFA](https://nrfa.ceh.ac.uk/) catchment areas (reproduce with
`python scripts/validate_gauges.py work` after a run):

| Gauging station | Modelled km² | NRFA km² |
|---|---|---|
| Thames at Kingston | 9,962 | 9,948 |
| Severn at Bewdley | 4,324 | 4,325 |
| Trent at Colwick | 7,492 | 7,486 |
| Tweed at Norham | 4,411 | 4,390 |
| Eden at Sheepmount | 2,282 | 2,287 |
| Ouse at Skelton | 3,307 | 3,315 |

Every output geometry is valid, every site code appears exactly once, and every site
polygon lies entirely within its watershed.

Against the 50 m watersheds (steps 1–8), the 1 m area of a refined watershed is within 1%
for a quarter of sites and within 10% for 59%. 531 shrank by more than half and 156 more
than doubled, mostly through the river rule (step 9, *Rebase*). In the Leighton Moss test
window, the 1 m watersheds match the Environment Agency's own 1 m flow grid to an
area-weighted IoU of 0.98 once culverts are opened
([`docs/lidar_exploration.md`](docs/lidar_exploration.md)).

### Performance

A full run takes about 16 minutes on 4 cores with 16 GB RAM, plus download time. The DEM
mosaic takes 5 s, conditioning and routing 196 million cells about 60 s, labelling every
cell's receiving water about 1 minute, testing site coverage of estuaries and coastal
waters about 5 minutes, and delineating all 4,549 sites about 8 minutes. The kernels are compiled with numba. The flow grid is
memory-mapped, so all workers share one copy, and per-worker search buffers only commit
memory in proportion to the largest watershed.

The first 1 m pass took 10.6 hours on 4 cores for England's 4,953 windows: about 30 s per
window to condition 36 million cells and label the band, with tile downloads (about 6 s
each) overlapping the computation. Stitching, the rebase and its redraw took 7 more passes (and part of an eighth)
over 283–2,135 windows each, about 29 hours, plus about 45 minutes per pass to assemble
and find the seams. Every pass downloads its tiles again (only 400 are cached), so the
whole run fetched about 24,000 DTM tiles. The final assembly takes about 30 minutes.

## Web map

Live at **<https://borealsole.github.io/protected-area-watersheds/>**.

[`web/`](web/) is a static web app (MapLibre GL JS with static `z/x/y` vector tiles, no server
code) for exploring the outputs:

* switch between SPA, SAC, Ramsar and SSSI layers, and outline every watershed of a layer;
* search sites by name or code; selecting one highlights its watershed and shows its
  statistics. Selections are shareable links such as `#sac/UK0030258`;
* **click anywhere to list every protected site that location drains into**, across all
  four designations;
* open each site's Natural England record;
* see which estuaries', coastal waters' and offshore areas' catchments a site includes;
* download every layer as GeoParquet or GeoPackage; light and dark themes; works on phones.

`.github/workflows/pages.yml` builds and deploys it to GitHub Pages on every push to
`main` that touches `outputs/`, `web/` or `src/`. It tiles the outputs with tippecanoe,
using the site boundaries from the same Natural England datasets, and copies in the
GeoParquet and GeoPackage files. Built data is never committed. To build locally:

```bash
sudo apt-get install tippecanoe
web/build_site.sh _site work           # then serve _site with any static file server
```

The basemap comes from [OpenFreeMap](https://openfreemap.org/) (© OpenMapTiles, data ©
OpenStreetMap contributors). MapLibre GL JS is vendored in `web/vendor/`
(BSD-3-Clause).

## Usage

```bash
pip install -e .
protected-area-watersheds --workdir work --outdir outputs --workers 4
```

Downloads (about 400 MB) and intermediate grids go to `--workdir`. They are cached between
runs and must not be committed (they are git-ignored). Options include `--designations`,
`--bounds`, `--no-burn`, `--burn-depth`, `--nearshore-m`, `--no-estuaries`,
`--estuary-min-ha`, `--no-marine` and `--simplify`; see `protected-area-watersheds --help`.

The run needs network access to `environment.data.gov.uk`, `datamap.gov.wales`,
`odims.ospar.org`, `api.os.uk` and the OS download host it redirects to.

The 1 m refinement (step 9) runs after that, from the same `--workdir`:

```bash
python -m protected_area_watersheds.refine run --workdir work --outdir outputs --workers 4
python -m protected_area_watersheds.refine stitch --workdir work --outdir outputs --workers 4
python -m protected_area_watersheds.refine rebase --workdir work --outdir outputs
python -m protected_area_watersheds.refine stitch --workdir work --outdir outputs --workers 4
python -m protected_area_watersheds.refine assemble --workdir work --outdir outputs --workers 4
```

`run` keeps a copy of the 50 m layers in `work/refine/base50`, downloads the DTM tiles one
at a time (`--pause` seconds apart; at most `--max-cached` kept on disk, each deleted once
its windows are done) and writes each window's result to `work/refine/pieces`. It is
resumable: rerunning it skips finished windows. `--windows TX_TY ...` processes only the
given tiles. `stitch` runs the stitching passes (step 9) and `rebase` re-traces the 50 m
watersheds and plans the next pass, which the second `stitch` runs; both are resumable.
Planning a pass holds every assembled watershed in memory (about 8 GB). `assemble` then
writes the refined layers to `--outdir`, applying the seam fallback. The refinement also
reads culverts from the `overturemaps-us-west-2` S3 bucket (OpenStreetMap data in the
Overture Maps release) and from `services3.arcgis.com` (River Obstacles).

Tests: `pip install -e .[test] && pytest`.

## Caveats

* These are **modelled overland-flow catchments**: 50 m routing with boundaries redrawn at
  1 m. They ignore groundwater (important on chalk and limestone, e.g. chalk-stream SACs
  and the Morecambe Bay limestone), sewers, field drains, pumping and water transfers.
* In the Fens and other artificially drained land, the DEM cannot represent pumped drainage.
* **Estuaries and coasts:** where water only reaches a site across tidal water or the
  sea outside it (`via_sea = True`), it is a modelling choice whether that land belongs
  to the watershed. Such land comes from three rules: flow paths crossing the near-shore
  sea (step 6; for example, Sefton Coast receives the Mersey and Middle Hope the Bristol
  Avon this way), and the estuary and marine rules (steps 7–8). The `estuaries`,
  `coastal_waters` and `marine_areas` columns say which rules apply. For a stricter rule,
  use only `via_sea = False` sites, or rerun with `--no-estuaries`, `--no-marine` or a
  different `--nearshore-m`.
* **Estuary catchments** (step 7) are added whatever the site's features, so a small
  intertidal or cliff-foot SSSI on the Severn or the Thames receives the whole river basin.
  Use the `estuaries` column to identify these sites, or rerun with `--no-estuaries` for
  the purely D8 watersheds. A site that only borders an estuary, without covering any of
  it, does not receive its catchment. For example, the Cycle 4 boundaries trace the Exe
  along the edge of Dawlish Warren and Poole Harbour along the edge of Arne. Open coasts
  and bays that are not transitional water bodies
  (for example the Solent itself, or Morecambe Bay outside its estuaries) are not treated
  as estuaries; they are handled as coastal waters (step 8).
* **Marine drainage** (step 8) is deliberately inclusive: it is where land-based inputs
  *can* reach a marine site, not a measure of how much does. Sites in large offshore units
  get very large watersheds: about 42,000 km² for The Wash (Humber/Wash plume unit),
  49,000 km² for Greater Wash SPA, 36,000–38,000 km² for Irish Sea sites such as Liverpool
  Bay SPA and Solway Firth SPA (including Welsh and Scottish land draining to the same
  unit, as far as the DEM extent reaches), and 64,000 km² for Southern North Sea SAC. Use the `coastal_waters` and `marine_areas`
  columns to identify these sites, or rerun with `--no-marine`.
* **1 m boundaries** (step 9) follow every road, railway, hedge bank and ditch that the
  DTM shows. Where water actually passes under them through a culvert or bridge missing
  from OpenStreetMap and River Obstacles, the 1 m divide is wrong; both sources miss many
  small culverts, especially field drains under farm tracks. In managed wetlands, where
  sluices and pumps decide the flow, the result can differ from reality in either
  direction: for example, Leighton Moss SPA's watershed comes out at 12.7 km², against
  9.8 km² in the EA's own 1 m flow model. Compare `watershed_area_km2` with
  `watershed_area_50m_km2` to see how much 1 m changed a site; large changes on flat land
  deserve a check. See [`docs/lidar_exploration.md`](docs/lidar_exploration.md) for the
  tests behind the method.
* **Outside the LIDAR coverage** (Welsh and Scottish land draining into England, and a few
  gaps in England) boundaries stay at 50 m, uncertain to about half a cell.
* **Riverside sites.** A site includes a river's upstream catchment only if the river's
  mapped channel (OS Open Rivers) runs inside the site polygon at 1 m (step 9, *Rebase*).
  Floodplain meadows and marshes beside a large river, but not containing its channel,
  receive only their local slopes (for example Offham Marshes SSSI beside the tidal Ouse,
  2.1 km²), while a small site that a river crosses receives the whole basin. A channel
  20 m outside a site and one 5 m inside are therefore treated very differently. Compare
  `watershed_area_km2` with `watershed_area_50m_km2` to find these sites.
* **Seams.** 378 refined watersheds keep short straight seams along 5 km tile edges where
  neighbouring tiles disagree (median 54 m; see step 9). 88 with longer seams keep a 50 m
  boundary (`lidar_1m = False`).

## Licence

* **Code:** MIT, see [`LICENSE`](LICENSE).
* **Data in `outputs/`:** derived from Natural England, Ordnance Survey, Environment Agency and
  Natural Resources Wales data under the
  [Open Government Licence v3.0](https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/).
  The 1 m boundaries also used culverts and bridges from OpenStreetMap
  ([ODbL v1.0](https://opendatacommons.org/licenses/odbl/1-0/)), read from the Overture Maps
  release. No OpenStreetMap data is included in the outputs, so they are a *Produced Work* under
  the ODbL: they carry its notice, and share-alike does not apply to them.
  When using the data, you must include this attribution:

  > © Natural England copyright. Contains Ordnance Survey data © Crown copyright and database right 2026.
  > Contains OS data © Crown copyright and database right 2026.
  > Contains Environment Agency information © Environment Agency and/or database right 2026.
  > Contains Natural Resources Wales information © Natural Resources Wales and Database Right. All rights
  > Reserved. Contains Ordnance Survey Data. Ordnance Survey Licence number AC0000849444. Crown Copyright and
  > Database Right.
  > OSPAR assessment units © OSPAR Commission (copyright waived).
  > Contains Environment Agency information © Environment Agency and/or database right 2022 (LIDAR Composite DTM).
  > River Obstacles © Environment Agency copyright and/or database right 2021.
  > © OpenStreetMap contributors. © Overture Maps Foundation.
  > Contains information from OpenStreetMap, which is made available here under the Open Database Licence (ODbL).

  See [`outputs/LICENCE.md`](outputs/LICENCE.md) for the full source list. The watersheds are
  a modelled product: they are not an official boundary, and no endorsement by Natural
  England, Ordnance Survey, the Environment Agency, Natural Resources Wales, OSPAR, the Rivers
  Trust, OpenStreetMap or the Overture Maps Foundation is implied.
