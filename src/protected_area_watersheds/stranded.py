"""Find and remove stranded blocks: parts of a 1 m watershed whose water never reaches the site.

At 1 m a river counts as entering a site only if its mapped channel runs inside the
polygon (method, step 9), so a site beside a river loses the basin the 50 m model gave it.
Where the LIDAR has gaps, or a tile was not labelled for the site, the redraw takes the
50 m answer, and part of the old basin can survive there, cut off from the site by ground
that the 1 m model says does not drain to it.

A block is stranded if it touches no part of the site, its main outlet follows the 50 m
flow grid across more than :data:`GAP_CELLS` cells outside the watershed before it meets
the site or the watershed again, and no mapped river leaving it (OS Open Rivers, followed
downstream) runs inside the site.  A block that reaches a ``via_sea`` site through tidal
water is not stranded, as that water is left out of the drawn watershed.

    python -m protected_area_watersheds.stranded scan --workdir W --outdir OUT
    python -m protected_area_watersheds.stranded prune --workdir W --outdir OUT [--skip layer:code ...]

``prune`` takes the blocks out of the site's 1 m pieces and its 50 m base, the two inputs
of the assembly, so run ``refine assemble`` after it, and ``prune`` again after any later join.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
from multiprocessing import get_context
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import rasterio.features
import shapely
from rasterio.transform import from_origin

from .hydrology import DCOL, DROW

log = logging.getLogger(__name__)

LAYERS = ("spa", "sac", "ramsar", "sssi")
CELL = 50
JOIN_M = 15.0  # m: parts closer than twice this count as one block
SITE_M = 100.0  # m: a block this close to the site belongs to it
GAP_CELLS = 3  # 50 m cells: how far the 50 m and 1 m paths may differ
MIN_KM2 = 0.1


def blocks(geom, site=None) -> np.ndarray:
    """The separate blocks of a watershed, joined across gaps of up to ``2 * JOIN_M`` and
    grown by ``JOIN_M``; slivers under 2,500 m2 are left out.  With ``site``, blocks within
    ``SITE_M`` of it are left out too, before the costly growing."""
    parts = shapely.get_parts(geom)
    parts = parts[shapely.area(parts) > 2500]
    if len(parts) == 0:
        return parts
    a, b = shapely.STRtree(parts).query(parts, predicate="dwithin", distance=2 * JOIN_M)
    group = np.arange(len(parts))
    while True:  # each part takes the lowest number among its neighbours until none changes
        low = group.copy()
        np.minimum.at(low, a, group[b])
        low = low[low]
        if (low == group).all():
            break
        group = low
    if site is not None:
        near = np.zeros(len(parts), bool)
        near[group[shapely.dwithin(parts, site, SITE_M - JOIN_M)]] = True
        parts, group = parts[~near[group]], group[~near[group]]
    out = [shapely.union_all(shapely.buffer(parts[group == k], JOIN_M, quad_segs=2)) for k in np.unique(group)]
    return shapely.get_parts(np.array(out, dtype=object)) if out else parts


def follow_outlet(block, geom, site, grid) -> tuple[int, str]:
    """Follow the block's main outlet down the 50 m flow grid.  Returns the cells passed
    outside the watershed and what ends the path: ``site``, ``watershed``, ``tidal`` or
    ``end`` (a sink or the edge of the grid)."""
    x0, y1, nr, nc = grid["x0"], grid["y1"], grid["nr"], grid["nc"]
    X0, Y0, X1, Y1 = block.bounds
    c0, r0 = max(int((X0 - x0) // CELL), 0), max(int((y1 - Y1) // CELL), 0)
    h, w = min(int((y1 - Y0) // CELL) + 1, nr) - r0, min(int((X1 - x0) // CELL) + 1, nc) - c0
    m = rasterio.features.rasterize([(block, 1)], (h, w), dtype="uint8",
                                    transform=from_origin(x0 + c0 * CELL, y1 - r0 * CELL, CELL, CELL)) > 0
    if not m.any():
        return 0, "end"
    rr, cc = np.nonzero(m)
    cells = (rr + r0) * nc + cc + c0
    i = int(cells[np.argmax(grid["acc"][cells])])
    gap = 0
    for _ in range(nr * nc):
        d = int(grid["d8"][i])
        if not 0 <= d < 8:
            return gap, "end"
        y, x = i // nc + int(DROW[d]), i % nc + int(DCOL[d])
        if not (0 <= y < nr and 0 <= x < nc):
            return gap, "end"
        i = y * nc + x
        if grid["sea"][i] or (grid["water"] is not None and grid["water"][i]):
            return gap, "tidal"
        q = shapely.Point(x0 + (x + 0.5) * CELL, y1 - (y + 0.5) * CELL)
        if shapely.dwithin(site, q, 40):
            return gap, "site"
        if not shapely.covers(block, q):
            if shapely.covers(geom, q):
                return gap, "watershed"
            gap += 1
    return gap, "end"


def river_name(name, other) -> str:
    """One name for a link that OS Open Rivers gives two: the river's, not that of a reach or
    pool on it, and both where one is Welsh ("River Severn (Afon Hafren)")."""
    name, other = (n if isinstance(n, str) else "" for n in (name, other))
    if name.startswith("Afon ") and other.startswith("River "):
        return f"{other} ({name})"
    if other.startswith("River ") and not name.startswith("River "):
        return other
    return name or other


class Rivers:
    """OS Open Rivers links, followed downstream or upstream.  Canal links carry the network
    on, as some rivers share their channel with a canal (the Kennet), but a canal itself
    never counts as a river: not as the start of a trace, nor inside or beside a site."""

    def __init__(self, links: gpd.GeoDataFrame):
        """Index OS Open Rivers links by their nodes, in the direction the water flows."""
        rev = (links.flow_direction == "in opposite direction").values
        self.start = np.where(rev, links.end_node, links.start_node)
        self.end = np.where(rev, links.start_node, links.end_node)
        self.canal = (links.form == "canal").values
        names = [links[c] if c in links else [None] * len(links)
                 for c in ("watercourse_name", "watercourse_name_alternative")]
        self.name = np.array([river_name(a, b) for a, b in zip(*names)], dtype=object)
        self.geom = shapely.force_2d(links.geometry.values)
        self.tree = shapely.STRtree(self.geom)
        self.next: dict = {}
        self.into: dict = {}
        for k, (a, b) in enumerate(zip(self.start, self.end)):
            self.next.setdefault(a, []).append(k)
            self.into.setdefault(b, []).append(k)

    def downstream(self, block) -> set[int]:
        """Links crossing ``block`` and every link downstream of them."""
        todo = [int(k) for k in self.tree.query(block, predicate="intersects") if not self.canal[k]]
        seen = set(todo)
        while todo:
            for n in self.next.get(self.end[todo.pop()], ()):
                if n not in seen:
                    seen.add(n)
                    todo.append(n)
        return seen

    def upstream(self, k: int, n: int) -> np.ndarray:
        """Link ``k`` and those up to ``n`` links upstream of it."""
        depth, todo = {k: 0}, [k]
        while todo:
            m = todo.pop(0)
            if depth[m] < n:
                for j in self.into.get(self.start[m], ()):
                    if j not in depth:
                        depth[j] = depth[m] + 1
                        todo.append(j)
        return np.array(sorted(depth))

    def beside(self, site, reach: float) -> np.ndarray:
        """Links within ``reach`` metres of ``site`` that do not run inside it."""
        k = self.tree.query(site, predicate="dwithin", distance=reach)
        k = k[~self.canal[k]]
        return k[shapely.length(shapely.intersection(self.geom[k], site)) < 1] if len(k) else k

    def inside_m(self, block, site) -> float:
        """Length of river inside the site that lies downstream of the block."""
        return float(sum(shapely.intersection(self.geom[k], site).length for k in self.downstream(block)
                         if not self.canal[k] and site.intersects(self.geom[k])))


def read_rivers(workdir: Path) -> Rivers:
    """The OS Open Rivers network of a run."""
    return Rivers(gpd.read_file(
        next(Path(workdir).glob("raw/**/oprvrs_gb.gpkg")), layer="watercourse_link",
        columns=["form", "flow_direction", "start_node", "end_node", "watercourse_name",
                 "watercourse_name_alternative"]))


def _grid(workdir: Path) -> dict:
    """The 50 m grids of a run (flow directions, routing, accumulation, sea, water) as flat arrays, with their
    extent."""
    rj = workdir / "region.json"
    x0, y0, x1, y1 = json.loads(rj.read_text())["bounds"] if rj.exists() else (0, 0, 700_000, 700_000)

    def newest(pattern):
        """The most recent grid matching ``pattern``, or None."""
        found = sorted(workdir.glob(pattern), key=lambda p: p.stat().st_mtime)
        return found[-1] if found else None

    d8 = newest("d8_*.npy")
    tag = d8.stem.split("_", 1)[1]
    load = lambda p: np.load(p, mmap_mode="r").reshape(-1)  # noqa: E731
    water, route = newest("water_*.npy"), newest("route_*.npy")
    return dict(route=load(route or d8), x0=x0, y1=y1, nr=(y1 - y0) // CELL, nc=(x1 - x0) // CELL, d8=load(d8),
                acc=load(workdir / f"acc_{tag}.npy"), sea=load(workdir / f"sea_{tag}.npy"),
                water=load(water) if water else None)


_S: dict = {}


def _scan_site(n: int) -> list[dict]:
    """Pool task: the stranded blocks of one watershed, one row each."""
    layer, r = _S["jobs"][n]
    i = _S["index"][(layer, r.site_code)]
    site = _S["sites"][i]
    shapely.prepare(site)
    shapely.prepare(r.geometry)
    rows = []
    for b in blocks(r.geometry, site):
        if b.area < _S["min_km2"] * 1e6 or shapely.dwithin(b, site, SITE_M):
            continue
        gap, meets = follow_outlet(b, r.geometry, site, _S["grid"])
        if gap <= GAP_CELLS or (meets == "tidal" and r.via_sea):
            continue
        inside = _S["rivers"].inside_m(b, site)
        if inside > 0:
            log.info("%s: a %.2f km2 block is cut off, but its river runs %.0f m inside the site; kept",
                     r.site_name, b.area / 1e6, inside)
            continue
        rows.append(dict(layer=layer, site_code=r.site_code, site_name=r.site_name, site=i,
                         watershed_area_km2=r.watershed_area_km2, block_km2=b.area / 1e6,
                         gap_cells=gap, meets=meets, geometry=b))
    return rows


def scan(workdir: Path, outdir: Path, min_km2: float = MIN_KM2, workers: int = 4,
         only=None) -> gpd.GeoDataFrame:
    """The stranded blocks of the assembled layers in ``outdir``, one row per block;
    ``site`` is the site's index in the refinement (``refine/sites.parquet``).  ``only``
    looks at just those sites (indices)."""
    workdir, outdir = Path(workdir), Path(outdir)
    sites = gpd.read_parquet(workdir / "refine" / "sites.parquet")
    index = {k: n for n, k in enumerate(zip(sites.layer, sites.site_code))}
    jobs = []
    for layer in LAYERS:
        g = gpd.read_parquet(outdir / f"{layer}_watersheds.parquet",
                             columns=["site_code", "site_name", "watershed_area_km2", "via_sea", "geometry"])
        jobs += [(layer, r) for r in g.itertuples(index=False)
                 if shapely.get_num_geometries(r.geometry) > 1 and (only is None or index[(layer, r.site_code)] in only)]
    jobs.sort(key=lambda j: -shapely.get_num_coordinates(j[1].geometry))
    _S.update(index=index, sites=sites.geometry.values,
              grid=_grid(workdir), rivers=read_rivers(workdir), min_km2=min_km2, jobs=jobs)
    with get_context("fork").Pool(workers) as pool:
        rows = [r for got in pool.imap_unordered(_scan_site, range(len(jobs)), chunksize=1) for r in got]
    _S.clear()
    cols = ["layer", "site_code", "site_name", "site", "watershed_area_km2", "block_km2", "gap_cells",
            "meets", "geometry"]
    out = gpd.GeoDataFrame(pd.DataFrame(rows, columns=cols), geometry="geometry", crs=27700)
    out = out.sort_values(["site", "block_km2"], ascending=[True, False]).reset_index(drop=True)
    log.info("%d stranded blocks in %d watersheds", len(out), out.site.nunique())
    return out


def _replace(path: Path, table: pa.Table) -> None:
    """Write a table over ``path`` in one move, so that an interruption never leaves half a file."""
    pq.write_table(table, path.with_suffix(".part"), compression="zstd")
    os.replace(path.with_suffix(".part"), path)


def prune(workdir: Path, outdir: Path, skip=(), min_km2: float = MIN_KM2) -> gpd.GeoDataFrame:
    """Remove the stranded blocks found by :func:`scan` from the sites' 1 m pieces and 50 m
    bases, except for the ``skip`` sites (``(layer, site_code)`` pairs).  Returns the
    blocks removed."""
    from .refine import base50_dir, base_layer

    workdir = Path(workdir)
    rdir = workdir / "refine"
    found = scan(workdir, outdir, min_km2)
    skip = set(skip)
    found = found[np.array([(a, b) not in skip for a, b in zip(found.layer, found.site_code)], bool)]
    if found.empty:
        return found
    gone = {int(i): shapely.union_all(v.geometry.values) for i, v in found.groupby("site")}
    for g in gone.values():
        shapely.prepare(g)
    changed = 0
    for f in sorted((rdir / "pieces").glob("*.parquet")):
        t = pq.read_table(f)
        d = t.to_pydict()
        hit = False
        for n, (i, w) in enumerate(zip(d["site"], d["wkb"])):
            if i not in gone:
                continue
            g = shapely.from_wkb(w)
            if gone[i].intersects(g):
                # an emptied piece is kept: it says no 1 m path in the window reaches the site
                d["wkb"][n] = shapely.to_wkb(shapely.make_valid(shapely.difference(g, gone[i])))
                hit = True
                changed += 1
        if hit:
            _replace(f, pa.table(d, schema=t.schema))
    p50 = base_layer(workdir, base50_dir(workdir, Path(outdir))).geometry.values
    rb = rdir / "rebase.parquet"
    old = pq.read_table(rb).to_pydict() if rb.exists() else {"site": [], "wkb": []}
    base = dict(zip(old["site"], old["wkb"]))
    for i, g in gone.items():
        if p50[i].intersects(g):
            base[i] = shapely.to_wkb(shapely.make_valid(shapely.difference(p50[i], g)))
    _replace(rb, pa.table({"site": pa.array(list(base), pa.int64()), "wkb": pa.array(list(base.values()), pa.binary())}))
    log.info("pruned %d blocks of %d watersheds (%.1f km2) from %d pieces and their bases",
             len(found), len(gone), found.block_km2.sum(), changed)
    return found


def main(argv=None) -> None:
    """Command line: ``scan`` lists stranded blocks, ``prune`` removes them."""
    ap = argparse.ArgumentParser(prog="python -m protected_area_watersheds.stranded",
                                 description="Find or remove watershed blocks cut off from their site.")
    ap.add_argument("command", choices=["scan", "prune"],
                    help="scan: list the blocks cut off from their site; prune: remove them from the layers")
    ap.add_argument("--workdir", type=Path, default=Path("work"), help="work directory of the run (default: work)")
    ap.add_argument("--outdir", type=Path, default=Path("outputs"), help="the assembled layers")
    ap.add_argument("--min-km2", type=float, default=MIN_KM2,
                    help=f"smallest block to report or remove (default: {MIN_KM2})")
    ap.add_argument("--skip", nargs="*", default=[], help="sites to leave alone, as layer:site_code")
    ap.add_argument("--skip-floodplain", action="store_true",
                    help="also leave alone the sites that the flood maps connect to a river (floodplain.py): "
                         "their blocks may be part of its catchment, which is added next")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if a.command == "scan":
        t = scan(a.workdir, a.outdir, a.min_km2)
    else:
        skip = [tuple(s.split(":", 1)) for s in a.skip]
        f = a.workdir / "refine" / "floodplain_rivers.parquet"
        if a.skip_floodplain and f.exists():
            sites = pd.read_parquet(f.with_name("sites.parquet"), columns=["layer", "site_code"])
            skip += list(sites.loc[pd.read_parquet(f, columns=["site"]).site.unique()].itertuples(index=False, name=None))
        t = prune(a.workdir, a.outdir, skip, a.min_km2)
    if len(t):
        print(t.drop(columns=["geometry", "site"]).sort_values("block_km2", ascending=False).round(2).to_string(index=False))


if __name__ == "__main__":
    main()
