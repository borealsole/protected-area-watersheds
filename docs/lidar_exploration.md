# Exploration: 1 m EA LIDAR flow directions instead of 50 m OS Terrain 50

Could the watersheds be made more accurate by using the Environment Agency's
1 m overland flow direction grid, derived from its LIDAR composite DTM, instead
of flow directions from OS Terrain 50? This note records a small experiment
(December 2026) and what it implies. The pipeline outputs are unchanged.

## Data access

The EA serves 1 m overland flow direction and accumulation grids from an
ArcGIS ImageServer. The endpoint was shared for limited external use: it has
little capacity and **must not be published**. It is therefore not in this
repository. [`lidar.py`](../src/protected_area_watersheds/lidar.py) reads it from
the `EA_OVERLAND_FLOW_URL` environment variable. The client is deliberately
restrained:

* it makes one request at a time, at least 10 s apart, and backs off for
  minutes after an error;
* each run has a hard request budget;
* every window is cached in the git-ignored work directory, so a rerun makes no
  requests.

What the service provides:

* **Flow directions:** 1 m, 8-bit, ESRI D8 encoding. They cover England (BNG
  80,000–655,645 E, 5,000–665,000 N).
* **Flow accumulation:** a 16-bit grid that **saturates at 65,535 cells
  (6.6 ha)**. It shows overland flow paths but cannot measure catchments, so
  only the direction grid is used here.
* **Request size:** at most 15,000 × 4,100 pixels per request.
* **Licence:** "© Environment Agency copyright and/or database right. All rights
  reserved". This is not the Open Government Licence. No fetched or derived
  rasters or polygons are committed here. Publishing watersheds derived from
  this grid would need the EA's permission.

## Experiment

[`scripts/compare_lidar.py`](../scripts/compare_lidar.py) traces each test site's
watershed on the 1 m grid. It uses every 1 m cell inside the site polygon, a
window around the 50 m watershed with a 500 m margin, and the same
upstream-search kernel as the pipeline. It then compares the result with the
published 50 m watershed. The six test sites are small SSSIs in contrasting
terrain. The whole experiment cost **6 requests**.

| Site (terrain) | 50 m km² | 1 m km² | IoU | only in 50 m km² | only in 1 m km² |
|---|---|---|---|---|---|
| Blea Tarn (Lake District fell) | 1.175 | 1.171 | 0.92 | 0.051 | 0.047 |
| Waterfall Meadows (Peak District) | 1.823 | 1.519 | 0.82 | 0.316 | 0.012 |
| Blackslade Mire (Dartmoor) | 1.209 | 1.200 | 0.96 | 0.032 | 0.023 |
| Draycote Meadows (Warwickshire clay) | 1.525 | 1.435 | 0.80 | 0.212 | 0.122 |
| Paines Cross Meadow (Weald) | 1.223 | 1.232 | 0.93 | 0.041 | 0.050 |
| Buxton Heath (flat Norfolk) | 1.241 | 1.345 | 0.88 | 0.033 | 0.136 |

None of the 1 m watersheds reached the edge of its window, so none were
truncated, and no cell was no-data.

**Findings**

* **Terrain with clear divides** (Blea Tarn, Blackslade Mire, Paines Cross Meadow in the Weald):
  the 50 m watershed is essentially right. The differences (IoU 0.92–0.96) are
  about what the 50 m pixelation alone produces, a band about half a cell wide
  along the boundary. The 1 m boundary is smoother and better placed, but the
  area changes by less than 1%.
* **Waterfall Meadows:** 1 m drops a 0.3 km² (17%) strip on the east. At 50 m,
  a stream that the 1 m grid routes just past the site's edge was attributed to
  the site. This is the kind of genuine error 1 m fixes: whether a passing
  channel enters a small site depends on detail well below 50 m.
* **Lowland farmland** (Draycote Meadows, Buxton Heath): differences of 8–20% of
  the area. The 1 m divides follow roads, embankments, hedge banks and field
  drains, which 50 m cannot see. Some of that is real. However, a 1 m DTM also
  turns roads and railways into barriers wherever culverts and bridges are not
  represented. Without field knowledge of the culverts, the 1 m answer is not
  necessarily the more correct one in these landscapes.
* **No independent truth was available** for such small catchments. The NRFA
  gauges used to validate the 50 m model drain hundreds to thousands of km². So
  these results measure **disagreement, not error**, except where a map makes
  the cause obvious.

## Where it would matter

| Watershed size | Sites | Median share of area within ½ cell (25 m) of the 50 m boundary |
|---|---|---|
| ≤ 10 km² | 3,058 | 19% |
| all | 4,549 | 11% |
| > 100 km² | 800 | 0.8% |

About half of all sites (2,191) have watersheds of 2 km² or less: small SSSIs on
hilltops, valley sides and headwaters. These are where 1 m would change the
answer, typically by 5–20% of the area, with a few larger errors like Waterfall
Meadows. For the large river and coastal catchments of most SACs, SPAs and Ramsar
sites, 1 m would change nothing material. Their main uncertainties lie
elsewhere: groundwater, artificial drainage and the estuary and marine rules.

The site polygons themselves are digitised at roughly 1:10,000, an accuracy of
several metres. So a 1 m trace from "every cell inside the polygon" is
sensitive to the drawn boundary. A site edge drawn along a stream can capture,
or miss, the whole stream. A robust 1 m method would need a rule like the
pipeline's clip filter (step 4), tuned for 1 m.

