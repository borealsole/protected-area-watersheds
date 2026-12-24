"""Compare modelled flow accumulation with NRFA catchment areas at some gauging stations.

Usage: python scripts/validate_gauges.py WORKDIR   (after a pipeline run)
"""

import glob
import sys

import numpy as np

# name: (easting, northing, NRFA catchment area km2)
GAUGES = {
    "Thames at Kingston": (517700, 169800, 9948),
    "Severn at Bewdley": (378200, 276200, 4325),
    "Trent at Colwick": (462000, 339900, 7486),
    "Tweed at Norham": (389800, 647700, 4390),
    "Eden at Sheepmount": (339000, 557100, 2287),
    "Ouse at Skelton": (456800, 455400, 3315),
}
YMAX, CELL, SEARCH = 700_000, 50, 20  # grid top, cell size, snap radius (cells)


def main(workdir: str) -> None:
    """Print the modelled and published catchment area of each gauge."""
    acc = np.load(sorted(glob.glob(f"{workdir}/acc_*.npy"))[-1], mmap_mode="r")
    print(f"{'Gauge':22s} {'modelled km2':>12s} {'NRFA km2':>9s} {'ratio':>6s}")
    for name, (x, y, area) in GAUGES.items():
        r, c = int((YMAX - y) // CELL), int(x // CELL)
        win = np.asarray(acc[r - SEARCH : r + SEARCH + 1, c - SEARCH : c + SEARCH + 1])
        model = float(win.max()) * CELL * CELL / 1e6
        print(f"{name:22s} {model:12.0f} {area:9d} {model / area:6.3f}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "work")
