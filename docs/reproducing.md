# Running the pipeline

One command runs every step for one country, from the downloads to the checked layers:

```bash
pixi run pipeline england        # or wales, or scotland
```

It can be stopped at any point. The same command carries on from where it stopped.

* [1. Set up](#1-set-up)
* [2. Try a small area first](#2-try-a-small-area-first)
* [3. Run a country](#3-run-a-country)
* [4. Check the result](#4-check-the-result)
* [5. Build the web map](#5-build-the-web-map)
* [How close a rerun comes to the published layers](#how-close-a-rerun-comes-to-the-published-layers)
* [If something goes wrong](#if-something-goes-wrong)

## 1. Set up

**Computer.** Linux, 4 cores, 16 GB of memory and about 20 GB of free disk. All the software is open
source. No accounts, keys or licences are needed: every dataset is open.

**Software.** With [pixi](https://pixi.sh), which installs the exact versions in `pixi.lock`:

```bash
git clone https://github.com/borealsole/protected-area-watersheds
cd protected-area-watersheds
pixi run test                    # installs everything, then runs the unit tests
```

Without pixi, use Python 3.10 or later: `pip install -e .[test]`, then `pytest`. This takes the newest
compatible versions rather than the locked ones. In the commands below, replace
`pixi run pipeline` with `python -m protected_area_watersheds.workflow` and `pixi run check` with
`python -m protected_area_watersheds.check`. The web map also needs
[Tippecanoe](https://github.com/felt/tippecanoe).

**Network.** The run downloads from these hosts. Behind a firewall, allow them first:

| Host | What it provides |
|---|---|
| `environment.data.gov.uk` | English sites, estuaries, 1 m LIDAR, flood zones, habitats |
| `api.os.uk`, `omseprd1stdstordownload.blob.core.windows.net` | OS Terrain 50 and OS Open Rivers |
| `datamap.gov.wales`, `dmwproductionblob.blob.core.windows.net` | Welsh sites, water bodies, LIDAR, flood zones, habitats |
| `overturemaps-us-west-2.s3.us-west-2.amazonaws.com` | OpenStreetMap culverts, bridges, roads and waterways |
| `services3.arcgis.com` | River Obstacles culverts |
| `services1.arcgis.com`, `map.sepa.org.uk` | Scottish sites, habitats, water bodies, flood zones, culverts |
| `srsp-open-data.s3.eu-west-2.amazonaws.com` | Scottish LIDAR |

These are shared public services. The pipeline downloads LIDAR tiles one at a time, two seconds apart, and
waits longer when a service is busy. Please keep it that way.

**OpenStreetMap release.** The data is read from an Overture Maps release, and Overture deletes old
releases after a few months. The published layers used `2026-11-18.0`. If it is gone, the run stops and
lists the releases that are available. Name one of them and run again:

```bash
export OVERTURE_RELEASE=2026-12-16.0
```

## 2. Try a small area first

This runs every step on the 30 sites of west Cornwall:

```bash
pixi run pipeline england --workdir work_cornwall \
    --sites-in 0 20000 165000 45000 --bounds 0 0 250000 100000
pixi run check compare outputs work_cornwall/final --common
```

Both boxes give the west, south, east and north edges in British National Grid metres:

* `--sites-in` picks the sites: those wholly inside this box.
* `--bounds` is the extent of the 50 m model. It must hold the **whole basin of every site picked, and the sea
  off their coast**. Land outside it is missing from the watersheds. The west edge must be 0 and the others multiples of 5,000.
  Leave it out to model the whole country, which is always right but takes longer and needs more memory.

Allow one to three hours: about 15 minutes of computing, and the rest for 3 GB of LIDAR from a service that is often slow.
The comparison should report 28 watersheds the same and 2 that differ, both of them Tregonning Hill (a SAC and an
SSSI with one boundary), by 80 m². There is no Ramsar site in the area, so that layer is empty.

## 3. Run a country

```bash
pixi run pipeline england
pixi run pipeline wales --share work
pixi run pipeline scotland --share work
```

`--share work` reuses what the first run downloaded, where it covers the area of the new run. It is optional.

| | Work directory | Final layers | Rough time on 4 cores |
|---|---|---|---|
| England | `work/` | `work/final/` | two to four days (estimated: England was not run this way in one go) |
| Wales | `work_wales/` | `work_wales/final/` | one day |
| Scotland | `work_scotland/` | `work_scotland/final/` | one day |

Most of the time goes on downloading and labelling 1 m tiles. A run never writes to the
published layers in `outputs/`. To publish a new run, copy its four `.parquet` files and
`provenance.json` there, or to `outputs/wales/` or `outputs/scotland/`.

The steps, in order (`pixi run pipeline england --list` shows which are done):

| Steps | What they do | [Method](method.md) |
|---|---|---|
| `layers50` | download the inputs; make the 50 m watersheds | 1–8 |
| `start`, `label-first`, `join-first` | fetch culverts and roads; draw every boundary at 1 m | 9 |
| `rebase`, `label-rebase`, `join-rebase` | trace riverside sites again from the 1 m answer | 9 |
| `plan-1` to `join-3` | up to three catch-up rounds; they end early when nothing is left | 9 |
| `assemble-1`, `floodplain` | find the rivers that flood a site from beside it | 11 |
| `prune-1` | remove land cut off from its site, except at those sites | 10 |
| `flood-plan` to `join-flood-2` | add those rivers' catchments and draw their boundaries | 11 |
| `assemble-2`, `prune-2`, `assemble-3` | remove what is still cut off; write the final layers | 10 |
| `provenance`, `check` | record the inputs and software; check the layers | – |

Useful options:

| Option | Meaning |
|---|---|
| `--list` | show the steps and which are done, and run nothing |
| `--until STEP` | stop after a step, for example `--until layers50` for the 50 m layers only |
| `--workers N` | parallel processes (default 4; allow about 4 GB of memory for each) |
| `--max-cached N` | 1 m tiles kept on disk at once (default 40) |
| `--workdir`, `--outdir` | other places for the intermediate files and the final layers |

Each step can also be run by itself: see the [code guide](code_guide.md#commands).

## 4. Check the result

The run ends with these checks. To repeat them, or to compare a run with the published layers:

```bash
pixi run check layers work/final --workdir work
pixi run check compare outputs work/final --table differences.csv
python -m protected_area_watersheds.provenance compare outputs/provenance.json work/final/provenance.json
```

`check layers` tests the files and that every site is there and lies in its watershed. `check compare` lists the
watersheds that differ, largest difference first. `provenance compare` lists the inputs and
software that differ, which is the first place to look for the reason.

## 5. Build the web map

```bash
pixi run web                     # builds the map from outputs/ and serves it at http://localhost:8000
```

`scripts/run_web_app.sh --help` lists the options and explains how to open the map from Posit Workbench. The live map is
built the same way by `.github/workflows/pages.yml`, whenever `outputs/`, `web/` or `src/` changes on `main`.

## How close a rerun comes to the published layers

The same inputs and software give the same layers: no step uses random numbers, and the order in which
parallel work finishes does not affect the result. A rerun can still differ from the published layers
for three reasons:

1. **The inputs change.** Most sources are live services without version numbers: sites are added and
   redrawn, and OS and the LIDAR surveys publish updates. Nothing here can fetch an old version.
   `provenance.json` beside the published layers records what was used (size, checksum and
   date of each file), so that a difference can at least be traced to its source.
2. **The software changes.** `pixi.lock` fixes every library version. An installation with `pip` does not.
3. **England's published layers were built up in stages,** while the method was being developed, and
   corrected where a rule changed. A new run applies the final rules from the start, so some English
   boundaries will differ even from the same inputs, mostly on flat ground where tiles disagree. Wales and
   Scotland were run with this sequence of steps, apart from corrections made
   along the way. [History](history.md) has the details.

**What was tested.** The [small area](#2-try-a-small-area-first) was run from the downloads to the checked layers on
25 December 2026, about three weeks after the sites and rivers behind the published layers were downloaded:

* **Against the published layers:** 19 of the 30 watersheds are identical, and 8 differ by less than 5 m². The other three
  are Tregonning Hill (SAC and SSSI), by 80 m², and Porthleven Cliffs East, by 1,880 m² of 68.85 km², nearly all of it one
  small enclosed block that the published layer leaves out.
* **Run again** in a new folder from the same LIDAR tiles and map extracts, with a different number of workers:
  all 30 watersheds are identical.
* **Not covered:** no site in the area is flooded from beside it and no boundary moved into new tiles, so 14 of
  the 30 steps had nothing to do. The commands behind those steps were run for the whole of Wales and Scotland
  when their layers were made. No whole country has been run from nothing with this one command.

## If something goes wrong

| What happens | What to do |
|---|---|
| The run stops, or the computer restarts | Run the same command again. |
| "Overture Maps release … is no longer on S3" | Set `OVERTURE_RELEASE` as shown above. |
| "holds another run" | The work directory belongs to another country, area or choice of sites. Give another `--workdir`. |
| "another run is using" | A run in that work directory is still going. |
| Warnings that a service "failed" or is "backing off" | Nothing: it waits and tries again. |
| "windows without a result … keep the 50 m boundary" | Some LIDAR tiles could not be read, three times over. One tile is damaged at its source (NY5590). To try the others again, delete that step's file in `<workdir>/steps/` and every later one, and rerun. |
| Out of memory | Rerun with fewer `--workers`. |
| Out of disk | Lower `--max-cached`. The tiles in `<workdir>/refine/tiles` are downloaded again when needed. |
| To start again from nothing | Delete the work directory. |