## Feasibility

| Option | Area | Requests (max-size windows) |
|---|---|---|
| All of England at 1 m | ~130,000 km² | ~2,200 |
| Refine only watersheds ≤ 10 km² | ~22,700 km² of windows | ~380 tiled, or ~3,600 per site |
| Refine only watersheds ≤ 5 km² | ~14,200 km² | ~240 tiled |

A full 1 m run is out of the question on a service the EA has asked not to
load. Refining only the small watersheds, with each window traced at 1 m inside
the 50 m model, is technically simple: this branch already does it per site. It
would still mean a few hundred large requests, which should only be made with
the EA's agreement and spread over days.

A better route, if 1 m is wanted at scale, is the EA's **LIDAR Composite DTM
(1 m)**. It is published as open data under the Open Government Licence on the
Defra Data Services Platform as downloadable tiles. Flow directions could be
derived locally with the existing numba kernels, after hydrological
conditioning, which a 1 m DTM needs in order to breach roads and embankments at
known culverts and watercourses. Taking that route:

* the outputs could be published under OGL;
* it avoids loading the private service;
* it gives control over the culvert and bridge handling that the lowland cases
  above show is the real issue.

## Recommendation

* Keep 50 m for the published watersheds of large sites.
* If greater precision is wanted, refine only watersheds ≤ 5–10 km², preferably
  from the OGL LIDAR Composite DTM. Burn OS Open Rivers into it and breach
  linear embankments where watercourses cross them.
* Validate against a set of small catchments with known boundaries before
  replacing any published output.

## Reproducing

```bash
export EA_OVERLAND_FLOW_URL=...   # the Overland_Flow_Products services folder (shared privately; never commit)
python scripts/compare_lidar.py work --max-requests 8
```

Results and the comparison polygons are written to `work/lidar/`, which is
git-ignored. They must not be committed.

## Prototype: shared units and 1 m bands

[`lidar_bands.py`](../src/protected_area_watersheds/lidar_bands.py) and
[`scripts/prototype_bands.py`](../scripts/prototype_bands.py) implement the
"50 m interiors, 1 m edges" idea with drainage units shared between sites.

**Shared units.** At 50 m, every cell is labelled with the *signature* of its
flow path: the set of protected sites it passes through, stored as a 64-bit
mask. Cells with equal signatures form a drainage unit. A site's watershed is
the union of the units whose signature includes it. So nested sites (Ramsar,
SPA and SSSI over the same moss) and neighbouring sites share both units and
divides, and every divide is refined once for all of them.

**Bands.** Only the 1 m cells within a band either side of a divide between
units are relabelled from 1 m flow directions. Each band cell follows its
1 m path until it leaves the band. It then takes the 50 m signature of the
cell it reaches, plus any sites it passed at 1 m.

**Leak check.** Water can change unit only by crossing a band. So a cell
just outside the band whose 1 m flow enters a band cell with a different
signature shows that the 50 m interior there drains elsewhere. Typical causes
are a stream that passes beside a site at 1 m, or a road diverting flow. The
1 m area upstream of such a cell is added to the refined area, and the
labelling repeats until nothing leaks. On a synthetic grid
(`test_band_refinement_reproduces_full_fine_labelling`) the result is
identical to a full fine-grid labelling.

### Test window: Leighton Moss and Silverdale, Lancashire

The window is 10 × 8 km and holds 27 sites (after dissolving) in limestone
hills, mosses and saltmarsh edges. 19 of them have watersheds wholly inside
it, including the Leighton Moss Ramsar site, SPA and SSSI. The whole window
was fetched at 1 m in **2 requests**, so the band method could be checked
against a full 1 m labelling. The band method itself used only the 1 m cells
recorded as read.

| Band either side of divides | 100 m | 250 m |
|---|---|---|
| Band, as % of window | 30% | 47% |
| 1 m data actually read (band, its rim, leak expansions) | 33% | 48% |
| Leak expansions | 2.4 km², 8 rounds | 0.65 km², 9 rounds |
| Cells differing from full 1 m, for the 19 sites | **0** | **0** |
| Band area, shared units | 24 km² | 37 km² |
| Band area if each site were refined separately | 44 km² | 83 km² |
| 250 m tiles touched (of 1,280) | 622 | 738 |
| 1 km tiles touched (of 80) | 58 | 60 |
| Labelling time | 7 s | 10 s |

* **The band method is exact.** All 19 watersheds match the full 1 m result
  cell for cell. A narrower band reads less data but needs more leak
  expansion. At 100 m, expansions added 2.4 km², about 3% of the window.
* **Sharing halves the work** here: 24 km² of band instead of 44 km² at 100 m,
  and 37 km² instead of 83 km² at 250 m. The 49 units serve all 27 sites.
  Across all of England the published watersheds have about 8× more boundary
  than there are distinct divides, so the saving grows with site density and
  nesting.
* **Data saving depends on how densely the land is divided.** This window is
  one of the most site-dense in England: 27 sites in 80 km², so a third of it
  lies near some divide. Across England, a 100 m band covers about 8% of the
  land. The saving also depends on fetch granularity. With 1 km tiles, most
  tiles still contain some band (58 of 80). With 250 m tiles, under half do.
  Against the EA server this is the trade-off noted above: fewer pixels, but
  many more requests.

