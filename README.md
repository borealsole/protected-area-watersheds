# protected-area-watersheds

Watersheds (upslope contributing areas) for **every Special Protection Area (SPA), Special
Area of Conservation (SAC), Ramsar site and Site of Special Scientific Interest (SSSI) in
England, Wales and Scotland**: 7,652 in all, derived from the Ordnance Survey **Terrain 50**
digital terrain model. Boundaries are then redrawn at **1 m** (method, step 9) wherever open
LIDAR exists: the Environment Agency's **LIDAR Composite DTM** in England (gaps filled from
newer EA LIDAR), the **Welsh Government LiDAR DTM** in Wales and the **Scottish Public Sector
LiDAR DTM** in Scotland. Nearly every English and Welsh watershed has 1 m boundaries. The
Scottish survey covers only part of the country: a third of Scottish watersheds keep a 50 m
boundary, many others are 1 m only in part, and about three-quarters of the total Scottish
boundary length still follows 50 m cells.

Each watershed is the land that drains, by overland flow, into **any part of the protected
area polygon**, not only into one outlet point. It is unioned with the site polygon itself.

**[Explore the watersheds on the interactive map →](https://borealsole.github.io/protected-area-watersheds/)**

![Overview of the four English output layers](docs/overview.png)

## Outputs

Four layers for each country in [`outputs/`](outputs/), in British National Grid
(EPSG:27700), with one row per site, as **GeoParquet** (v1.1, zstd). The [web map](#web-map) also offers each layer as a
**GeoPackage** (identical content, for software that cannot read GeoParquet, e.g. ArcGIS or
QGIS before 3.30). The GeoPackages are too large to keep in git, so the web map build makes them
and offers them zipped (about a quarter of the size); to make them locally, run
`python -m protected_area_watersheds.publish gpkg` (add `--zip` for the zipped copies).

| File | England (`outputs/`) | Wales (`outputs/wales/`) | Scotland (`outputs/scotland/`) |
|---|---|---|---|
| `spa_watersheds.parquet` (Special Protection Areas) | 88 | 21 | 164 |
| `sac_watersheds.parquet` (Special Areas of Conservation) | 260 | 95 | 253 |
| `ramsar_watersheds.parquet` (Ramsar sites) | 73 | 10 | 51 |
| `sssi_watersheds.parquet` (Sites of Special Scientific Interest) | 4,128 | 1,087 | 1,422 |
| **All sites** | **4,549** | **1,213** | **1,890** |
| with 1 m boundaries (`lidar_1m`) | 4,524 | 1,211 | 1,225 |

A site that crosses a border is in both countries' files, with the polygon each country's
agency publishes.

| Column | Meaning |
|---|---|
| `designation` | designation type |
| `site_code` | the publishing agency's site code (in England `spa_code`, `sac_code`, `code` or `ref_code` in the source) |
| `site_name` | site name |
| `ne_url` (England) | the site's page on Natural England's [Designated Sites View](https://designatedsites.naturalengland.org.uk/) |
| `site_url` (Wales, Scotland) | the site's page: NatureScot's [SiteLink](https://sitelink.nature.scot/) or, for Welsh SACs, JNCC; empty for other Welsh sites |
| `site_area_ha` | area of the (dissolved) site polygon |
| `site_cells` | number of 50 m DEM cells representing the site (steps 1–8) |
| `clipped_cells` | site cells dropped because they only clip a passing river (see method, step 4) |
| `estuaries` | estuaries (WFD transitional water bodies) through which water reaches the site (see method, steps 7–8); `; `-separated, empty if none |
| `estuary_ids` | WFD water body IDs of those estuaries |
| `coastal_waters` | WFD coastal water bodies through which water reaches the site (steps 7–8) |
| `coastal_water_ids` | WFD water body IDs of those coastal water bodies |
| `watershed_cells` | number of 50 m land cells in the 50 m watershed (site cells included) |
| `via_sea` | `True` if some of the watershed reaches the site only across tidal water or sea outside the site: through an estuary, coastal water or the sea (steps 7–8), or down a tidal river that floods the site (step 11). `False` means every cell drains into the site directly (see caveats) |
| `floodplain_river` | `True` if the flood maps connect a river to the site because it floods the site from beside it (step 11): 139 sites in England, 10 in Wales and 16 in Scotland. Rivers that run through a site are not flagged |
| `flood_rivers` | names of those rivers in OS Open Rivers, largest catchment first; `; `-separated. Empty for other sites, and where none of the rivers has a name in the source |
| `watershed_area_km2` | area of the output geometry |
| `watershed_area_local_km2` | area of the watershed without the catchments that step 11 added. Equal to `watershed_area_km2` where `floodplain_river` is `False` |
| `watershed_area_50m_km2` | area of the 50 m watershed from steps 1–8, before the 1 m refinement (step 9) |
| `lidar_1m` | `True` if any part of the boundary was redrawn at 1 m (step 9). The rest of the boundary, where there is no LIDAR, follows 50 m cells. `False` where neighbouring 1 m tiles still disagreed (step 9, *Seam fallback*: 19 watersheds in England and 11 in Scotland), and for watersheds outside the LIDAR coverage or that are only the site itself (6 in England, 2 in Wales, 654 in Scotland) |
| `geometry` | watershed (MultiPolygon), always containing the whole site polygon |

In England, for SPAs, SACs and Ramsar sites the Designated Sites View code is the `site_code`. For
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
     bridges (74,688 and 3,194 pieces) are extended 10 m at each end and cut 0.5 m below
     the lowest ground within 5 m of either end, and EA River Obstacles culverts (27,697
     points; none in Scotland) are lowered across 15 m. Where a watercourse crosses a road,
     track or railway with none of these mapped nearby, it is opened as a culvert too
     (*Culverts at crossings*, below). OS Open Rivers watercourses (canals excluded) are
     burned 5 m in. Depressions are then
     breached and filled, and flats are routed by Priority-Flood, as in step 3. Cells at or
     below 4 m on 50 m sea cells are treated as sea.
   * **Shared units.** Every 1 m cell is labelled with the set of sites it drains into, one
     bit per site, so neighbouring sites that share a divide are traced once rather than
     once per site. A site's 1 m seeds are its polygon's cells, except that a watercourse
     which only clips the polygon edge is dropped unless the 50 m model also drains it into
     the site (the 1 m counterpart of step 4).
   * **Rivers passing under a site.** A river can cross a site's polygon without reaching
     it: under a canal on an aqueduct, or in a pipe below the site. Such a stretch is left
     out of the site's seeds, with the site's cells over the structure, only where
     OpenStreetMap or an obstacle survey maps the structure and the river comes in on one
     side of the site and out on another
     ([`_window_seeds`](src/protected_area_watersheds/refine.py)):
     - *canal sites* (at least half the site's area within 25 m of an OpenStreetMap canal):
       at least 60% of the stretch lies within 15 m of an OpenStreetMap aqueduct, an
       OpenStreetMap culvert, or a River Obstacles or SEPA culvert;
     - *any other site*: at least 80% of the stretch, and at least 50 m of it, runs along
       OpenStreetMap culverts. Culverts longer than 1 km are ignored as water-transfer
       tunnels or tagging errors.

     Every other river through a site still seeds it: rivers through floodplain meadows,
     wetlands and lakes, rivers under a road bridge inside a site, and becks that flow into
     a canal. So the Montgomery Canal does not receive the Vyrnwy, the Rhiw or the streams
     culverted beneath it (59 km², where it had 968 km² without the rule). In England the
     rule changed 16 watersheds, mostly canals: Ashby Canal SSSI went from 60 to 6 km²,
     Huddersfield Narrow Canal SSSI from 102 to 23 km², Rochdale Canal SAC from 57 to
     19 km² and Basingstoke Canal SSSI from 73 to 47 km².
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
     of the cell where it stops. Before this rule,
     those paths counted as leaving every catchment, which dropped whole valleys where
     coverage is patchy, for example about 400 km² of the Teviot from the River Tweed. The
     799 windows where that had removed land were relabelled (4.9 hours), and one catch-up
     pass (22 windows) followed.
   * **Culverts at crossings.** A check of the published boundaries found 160 places
     where a mapped stream flowing into a site met a road or railway and the 1 m boundary
     stopped there, 102 of them with no culvert or bridge mapped. Water passes under
     nearly every such crossing, so where an OpenStreetMap waterway or an OS Open Rivers
     watercourse (canals excluded) crosses an OpenStreetMap road, track or railway with no
     OSM culvert, OSM bridge or River Obstacles culvert within 20 m, the watercourse within
     25 m of the crossing is opened as a culvert
     ([`crossing_culverts`](src/protected_area_watersheds/culverts.py); 108,618 in England
     and 6,802 across the Scottish border area). Mapped culverts are now also burned along
     their whole length and beyond their ends (*Hydrological conditioning*, above), so one
     whose mapped line stops short of the channel still connects it. Every window within
     30 m of a culvert or crossing that holds a refined boundary was relabelled (1,538
     windows, then 31 in a catch-up pass), and so were the windows of watersheds still
     drawn by the band method of the first passes (1,567 windows, then 137).
   * **Sea ends.** A 1 m path can also end where the land meets open sea at 1 m, often
     at the head of an estuary that the 50 m grid already counts as water. Such a path now
     takes the 50 m membership of the cell where it stops, as at a survey gap, so the
     freshwater route of steps 7–8 decides where its water goes. Before this rule, those
     paths counted as leaving every catchment, which cut land from estuary and coastal
     sites (Polruan to Polperro SAC had lost about 90 km² of the upper Fowey). The 688
     windows with coast in their core were relabelled, and a catch-up pass (21 windows) followed.
   * **Routed water.** The 50 m watersheds never draw open sea (step 6), and the sea rule
     also classes some tidal channels as sea, for example the Ribble through Preston. The
     1 m labelling had taken the drawn 50 m outline as the membership of water cells, so a
     path reaching such a channel counted as reaching no site: Ribble & Alt Estuaries SPA
     lost 868 km² of the Ribble basin. Water the 50 m watersheds do not draw now takes the
     membership of its freshwater route (step 7): it belongs to a site if its route enters
     the site's watershed ([`_routed_mask`](src/protected_area_watersheds/refine.py)). The
     844 windows where this changed a site's membership were relabelled (385 sites), with
     a catch-up pass (49 windows). As at 50 m, that water is a route only: assembly leaves
     it out of the drawn watershed, keeping the site itself.
   * **Empty joins.** A window whose join gave a site no 1 m cells had written nothing, so
     assembly kept the site's 50 m area there. That left phantom area and long straight
     seams, mostly in estuary and coastal basins; an empty result is now kept as such.
   * **Dense urban blocks.** In towns, kerbs and buildings break the 1 m divide into small
     blocks that drain to street gullies and sewers the DTM cannot see, so the 1 m model
     can cut such a block off from the watershed around it. Where a block is cut off (a
     hole in the watershed, or land the 50 m watershed includes) and at least 80% of its
     edge borders the watershed, it is added back if it is at least 2,500 m² and the
     OpenStreetMap road density over it is at least 15 km per km²
     ([`_fill_urban`](src/protected_area_watersheds/refine.py)). This added 13.2 km² to 164 watersheds, a median of 0.02 km² each; the largest, 6 km² of Farnborough and Aldershot, joined Thames Basin Heaths SPA.
   * **Seam fallback.** 19 watersheds still have seams totalling more than 2 km, or more
     than 250 m and 1% of their perimeter. They keep their (re-traced) 50 m geometry,
     unioned with the site, and have `lidar_1m = False`. 21 of all 25 watersheds without
     1 m boundaries are over 10 km² (6 over 1,000 km²). Of the six largest, three are
     offshore sites whose watershed is the site itself (Dogger Bank, North Norfolk
     Sandbanks and Saturn Reef, Wight-Barfleur Reef) and three are the Broads (The Broads
     SAC, Broadland SPA and Ramsar). Most of the other fallbacks are fens and levels with
     pumped drainage, where the flat 1 m divides disagree by much more than the seams: the
     Somerset Levels moors (Westhay Moor, Moorlinch, Catcott Edington and Chilton Moors),
     Nene Washes SAC, Holme Fen, Horbling Fen and Epworth Turbary. Witton Lime Beds (123 km²)
     is the largest inland exception. In the refined watersheds, seams remain in 486,
     mostly short: a median of 25 m and 35 km in all.

10. **Wales and Scotland.** Each country is a separate run of steps 1–9 for its own sites
    ([`regions.py`](src/protected_area_watersheds/regions.py)), with the rules
    above in their final form (windows labelled before the rule for rivers passing under a
    site was settled were relabelled where it changed them). What differs:
    * **Sites.** Natural Resources Wales' four layers from DataMapWales, and NatureScot's
      from its open data service. A site that crosses the border is in each country's file,
      with the polygon that country's agency publishes.
    * **Extent.** Wales uses England's grid, which holds the English land that drains into
      Wales (parts of the Wye, Dee and Severn basins). Scotland's grid is E 0–490 km,
      N 480–1,230 km, which holds the English land draining to the Solway and the Tweed.
    * **Estuaries and coastal waters.** Wales uses the same Environment Agency and Natural
      Resources Wales layers as England. Scotland uses the Environment Agency's and the
      Scottish Environment Protection Agency's (SEPA). SEPA's coastal water bodies reach
      three nautical miles out, so they are used only within 1,852 m of land, the width of
      the English and Welsh ones; the rule of step 7 is then the same everywhere.
    * **Culverts.** SEPA's obstacles to fish passage (culverts) are used in Scotland, where
      River Obstacles has none.
    * **Estuary bases.** The re-trace of *Rebase* follows the 50 m land flow grid, which
      cannot follow a route through an estuary, so these runs do not apply it to sites that
      receive water through an estuary or coastal water.
    * **Stranded blocks.** Beyond a gap in the LIDAR the redraw takes the 50 m answer, so
      part of the basin of a river that passes *beside* a site could survive there, cut off
      from the site by ground that the 1 m model says does not drain to it. A block that
      touches no part of the site is removed if its outlet crosses more than three 50 m
      cells outside the watershed on its way to the site and no mapped river leaving it
      runs inside the site ([`stranded.py`](src/protected_area_watersheds/stranded.py)).
      That removed 24 blocks from 18 Scottish watersheds (for example 907 km² of the Earn
      basin from Carey SSSI, on the river's bank, and 39 km² of the upper Jed Water from
      Jedwater Woodlands SSSI) and one from Carn Gafallt SSSI in Wales (77 km²). The same
      check then removed 28 blocks from 19 English watersheds that step 11 does not connect
      to the river (for example 441 km² of the Stour from Piddles Wood SSSI, a wood above it).

11. **Rivers that flood a site.** At 1 m a river counts as entering a site only if its mapped
    channel runs inside the polygon (step 9, *Rebase*). That suits a wood on the bank or a cliff
    above the river, but a floodplain meadow, marsh or reedbed is flooded by the river next to
    it. On very flat ground the 1 m terrain can also lose a river that does run through a fen.
    [`floodplain.py`](src/protected_area_watersheds/floodplain.py) finds those sites. A river
    inside or within 100 m of an area of a site (its parts, grouped where under 100 m apart) is
    connected to it if
    * the watershed does not already hold it, its catchment is at least 1 km², and at least a
      tenth of that is land the watershed lacks. This leaves out the stream that drains a lake;
      a side arm counts with the catchment of the river that feeds it, and a second channel
      beside the river (within 30 m for at least 50 m, and with no larger flow) counts with it;
    * at least half the area lies in the river's 1 in 100 year flood zone (1 in 200 in
      Scotland), within 3 km of the river. The zones are the Environment Agency's, Natural
      Resources Wales' (which allow for climate change, unlike the other two) and SEPA's. Zones
      that only the sea floods are left out; and
    * at least a quarter of the area is mapped as floodplain or wetland habitat (Priority
      Habitats Inventory, Phase 1 survey, Habitat Map of Scotland), or as woodland where at
      least 75% of it floods. Blanket and raised bogs, which rain feeds, do not count.

    Sites that are river channels themselves are left out, as are 12 sites checked by hand (such as
    bat roosts, rock exposures, dry woodland on a bank and lochs that stand above the river
    they drain to), and 16 that the inventories miss are let in (such as flooded gravel pits,
    flood meadows and river gravels); both lists are in the code, with reasons. Beside a tidal
    river the catchment is traced as in step 7: the land upstream counts, and nothing that
    reaches the river below the site (as at Offham Marshes SSSI beside the Ouse, and six other
    English sites). The river's 50 m catchment joins the site's base, its stretch at the site
    joins the site as a starting point for the 1 m labels, and the new boundary is redrawn as
    in step 9. Then the check for stranded blocks (step 10) runs again: where the 1 m terrain
    takes a river elsewhere, part of the 50 m catchment is cut off, and is removed (six blocks
    from five of these watersheds, for example 28 km² of the upper Brue from Shapwick Heath
    SSSI, beside the South Drain, and 37 km² of the Pulford Brook, which now runs 300 m from
    Old Pulford Brook Meadows SSSI). This step connected 139 watersheds in England, 10 in Wales
    and 16 in Scotland. The largest gains are the Severn at Severn Ham SSSI, Tewkesbury (9,853
    km²), the Trent at Lea Marsh SSSI (8,670 km²) and the Thames at Dumsey Meadow SSSI (8,215
    km²). `floodplain_river` marks the connected sites, `flood_rivers` names their rivers and
    `watershed_area_local_km2` gives the area of the watershed without them. For five watersheds in
    England and seven in Scotland that area comes from a 50 m boundary.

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

In every country's files, every output geometry is valid, every site code appears once per
layer, and every site polygon lies entirely within its watershed.

Against the 50 m watersheds (steps 1–8), the area of a watershed with 1 m boundaries changed
as follows, mostly through the river rule (step 9, *Rebase*). Scotland changed least because
its boundaries are partly still at 50 m:

| | within 1% | within 10% | shrank by more than half | more than doubled |
|---|---|---|---|---|
| England | 24% | 59% | 530 | 144 |
| Wales | 27% | 65% | 109 | 29 |
| Scotland | 58% | 86% | 25 | 8 |

 In the Leighton Moss test window, the 1 m watersheds match the Environment Agency's own 1 m flow grid to an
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
hours of labelling (about 8,300 tile downloads) and about 20 hours of joining. The culvert,
band and sea-end passes took about 25 hours of labelling (about 14,000 tile downloads)
and about 38 hours of joining. The final assembly takes about 15 minutes.

Wales and Scotland needed one full labelling pass (1,527 and 2,248 windows), a rebase and
a few small catch-up passes. Wales took about 19 hours of labelling, some of it repeated
once the rule for rivers passing under a site was settled, and about 5 hours of joining.
Scotland took about 15 and 2 hours.

## Web map

Live at **<https://borealsole.github.io/protected-area-watersheds/>**.

[`web/`](web/) is a static web app (MapLibre GL JS with static `z/x/y` vector tiles, no server
code) for exploring the outputs:

* choose **England, Wales, Scotland or all** three, and switch between their SPA, SAC,
  Ramsar and SSSI layers; each country's designation is its own layer;
* outline every watershed of a layer;
* search sites by name or code; selecting one highlights its watershed and shows its
  statistics. Selections are shareable links such as `#england/sac/UK0030258` (links from
  before Wales and Scotland were added, without the country, still open);
* **click anywhere to list every protected site that location drains into**, across all
  four designations;
* open each site's page: Natural England's record, NatureScot's SiteLink, or JNCC's page
  for Welsh SACs;
* see which estuaries and coastal waters carry water to a site;
* download every layer as GeoParquet or GeoPackage; light and dark themes; works on phones.

`.github/workflows/pages.yml` builds and deploys it to GitHub Pages on every push to
`main` that touches `outputs/`, `web/` or `src/`. It tiles the outputs with tippecanoe,
using the site boundaries from the same Natural England, Natural Resources Wales and
NatureScot datasets, and copies in the GeoParquet and GeoPackage files. Built data is never committed. To build locally:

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

Wales and Scotland are run with `--region`, each in its own work directory (which records
the region, so the refinement commands below need no such option):

```bash
protected-area-watersheds --region wales --workdir work_wales --outdir outputs/wales --workers 4
protected-area-watersheds --region scotland --workdir work_scotland --outdir outputs/scotland --workers 4
```

The run needs network access to `environment.data.gov.uk`, `datamap.gov.wales`,
`api.os.uk` and the OS download host it redirects to, and for Scotland to
`services1.arcgis.com` (NatureScot) and `map.sepa.org.uk` (SEPA). Step 11 reads the flood
zones and habitat maps from the same hosts.

The 1 m refinement (step 9) runs after that, from the same `--workdir`. The commands below are
those England went through, as the method was developed. A new region needs only this
sequence, in which the `exact-plan`, `exact-run`, `exact-join --latest` and `assemble` round
is repeated until few seams remain:

```bash
r() { python -m protected_area_watersheds.refine "$@" --workdir work_wales --workers 4; }
r start --outdir outputs/wales          # keeps a copy of the 50 m layers, plans every window
r exact-run --outdir outputs/wales
r exact-join --outdir outputs/wales
r start-rebase --outdir outputs/wales   # re-traces the 50 m bases, plans what they add
r exact-run --outdir outputs/wales
r exact-join --outdir outputs/wales --latest
r assemble --outdir outputs/wales
# catch-up round: exact-plan, exact-run, exact-join --latest, assemble
python -m protected_area_watersheds.floodplain --workdir work_wales --outdir outputs/wales   # step 11
python -m protected_area_watersheds.stranded prune --workdir work_wales --outdir outputs/wales --skip sssi:411   # sites step 11 connects
r exact-floodplain --outdir outputs/wales   # adds the rivers' catchments, plans their boundaries
r exact-run --outdir outputs/wales
r exact-join --outdir outputs/wales --latest
r assemble --outdir outputs/wales           # --sites LAYER:CODE ... updates only those rows
python -m protected_area_watersheds.stranded prune --workdir work_wales --outdir outputs/wales   # blocks still cut off
r assemble --outdir outputs/wales
```

`assemble` also fills `floodplain_river`, `flood_rivers` and `watershed_area_local_km2` from
step 11's results. To update only those fields in layers that are already assembled:
`python -m protected_area_watersheds.publish floodplain-fields --workdir work_wales --outdir outputs/wales`.

England's run:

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
The same holds for the sea-end rule, the crossing culverts and the deeper culvert burn.
To apply the culvert changes to an existing run, `exact-culverts` writes the crossing
culverts (it reads OpenStreetMap roads, railways and waterways from the Overture release)
and plans a relabelling of every window within 30 m of a culvert or crossing that holds a
refined boundary, followed by `exact-run`, `exact-join --latest`, catch-up rounds and
`assemble`; `assemble` applies the dense-urban fill:

```bash
python -m protected_area_watersheds.refine exact-culverts --workdir work --outdir outputs
```

The join is checkpointed (`work/refine/join_cache`), so an interrupted `exact-join`
resumes where it stopped.

`run` keeps a copy of the 50 m layers in `work/refine/base50`, downloads the DTM tiles one
at a time (`--pause` seconds apart; at most `--max-cached` kept on disk, each deleted once
its windows are done) and writes each window's result to `work/refine/pieces`. It is
resumable: rerunning it skips finished windows. `--windows TX_TY ...` processes only the
given tiles. `stitch` runs the stitching passes (step 9) and `rebase` re-traces the 50 m
watersheds and plans the next pass, which the second `stitch` runs; both are resumable.
Planning a pass holds every assembled watershed in memory (about 8 GB). `assemble` then
writes the refined layers to `--outdir`, applying the seam fallback. The refinement also
reads culverts and canals from the `overturemaps-us-west-2` S3 bucket (OpenStreetMap data in
the Overture Maps release), culverts from `services3.arcgis.com` (River Obstacles) and
`map.sepa.org.uk` (SEPA, for Scotland), and DTM tiles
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
  bodies it passes through (empty for North Moor SSSI, whose river is tidal there but not mapped
  as an estuary); use only `via_sea = False` sites, or rerun with `--no-plume`, for land
  draining straight into each site.
* **Large basins for small tidal sites:** a small intertidal or cliff-foot SSSI covering
  water on a large river's route to the sea (for example Middle Hope or Garden Cliff on
  the Severn) receives that whole basin, because the river passes it.
* **Offshore sites** keep their own sea area, so sites such as Dogger Bank SAC and
  Southern North Sea SAC have very large watersheds even where little or no land drains
  to them.
* **1 m boundaries** (step 9) follow every road, railway, hedge bank and ditch that the
  DTM shows. Crossings of mapped watercourses are opened as culverts, but where water
  passes under a road or track through a culvert on an unmapped ditch or field drain, or a
  ditch runs beside a road and crosses it unmapped, the 1 m divide is wrong. A check after
  the culvert pass found 88 places where a mapped stream flowing towards a site meets a
  road and the boundary stops there with no culvert mapped (in 86 watersheds,
  68 km² cut off); in 79 of them the stream runs beside the road rather than under
  it. In dense urban areas, blocks cut off by kerbs are added back (step 9), but sewers
  can still carry water across divides the DTM shows. In managed wetlands, where
  sluices and pumps decide the flow, the result can differ from reality in either
  direction: for example, Leighton Moss SPA's watershed comes out at 12.7 km², against
  9.8 km² in the EA's own 1 m flow model. Compare `watershed_area_km2` with
  `watershed_area_50m_km2` to see how much 1 m changed a site; large changes on flat land
  deserve a check. See [`docs/lidar_exploration.md`](docs/lidar_exploration.md) for the
  tests behind the method.
* **Outside the LIDAR coverage** boundaries stay at 50 m, uncertain to about half a cell.
  Coverage is near complete in England and Wales (about 1% of the boundary length of
  watersheds with 1 m boundaries follows 50 m cells) but not in Scotland (about 75%).
  Much of the Highlands and Islands has no open LIDAR, and it is patchy in the Borders and
  Dumfriesshire. `lidar_1m = True` means that some of the boundary is at 1 m, not all of it.
* **Riverside sites.** A river counts as entering a site if its mapped channel (OS Open Rivers)
  runs inside the polygon, or if it floods a floodplain or wetland site (step 11). Other
  riverside sites receive only their local slopes, so a wood 20 m from a river and one the
  river crosses are treated very differently. The flood zones behind step 11 ignore flood
  defences, sluices and pumps: a meadow behind a flood bank counts as flooded. Many of these
  watersheds are very large for the size of the site: Severn Ham SSSI at Tewkesbury (72 ha) has
  9,854 km² of the Severn and Avon. Where the river reaches the site only in floods, the land
  draining straight into it matters more the rest of the time. `floodplain_river` marks the
  sites that step 11 connected, and `watershed_area_local_km2` gives their watershed without the
  added catchments. That local area still holds any river the site had already: Portholme SSSI
  has 2,827 of its 2,833 km² without step 11, because its boundary took in the Great Ouse's
  basin in step 9, while the smaller Portholme SAC has 0.93 of 2,835 km².
* **Seams.** In England, 486 refined watersheds keep short straight seams along 5 km tile edges where
  neighbouring tiles disagree (median 25 m a watershed; see step 9). A later check
  (`scripts/tile_edge_scan.py`) found seams hidden from that count, where a re-traced 50 m
  base had copied a seam (step 9, *Rebase*). The 83 affected watersheds were relabelled by
  exact join (1,750 windows), which fixed Bomere, Shomere and Betton Pools SSSI (now
  1.36 km², not 1.53 km²) and 38 others by small amounts. 71 still have straight runs of at
  least 50 m along tile edges, mostly on flat ground (for example Sea Bank Clay Pits,
  Sizewell Marshes, Kempton Park Reservoirs, Thorne Moors, and a 788 m run on the
  Ribble-Mersey divide near Hindley). There, both tiles are labelled exactly, but flow
  paths pass back and forth across the tile edge until the join falls back to the 50 m
  base. Kennet and Lambourn Floodplain SSSI keeps its earlier boundary: the relabelled
  answer dropped 153 km² of the upper Kennet, Dun and Shalbourne above the site, which is
  not credible. 19 with longer seams keep a
  50 m boundary (`lidar_1m = False`), mostly the Broads and fens and levels with pumped
  drainage. In Wales 113 watersheds keep short seams, and 14 have straight runs of at least
  50 m along tile edges (the longest 160 m); in Scotland 149 and 110 (many of them large
  basins that share a few runs, the longest 858 m).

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
