# Method

How the watersheds are made, step by step. The step numbers are the ones used in the code's
comments. [Running the pipeline](reproducing.md) gives the commands,
[limitations](limitations.md) says what the result can and cannot be used for, and
[history](history.md) explains how England's published layers came to be.

| Stage | Steps | Resolution | Code |
|---|---|---|---|
| [Inputs and terrain](#inputs-and-terrain) | 1–3 | 50 m | `sources`, `sites`, `dem`, `hydrology` |
| [Watersheds at 50 m](#watersheds-at-50-m) | 4–8 | 50 m | `watersheds`, `plume`, `estuaries`, `marine` |
| [1 m boundaries](#1-m-boundaries) | 9 | 1 m | `refine`, `dtm_sources`, `lidar_dtm`, `culverts` |
| [Land cut off from its site](#land-cut-off-from-its-site) | 10 | both | `stranded` |
| [Rivers that flood a site](#rivers-that-flood-a-site) | 11 | both | `floodplain`, `refine` |
| [Final layers](#final-layers) | – | – | `publish`, `check` |

**Definition.** The watershed of a site is the land that drains, by overland flow, into any part
of the site's polygon, joined with the polygon itself. It is not the land above a single outlet.

**The idea.** A 50 m model of the whole country decides *which* land drains to each site,
because a river basin can cross the country. A 1 m model then decides *where exactly* the
boundary runs, and reads the detailed terrain only where a boundary is.

## Inputs and terrain

**1. Sites.** The SPA, SAC, Ramsar and SSSI polygons come from Natural England, Natural Resources
Wales and NatureScot. Invalid polygons are repaired, and the parts of a site are joined into one
row per site code.

**2. Terrain.** The OS Terrain 50 tiles of the area are joined into one grid of 50 m cells. For
England and Wales the grid runs from 0 to 700 km east and north (14,000 × 14,000 cells), which
holds every catchment that crosses a border into either country, such as the Wye, Severn, Dee and
Tweed. Rivers mapped in OS Open Rivers are cut 10 m into the grid, so that flow follows the real
channels. Canals are left out, because they cross natural divides.

**3. Flow directions.** A
[Priority-Flood](https://doi.org/10.1016/j.cageo.2013.04.024) pass (Barnes and others, 2014) fills
hollows and routes flow across flats. Every cell with a lower neighbour then drains to the
steepest one (D8). The open sea and the edge of the grid are outlets. The result is checked to
have no loops.

## Watersheds at 50 m

**4. Site cells.** A cell belongs to a site if its centre lies in the polygon. Parts of a polygon
narrower than about one cell, such as river corridors, take every cell they touch. A touched cell
that only clips a large river passing the site is dropped: one where the main flow stays in the
site for at most three cells and drains at least 1 km². Without this, a tributary site that ends
at its confluence would receive the main river.

**5. Tracing.** From all cells of a site at once, the flow directions are followed upstream. The
cells found are turned into a polygon along the exact cell edges and joined with the site.

**6. Sea.** OS Terrain 50 shows sea as a flat. Flats at or below 2 m that touch the open edge of
the data are open sea, and are never drawn as watershed.

**7. Where rivers go beyond their mouths.** Flow directions mean nothing on a flat sea, so in water
they are replaced by a route out to sea. *Water* is the open sea and every estuary and coastal
water body of the Water Framework Directive. Each water cell drains along the shortest way through
water to the open sea beyond the coastal zone (the coastal water bodies, and anything within
1,852 m of land), and on for 5 km. River water therefore leaves down its estuary and straight
offshore. It is not carried along the coast, up another estuary or into the next bay by tides
and currents.

**8. Estuary, coastal and marine sites.** The water that a site covers, and all water within 1 km of
it, is traced upstream along the routes of step 7. A site therefore receives a river whose way to
the sea passes through or within 1 km of water in the site, and no other. For example:

* The Wash SPA receives the Witham, Welland, Nene and Great Ouse (16,500 km²). Greater Wash SPA
  receives the Humber too, which leaves the coast through it (46,400 km²).
* Chichester and Langstone Harbours SPA receives the land draining into the two harbours
  (414 km²), not the rivers of the Solent.
* Liverpool Bay SPA receives the Mersey, Dee, Ribble and the other rivers entering the bay
  (16,500 km²), not those of west Wales or Scotland.

The fields `estuaries` and `coastal_waters` name the water bodies that the water passes through, and
`via_sea` marks the sites with land that reaches them only this way.

## 1 m boundaries

**9.** The boundary of each 50 m watershed is redrawn at 1 m wherever open LIDAR exists.

**Terrain.** The 1 m terrain comes from open LIDAR surveys, read in this order, each one filling
only the cells that those before it leave empty:

1. the Environment Agency's LIDAR Composite DTM 2022;
2. the Welsh Government's LiDAR DTM 2020–2023;
3. the Scottish Public Sector LiDAR DTM (its 50 cm tiles averaged to 1 m);
4. the Environment Agency's National LIDAR Programme and survey DTMs from 2016 on, for gaps in 1.

**Windows.** The land is divided into 5 km tiles. A tile is processed if a watershed boundary crosses
it or a site reaches into it, with a 500 m margin around it.

**Conditioning.** A 1 m terrain model shows a road or railway bank as a dam, even where water passes
beneath it. In each window, before any flow is traced:

* *mapped culverts and bridges are opened*: OpenStreetMap culverts, and waterways under
  OpenStreetMap bridges, are extended by 10 m at each end and cut 0.5 m below the lowest ground
  within 5 m of either end. River Obstacles culverts in England, and those of the Scottish
  Environment Protection Agency (SEPA) in Scotland, are points, and are opened across 15 m;
* *unmapped crossings are opened*: where a mapped stream crosses a road, track or railway with no
  culvert or bridge mapped within 20 m, the stream is opened for 25 m either side;
* *rivers* of OS Open Rivers, without canals, are cut 5 m deep;
* *remaining hollows* are breached along the cheapest short cut where there is one, and filled
  otherwise, and flats are routed as in step 3.

**Labels.** The path of every 1 m cell is followed downhill until it leaves the tile. The cell is
labelled with every site the path meets and the place where it leaves. Sites that share a tile
share this work. A path counts as reaching a site when it meets the site's polygon, with two
exceptions:

* *A river that only clips the edge* (never more than 10 m inside) counts only if the 50 m model
  also drains that river into the site.
* *A river that passes under a site* does not count: under a canal on an aqueduct, or in a pipe.
  The river must come in on one side of the site and out on another, inside structures that
  OpenStreetMap or an obstacle survey maps. For a canal (at least half of the site within 25 m of a
  mapped canal), at least 60% of the stretch must lie within 15 m of an aqueduct or culvert.
  For any other site, at least 80% and at least 50 m of it must run along a mapped culvert no longer
  than 1 km. So the Montgomery Canal does not receive the Vyrnwy, which it crosses on an aqueduct.
  Every other river through a site counts, including those through floodplain meadows, wetlands and
  lakes, and those under a road bridge.

**Joining.** Paths are then followed from tile to tile, so each cell's answer comes from the whole of
its path. A path that ends at a gap in the survey, at the sea or in tidal water, or that enters a
tile not labelled for the site, takes the 50 m answer of the place it reaches.

**Riverside sites.** At 50 m, a river's cells can overlap a site that the river only passes. At 1 m, a
river enters a site only if its mapped channel runs inside the polygon, so many riverside sites lose
a whole river basin, and a few gain one. The 50 m outline of these sites is traced again from the
1 m answer near the site, and the tiles that the new outline crosses are labelled in turn. For
example, Dumsey Meadow SSSI on the Thames went from 8,216 to 0.3 km² in this step (step 11 then
gives it back the river, which floods it). Sites that receive water through an estuary or the sea
keep their 50 m outline, because the flow grid cannot follow that route.

**Catch-up rounds.** Where a 1 m boundary moves into a tile not read yet, that tile still holds the
50 m answer and the boundary shows a straight *seam* along the tile edge. Those tiles are labelled
and joined in up to three rounds.

**Assembly.** Within the tiles labelled for a site, its watershed is replaced by the 1 m answer.
Elsewhere it keeps the 50 m outline: in the interior, where nothing depends on it, and where there is
no LIDAR. Then:

* *Street blocks.* Kerbs and buildings split a town into blocks that drain to gullies the terrain
  does not show. A block that the 1 m model cuts off is added back if at least 80% of its edge
  borders the watershed, it is at least 2,500 m² and it has at least 15 km of road per km².
* *Seam fallback.* A watershed whose tiles still disagree along more than 2 km of tile edge, or more
  than 250 m and 1% of its perimeter, keeps its 50 m outline and has `lidar_1m = False`.
* The outline is joined with the site polygon and simplified by 2 m.

## Land cut off from its site

**10.** Beyond a gap in the LIDAR the redraw takes the 50 m answer. Part of the basin of a river that
passes *beside* a site can survive there, cut off from the site by ground that does not drain to
it at 1 m. A block of at least 0.1 km² is removed if

* no part of it lies within 100 m of the site;
* the flow from its main outlet crosses more than three 50 m cells outside the watershed before it
  meets the site or the watershed again; and
* no mapped river that leaves it runs inside the site.

A block that reaches a site through tidal water is kept, as that water is never drawn.

For example, 907 km² of the Earn's basin was removed from Carey SSSI, which lies on the river's bank. The
check runs before step 11, without the sites that step 11 connects to a river, and again after it on
all sites.

## Rivers that flood a site

**11.** Counting only the rivers that run inside a polygon suits a wood on the bank or a cliff above the
river. A floodplain meadow, marsh or reedbed, though, is flooded by the river next to it. A river inside or
within 100 m of an area of a site (parts under 100 m apart are one area) is connected to the site if:

* **it is new:** the watershed does not already hold the river, its catchment is at least 1 km², and at
  least a tenth of that is land the watershed lacks. This leaves out the stream that drains a lake. A
  side arm counts with the catchment of the river that feeds it, and a second channel beside the
  river (within 30 m, for at least 50 m, with no larger flow) counts with the river;
* **it floods the area:** at least half the area lies in the river's 1 in 100 year flood zone (1 in 200
  in Scotland), within 3 km. The zones are those of the Environment Agency, Natural Resources Wales and
  SEPA. Zones that only the sea floods are left out; and
* **the area is floodplain or wetland:** at least a quarter of it is mapped as such a habitat (Priority
  Habitats Inventory in England, Phase 1 habitat survey in Wales, Habitat Map of Scotland), or as
  woodland where at least 75% of the area floods. Blanket and raised bogs, which rain feeds, do not count.

Sites that are themselves river channels are left out. The rule was checked by hand: 12 sites are left
out (such as bat roosts, rock exposures and lochs that stand above the river they drain to) and 16 that
the habitat maps miss are added (such as flooded gravel pits). Both lists are in
[`floodplain.py`](../src/protected_area_watersheds/floodplain.py), with the reasons.

The river's 50 m catchment is added to the site, and its new boundary is drawn as in step 9. Beside a
tidal river only the land upstream counts, as in step 7. This connected 139 sites in England, 10 in Wales
and 16 in Scotland. The largest gain is the Severn at Severn Ham SSSI, Tewkesbury (9,853 km²).

The field `floodplain_river` marks these sites, `flood_rivers` names the rivers, and
`watershed_area_local_km2` gives the area without them.

## Final layers

Each country's four layers are written as GeoParquet with their fields, sources, licence and
attribution ([data dictionary](data_dictionary.md)), and checked: the fields, the coordinate system,
valid polygons, one row per site, areas that match the polygons, and every site inside its
watershed.

## Differences between countries

Each country is a separate run for its own sites. A site that crosses a border is in both countries'
files, with the polygon that each country's agency publishes.

| | England | Wales | Scotland |
|---|---|---|---|
| Grid (km) | E 0–700, N 0–700 | the same | E 0–490, N 480–1,230 |
| Water bodies | Environment Agency, Natural Resources Wales | the same | Environment Agency, SEPA |
| Culvert points | River Obstacles | River Obstacles | SEPA, and River Obstacles near the border |
| Flood zones | Environment Agency, 1 in 100 | Natural Resources Wales, 1 in 100 with climate change | SEPA, 1 in 200 |
| LIDAR coverage | nearly complete | nearly complete | partial |

SEPA's coastal water bodies reach three nautical miles out. They are used only within 1,852 m of
land, the width of the English and Welsh ones, so that step 7 works the same way everywhere.

## Validation

**Catchment areas.** Flow accumulation on the 50 m grid against the areas published by the
[National River Flow Archive](https://nrfa.ceh.ac.uk/) (`python scripts/validate_gauges.py work`
after a run):

| Gauging station | Modelled km² | Published km² |
|---|---|---|
| Thames at Kingston | 9,962 | 9,948 |
| Severn at Bewdley | 4,324 | 4,325 |
| Trent at Colwick | 7,492 | 7,486 |
| Tweed at Norham | 4,411 | 4,390 |
| Eden at Sheepmount | 2,282 | 2,287 |
| Ouse at Skelton | 3,307 | 3,315 |

**1 m flow paths.** In a test area around Leighton Moss, Lancashire, watersheds from this method
matched those from the Environment Agency's own 1 m flow grid with an area-weighted overlap
(intersection over union) of 0.98, once culverts were opened ([test notes](lidar_exploration.md)).
There is no independent check on most small watersheds.

**What 1 m changed.** Area of the watersheds with 1 m boundaries against their 50 m version from steps
1–8. Most large changes come from the rules for riverside sites and floodplains. Scotland changed least because much
of its boundary is still at 50 m.

| | within 1% | within 10% | shrank by more than half | more than doubled |
|---|---|---|---|---|
| England | 25% | 60% | 482 | 190 |
| Wales | 27% | 64% | 106 | 33 |
| Scotland | 58% | 86% | 25 | 10 |