What 1 m changed for these sites:

| Site | 50 m km² | 1 m km² |
|---|---|---|
| Leighton Moss (Ramsar, SPA, SSSI) | 9.77 | 9.84 |
| Hawes Water SSSI | 9.35 | 10.44 |
| Coldwell Farm Pasture SSSI | 6.91 | 8.31 |
| Hale Moss Caves SSSI | 3.21 | 3.31 |
| Arnside Knott SSSI | 1.76 | 1.71 |
| Gait Barrows SSSI | 1.39 | 1.35 |
| Far Arnside SSSI | 0.28 | 0.03 |
| Jack Scout SSSI | 0.34 | 0.27 |

Large watersheds change by under 1%, as expected. On the low, karstic ground
around Hawes Water and Coldwell Farm, 1 m adds 12–20%. Small coastal sites can
change by a large factor: Far Arnside's 50 m watershed includes land that, at
1 m, runs past the site to the shore. (Limestone here also drains
underground, which neither resolution represents.)

### Towards production

* Process England in windows with overlapping margins. Signatures need ≤ 64
  sites per window, or a table of site sets instead of a bitmask.
* Cache signatures and band labels per window, keyed by the 50 m model
  version and the site list. Adding a site changes only the units its seeds
  split, so only their divides need refining.
* Fetch 1 m data only for the band, its one-cell rim and leak expansions.
  This suits tiled local data (the OGL LIDAR Composite DTM) far better than
  the request-limited EA service.
* Treat a site's own boundary and low-relief divides as the first priority,
  since that is where the differences above arise.

## The same prototype from the OGL LIDAR Composite DTM

