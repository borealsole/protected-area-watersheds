# Limitations

The watersheds are **modelled overland-flow catchments**. They are not official boundaries. Check them against
local knowledge before using them for a decision about a particular site.

## What the model leaves out

* **Groundwater.** It matters most on chalk and limestone, such as chalk stream SACs and Morecambe Bay.
* **Artificial drainage.** Sewers, field drains, pumps and water transfers are not modelled. In the Fens, the
  Somerset Levels and other pumped land, water can cross the boundaries shown here.
* **Sluices and managed water levels.** Leighton Moss, for example, has 12.7 km² here and 9.8 km² in the Environment
  Agency's own 1 m flow model.

## Estuaries, coasts and the sea

* **River water is followed straight out to sea.** Tides that carry water back up an estuary, and currents that
  carry it along the coast, are left out on purpose. The watersheds show land whose water heads towards a site,
  not every source that mixing could bring there. A site down the coast from a large river mouth,
  such as the Lincolnshire coast south of the Humber, does not show what drifts to it.
* **Small tidal sites can have very large basins.** An intertidal SSSI on a large river's way to the sea, such
  as Middle Hope or Garden Cliff on the Severn, receives the whole basin.
* **Offshore sites** keep their own sea area in the watershed. Dogger Bank SAC, for example, has a very large
  one with no land in it.
* For land that drains straight into a site, use only the sites with `via_sea = False`.

## Rivers beside sites

* **A river counts only if its mapped channel runs inside the polygon, or if it floods the site** (method,
  steps 9 and 11). A wood 20 m from a river gets only its local slopes; one that the river crosses gets the
  whole river basin.
* **Floodplain sites can have basins far larger than the site.** Severn Ham SSSI at Tewkesbury covers 72 ha
  and has 9,854 km² of the Severn and Avon. Where the river arrives only in floods, the land draining
  straight into the site matters more the rest of the time: `watershed_area_local_km2` gives that area. It
  still holds any river the site already had. Portholme SSSI has 2,827 of its 2,833 km² without step 11, while the
  smaller Portholme SAC has 0.93 of 2,835 km².
* **The flood maps ignore defences, sluices and pumps,** so a meadow behind a flood bank counts as flooded.

## Accuracy of the boundary

* **Where there is no LIDAR, boundaries follow 50 m cells** and look stepped. That is about 1% of the boundary length in
  England and Wales, and about 75% in Scotland, where much of the Highlands and Islands has no open survey. (These shares are of
  the watersheds with a 1 m boundary somewhere.) `lidar_1m = True` means that some of the boundary is at 1 m, not all of it.
* **Roads and railways can stop water that really passes under them.** Mapped culverts and bridges are opened, and so is
  every place where a mapped stream crosses a road. Ditches and drains that no open map shows are not. A
  check of England found 88 places where a mapped stream flowing towards a site meets a road and the boundary
  still stops there, cutting off 68 km² across 86 watersheds. In 79 of them, the stream runs beside the
  road rather than under it.
* **Straight edges where tiles meet.** The 1 m terrain is processed in 5 km tiles, and on flat ground
  neighbouring tiles can disagree:

  | | England | Wales | Scotland |
  |---|---|---|---|
  | Watersheds with short seams along a tile edge | 486 | 113 | 149 |
  | Watersheds with a straight run of 50 m or more | 71 | 14 | 110 |
  | Watersheds kept at 50 m because their tiles disagree | 19 | 0 | 11 |

  In England the seams are short (a median of 25 m for each watershed). The longer runs are
  mostly on flat ground, such as Sea Bank Clay Pits, Sizewell Marshes, Kempton Park Reservoirs, the Thorne
  Moors and a 788 m run on the Ribble–Mersey divide near Hindley. In Scotland, many of the watersheds with
  a long run are large basins that share a few of them, the longest 858 m. `scripts/tile_edge_scan.py` lists
  them. The English sites kept at 50 m are mostly the Broads, and fens and levels with pumped drainage.
* **One exception.** Kennet and Lambourn Floodplain SSSI keeps an earlier version of its boundary, because redrawing its
  tiles dropped 153 km² of the upper Kennet that plainly drains to it.

## Using the layers together

* **Watersheds overlap.** Nested and neighbouring sites share land, so areas cannot be added up across sites.
* **The layers are a snapshot.** Site boundaries, rivers and terrain data change; `provenance.json` gives the dates.
