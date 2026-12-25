"""The countries processed: England, Wales and Scotland.

Each country is a separate run with its own work directory and outputs.  A region fixes
the extent of the 50 m grid (every catchment draining to the country's sites must lie
inside it), the culvert, bridge and road extracts used by the 1 m refinement, and the
protected-site layers (:data:`.sources.REGION_SITE_DATASETS`).  The work directory of a
run records its region, and the extent it covers, in ``region.json``; a directory without
one is England's.

A run may cover part of a region, to try the whole pipeline on a small area.  ``--sites-in``
picks the sites, and ``--bounds`` the extent of the grid, to which the culvert, bridge and
road extracts are also cut.  The grid must hold the whole basin of every site picked, and the
sea off their coast, or their watersheds are cut short.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path


@dataclass(frozen=True)
class Extract:
    """Culvert, bridge and road data for a box (see :func:`.culverts.extracts`).

    ``bbox``: the box (BNG m).  ``name``: the suffix of its files.  ``parent``: if that
    extract's files are in the same cache directory, clip from them instead of fetching.
    ``points``: the culvert points to use, ``"ro"`` (EA River Obstacles) or ``"sepa"``
    (SEPA's obstacles to fish passage, every culvert in Scotland)."""

    bbox: tuple[int, int, int, int]
    name: str
    parent: str = ""
    points: str = "ro"


# all of England and Wales, and southern Scotland as far as northing 658 km
ENGLAND_BBOX = (82000, 5000, 656000, 658000)
# the rest of the area that basins draining to English sites reach (southern Scotland)
NORTH_BBOX = (82000, 658000, 656000, 700000)
SCOTLAND_BBOX = (0, 700000, 490000, 1230000)
# the part of ENGLAND_BBOX that Scottish basins reach (Galloway, the Borders, the Eden and Tyne)
SCOTLAND_SOUTH_BBOX = (0, 480000, 490000, 658000)


@dataclass(frozen=True)
class Region:
    """A country as processed: its key, name, grid extent and culvert and road extracts, and
    for a run of part of it, the box (BNG m) whose sites are run (``None``: every site)."""

    key: str
    name: str
    # extent of the 50 m grid (BNG m; multiples of the 5 km tile)
    bounds: tuple[int, int, int, int]
    extracts: tuple[Extract, ...] = field(default_factory=tuple)
    sites_in: tuple[int, int, int, int] | None = None

    def box(self) -> tuple[int, int, int, int] | None:
        """The box that a site must lie in to be run: ``sites_in``, or the extent of a run of
        part of the region.  ``None`` for the whole region."""
        return self.sites_in or (self.bounds if self.bounds != REGIONS[self.key].bounds else None)


ENGLAND_EXTRACTS = (Extract(ENGLAND_BBOX, "england"), Extract(NORTH_BBOX, "north"))

REGIONS: dict[str, Region] = {r.key: r for r in [
    # England plus every Welsh and Scottish catchment that drains into England
    Region("england", "England", (0, 0, 700000, 700000), ENGLAND_EXTRACTS),
    # the same grid: Wales and the English catchments that drain into Wales lie inside it
    Region("wales", "Wales", (0, 0, 700000, 700000), (Extract(ENGLAND_BBOX, "england"),)),
    # Scotland and the English catchments that drain into Scotland (the Eden and the
    # Esk into the Solway, the Till into the Tweed)
    Region("scotland", "Scotland", (0, 480000, 490000, 1230000),
           (Extract(SCOTLAND_SOUTH_BBOX, "south", parent="england"), Extract(NORTH_BBOX, "north"),
            Extract(SCOTLAND_BBOX, "scotland", points="sepa"))),
]}


def _within(region: Region, bounds) -> Region:
    """``region`` limited to ``bounds``: the extent of the grid and of every extract (those
    outside it are dropped)."""
    bounds = tuple(int(v) for v in bounds)
    if bounds == region.bounds:
        return region
    x0, y0, x1, y1 = bounds
    ex = []
    for e in region.extracts:
        b = (max(e.bbox[0], x0), max(e.bbox[1], y0), min(e.bbox[2], x1), min(e.bbox[3], y1))
        if b[0] < b[2] and b[1] < b[3]:
            ex.append(replace(e, bbox=b))
    return replace(region, bounds=bounds, extracts=tuple(ex))


def part_of(key: str, bounds=None, sites_in=None) -> Region:
    """Region ``key``, limited to the extent ``bounds`` and to the sites inside ``sites_in``
    (boxes in BNG m) where given."""
    region = _within(REGIONS[key], bounds) if bounds is not None else REGIONS[key]
    return replace(region, sites_in=tuple(int(v) for v in sites_in) if sites_in is not None else None)


def write_region(workdir: Path, key: str, bounds=None, sites_in=None) -> Region:
    """Record that ``workdir`` holds the run of region ``key``, limited as in :func:`part_of`.
    Raises if it already holds a run of another region, extent or choice of sites."""
    region = part_of(key, bounds, sites_in)
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    path = workdir / "region.json"
    if path.exists():
        old = region_of(workdir)
        if old != region:
            raise RuntimeError(f"{workdir} holds another run ({old.key}, extent {old.bounds}, sites in "
                               f"{old.box() or 'all of it'}); use another --workdir")
    path.write_text(json.dumps(asdict(region)))
    return region


def region_of(workdir: Path) -> Region:
    """The region of the run in ``workdir`` (England if it has no ``region.json``), limited to
    the extent and the sites that the run covers."""
    path = Path(workdir) / "region.json"
    if not path.exists():
        return REGIONS["england"]
    d = json.loads(path.read_text())
    return part_of(d["key"], d.get("bounds"), d.get("sites_in"))