[`lidar_dtm.py`](../src/protected_area_watersheds/lidar_dtm.py) derives 1 m flow
directions from the EA's
[LIDAR Composite DTM 2022 (1 m)](https://environment.data.gov.uk/dataset/13787b9a-26a4-4775-8523-806d13af58fc),
which is published under the **Open Government Licence**.
[`scripts/compare_dtm_flow.py`](../scripts/compare_dtm_flow.py) runs the band
prototype on the result and compares it with the EA flow direction grid in the
same Leighton Moss window.

### Access

The DTM's public WCS rate-limits this cloud environment's shared address after
a few requests ("too many requests", even after minutes of back-off). The EA
survey download service works well instead. It offers the same search the
download page uses (`/tiles/collections/survey/search`, with a WGS84 polygon)
and 5 km GeoTIFF tiles. The window needed **6 tiles**, 25–55 MB each as zip
files, in 7 requests made 30 s apart. One tile returned 404 at first ("may
take a couple of minutes while the data is prepared") and succeeded on retry.

### Hydrological pre-processing

1. **No-data:** enclosed holes are filled with their rim minimum. No-data at
   the window edge stays an outlet.
2. **Coast:** ground at or below mean high water (4 m OD here) that is
   connected to the window edge through such ground becomes sea, i.e. an
   outlet. Land behind sea walls is kept. The EA grid is masked the same way:
   it has no direction for 29.6% of this window (Morecambe Bay); the DTM after
   this step has none for 27.5%.
3. **Stream burning:** OS Open Rivers (canals excluded) is lowered by 5 m, on
   a 1 m line drawn through every cell it touches. This carries mapped rivers
   through bridges and culverts.
4. **Breaching:** a single fill finds the depressions; 37,000 of them are at
   least 5 cm deep. From the lowest cell of each, a least-cost (Dijkstra)
   search can cross the depression floor freely. It cuts through at most
   30 cells, at most 3 m above the pit, to lower ground; 92% of the
   depressions were breached. Shallower pits (about 1.1 million, mostly survey
   noise) are left to the fill.
5. **Fill and route:** the same Priority-Flood as the 50 m pipeline, then
   steepest-descent D8.

Conditioning the 80 million cells took 45–60 s.
`test_dtm_breaching_cuts_thin_embankment_instead_of_distant_spill` checks that
breaching opens a thin embankment that filling would overflow far away.

### Results

| Conditioning | Same D8 direction as EA grid | Median site IoU vs EA grid | Area-weighted IoU | 1 m data read by band method |
|---|---|---|---|---|
| fill only | 79.9% | 0.998 | 0.57 | 45% |
| + burn OS Open Rivers | 85.5% | 0.998 | 0.76 | 35% |
| + breach | 84.7% | 0.984 | 0.75 | 35% |
| + coast (full pre-processing) | 84.9% | 0.984 | 0.75 | 34% |
| *50 m published watersheds* | – | *0.859* | *0.87* | – |

The band method reproduced the full 1 m labelling exactly (0 differing cells
for the 19 sites) with every variant.

| Site | EA grid km² | DTM, full pre-processing km² | IoU |
|---|---|---|---|
| Leighton Moss (Ramsar, SPA, SSSI) | 9.84 | 5.96 | 0.59 |
| Hawes Water SSSI | 10.44 | 12.39 | 0.82 |
| Coldwell Farm Pasture SSSI | 8.31 | 8.18 | 0.98 |
| Hale Moss Caves SSSI | 3.31 | 3.20 | 0.96 |
| Jack Scout SSSI (coast) | 0.27 | 0.27 | 0.98 |
| 12 other SSSIs | | | 0.95–1.00 |

* **Over most ground the DTM route reproduces the EA product.** For 14 of the
  17 distinct watersheds the IoU is 0.95–1.00, so the EA grid is evidently
  derived from the same DTM.
* **Stream burning is essential.** Without it, a valley-floor road or field
  bank diverts whole sub-catchments: Hale Moss Caves fell to IoU 0.26 and
  Coldwell Farm Pasture to 0.64.
* **The coast step matters for shore sites.** Jack Scout rose from 0.79 to
  0.98.
* **Breaching changed little here.** The important crossings are on mapped
  rivers, which burning already opens.
* **One disagreement remains, and it is about culverts.** The EA grid drains
  the Hawes Water valley (about 4 km² around E347500 N476400) south into
  Leighton Moss. Its flow path crosses a ridge 4.3 m above the valley floor
  at E347642 N475349, beside Silverdale station: almost certainly the railway
  embankment, with a culvert under it. No OS Open Rivers watercourse is mapped
  there. The DTM therefore spills the valley north-west, along the railway, to
  Silverdale Moss. Even allowing 5 m-deep breaches gives the same answer,
  because the north-western route is the cheaper cut. The EA product
  evidently encodes culverts or drains that the open data lack. Here it is
  probably right, though that needs local confirmation.

### Recommendation for a full run

**Use the OGL LIDAR Composite DTM with the full pre-processing, inside the
shared-unit band framework, and add culvert data where it can be licensed.**

| | EA flow direction grid | OGL DTM + pre-processing |
|---|---|---|
| Licence | All rights reserved: outputs cannot be published without EA permission | OGL: outputs can be published, like the existing ones |
| Access | Private endpoint, low capacity, must not be loaded | Public tile download (5 km tiles, ~5,300 for England); bulk extracts can also be requested offline from the EA |
| Culverts and drains | Included (better in drained lowlands, e.g. Leighton Moss) | Only OS Open Rivers crossings; unmapped culverts need extra data |
| Control and reproducibility | Method undocumented, fixed | Every step in this repository and tunable; reproducible from open data |
| Agreement | Reference | Median IoU 0.98; 14 of 17 watersheds ≥ 0.95 |
| Compute | None | About 1 min per 80 km² window on one core; about 1,700 windows for England, so roughly 10 h on 4 cores |

For the full run:

1. Download each 5 km tile once (politely, cached), or ask the EA for a bulk
   extract. Because a 5 km tile almost always contains some divide, the band
   method saves computation and storage rather than downloads.
2. Condition overlapping windows with a margin, for example 1 km, so that
   depressions and breaches are not cut at window edges. Keep the 50 m model
   for connections between windows, which the band method already relies on.
3. Add culverts at least where flow crosses railway and road embankments in
   low-lying land. Two sources are plausible: the EA's Detailed River Network,
   if its licence allows publication, or OpenStreetMap culverts (ODbL, which
   would add attribution and share-alike conditions). The EA flow grid could
   also be used **as a check**, without publishing anything derived from it:
   where the two disagree by more than a threshold, the site is flagged for
   review. At Leighton Moss that would have flagged exactly the culvert above.
   The comparison of culvert sources below found OSM the better choice: its
   culverts fix Leighton Moss.
4. Refine first the small and lowland sites, where 1 m changes the answer.
   Large catchments can stay at 50 m with refined edges.

## Culvert coverage: EA data versus OpenStreetMap

The test above showed that the DTM route needs culverts. This section compares
the two candidate sources.

### Sources

- **EA Detailed River Network (DRN).** The DRN itself is licensed, not open
  data, and the EA is replacing it with OS MasterMap Water Network. It cannot
  be tested or published here. Its open counterpart is **EA River Obstacles**
  (OGL; © Environment Agency copyright and/or database right 2021). That is
  the EA's obstacle inventory, compiled from OS maps and the DRN and maintained
  with the Rivers Trust. It records culverts as points, but only those catalogued as
  obstacles to fish, not every culvert in the DRN. It is used here as the EA
  source.
- **OpenStreetMap** (ODbL; © OpenStreetMap contributors). These are waterways
  tagged `tunnel=culvert` (or `yes`/`flooded`), mapped as lines through the
  structure. OSM's own servers (Overpass, Geofabrik) dropped every connection
  from this environment. The same data was therefore read from the
  [Overture Maps](https://overturemaps.org/) release on AWS, which keeps
  OSM's original tags (release 2026-11-18.0). Roads and railways, with their
  bridge flags, came from the same release.

Code: `protected_area_watersheds.culverts` (fetching and burning) and
`scripts/compare_culverts.py`.

### Coverage in five contrasting windows (each 10 × 8 km)

"Crossings" are points where an OS Open Rivers watercourse (canals excluded)
crosses a road or railway not flagged as a bridge. Each must carry the water
through a culvert, or under an unmapped bridge. A crossing counts as covered
when a source has a culvert within 30 m. Open Rivers omits most field drains,
so these crossings understate the culverts that matter.

| Window | River Obstacles culverts /km² | OSM culverts /km² | River Obstacles points with an OSM culvert within 30 m | Crossings | Covered by River Obstacles | Covered by OSM | Covered by either |
|---|---|---|---|---|---|---|---|
| Leighton Moss (limestone coast) | 0.17 | 0.76 | 36% | 21 | 24% | 29% | 48% |
| Somerset Levels (drained peat) | 0.10 | 0.33 | 12% | 15 | 33% | 27% | 53% |
| Fens, Woodwalton (drained fen) | 0.19 | 1.38 | 7% | 24 | 50% | 4% | 50% |
| Manchester (urban) | 0.56 | 1.21 | 82% | 97 | 40% | 86% | 90% |
| Dark Peak (upland) | 0.11 | 0.33 | 44% | 4 | 25% | 50% | 75% |

- **Count:** OSM has 2 to 7 times as many culverts as River Obstacles in every
  window.
- **Overlap:** the two sources overlap little. Outside Manchester, only 7–44%
  of River Obstacles culverts have an OSM culvert within 30 m, so each source
  holds culverts the other lacks.
- **Where OSM wins:** where mappers have been thorough, OSM is much better.
  In Manchester it covers 86% of crossings against 40%. It is also better in
  the uplands.
- **Where River Obstacles wins:** in the drained lowlands River Obstacles
  covers the main-river crossings better. In the Fens it covers 50% against
  4%, because OSM's Fenland culverts are almost all on field drains and
  ditches. Those culverts still matter at 1 m, but they don't show in this
  measure.
- **Together** the two cover about half of the rural crossings, so many
  culverts are missing from both. Some of these crossings are bridges that
  aren't flagged.

### Effect on the DTM watersheds (Leighton Moss window)

The fully pre-processed DTM was conditioned again with culverts opened first.
OSM lines are lowered to the lower of their two ends. Each River Obstacles
point opens a 15 m-radius pass to the lowest ground around it. The results
were compared with the EA flow grid as before.

| Variant | Same direction as EA grid | Median IoU | Area-weighted IoU | Leighton Moss km² (EA 9.84) | Hawes Water SSSI km² (EA 10.44) |
|---|---|---|---|---|---|
| Full pre-processing, no culverts | 84.9% | 0.984 | 0.754 | 5.96 | 12.39 |
| + River Obstacles culverts | 84.9% | 0.984 | 0.754 | 5.96 | 12.39 |
| + OSM culverts | 85.1% | 0.987 | **0.984** | **9.96** | **10.31** |
| + both | 85.1% | 0.987 | 0.984 | 9.96 | 10.31 |
| 50 m published | — | 0.859 | 0.870 | 9.77 | 9.35 |

- OSM has the culvert under the railway at Silverdale station, 2 m from where
  the EA grid crosses the embankment. With it opened, Leighton Moss (SPA,
  Ramsar and SSSI) goes from IoU 0.59 to 0.985, and Hawes Water from 0.82 to
  0.99.
- River Obstacles' nearest culvert is 1.1 km away, and its 14 culverts in the
  window change no watershed.
- Every watershed in the window now agrees with the EA grid at IoU ≥ 0.95.
- OSM tags the railway there as a bridge. A crossing that OSM marks as a
  bridge also needs opening, so bridges should be burned too (see
  "Recommendation" below).

### Recommendation

**Use OpenStreetMap culverts as the primary source, and add EA River Obstacles
culverts as well.** OSM has several times the culverts, and it was the source
that fixed the watershed which mattered here. River Obstacles is cheap to add,
does no harm in this test, and fills gaps on the main rivers of the drained
lowlands. The DRN itself isn't needed for this, and couldn't be published
from anyway.

For a full run:

1. **Get OSM data as one England extract.** Use a Geofabrik `.osm.pbf` or
   Overture, not per-window API calls. Fetch River Obstacles once for England
   (about 1,000 records per request).
2. **Burn bridges as well as culverts.** Use OSM road and rail bridges over
   watercourses, and pass the watercourse under the deck the same way.
3. **Accept that both sources are incomplete,** especially for field drains
   under farm tracks. Keep the EA grid as a private check: where it and the
   DTM disagree on a site, flag the site for review.
4. **Licence.** OSM data is under the ODbL. Watersheds produced *using* OSM
   culverts are most likely a "Produced Work": they need the attribution
   "© OpenStreetMap contributors", and share-alike would apply only to any
   database of culverts that is published. Check the OSM Foundation's
   Produced Work and substantiality guidelines before publishing. River
   Obstacles needs only the OGL attribution above.

## Full run for England, Wales and Scotland

The full run used the OGL LIDAR Composite DTM with the band and shared-unit method,
OpenStreetMap culverts and bridges, and River Obstacles culverts, as recommended above.
The method, settings and timings are in the README (method, step 9). What the
prototypes did not anticipate:

* **Seams between tiles.** Each 5 km tile takes its margin from the 50 m answer, so where
  1 m moves a divide across a tile edge the neighbour disagrees. Stitching passes reprocess
  those tiles with margins from the assembled 1 m answer. Seams fell from 1,248 sites
  (pass 1) to 693 (pass 3), then only slowly. Some tiles passed a change back and forth
  between passes; repeated margins are now replaced by the union of all margins tried.
* **Riverside sites.** Most slow seams came from rivers. At 1 m a river enters a site only
  if its mapped channel runs inside the polygon; at 50 m, a river cell overlapping the site
  was enough. Offham Marshes SSSI, beside the tidal Ouse (16–23 m outside the polygon),
  falls from 428 km² to 2 km², and the change could only travel upstream one tile per pass.
  A *rebase* step re-traced each site's 50 m watershed from the 1 m answer in its own
  tiles, which changed 634 watersheds (409 smaller, 225 larger) in one step.
* **Stopping.** After the rebase and three more passes, seams still affected 521 sites,
  falling by about 10 a pass, so the last pass was stopped early. Watersheds with long
  seams (88 at that point) kept a 50 m boundary; 378 kept short seams, median 54 m.
* **Reseat.** The estuary and marine rule was later replaced (README, steps 7–8), which
  changed 547 50 m watersheds. A *reseat* step swapped them in and redrew only the 2,629
  windows where a changed boundary moved, in one pass of 4.4 hours. Without further
  stitching, 250 watersheds (115 of them over 1,000 km²) then kept a 50 m boundary.
* **Exact joins.** Mapping the worst seams showed two faults besides small mismatches:
  phantom areas kept alive by neighbouring windows' margins (Aldwincle Marsh SSSI had
  65 km² though its 50 m base and its own tile gave 0.06 km²), and catchments growing or
  shrinking only one tile per pass. Labelling each window from full 1 m paths and joining
  the windows through the cells where paths leave them removes both: on Aldwincle Marsh,
  Wareham Common and Baston Fen it left no seams. Over England, three passes cut the
  watersheds with seams from 566 to 107, leaving 193 at 50 m, most of them estuary and
  coastal sites, where 1 m terrain routing across tidal flats disagreed with the
  freshwater-route rule. A follow-up pass gave tidal and sea cells the freshwater-route
  answer inside relabelled windows and re-traced the 50 m base of inland catchments that
  shrank or grew at 1 m (for example Upper Wye Gorge SSSI 110 → 10 km², Witton Lime Beds
  SSSI 59 → 123 km²). That left 89 at 50 m, 67 of them over 1,000 km² and mostly large
  estuary basins, and 196 with short seams, median 50 m.
* **Wales, Scotland and gaps.** Mapping the straight edges that remained showed about
  7,300 km of boundary running along 50 m cells where there was no 1 m data (Welsh and
  Scottish land, and gaps in the EA Composite) and about 1,900 km inside tiles. The Welsh
  Government LiDAR DTM, the Scottish Public Sector LiDAR DTM and the EA's National LIDAR
  Programme and survey DTMs now fill those, read in that order after the Composite. A
  coverage pass (712 windows) and catch-up passes (282, 152, 94 and 67 windows, the last
  two after adding 180 interior windows the new data covers) cut the no-data edges to
  about 7 km.
* **Gap ends.** That run first came out worse for the Tweed and Solway: their 1 m
  watersheds were 8–9% smaller than at 50 m. Whole tiles of the Teviot valley were
  missing because Priority-Flood drains each cell to the edge of the data, so a path
  that reached a hole in the patchy Scottish survey stopped there and counted as leaving
  every catchment. A path stopping at a survey gap now takes the 50 m answer of the cell
  where it stops. A scan of all 34,303 site-window labellings found 799 windows where the
  old rule had removed land (about 5,800 km² in all, largest in the Solway, Tweed and
  Northumberland basins); relabelling them (4.9 hours) and one catch-up pass brought the
  Tweed sites back to 1 m. Where the survey has holes, boundaries now follow the 50 m
  cells through them: about a quarter of the Tweed basin's boundary.
* **Layers after the coverage run.** 4,446 of 4,549 watersheds have 1 m boundaries; 97 keep 50 m because
  of long seams (95 of the 103 without 1 m are over 10 km², 64 over 1,000 km²) and 224
  keep short seams, median 50 m, 51 km in all. Compared with the England-only run, the
  Severn Estuary, Wye Valley, Solent & Dorset Coast and Tweed sites gained 1 m
  boundaries, while 18 lost them, among them the Solway Firth SPA, the Taw-Torridge
  sites and Somerset Levels moors, whose new 1 m answers still break along tile edges.
  The wider coverage came at about 22 hours of labelling, 8,300 tile downloads and 20
  hours of joining.
* **Roads, culverts and crossings.** A check of those layers against OpenStreetMap roads,
  railways and waterways found 160 places where a mapped stream flowing towards a site met
  a road or railway and the 1 m boundary stopped there, 102 of them with no culvert or
  bridge mapped. Every unmapped stream crossing of a road, track or railway (108,618 in
  England, 6,802 across the Scottish border area) is now opened as a culvert unless an OSM
  bridge or culvert, or a River Obstacles culvert, is mapped within 20 m, and mapped
  culverts are burned along their whole length and 10 m beyond each end, 0.5 m below the
  lowest ground within 5 m. Relabelling every window near a culvert or crossing (1,538,
  then 31) and the windows still drawn by the band method (1,567, then 137) cut the
  inflow crossings where a boundary stops from 160 to 120 and those with no culvert
  mapped from 102 to 88 (86 watersheds, 68 km²). Of those 88, 79 are streams that run
  beside a road within about 15 m rather than under it, often in a roadside ditch, where
  a culvert cannot help.
* **Three faults found in checking.** Checking the layers of these passes against the published ones showed:
  1. *Empty joins.* A window whose join gave a site no 1 m cells wrote nothing, so
     assembly kept the site's 50 m area there: 538 window-site pairs in 187 sites, almost
     all truly empty. Keeping empty results cut the seam fallbacks from 82 to 28.
  2. *Sea ends and routed water.* 1 m paths that end at the open sea, or at a tidal
     channel the 50 m sea rule classes as sea (the Ribble through Preston), counted as
     reaching no site, so Ribble & Alt Estuaries SPA had lost 868 km² and Polruan to
     Polperro SAC about 90 km² of the upper Fowey. Such paths now take the membership of
     their 50 m freshwater route; 688 coastal windows, then 844 windows whose membership
     changed (385 sites), were relabelled. That water is a route only, and assembly
     leaves it out of the drawn watershed, which also removed long seams across estuaries
     (Greater Wash 57 km of seams to 47 m).
  3. *Dense urban blocks.* Kerbs and buildings break the 1 m divide into street blocks
     that drain to gullies and sewers. A block the 1 m model cuts off is added back if at
     least 80% of its edge borders the watershed, it is at least 2,500 m² and the OSM road
     density over it is at least 15 km per km²: 13.2 km² in 164 watersheds, median
     0.02 km², the largest 6 km² of Farnborough and Aldershot (Thames Basin Heaths SPA).
* **Final layers.** 4,518 of 4,549 watersheds have 1 m boundaries. 25 keep 50 m because
  of long seams and 6 lie outside the LIDAR or are only the site itself. Over 1,000 km²,
  only 6 lack 1 m boundaries (64 before), three offshore sites with no land watershed
  and the three Broads sites; the rest are mostly fens and levels with pumped drainage.
  195 watersheds keep short seams, 294 pieces, median 20 m, 24 km in all. Ribble & Alt
  Estuaries (2,488 km²), Liverpool Bay (16,521 km²) and the Greater Wash (46,357 km²)
  now have 1 m boundaries. Some large changes follow the river rule without the phantom
  area that seams had kept, for example Wytham Woods SSSI (1,710 km², the Evenlode no
  longer included). Pumped levels such as Westhay Heath (241 → 77 km²) and Byton and
  Combe Moors (83 → 4.5 km²) remain uncertain. These passes took about 25 hours of
  labelling, about 14,000 tile downloads in all and about 38 hours of joining.
* **Leighton Moss** comes out at 12.7 km², against 9.8 km² on the EA flow grid: the
  reedbed is pumped and sluiced, which neither the DTM nor the open culvert data describe.
  Hawes Water SSSI (10.3 km² against the EA grid's 10.4 km²) and the other test sites
  matched as in the prototype.

If the river rule should be different (for example counting a channel within 25 m of the
site edge), only the affected sites' own tiles and one redraw pass need rerunning.

## OpenStreetMap ditches and drains at road-limited boundaries

Before carving ditches and drains into the DTM, a check asked whether OSM `waterway=ditch`
and `waterway=drain` lines cross the published boundaries where they follow a road. It
used the road check of the published layers: 1,516 cut-off areas (counted once per layer)
whose boundary with a watershed runs within 15 m of an OSM road or railway. Of these,
244 have a mapped waterway flowing into the watershed across the road stretch, 418 have
one crossing with unclear direction, and 854 follow a rural road with no waterway mapped.

* **Ditches and drains already made up much of the first group.** The road check counted
  every OSM waterway, so 103 of the 244 cut-off areas where water flows in across the road
  stretch are crossed only by a ditch or drain. No area is crossed by both a ditch and a
  stream. These are 56 distinct areas, 185 km² in all, cut off from 71 site watersheds
  (62 of them over 10 km²). 22 areas are over 1 km² and 17 under 0.1 km².
* **They run beside the road, not under it.** In 99 of the 103 the ditch crosses the
  divide alongside the road without crossing it within 25 m, so the crossing culverts
  (which already include ditches and drains) cannot reach them. Burning ditches and
  drains along their length would.
* **None in the other groups.** Ditches cross the boundary in 118 of the areas where the
  direction is unclear, but never flowing in, and no ditch crosses a boundary that
  follows a rural road with no waterway mapped.
* **Largest areas:**
  * Gibraltar Point, 36.9 km² across its SPA, Ramsar and SSSI;
  * Misson Training Area and Hatfield Chase Ditches SSSIs, 17.3 km²;
  * Shippea Hill SSSI, 13.4 km²;
  * Holehaven Creek SSSI, 10.2 km²;
  * Ouse Washes, 8.4 km² across all four layers;
  * the Somerset Levels and the North Somerset moors, 5–7 km² each.

  The 35 km² attributed to Cromford Canal SSSI (watershed 7.6 km²) comes from canal
  feeders and should not be reconnected.

### Would carving ditches change the watersheds of ditch-rich sites?

A test redrew ten watersheds of sites with dense OSM ditch networks (2–8 km of ditch and drain
per km² of watershed) twice with the published 1 m method: once as published, and once
with every OSM ditch and drain lowered into the DTM first, by 1 m and then by 0.5 m.
The script is [`scripts/experiments/ditch_carve_test.py`](../scripts/experiments/ditch_carve_test.py).
Each site was run as one region covering its watershed plus 750 m. Paths reaching the
edge of the region, a survey gap or 50 m water take the published membership there. The
as-published rerun matched the published watershed closely for seven sites
(intersection over union 0.86–1.00), but not for three (Leven Canal 0.71, Woodwalton Fen
0.55, Shippea Hill 0.04), so their changes below are only indicative.

| Site | Published km² | Rerun km² | 1 m carve: gained / lost km² | 0.5 m carve: gained / lost km² |
|---|---|---|---|---|
| Kenn Church, Kenn Pier & Yew Tree Farm SSSI | 43.2 | 43.3 | 1.2 / **29.9** | 0.5 / **29.9** |
| Puxton Moor SSSI | 32.0 | 32.0 | 2.4 / 0.5 | 2.4 / 0.5 |
| Strensall Common SAC | 17.8 | 17.8 | 0.4 / 0.3 | 0.4 / 0.3 |
| Stow-cum-Quy Fen SSSI | 8.1 | 8.1 | 0.3 / 0.0 | 0.3 / 0.0 |
| Adventurers' Land SSSI | 4.2 | 4.9 | 0.3 / 0.0 | 0.1 / 0.0 |
| Gordano Valley SSSI | 6.8 | 6.9 | 0.1 / 0 | 0.1 / 0 |
| Sizewell Marshes SSSI | 13.2 | 13.5 | 0 / 0.0 | 0 / 0.0 |
| Leven Canal SSSI | 27.6 | 19.6 | 2.0 / 0 | 0.0 / 0.0 |
| Woodwalton Fen SSSI | 33.6 | 18.6 | 0.1 / 0.0 | 1.8 / 0.0 |
| Shippea Hill SSSI | 35.6 | 4.0 | 5.3 / 0.4 | 3.9 / 0.9 |

* **Kenn Church loses two-thirds of its watershed.** On the North Somerset Levels, carving
  the rhynes diverts one 29.5 km² block, the moors and hill slopes around Nailsea and
  Backwell, to another outfall. The change is the same at 1 m and 0.5 m, so one link
  in the ditch network decides it, not how deep the ditches are cut. Neighbouring Puxton
  Moor gains 2.4 km².
* **Elsewhere the changes are a few per cent.** Most are gains, where a ditch carries
  water across a low divide into the site. On Strensall Common, gains and losses balance.
* **Depth matters on the flattest fens.** Adventurers' Land, Leven Canal and Woodwalton
  Fen change differently at the two depths, which shows the result is sensitive there.

Carving therefore helps where a ditch carries water across a road or low divide. In
interconnected drainage on levels and fens, it can move whole blocks between outfalls
in ways that depend on single ditch links, and on sluices and pumps the data do not
describe. The carve here lowers every ditch cell by the same depth and ignores the
direction OSM records for each ditch. A safer version would lower ditches progressively
along their mapped direction, and only where they cross a divide near a road.

### A safer carve: only roadside boundary crossings, sloped along the mapped direction

The second test carved only ditches and drains that cross the published boundary within
15 m of a road or railway. Each was carved from 60 m upstream to 150 m downstream of the
crossing, sloping down along the direction mapped in OSM (from 0.3 m below the lowest
ground at its upstream end, falling 2 mm per m). The script is
[`scripts/experiments/ditch_carve_safe_test.py`](../scripts/experiments/ditch_carve_safe_test.py).
It ran on the same ten sites and on the 22 largest roadside areas cut off where a ditch
flows in, each run as a region covering the area plus 1.5 km.

**On the ten ditch-rich sites, nothing moves between outfalls.** Kenn Church now loses
0.5 km² (net −0.47 km², −1%) instead of 29.9 km². Puxton Moor gains 0.9 km² (+2.4%) and
Adventurers' Land 0.1 km². The rest change by under 0.03 km²; four have no qualifying
crossing at all.

**But it reconnects little of the roadside cut-off land: about 3.5 km² of 185 km².**

| Area cut off from | Area km² | Reconnected km² |
|---|---|---|
| Lugg and Hampton Meadows SSSI | 2.2 | 1.5 |
| Bridgwater Bay SSSI | 1.7 | 1.1 |
| Puxton Moor SSSI | 1.1 | 0.6 |
| Humber Estuary SSSI | 4.0 | 0.2 |
| Ouse Washes (SAC, SPA) | 8.4 | 0.1 |
| Gibraltar Point, Misson Training Area, Shippea Hill, Kenn Church, Tickenham, Southlake Moor and the rest | 160 | under 0.02 each |

Cromford Canal SSSI also gained 0.18 km² from canal feeders, which should not count. In
three areas (Holehaven Creek, Somerset Levels & Moors, part of Ouse Washes), the rerun
already joined the land without carving. Elsewhere the regional rerun reproduced the
published boundary less well (intersection over union 0.44–0.74 for Gibraltar Point,
Misson, Shippea Hill, Severn Estuary SSSI, Potterhanworth Wood and Stallode Wash), so
those results are only indicative. The large areas are cut off at many points along the
divide, not only where a ditch crosses next to a road.

**Carving crossings that flow out also removes land.** About half the qualifying
crossings flow out of the watershed. Carving them took 2.2 km² from Southlake Moor SSSI,
0.8 km² from Severn Estuary SAC, 0.3 km² from each of Humber Estuary SAC and Humber
Estuary SSSI, and 0.2 km² from Tickenham, Nailsea and Kenn Moors. Ouse Washes SAC
gained 2.9 km² outside the target area. These moves follow the mapped ditch direction,
so they may well be right, but they are still changes that need a check.

**Conclusion.** The safer carve avoids the large block moves of carving every ditch, but
it fixes only about 2% of the roadside cut-off land. Most of that land is held back by
something other than a roadside ditch crossing. It does not justify a full rerun on its
own. It could be applied to the few areas where it clearly helps (Lugg and Hampton
Meadows, Bridgwater Bay, Puxton Moor) after those are checked on the ground or against
the EA's flow data.
