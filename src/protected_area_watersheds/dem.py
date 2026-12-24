"""Building the OS Terrain 50 mosaic and burning in the OS Open Rivers network."""

from __future__ import annotations

import io
import logging
import zipfile
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from affine import Affine

log = logging.getLogger(__name__)

CELL = 50.0


@dataclass(frozen=True)
class Grid:
    """A north-up raster grid in British National Grid (EPSG:27700)."""

    xmin: float
    ymin: float
    xmax: float
    ymax: float
    cellsize: float = CELL

    @property
    def ncols(self) -> int:
        """Number of columns."""
        return int(round((self.xmax - self.xmin) / self.cellsize))

    @property
    def nrows(self) -> int:
        """Number of rows."""
        return int(round((self.ymax - self.ymin) / self.cellsize))

    @property
    def shape(self) -> tuple[int, int]:
        """``(rows, columns)``, as numpy orders them."""
        return self.nrows, self.ncols

    @property
    def transform(self) -> Affine:
        """The affine transform from (column, row) to easting and northing."""
        return Affine(self.cellsize, 0.0, self.xmin, 0.0, -self.cellsize, self.ymax)


def _parse_tile(blob: bytes):
    """Parse one inner Terrain 50 tile zip into (xll, yll, array)."""
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        name = next(n for n in z.namelist() if n.lower().endswith(".asc"))
        text = z.read(name).decode("ascii")
    lines = text.split("\n", 6)
    header = {}
    body_start = 0
    for ln in lines:
        parts = ln.split()
        if len(parts) == 2 and parts[0][0].isalpha():
            header[parts[0].lower()] = float(parts[1])
            body_start += len(ln) + 1
        else:
            break
    ncols, nrows = int(header["ncols"]), int(header["nrows"])
    data = np.fromstring(text[body_start:], dtype=np.float32, sep=" ")
    if data.size != ncols * nrows:
        raise ValueError(f"{name}: expected {ncols * nrows} values, got {data.size}")
    data = data.reshape(nrows, ncols)
    if "nodata_value" in header:
        data[data == header["nodata_value"]] = np.nan
    if header["cellsize"] != CELL:
        raise ValueError(f"{name}: unexpected cell size {header['cellsize']}")
    return header["xllcorner"], header["yllcorner"], data


def _parse_batch(args):
    """Parse several OS Terrain 50 tiles of the archive ``zip_path`` (one task of the worker pool)."""
    zip_path, names = args
    out = []
    with zipfile.ZipFile(zip_path) as outer:
        for n in names:
            out.append(_parse_tile(outer.read(n)))
    return out


def build_mosaic(terrain_zip: Path, grid: Grid, workers: int = 4) -> np.ndarray:
    """Mosaic every Terrain 50 tile intersecting ``grid`` into one float32 array.

    Cells not covered by any tile (open sea) are NaN.
    """
    with zipfile.ZipFile(terrain_zip) as outer:
        names = [
            n for n in outer.namelist() if n.startswith("data/") and n.lower().endswith(".zip")
        ]
    log.info("Terrain 50 archive holds %d tiles", len(names))
    z = np.full(grid.shape, np.nan, dtype=np.float32)
    batches = [(terrain_zip, names[i : i + 50]) for i in range(0, len(names), 50)]
    used = 0
    with ProcessPoolExecutor(workers) as ex:
        for res in ex.map(_parse_batch, batches):
            for xll, yll, a in res:
                nr, nc = a.shape
                c0 = int(round((xll - grid.xmin) / grid.cellsize))
                r0 = int(round((grid.ymax - (yll + nr * grid.cellsize)) / grid.cellsize))
                # clip to grid
                rs, cs = max(r0, 0), max(c0, 0)
                re, ce = min(r0 + nr, grid.nrows), min(c0 + nc, grid.ncols)
                if rs >= re or cs >= ce:
                    continue
                z[rs:re, cs:ce] = a[rs - r0 : re - r0, cs - c0 : ce - c0]
                used += 1
    log.info("Mosaicked %d tiles into a %d x %d grid", used, *grid.shape)
    return z


def river_mask(rivers_gpkg: Path, grid: Grid, exclude_forms=("canal",)) -> np.ndarray:
    """Rasterise OS Open Rivers watercourse links (excluding canals) onto ``grid``.

    Canals are excluded because they cross natural catchment divides.
    """
    import pyogrio
    from rasterio import features

    where = " AND ".join(f"form <> '{f}'" for f in exclude_forms) or None
    df = pyogrio.read_dataframe(
        rivers_gpkg,
        layer="watercourse_link",
        columns=["form"],
        where=where,
        bbox=(grid.xmin, grid.ymin, grid.xmax, grid.ymax),
    )
    log.info("Burning %d Open Rivers links", len(df))
    return features.rasterize(
        ((g, 1) for g in df.geometry.values),
        out_shape=grid.shape,
        transform=grid.transform,
        fill=0,
        dtype="uint8",
    ).astype(bool)


def burn_streams(z: np.ndarray, mask: np.ndarray, depth: float) -> None:
    """Lower the DEM by ``depth`` metres along mapped watercourses (in place)."""
    sel = mask & np.isfinite(z)
    z[sel] -= np.float32(depth)
    log.info("Burned %d river cells by %.1f m", int(sel.sum()), depth)
