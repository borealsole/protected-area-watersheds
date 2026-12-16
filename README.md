# protected-area-watersheds

Watersheds (upslope contributing areas) for **every Special Protection Area (SPA), Special
Area of Conservation (SAC), Ramsar site and Site of Special Scientific Interest (SSSI) in
England**, derived from the Ordnance Survey **Terrain 50** digital terrain model, with every
watershed boundary redrawn at **1 m** (method, step 9) from the Environment Agency's **LIDAR
Composite DTM** in England (gaps filled from newer EA LIDAR), the **Welsh Government LiDAR
DTM** in Wales and the **Scottish Public Sector LiDAR DTM** in Scotland, except 103
watersheds (mostly estuary, coastal and offshore sites' basins) that keep a 50 m boundary.

Each watershed is the land that drains, by overland flow, into **any part of the protected
area polygon**, not only into one outlet point. It is unioned with the site polygon itself.

**[Explore the watersheds on the interactive map →](https://borealsole.github.io/protected-area-watersheds/)**

![Overview of the four output layers](docs/overview.png)

## Outputs

Four layers in [`outputs/`](outputs/), in British National Grid (EPSG:27700), with one row
per site, as **GeoParquet** (v1.1, zstd). The [web map](#web-map) also offers each layer as a
**GeoPackage** (identical content, for software that cannot read GeoParquet, e.g. ArcGIS or
QGIS before 3.30). The GeoPackages are too large to keep in git, so the web map build makes them
and offers them zipped (about a quarter of the size); to make them locally, run
`python -m protected_area_watersheds.publish gpkg` (add `--zip` for the zipped copies).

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
| `estuaries` | estuaries (WFD transitional water bodies) through which water reaches the site (see method, steps 7–8); `; `-separated, empty if none |
| `estuary_ids` | WFD water body IDs of those estuaries |
| `coastal_waters` | WFD coastal water bodies through which water reaches the site (steps 7–8) |
| `coastal_water_ids` | WFD water body IDs of those coastal water bodies |
| `watershed_cells` | number of 50 m land cells in the 50 m watershed (site cells included) |
| `via_sea` | `True` if some of the watershed reaches the site only across tidal water or sea outside the site: through an estuary, coastal water or the sea (steps 7–8). `False` means every cell drains into the site directly (see caveats) |
| `watershed_area_km2` | area of the output geometry |
| `watershed_area_50m_km2` | area of the 50 m watershed from steps 1–8, before the 1 m refinement (step 9) |
| `lidar_1m` | `True` if any part of the boundary was redrawn at 1 m (step 9). `False` for 97 watersheds where neighbouring 1 m tiles still disagreed, which keep a 50 m boundary (step 9, *Seam fallback*), and for 6 that lie outside the LIDAR coverage or are the site itself |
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
   open sea. Open sea is never drawn as watershed.
7. **Freshwater routes to the sea** ([`plume.py`](src/protected_area_watersheds/plume.py)).
   D8 routing across tidal flats and flat sea is arbitrary, so it is replaced in the water
   by a route that follows river water out to sea. *Water* is open sea plus every cell
   touched by a Water Framework Directive transitional (estuary) or coastal water body:
   the Environment Agency's Cycle 4 (2025) full-resolution layer, plus Natural Resources
   Wales' Cycle 3 layers for the Dee, Wye, Usk and Severn. Each water cell drains along
   the shortest path through water to the open sea beyond the coastal zone (the coastal
   water bodies, about one nautical mile wide, plus anything within 1,852 m of land) and a
   further 5 km. A river therefore leaves down its estuary, out through the mouth and
   straight offshore, and is never carried along the coast, back up another estuary or
   into a neighbouring bay by tides or currents. Land keeps its D8 directions.
8. **Estuary, coastal and marine sites.** A site's water cells (cells whose centre lies in
   both the site and an estuary, coastal water body or the sea), together with all water
   within 1 km of them, are traced upstream with the site through the routes of step 7.
   A site therefore receives a river when the river's route to the sea passes through or
   within 1 km of water the site covers, and does not when the river reaches the sea
   elsewhere. Examples:
   * The Wash SPA receives the Witham, Welland, Nene and Great Ouse (16,500 km²), and
     Greater Wash SPA also the Humber, whose route out passes through it (46,400 km²).
   * Chichester and Langstone Harbours SPA receives only the land draining into the two
     harbours (414 km²), not the Solent's rivers.
   * Liverpool Bay SPA receives the Mersey, Dee, Ribble and the other rivers entering the
     bay (16,500 km²), not west Wales or Scotland.
   * Sites covering tidal water on a river's route also receive it: Middle Hope SSSI and
     Garden Cliff SSSI on the Severn, Lower Wye Gorge on the Wye.

   The clip filter of step 4 still applies to non-tidal confluences: the River Mease SAC
   does not receive the Trent. 579 sites receive water through an estuary or coastal water
   body; the `estuaries` and `coastal_waters` columns list them.
9. **1 m boundaries.** Steps 1–8 give every watershed at 50 m. Its boundary is then
   redrawn at 1 m from a mosaic of open (OGL) LIDAR DTMs: the Environment Agency's
   [LIDAR Composite DTM 2022](https://environment.data.gov.uk/dataset/13787b9a-26a4-4775-8523-806d13af58fc)
   in England, with its gaps filled from the EA's National LIDAR Programme DTM and 1 m
   survey DTMs from 2016 on; the
   [Welsh Government LiDAR DTM 2020–2023](https://datamap.gov.wales/layers/geonode:welsh_government_lidar_tile_catalogue_2020_2023)
   in Wales; and the [Scottish Public Sector LiDAR DTM](https://remotesensingdata.gov.scot/)
   (50 cm tiles averaged to 1 m) in Scotland. Each tile is read from those sources in that
   order, a later one filling only cells the earlier ones leave empty
   ([`dtm_sources.py`](src/protected_area_watersheds/dtm_sources.py)). Interiors, the routes through estuaries and the sea and the links between distant areas stay
   at 50 m ([`refine.py`](src/protected_area_watersheds/refine.py)):
   * **Windows.** England is split into the 5 km tiles of the DTM. A tile is processed only
     if some 50 m watershed is partly inside and partly outside it: 4,953 tiles, nearly all
     of England's land. Each is processed with a 500 m margin (a 6 × 6 km window, 36
     million cells).
   * **Hydrological conditioning.** In each window, culverts and bridges are opened through
     road and rail embankments: OpenStreetMap culvert lines (121,416 in England, and
     4,246 more across the Scottish border area) and watercourses under OpenStreetMap
     bridges (74,688 and 3,194 pieces) are lowered to the lower of their ends, and EA River
     Obstacles culverts (27,697 points; none in Scotland) are lowered across 15 m.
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
     site polygon and simplified with a 2 m tolerance. Land without LIDAR coverage keeps the
     50 m boundary.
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
   * **Reseat.** When steps 7–8 changed (the rule for estuary, coastal and marine sites),
     the 547 changed 50 m watersheds were swapped into the base and one pass redrew only
     the 2,629 windows where a changed boundary moved (4.4 hours); all other 1 m pieces were
     kept, and pieces in 1,704 windows that no longer held a boundary were dropped. No
     stitching passes followed, so new seams there fall back to 50 m (below).
   * **Exact joins.** Stitching hands 50 m margins from window to window, so a change
     crosses one tile edge per pass, and two windows can keep each other's mistaken area
     alive (Aldwincle Marsh SSSI had 65 km² that no 1 m path leads to the site). For every
     watershed that still had seams (566), each window it has 1 m pieces in, and each
     window beside a seam, was relabelled from full 1 m flow paths: every core cell gets
     the sites its path meets before it leaves the tile, and the cell where it leaves
     ([`exact_window`](src/protected_area_watersheds/refine.py)). A join then follows
     those exits from tile to tile, so each cell's answer comes from its whole 1 m path;
     exits into tiles not relabelled for the site take its 50 m membership there. Three
     passes (3,933, 240 and 135 windows, about 16.5 hours) brought the watersheds with
     seams from 566 to 166 and 107, each pass adding the tiles that the joined answer
     reached.
   * **Follow-up exact joins.** Two causes kept large watersheds at 50 m after that. In
     tidal water the 1 m model routed water across the flats by terrain while steps 7–8
     follow the freshwater route out to sea, so relabelled windows now give estuary,
     coastal and sea cells their 50 m membership (the freshwater-route answer) and label
     only land at 1 m. And where a catchment shrank or grew at 1 m beyond the relabelled
     tiles, its 50 m base is re-traced from the joined 1 m answer
     ([`rebase_exact`](src/protected_area_watersheds/refine.py)): upstream on the 50 m
     grid from every cell at least half inside it, across all tiles. One pass for the
     161 estuary and coastal and 37 inland fallbacks with land (27 bases re-traced; 836
     windows, about 2 hours, then a 4.5-hour join) and a catch-up pass (44 windows) cut
     the fallbacks from 193 to 89.
   * **Wales, Scotland and gaps.** The passes above used the EA Composite alone, so Welsh
     and Scottish land and gaps in the Composite kept 50 m boundaries. A coverage pass
     relabelled the 455 windows that had no Composite data, mostly in Wales and southern
     Scotland, and 257 English windows where a refined boundary still ran straight along
     50 m cells inside a tile (712 windows, 916 sites, 7.5 hours). Windows inside a
     watershed's interior that had been skipped for lack of data were then added to the
     tile index where the new sources cover them (`exact-index`, 180 windows), and catch-up
     passes followed (282, 152, 94 and 67 windows).
   * **Gap ends.** Priority-Flood drains every cell to the edge of the data, so a 1 m path
     that runs into a hole in the survey stops there. Such a path takes the 50 m membership
     of the cell where it stops (one stopping against the sea takes none). Before this rule,
     those paths counted as leaving every catchment, which dropped whole valleys where
     coverage is patchy, for example about 400 km² of the Teviot from the River Tweed. The
     799 windows where that had removed land were relabelled (4.9 hours), and one catch-up
     pass (22 windows) followed.
   * **Seam fallback.** 97 watersheds still have seams totalling more than 2 km, or more
     than 250 m and 1% of their perimeter. They keep their (re-traced) 50 m geometry,
     unioned with the site, and have `lidar_1m = False`. 95 of all 103 watersheds without
     1 m boundaries are over 10 km² (64 over 1,000 km²); most are the basins of estuary,
     coastal and offshore sites, whose boundaries meet tidal water along many tile edges,
     such as Liverpool Bay, the Greater Wash, the Solway Firth and the Broads. Others are
     inland sites where the 1 m and 50 m divides disagree by much more than the seams,
     such as the Somerset Levels moors (Westhay Heath, Moorlinch, North Moor). In the
     refined watersheds, seams remain in 224, mostly short: 416 pieces, median 50 m, 99%
     under 0.9 km, 51 km in all, and under 0.4% of the perimeter in 90% of these
     watersheds.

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
for 23% of sites and within 10% for 58%. 534 shrank by more than half and 158 more
than doubled, mostly through the river rule (step 9, *Rebase*). In the Leighton Moss test
window, the 1 m watersheds match the Environment Agency's own 1 m flow grid to an
area-weighted IoU of 0.98 once culverts are opened
([`docs/lidar_exploration.md`](docs/lidar_exploration.md)).

### Performance

A full run takes about 10 minutes on 3 workers with 16 GB RAM, plus download time. The DEM
mosaic takes 5 s, conditioning and routing 196 million cells about 60 s, building the
seaward routes of step 7 about 50 s, and delineating all 4,549 sites about 8 minutes. The kernels are compiled with numba. The flow grid is
memory-mapped, so all workers share one copy, and per-worker search buffers only commit
memory in proportion to the largest watershed.

The first 1 m pass took 10.6 hours on 4 cores for England's 4,953 windows: about 30 s per
window to condition 36 million cells and label the band, with tile downloads (about 6 s
each) overlapping the computation. Stitching, the rebase and its redraw took 7 more passes (and part of an eighth)
over 283–2,135 windows each, about 29 hours, plus about 45 minutes per pass to assemble
and find the seams. Every pass downloads its tiles again (only 400 are cached), so the
whole run fetched about 24,000 DTM tiles, and the reseat pass about 3,500 more. The exact
joins took 16.5 hours over three passes (about 7,300 tile downloads) plus about 8 hours of
joining, most of it the first join. The Wales, Scotland and gap passes took about 22
hours of labelling (about 8,300 tile downloads) and about 20 hours of joining. The final
assembly takes about 15 minutes.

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
* see which estuaries and coastal waters carry water to a site;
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
`--bounds`, `--no-burn`, `--burn-depth`, `--no-plume` (plain D8 watersheds, with no
routing through estuaries or the sea), `--plume-m`, `--reach-m` and `--simplify`; see `protected-area-watersheds --help`.

The run needs network access to `environment.data.gov.uk`, `datamap.gov.wales`,
`api.os.uk` and the OS download host it redirects to.

The 1 m refinement (step 9) runs after that, from the same `--workdir`:

```bash
python -m protected_area_watersheds.refine run --workdir work --outdir outputs --workers 4
python -m protected_area_watersheds.refine stitch --workdir work --outdir outputs --workers 4
python -m protected_area_watersheds.refine rebase --workdir work --outdir outputs
python -m protected_area_watersheds.refine stitch --workdir work --outdir outputs --workers 4
python -m protected_area_watersheds.refine assemble --workdir work --outdir outputs --workers 4
```

When the 50 m watersheds change later (for example after a change to steps 7–8), `reseat`
swaps the new 50 m layers in and plans a pass that redraws only the windows where a
changed watershed's boundary moved, keeping every other 1 m piece; `pass` runs it:

```bash
protected-area-watersheds --workdir work --outdir new50 --workers 3
python -m protected_area_watersheds.refine reseat --workdir work --new new50
python -m protected_area_watersheds.refine pass --workdir work --outdir outputs --workers 4
python -m protected_area_watersheds.refine assemble --workdir work --outdir outputs --workers 4
```

The exact joins (step 9) then run as up to three rounds of plan, run and join (resumable;
`exact-plan` holds every assembled watershed in memory, about 8 GB):

```bash
python -m protected_area_watersheds.refine exact-plan --workdir work --outdir outputs --workers 4
python -m protected_area_watersheds.refine exact-run --workdir work --outdir outputs --workers 3
python -m protected_area_watersheds.refine exact-join --workdir work --outdir outputs --workers 2
```

followed by `assemble`. The follow-up pass then plans from the assembled layers' `lidar_1m`
column, runs, joins only its own sites, and a catch-up round (`exact-plan`, `exact-run`,
`exact-join --latest`) and `assemble` finish it:

```bash
python -m protected_area_watersheds.refine exact-followup --workdir work --outdir outputs
python -m protected_area_watersheds.refine exact-run --workdir work --outdir outputs --workers 3
python -m protected_area_watersheds.refine exact-join --workdir work --outdir outputs --workers 2 --latest
```

The coverage pass plans the windows without EA Composite data and those with straight
50 m edges inside a tile (`exact-coverage`; it fetches the Welsh, Scottish and EA tile
catalogues into `work/dtm_sources`), and `exact-index` adds interior windows that the new
sources cover; each is followed by `exact-run`, `exact-join --latest`, catch-up rounds and
`assemble` as above:

```bash
python -m protected_area_watersheds.refine exact-coverage --workdir work --outdir outputs
python -m protected_area_watersheds.refine exact-index --workdir work --outdir outputs
```

Labellings made before the gap-end rule (step 9) were relabelled from a one-off scan for
paths that had stopped at survey gaps; a run from scratch applies the rule throughout.

`run` keeps a copy of the 50 m layers in `work/refine/base50`, downloads the DTM tiles one
at a time (`--pause` seconds apart; at most `--max-cached` kept on disk, each deleted once
its windows are done) and writes each window's result to `work/refine/pieces`. It is
resumable: rerunning it skips finished windows. `--windows TX_TY ...` processes only the
given tiles. `stitch` runs the stitching passes (step 9) and `rebase` re-traces the 50 m
watersheds and plans the next pass, which the second `stitch` runs; both are resumable.
Planning a pass holds every assembled watershed in memory (about 8 GB). `assemble` then
writes the refined layers to `--outdir`, applying the seam fallback. The refinement also
reads culverts from the `overturemaps-us-west-2` S3 bucket (OpenStreetMap data in the
Overture Maps release) and from `services3.arcgis.com` (River Obstacles), and DTM tiles
from `environment.data.gov.uk`, `dmwproductionblob.blob.core.windows.net` (DataMapWales)
and the `srsp-open-data` S3 bucket (Scottish Remote Sensing Portal). A tile that cannot be
read (one EA National LIDAR Programme file, NY5590 of 2019, is damaged at source) is
skipped, and its cells count as gaps.

Tests: `pip install -e .[test] && pytest`.

## Caveats

* These are **modelled overland-flow catchments**: 50 m routing with boundaries redrawn at
  1 m. They ignore groundwater (important on chalk and limestone, e.g. chalk-stream SACs
  and the Morecambe Bay limestone), sewers, field drains, pumping and water transfers.
* In the Fens and other artificially drained land, the DEM cannot represent pumped drainage.
* **Estuaries and coasts:** routes through tidal water and the sea (step 7) follow the
  shortest way out to sea. They ignore tides, which carry water up estuaries and back,
  and coastal currents and plumes, which carry river water along the coast for tens of
  kilometres. This is deliberate: the watersheds show land whose water heads towards a
  site, not every source that mixing could bring there. For a site downcoast of a large
  river mouth (for example the Lincolnshire coast south of the Humber), inputs carried
  along the shore are not counted. Where water reaches a site only through tidal water or
  the sea (`via_sea = True`), the `estuaries` and `coastal_waters` columns name the water
  bodies it passes through; use only `via_sea = False` sites, or rerun with `--no-plume`,
  for land draining straight into each site.
* **Large basins for small tidal sites:** a small intertidal or cliff-foot SSSI covering
  water on a large river's route to the sea (for example Middle Hope or Garden Cliff on
  the Severn) receives that whole basin, because the river passes it.
* **Offshore sites** keep their own sea area, so sites such as Dogger Bank SAC and
  Southern North Sea SAC have very large watersheds even where little or no land drains
  to them.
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
* **Outside the LIDAR coverage** boundaries stay at 50 m, uncertain to about half a cell.
  Coverage is near complete in England and Wales but patchy in the Scottish Borders and
  Dumfriesshire: about a quarter of the River Tweed basin's boundary (142 of 603 km)
  follows 50 m cells through survey gaps, and similar stretches remain in the Solway
  basins.
* **Riverside sites.** A site includes a river's upstream catchment only if the river's
  mapped channel (OS Open Rivers) runs inside the site polygon at 1 m (step 9, *Rebase*).
  Floodplain meadows and marshes beside a large river, but not containing its channel,
  receive only their local slopes (for example Offham Marshes SSSI beside the tidal Ouse,
  2.1 km²), while a small site that a river crosses receives the whole basin. A channel
  20 m outside a site and one 5 m inside are therefore treated very differently. Compare
  `watershed_area_km2` with `watershed_area_50m_km2` to find these sites.
* **Seams.** 224 refined watersheds keep short straight seams along 5 km tile edges where
  neighbouring tiles disagree (median 50 m; see step 9). 97 with longer seams keep a
  50 m boundary (`lidar_1m = False`), mostly the river basins of large estuary and
  coastal sites.

## Licence

* **Code:** MIT, see [`LICENSE`](LICENSE).
* **Data in `outputs/`:** derived from Natural England, Ordnance Survey, Environment Agency,
  Natural Resources Wales, Welsh Government and Scottish Government data under the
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
  > Contains Environment Agency information © Environment Agency and/or database right 2022 (LIDAR Composite DTM).
  > Contains Environment Agency information © Environment Agency and/or database right (National LIDAR Programme and LIDAR survey DTMs).
  > Welsh Government LiDAR 2020–2023 © Welsh Government, licensed under the Open Government Licence v3.0.
  > Scottish Public Sector LiDAR © Scottish Government and its partners, licensed under the Open Government Licence v3.0.
  > River Obstacles © Environment Agency copyright and/or database right 2021.
  > © OpenStreetMap contributors. © Overture Maps Foundation.
  > Contains information from OpenStreetMap, which is made available here under the Open Database Licence (ODbL).

  See [`outputs/LICENCE.md`](outputs/LICENCE.md) for the full source list. The watersheds are
  a modelled product: they are not an official boundary, and no endorsement by Natural
  England, Ordnance Survey, the Environment Agency, Natural Resources Wales, the Welsh
  Government, the Scottish Government, the Rivers
  Trust, OpenStreetMap or the Overture Maps Foundation is implied.
