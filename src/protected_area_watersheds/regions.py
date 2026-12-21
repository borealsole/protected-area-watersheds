"""The countries processed: England, Wales and Scotland.

Each country is a separate run with its own work directory and outputs.  A region fixes
the extent of the 50 m grid (every catchment draining to the country's sites must lie
inside it), the culvert, bridge and road extracts used by the 1 m refinement, and the
protected-site layers (:data:`.sources.REGION_SITE_DATASETS`).  The work directory of a
run records its region in ``region.json``; a directory without one is England's.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Extract:
    """Culvert, bridge and road data for a box (see :func:`.culverts.extracts`).

    ``parent``: clip from that extract's files instead of fetching (they must be in the same
    cache directory).  ``points``: the culvert points to use, ``"ro"`` (EA River Obstacles)
    or ``"sepa"`` (SEPA's obstacles to fish passage, every culvert in Scotland)."""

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
    key: str
    name: str
    # extent of the 50 m grid (BNG m; multiples of the 5 km tile)
    bounds: tuple[int, int, int, int]
    extracts: tuple[Extract, ...] = field(default_factory=tuple)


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


def write_region(workdir: Path, key: str) -> Region:
    """Record that ``workdir`` holds the run of region ``key``."""
    region = REGIONS[key]
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    path = workdir / "region.json"
    if path.exists() and json.loads(path.read_text())["key"] != key:
        raise RuntimeError(f"{workdir} holds another region's run")
    path.write_text(json.dumps(asdict(region)))
    return region


def region_of(workdir: Path) -> Region:
    """The region of the run in ``workdir`` (England if it has no ``region.json``)."""
    path = Path(workdir) / "region.json"
    if not path.exists():
        return REGIONS["england"]
    return REGIONS[json.loads(path.read_text())["key"]]
