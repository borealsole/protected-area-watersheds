"""Command-line interface: ``protected-area-watersheds`` / ``python -m protected_area_watersheds``."""

from __future__ import annotations

import argparse
import logging
from pathlib import Path

from .sources import SITE_DATASETS


def main(argv=None) -> None:
    p = argparse.ArgumentParser(
        prog="protected-area-watersheds",
        description=(
            "Delineate the watershed of every SPA, SAC, Ramsar site and SSSI in England "
            "from OS Terrain 50 and write one GeoParquet layer per designation."
        ),
    )
    p.add_argument("--workdir", type=Path, default=Path("work"),
                   help="directory for downloads and intermediate grids (default: ./work)")
    p.add_argument("--outdir", type=Path, default=Path("outputs"),
                   help="directory for the GeoParquet outputs (default: ./outputs)")
    p.add_argument("--designations", nargs="+", choices=list(SITE_DATASETS),
                   default=list(SITE_DATASETS), help="which layers to process (default: all)")
    p.add_argument("--bounds", nargs=4, type=float, metavar=("XMIN", "YMIN", "XMAX", "YMAX"),
                   default=(0.0, 0.0, 700000.0, 700000.0),
                   help="processing extent in British National Grid metres")
    p.add_argument("--no-burn", action="store_true",
                   help="do not burn OS Open Rivers into the DEM")
    p.add_argument("--burn-depth", type=float, default=10.0,
                   help="depth in metres to lower mapped watercourses (default: 10)")
    p.add_argument("--nearshore-m", type=float, default=500.0,
                   help="open sea further than this from land (m) is not crossed when "
                        "tracing upstream (default: 500)")
    p.add_argument("--no-estuaries", action="store_true",
                   help="do not give sites that cover part of an estuary the catchment of the "
                        "whole estuary")
    p.add_argument("--estuary-min-ha", type=float, default=1.0,
                   help="minimum coverage (ha, in parts at least one cell wide) of an estuary "
                        "for a site to receive its whole catchment (default: 1)")
    p.add_argument("--no-marine", action="store_true",
                   help="do not give marine and coastal sites the land draining to the coastal "
                        "water bodies and OSPAR assessment units they cover")
    p.add_argument("--simplify", type=float, default=0.0,
                   help="Douglas-Peucker tolerance (m) applied to raster watershed outlines")
    p.add_argument("--workers", type=int, default=4, help="parallel worker processes")
    p.add_argument("-v", "--verbose", action="store_true")
    a = p.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if a.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    from .pipeline import Config, run

    run(Config(workdir=a.workdir, outdir=a.outdir, designations=a.designations,
               bounds=tuple(a.bounds), burn_rivers=not a.no_burn, burn_depth=a.burn_depth, nearshore_m=a.nearshore_m,
               simplify=a.simplify, workers=a.workers,
               estuaries=not a.no_estuaries, estuary_min_ha=a.estuary_min_ha,
               marine=not a.no_marine))


if __name__ == "__main__":
    main()
