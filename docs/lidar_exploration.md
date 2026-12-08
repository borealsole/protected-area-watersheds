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
