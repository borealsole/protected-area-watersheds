"""Command-line interface: ``protected-area-watersheds`` / ``python -m protected_area_watersheds``."""

from __future__ import annotations

import argparse
import logging
from pathlib import Path

from .sources import SITE_DATASETS


def main(argv=None) -> None:
    """Command line of the 50 m stage: read the options into a :class:`.pipeline.Config` and run it."""
    p = argparse.ArgumentParser(
        prog="protected-area-watersheds",
        description=(
            "Delineate the watershed of every SPA, SAC, Ramsar site and SSSI in England, Wales "
            "or Scotland from OS Terrain 50 and write one GeoParquet layer per designation."
        ),
    )
    p.add_argument("--workdir", type=Path, default=Path("work"),
                   help="directory for downloads and intermediate grids (default: ./work)")
    p.add_argument("--outdir", type=Path, default=Path("outputs"),
                   help="directory for the GeoParquet outputs (default: ./outputs)")
    p.add_argument("--designations", nargs="+", choices=list(SITE_DATASETS),
                   default=list(SITE_DATASETS), help="which layers to process (default: all)")
    p.add_argument("--region", choices=["england", "wales", "scotland"], default="england",
                   help="whose protected sites to process (default: england); each region is a "
                        "separate run, in its own --workdir and --outdir")
    p.add_argument("--bounds", nargs=4, type=float, metavar=("XMIN", "YMIN", "XMAX", "YMAX"),
                   help="processing extent in British National Grid metres (default: the "
                        "region's, E 0-700 km and N 0-700 km for England and Wales)")
    p.add_argument("--sites-in", nargs=4, type=float, metavar=("XMIN", "YMIN", "XMAX", "YMAX"),
                   help="only the sites inside this box, in the same metres (default: every site inside --bounds)")
    p.add_argument("--no-burn", action="store_true",
                   help="do not burn OS Open Rivers into the DEM")
    p.add_argument("--burn-depth", type=float, default=10.0,
                   help="depth in metres to lower mapped watercourses (default: 10)")
    p.add_argument("--no-plume", action="store_true",
                   help="do not follow river water through estuaries and the near-shore sea: "
                        "sites receive only land draining into them directly")
    p.add_argument("--plume-m", type=float, default=5000.0,
                   help="how far beyond the coastal zone river water is followed (m, default: 5000)")
    p.add_argument("--reach-m", type=float, default=1000.0,
                   help="a site receives rivers whose seaward path passes within this distance "
                        "of the water it covers (m, default: 1000)")
    p.add_argument("--simplify", type=float, default=0.0,
                   help="Douglas-Peucker tolerance (m) applied to raster watershed outlines")
    p.add_argument("--workers", type=int, default=4, help="parallel worker processes")
    p.add_argument("-v", "--verbose", action="store_true", help="log more detail")
    a = p.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if a.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    from .pipeline import Config, run

    run(Config(workdir=a.workdir, outdir=a.outdir, designations=a.designations, region=a.region,
               bounds=tuple(a.bounds) if a.bounds else None,
               sites_in=tuple(a.sites_in) if a.sites_in else None, burn_rivers=not a.no_burn, burn_depth=a.burn_depth,
               simplify=a.simplify, workers=a.workers,
               plume=not a.no_plume, plume_m=a.plume_m, reach_m=a.reach_m))


if __name__ == "__main__":
    main()
