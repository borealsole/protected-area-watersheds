# How the published layers were made

The [method](method.md) describes the final rules, and [running the pipeline](reproducing.md) applies
them from the start. The published layers of England were instead built up between 4 and 24 December 2026
while those rules were being worked out. This page records how, for anyone who compares a new run
with them, and says what each problem taught. No step here needs to be repeated.

`outputs/provenance.json` records the inputs. Its software versions are those of the environment on
24 December 2026.

## England

The commands named here are those of `python -m protected_area_watersheds.refine`.

| Stage | Commands | What it did | Work |
|---|---|---|---|
| 50 m | (the 50 m stage) | steps 1–8 for 4,549 sites | 10 minutes |
| First 1 m pass | `run` | labelled a 100 m band either side of each 50 m boundary | 4,953 windows, 10.6 hours |
| Stitching | `stitch`, `rebase` | repeated tiles until neighbours agreed; traced 634 riverside sites again | 7 passes, 29 hours |
| New estuary rule | `reseat`, `pass` | swapped in 547 changed 50 m watersheds (steps 7–8) | 2,629 windows, 4.4 hours |
| Exact joins | `exact-plan`, `exact-run`, `exact-join` | labelled whole tiles and joined paths across them | 4,308 windows, 16.5 hours |
| Estuaries and inland fallbacks | `exact-followup` | gave tidal cells the freshwater route; traced 27 catchments again | 880 windows |
| Welsh, Scottish and newer LIDAR | `exact-coverage`, `exact-index` | added the other LIDAR sources and filled gaps | about 1,300 windows |
| Survey gaps, sea ends, tidal water | (one-off scans) | relabelled windows where a path had stopped too early | about 2,400 windows |
| Culverts and crossings | `exact-culverts` | cut culverts deeper; opened unmapped stream crossings | about 3,300 windows |
| Straight tile edges | `exact-run`, `exact-join` | relabelled 83 watersheds with straight runs along tile edges | 1,750 windows |
| Cut-off land and flooding rivers | `exact-floodplain` | steps 10 and 11 | 440 windows |

What the stages taught:

* **Neighbouring tiles must share whole flow paths.** At first a tile took its margin from the 50 m answer, so
  where the 1 m boundary moved across a tile edge, the neighbour disagreed. Repeating the tiles passed a change
  on by only one tile at a time, and two tiles could keep each other's mistake alive: Aldwincle Marsh SSSI had
  65 km² that no path led to. Labelling whole tiles and joining paths from tile to tile removed
  both faults. Watersheds with seams fell from 566 to 107.
* **Riverside sites decide themselves at the site.** Offham Marshes SSSI lies 16–23 m from the Ouse. It fell
  from 428 to 2 km² at 1 m, a change that would have had to travel up the whole basin tile by tile. Tracing the
  50 m outline again from the 1 m answer at the site does it in one step.
* **A path that stops has not left the catchment.** In patchy Scottish surveys, paths that ran into a gap
  counted as leaving, and the Tweed sites lost the Teviot valley. The same happened at the open sea and in
  tidal channels: Ribble & Alt Estuaries SPA lost 868 km². Such paths now take the 50 m answer.
* **An empty answer is an answer.** Tiles where no path reached a site wrote nothing, so the 50 m area stayed.
  Keeping the empty result cut the watersheds held at 50 m from 82 to 28.
* **A tile edge can be copied into the 50 m outline.** Bomere, Shomere and Betton Pools SSSI had a straight
  839 m edge that the seam check could not see, because the re-traced 50 m outline had it too.
  `scripts/tile_edge_scan.py` compares with the original outline instead. Relabelling fixed that site and
  changed 38 others slightly; 71 keep straight runs, on flat ground where paths cross the
  same tile edge back and forth.
* **Culverts decide more than terrain.** Opening unmapped crossings cut the places where a road stops a mapped
  stream from 160 to 120.

## Wales and Scotland

Both were run on 21–24 December 2026 with the steps of the final method: a 50 m run, one full 1 m
labelling (1,527 windows for Wales, 2,248 for Scotland), one re-trace of riverside sites, catch-up
rounds, then steps 10 and 11. Labelling took about 19 hours for Wales, some of it repeated when a rule changed,
and 15 for Scotland. Two rules came from these runs:

* **Rivers under a canal.** The Montgomery Canal first came out at 968 km², because it crosses the Vyrnwy and
  the Rhiw on aqueducts. It now has 59 km². The first remedy went too far, counting road bridges inside
  meadows, so the rule asks for a mapped aqueduct or culvert along most of the crossing. Applied to
  England, it changed 16 watersheds, nearly all of them canals.
* **Blocks cut off from their site** (step 10). Twelve Scottish riverside sites had areas between that of
  their local slopes and that of the river. Most were right, as a tributary does run through the site.
  Others held a block of the river's basin with no way to the site. Removing these took
  24 blocks from 18 Scottish watersheds, one from Wales and 28 from 19 in England.

**Corrected on 24 December 2026.** The grid of road density used for street blocks (step 9) had counted southern
Scotland's roads twice. With the count put right, 4 of the 400 Scottish watersheds in that area changed: Troon Golf Links and
Foreshore SSSI from 61.54 to 61.37 km², and three others by less than 0.001 km².

## Rivers that flood a site

Testing step 11 on the three countries settled its details:

* Flood zones that merge river and sea connect coastal levels to small rivers at their edge, so only
  river flooding is used.
* A lake always lies in its own flood zone, so levels decide: Cam Loch stands 5 m above the river it drains to.
* Side arms carry no flow of their own on the 50 m grid. Rye Meads SSSI lies beside an arm of the Lea with
  0.5 km², fed by the river's 640 km².
* A river can have two channels. At Wilbraham Fens SSSI, two run 20 m apart; the 50 m grid put the water in one
  and the 1 m terrain in the other, so the first run missed the river. Of the 130 English sites with mapped rivers
  upstream, 128 now hold at least 90% of their length.
* The 50 m grid can send a river the wrong way on flat land. It takes the Welland down fen drains beside
  Baston and Thurlby Fens SSSI, which is left out for that reason.
* Of the 36 watersheds that first had cut-off blocks, 17 were connected to their river and 19 lost the block.

## Ideas tested and not used

* **The Environment Agency's own 1 m flow grid.** It is not open data, and its server is not for general use. The
  [test notes](lidar_exploration.md) compare it with flow paths made from the open terrain.
* **Cutting OpenStreetMap ditches and drains into the terrain.** On the branch
  [`ditches`](https://github.com/borealsole/protected-area-watersheds/tree/ditches), cutting them all
  took two-thirds of the catchment of one site on the North Somerset Levels to another outfall. Cutting them
  only where they cross a boundary beside a road reconnected about 3.5 of 185 km².
