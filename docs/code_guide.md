# Code guide

For anyone who changes the code or runs single steps. Every module, class and function has a docstring;
this page shows how the parts fit together.

## Repository

| Path | What it holds |
|---|---|
| `src/protected_area_watersheds/` | the pipeline (a Python package) |
| `outputs/`, `outputs/wales/`, `outputs/scotland/` | the published layers, with `provenance.json` and `LICENCE.md` |
| `web/` | the web map, and `build_site.sh`, which builds it from `outputs/` |
| `tests/` | unit tests on small made-up terrains (`pixi run test`) |
| `scripts/` | the local web map, validation and the tests behind the method ([below](#scripts)) |
| `docs/` | this documentation |
| `pixi.toml`, `pixi.lock`, `pyproject.toml` | the environment, its exact versions, and the package |
| `.github/workflows/pages.yml` | builds and publishes the live map from `main` |

## Modules

```text
workflow ──► cli ► pipeline        50 m watersheds          (method, steps 1–8)
         ├─► refine                1 m boundaries           (step 9)
         ├─► stranded              land cut off             (step 10)
         ├─► floodplain, refine    rivers that flood a site (step 11)
         ├─► publish               final layers
         └─► provenance, check     record and checks
```

| Module | Purpose | Start reading at |
|---|---|---|
| `workflow` | runs every step for one country, and resumes | `steps`, `run` |
| `cli`, `pipeline` | the 50 m stage | `pipeline.run` |
| `regions` | extent and data of each country | `REGIONS` |
| `sources` | addresses, licences and downloads of the open datasets | `REGION_SITE_DATASETS` |
| `sites` | site polygons, and the 50 m cells of a site | `load_sites`, `site_cells` |
| `dem` | OS Terrain 50 as one grid, with rivers cut in | `Grid` |
| `hydrology` | compiled routines: filling, flow directions, upstream search | `upstream_cells` |
| `estuaries`, `marine`, `plume` | water bodies, and where rivers go beyond their mouths | `plume` (module docstring) |
| `watersheds` | traces each site upstream on the 50 m grid | `delineate` |
| `refine` | the 1 m stage | the module docstring, then `exact_window`, `join_exact`, `assemble` |
| `dtm_sources`, `lidar_dtm` | which LIDAR covers a tile; turning terrain into flow directions | `tile_sources`, `condition` |
| `culverts` | culverts, bridges and roads, and opening them in the terrain | `burn_culverts`, `crossing_culverts` |
| `lidar_bands` | labels 1 m cells by the sites that their path meets | `label_paths_core` |
| `stranded` | finds and removes land cut off from its site | `scan`, `prune` |
| `floodplain` | finds the rivers that flood a site from beside it | `find` |
| `publish` | the final layers, their metadata and GeoPackage copies | `write_refined` |
| `provenance`, `check` | the record of a run, and the checks of its layers | `record`, `check_layer` |
| `lidar` | reads the Environment Agency's private flow grid, for `scripts/` only | – |

## Commands

`workflow` runs these. Each takes `--help`, and `--workdir` to say which run it belongs to.

| Command (`python -m protected_area_watersheds…`) | What it does |
|---|---|
| ` ` (no module name) | the 50 m stage. `--no-plume` leaves out all routes through tidal water, `--designations` picks layers |
| `.refine start` | fetches culverts and roads, plans every 1 m tile |
| `.refine exact-run`, then `exact-join` | labels the tiles of the latest plan, then joins them (`--latest`: only that plan's sites) |
| `.refine start-rebase` | traces riverside sites again and plans their tiles |
| `.refine exact-plan` | plans a catch-up round (`--floodplain`: only sites connected in step 11) |
| `.floodplain` | finds the rivers that flood sites (`--table FILE` writes every candidate and why it passed or failed) |
| `.refine exact-floodplain` | adds those rivers' catchments and plans their tiles |
| `.stranded scan`, `.stranded prune` | lists, or removes, land cut off from its site |
| `.refine assemble` | writes the final layers (`--sites sac:UK0030258` updates single rows) |
| `.publish gpkg` | GeoPackage copies (`--zip` for zipped ones) |
| `.publish floodplain-fields` | updates only the three fields of step 11 |
| `.provenance record`, `compare` | records a run; compares two records |
| `.check layers`, `compare` | checks layers; compares two sets |

`refine` has more commands (`run`, `stitch`, `rebase`, `reseat`, `pass`, `exact-followup`, `exact-coverage`,
`exact-index`, `exact-culverts`). They belong to the way England's layers were first made
([history](history.md)), and a new run does not use them.

## Work directory

Everything a run downloads or calculates is kept in its work directory, which git ignores. It can be deleted
once the layers are finished.

| Path | What it holds |
|---|---|
| `region.json` | the country and extent of the run |
| `steps/` | one marker for each finished step (`workflow`) |
| `raw/` | OS Terrain 50, OS Open Rivers, `sites/`, `estuaries/`, `marine/` |
| `d8_*.npy`, `acc_*.npy`, `sea_*.npy` | 50 m flow directions, accumulation and open sea |
| `route_*.npy`, `water_*.npy`, `wb_*.npy`, `wet_*.npy` | 50 m routes through water (step 7) |
| `layers50/` | the 50 m layers |
| `dtm_sources/` | catalogues of the Welsh and Scottish LIDAR |
| `floodzones/`, `habitats/` | flood maps and habitats around the sites |
| `refine/` | the 1 m stage: its files are listed in the docstring of `refine.py` |
| `final/` | the finished layers and `provenance.json` |

The names of the grids hold a tag made from the inputs and settings, so a changed setting makes new grids rather than
reusing old ones.

## Settings that shape the result

They are constants at the top of the module that uses them, each with a comment.

| Setting | Value | Where |
|---|---|---|
| depth rivers are cut, at 50 m and 1 m | 10 m, 5 m | `Config.burn_depth`, `refine.BURN_DEPTH` |
| how far a route goes on beyond the coastal zone; reach around water in a site | 5 km, 1 km | `plume.PLUME_M`, `plume.REACH_M` |
| 1 m tile and margin | 5 km, 500 m | `refine.TILE`, `refine.MARGIN` |
| length and depth of culverts beyond their ends | 10 m, 0.5 m | `culverts.CULVERT_EXTEND_M`, `CULVERT_DEPTH_M` |
| rivers under canals and other sites | 60%, 80% | `refine.CANAL_FRAC`, `UNDER_FRAC` |
| tile disagreement that sends a watershed back to 50 m | 2 km, or 250 m and 1% | `refine.FALLBACK_SEAM_M`, `FALLBACK_SEAM_SHARE` |
| smallest block that can be removed | 0.1 km² | `stranded.MIN_KM2` |
| flooding river: distance, share flooded, share wet habitat | 100 m, 50%, 25% | `floodplain.RIVER_M`, `FLOOD_SHARE`, `WET_SHARE` |
| simplification of the final outline | 2 m | `publish.SIMPLIFY_M` |

## Making a change

1. Add a test to `tests/test_core.py` that builds a small terrain showing the problem.
2. Run the pipeline on a [small area](reproducing.md#2-try-a-small-area-first), and compare it with the
   published layers.
3. Run each country, check the layers, and copy them to `outputs/` with their `provenance.json`.
4. If the rule changed, update [method.md](method.md).

Do not commit work directories, LIDAR tiles or OpenStreetMap extracts. Only the finished layers go in the
repository: they are covered by the licence in [`outputs/LICENCE.md`](../outputs/LICENCE.md), and the extracts are not.

## Scripts

| Script | What it does |
|---|---|
| `run_web_app.sh` | builds the web map and serves it locally (`pixi run web`) |
| `validate_gauges.py` | compares catchment areas with river gauges (method, *Validation*) |
| `tile_edge_scan.py` | lists watersheds with straight runs along tile edges |
| `compare_lidar.py`, `prototype_bands.py`, `compare_dtm_flow.py`, `compare_culverts.py` | the tests in the [test notes](lidar_exploration.md) |

`compare_lidar.py`, `prototype_bands.py` and `compare_dtm_flow.py` need the Environment Agency's flow grid. It was shared privately and is not for general use,
so its address is not in this repository. The pipeline does not need it.
