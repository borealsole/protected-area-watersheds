"""Run the whole pipeline for one country, from the downloads to the checked layers.

    python -m protected_area_watersheds.workflow england

runs these stages in order, each as its own process (so that its memory is given back):

========== ==================================================================================
Stage      What it does
========== ==================================================================================
50 m       :mod:`.pipeline`: download the sites, terrain, rivers and water bodies; trace each
           site's watershed on the 50 m grid, following river water down through estuaries.
1 m        :mod:`.refine`: redraw every boundary from 1 m flow paths (``start``), re-trace the
           50 m outline of riverside sites from that answer (``rebase``), then catch-up rounds
           for boundaries that moved into tiles not yet read.
Floodplain :mod:`.floodplain` finds the rivers that flood a site from beside it;
           :mod:`.stranded` removes blocks of land cut off from their site; the rivers'
           catchments are added and their boundaries drawn at 1 m; blocks still cut off go.
Publish    :mod:`.publish`: write the final layers; :mod:`.provenance` records the inputs and
           software; :mod:`.check` checks the layers.
========== ==================================================================================

A finished step leaves a marker in ``<workdir>/steps``.  Rerunning the same command after an
interruption skips the finished steps and resumes the one that was cut short.  The final layers
go to ``<workdir>/final`` unless ``--outdir`` names another place, so a run never touches the
published layers in ``outputs/``.  ``--sites-in`` and ``--bounds`` try the pipeline
on a small area.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import logging
import pickle
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from . import __version__
from .regions import ENGLAND_EXTRACTS, REGIONS, Region, part_of, region_of

log = logging.getLogger(__name__)

PACKAGE = __package__
WORKDIRS = {"england": Path("work"), "wales": Path("work_wales"), "scotland": Path("work_scotland")}
# the files of each extract in <workdir>/refine, before "_<name>.parquet" (see :mod:`.culverts`)
EXTRACT_FILES = ("ro_culverts", "osm_culverts", "osm_bridge_waterways", "roads", "waterways", "crossing_culverts")
RETRY_S = 60  # s: wait before a failed step is tried again (times the attempt)


@dataclass(frozen=True)
class Step:
    """One step: ``module`` of this package run with ``args``.

    ``needs`` names what must be there for the step to do anything: ``"plan"`` (the latest 1 m
    plan has windows) or ``"flood"`` (the flood maps connect a river to some site); else it is
    skipped.  ``label`` marks the steps that label windows, whose results are counted;
    ``restore`` those that change the 50 m base before they write their plan."""

    name: str
    about: str
    module: str
    args: tuple[str, ...]
    needs: str = ""
    label: bool = False
    restore: bool = False


@dataclass
class Options:
    """What to run: the country, where, and with how many workers (see ``--help``)."""

    region: str
    workdir: Path
    outdir: Path
    bounds: tuple[int, int, int, int] | None = None
    workers: int = 4
    pause: float = 2.0
    max_cached: int = 40
    rounds: int = 3
    sites_in: tuple[int, int, int, int] | None = None
    tries: int = 3


def steps(o: Options) -> list[Step]:
    """Every step of a run, in order."""
    base = str(o.workdir / "layers50")  # the 50 m layers, the refinement's input
    final = str(o.outdir)
    work = ("--workdir", str(o.workdir))
    many = ("--workers", str(o.workers))

    def refine(command, outdir=base, *more):
        """Arguments of one :mod:`.refine` command."""
        return (command, *work, "--outdir", outdir, *many, "--pause", str(o.pause),
                "--max-cached", str(o.max_cached), *more)

    def draw(tag, about, needs, first=False):
        """The two steps that carry out a 1 m plan: label its windows, then join them."""
        return [Step(f"label-{tag}", f"label 1 m flow paths: {about}", "refine", refine("exact-run"), needs, label=True),
                Step(f"join-{tag}", "join the paths across tiles", "refine",
                     refine("exact-join", base, *(() if first else ("--latest",))), needs)]

    out = [
        Step("layers50", "download the inputs and trace the 50 m watersheds", "cli",
             ("--region", o.region, *work, "--outdir", base, *many,
              *(("--bounds", *map(str, o.bounds)) if o.bounds else ()),
              *(("--sites-in", *map(str, o.sites_in)) if o.sites_in else ()))),
        Step("start", "fetch culverts, bridges and roads; plan every 1 m window", "refine", refine("start")),
        *draw("first", "every boundary", "plan", first=True),
        Step("rebase", "re-trace the 50 m outline of riverside sites from the 1 m answer", "refine",
             refine("start-rebase"), restore=True),
        *draw("rebase", "the re-traced outlines", "plan"),
    ]
    for n in range(1, o.rounds + 1):
        out += [Step(f"plan-{n}", f"catch-up round {n}: plan tiles that boundaries moved into", "refine",
                     refine("exact-plan"), "round"),
                *draw(str(n), f"catch-up round {n}", "plan")]
    skip = ("--skip-floodplain",)
    out += [
        Step("assemble-1", "assemble the layers", "refine", refine("assemble", final)),
        Step("floodplain", "find the rivers that flood sites from beside them", "floodplain",
             (*work, "--outdir", final, "--table", str(o.workdir / "floodplain_areas.csv"))),
        Step("prune-1", "remove blocks cut off from their site", "stranded", ("prune", *work, "--outdir", final, *skip)),
        Step("flood-plan", "add those rivers' catchments; plan their boundaries", "refine",
             refine("exact-floodplain"), "flood"),
        *draw("flood", "the rivers' catchments", "flood"),
        Step("flood-plan-2", "catch-up round for those sites", "refine", refine("exact-plan", base, "--floodplain"), "flood"),
        *draw("flood-2", "their catch-up round", "flood"),
        Step("assemble-2", "assemble the layers", "refine", refine("assemble", final)),
        Step("prune-2", "remove blocks still cut off", "stranded", ("prune", *work, "--outdir", final)),
        Step("assemble-3", "assemble the final layers", "refine", refine("assemble", final)),
        Step("provenance", "record the inputs and software", "provenance",
             ("record", *work, "--out", str(o.outdir / "provenance.json"))),
        Step("check", "check the final layers", "check", ("layers", final, *work)),
    ]
    return out


def _plan(workdir: Path) -> tuple[Path, dict]:
    """The file and content of the latest 1 m plan."""
    ed = Path(workdir) / "refine" / "exact"
    k = 1
    while (ed / f"plan{k + 1}.pkl").exists():
        k += 1
    with open(ed / f"plan{k}.pkl", "rb") as f:
        return ed / f"plan{k}.pkl", pickle.load(f)


def _unlabelled(workdir: Path) -> list:
    """Windows of the latest plan without a result: their tile could not be read, or their
    worker failed (the refinement logs either and goes on)."""
    path, plan = _plan(workdir)
    done = path.with_name("done" + path.stem.removeprefix("plan"))
    return sorted(k for k in plan["windows"] if not (done / f"{k[0]}_{k[1]}.json").exists())


def _idle(step: Step, o: Options, done: Path) -> str:
    """Why ``step`` has nothing to do, or an empty string."""
    if step.needs == "flood":
        import pyarrow.parquet as pq

        if pq.read_metadata(o.workdir / "refine" / "floodplain_rivers.parquet").num_rows == 0:
            return "no site is connected to a river by the flood maps"
    if step.needs == "round" and step.name != "plan-1":
        last = done / f"label-{int(step.name.split('-')[1]) - 1}.json"
        if json.loads(last.read_text()).get("skipped"):
            return "the last round had nothing left to do"
    if (step.needs == "plan" or step.label or step.name.startswith("join-")) and not _plan(o.workdir)[1]["windows"]:
        return "the plan has no windows"
    return ""


def _run_step(step: Step, o: Options) -> None:
    """Run ``step``, trying again after a failure (a server that did not answer, windows left
    without a result).  Raises after the last try."""
    cmd = [sys.executable, "-m", f"{PACKAGE}.{step.module}", *step.args]
    rebase = o.workdir / "refine" / "rebase.parquet"
    keep = o.workdir / "steps" / f"{step.name}.before.parquet"
    if step.restore and rebase.exists() and not keep.exists():
        shutil.copy2(rebase, keep)
    for n in range(1, o.tries + 1):
        if step.restore:  # start again from the base as it was before the step
            rebase.unlink(missing_ok=True)
            if keep.exists():
                shutil.copy2(keep, rebase)
        code = subprocess.run(cmd).returncode
        left = _unlabelled(o.workdir) if code == 0 and step.label else []
        if code == 0 and not left:
            break
        why = f"exit code {code}" if code else f"{len(left)} windows without a result"
        if n < o.tries:
            log.warning("%s: %s; trying again in %d s", step.name, why, RETRY_S * n)
            time.sleep(RETRY_S * n)
        elif code == 0:  # tiles damaged or missing at source: those windows keep the 50 m answer
            log.warning("%s: %s after %d tries; they keep the 50 m boundary: %s", step.name, why, n, left[:20])
        else:
            raise RuntimeError(f"step {step.name} failed ({why}): {' '.join(cmd)}")
    keep.unlink(missing_ok=True)


def run(o: Options, until: str | None = None) -> None:
    """Run the steps of :func:`steps` that are not done yet, up to ``until`` if given."""
    done = o.workdir / "steps"
    done.mkdir(parents=True, exist_ok=True)
    o.outdir.mkdir(parents=True, exist_ok=True)
    lock = open(done / "lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise RuntimeError(f"another run is using {o.workdir}") from None
    todo = steps(o)
    if until is not None and until not in {s.name for s in todo}:
        raise ValueError(f"no step {until!r}; see --list")
    if (o.workdir / "region.json").exists():
        r = region_of(o.workdir)
        if r != part_of(o.region, o.bounds, o.sites_in):
            raise RuntimeError(f"{o.workdir} holds another run ({r.name}, extent {r.bounds}, sites in "
                               f"{r.box() or 'all of it'}); use another --workdir")
    for n, step in enumerate(todo, 1):
        mark = done / f"{step.name}.json"
        if not mark.exists():
            idle = _idle(step, o, done)
            t0 = time.time()
            if idle:
                log.info("step %d/%d %s: skipped, %s", n, len(todo), step.name, idle)
            else:
                log.info("step %d/%d %s: %s", n, len(todo), step.name, step.about)
                _run_step(step, o)
            rec = {"step": step.name, "module": step.module, "args": step.args, "version": __version__,
                   "finished": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                   "seconds": round(time.time() - t0, 1), "skipped": idle}
            mark.with_suffix(".part").write_text(json.dumps(rec, indent=1))
            mark.with_suffix(".part").replace(mark)
        if step.name == until:
            break
    log.info("%s: finished; layers in %s", o.region if until is None else f"up to {until}", o.outdir)


def _covers(outer, inner) -> bool:
    """Whether box ``outer`` holds the whole of box ``inner``."""
    return outer[0] <= inner[0] and outer[1] <= inner[1] and outer[2] >= inner[2] and outer[3] >= inner[3]


def share(src: Path, workdir: Path, region: Region) -> int:
    """Link into a new ``workdir`` the downloads that every country uses and another run
    (``src``) already has: OS Terrain 50 and Open Rivers, the EA's water bodies, the canals and
    the EA tile searches, and the culvert, bridge, road and waterway extracts.  The extracts are
    cut to the area of the run that fetched them, so they are linked only where that covers what
    ``region``, the new run, needs; the new run fetches the others.  Returns the files linked."""
    src, workdir = Path(src).resolve(), Path(workdir)
    names = [p for k in ("raw/*.zip", "raw/oprvrs_gb.gpkg", "raw/estuaries/WFD_*", "refine/tiles/search_*.json",
                         "refine/osm_canals_gb.parquet") for p in src.glob(k)]
    have = {e.name: e.bbox for e in region_of(src).extracts}
    for full in ENGLAND_EXTRACTS:
        # Scotland's southern box runs west of the full extract it is cut from, over open sea
        name = full.name
        need = [(*map(max, e.bbox[:2], full.bbox[:2]), *map(min, e.bbox[2:], full.bbox[2:]))
                for e in region.extracts if name in (e.name, e.parent)]
        files = [src / "refine" / f"{kind}_{name}.parquet" for kind in EXTRACT_FILES]
        if need and name in have and all(_covers(have[name], b) for b in need):
            names += files
        elif need and any(p.exists() for p in files):
            log.info("the culvert and road files (%s) in %s do not cover this run: fetching them again", name, src)
    n = 0
    for p in names:
        q = workdir / p.relative_to(src)
        if p.exists() and not q.exists():
            q.parent.mkdir(parents=True, exist_ok=True)
            q.symlink_to(p)
            n += 1
    log.info("linked %d downloads from %s", n, src)
    return n


def main(argv=None) -> None:
    """Command line: ``python -m protected_area_watersheds.workflow REGION [options]``."""
    ap = argparse.ArgumentParser(
        prog="python -m protected_area_watersheds.workflow",
        description="Run the whole pipeline for one country. Rerun the same command to resume an interrupted run.")
    ap.add_argument("region", choices=list(REGIONS), help="the country to run")
    ap.add_argument("--workdir", type=Path, help="downloads and intermediate files (default: work, work_wales "
                                                 "or work_scotland)")
    ap.add_argument("--outdir", type=Path, help="the final layers (default: <workdir>/final)")
    ap.add_argument("--bounds", nargs=4, type=int, metavar=("XMIN", "YMIN", "XMAX", "YMAX"),
                    help="model only this extent, in British National Grid metres: XMIN must be 0 and the others "
                         "multiples of 5000. It must hold the whole basin of every site run, and the sea off its coast")
    ap.add_argument("--sites-in", nargs=4, type=int, metavar=("XMIN", "YMIN", "XMAX", "YMAX"),
                    help="run only the sites inside this box, in the same metres (default: every site inside --bounds)")
    ap.add_argument("--share", type=Path, metavar="WORKDIR",
                    help="reuse the downloads of another run, where they cover the area of this one")
    ap.add_argument("--workers", type=int, default=4, help="parallel processes (default: 4; about 4 GB of memory each)")
    ap.add_argument("--pause", type=float, default=2.0, help="seconds between tile downloads (default: 2)")
    ap.add_argument("--max-cached", type=int, default=40, help="1 m tiles kept on disk at once (default: 40)")
    ap.add_argument("--rounds", type=int, default=3,
                    help="most catch-up rounds (default: 3); they stop early once nothing is left to do")
    ap.add_argument("--until", metavar="STEP", help="stop after this step")
    ap.add_argument("--list", action="store_true", help="list the steps and which are done, and run nothing")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if a.bounds and (a.bounds[0] != 0 or any(v % 5000 for v in a.bounds)):
        ap.error("--bounds: XMIN must be 0 and the others multiples of 5000")
    workdir = a.workdir or WORKDIRS[a.region]
    o = Options(a.region, workdir, a.outdir or workdir / "final", tuple(a.bounds) if a.bounds else None,
                a.workers, a.pause, a.max_cached, a.rounds, sites_in=tuple(a.sites_in) if a.sites_in else None)
    if a.list:
        for s in steps(o):
            print(f"{'done' if (o.workdir / 'steps' / f'{s.name}.json').exists() else '-':5} {s.name:14} {s.about}")
        return
    if a.share:
        share(a.share, workdir, part_of(o.region, o.bounds, o.sites_in))
    try:
        run(o, a.until)
    except (RuntimeError, ValueError) as e:
        sys.exit(f"{e}\nRerun the same command to resume.")


if __name__ == "__main__":
    main()
