"""Unit tests: each builds a small terrain, network or run by hand and checks one rule of the method."""

from pathlib import Path

import numpy as np
import pytest
import shapely
from shapely.geometry import LineString, box

from protected_area_watersheds import hydrology as h
from protected_area_watersheds.dem import Grid
from protected_area_watersheds.sites import site_cells
from protected_area_watersheds.watersheds import cells_to_polygon


def _upstream(dirs, seeds, block=None):
    nr, nc = dirs.shape
    visited = np.zeros(dirs.size, np.uint8)
    queue = np.empty(dirs.size, np.int32)
    block = np.zeros(dirs.size, np.uint8) if block is None else block.ravel()
    n = h.upstream_cells(dirs.ravel(), nr, nc, np.asarray(seeds, np.int64), visited, queue, block)
    assert not visited.any(), "work buffer must be reset"
    return set(queue[:n].tolist())


def _two_valleys(n=21):
    """Two parallel south-flowing valleys (cols 5 and 15) separated by a ridge at col 10."""
    cols = np.arange(n)
    across = np.minimum(np.abs(cols - 5), np.abs(cols - 15)).astype(np.float32)
    along = np.linspace(20, 0, n, dtype=np.float32)[:, None]  # higher in the north
    return (along + 2 * across[None, :]).astype(np.float32)


def test_depression_is_filled_and_drains():
    z = np.full((9, 9), 10.0, np.float32)
    z[4, 4] = 1.0  # a pit
    z[0, :] = 5.0  # outlet side lower
    orig = z.copy()
    dirs = h.condition_and_route(z, 50.0)
    assert (z >= orig).all()
    _, unreleased = h.flow_accumulation(dirs.ravel(), *dirs.shape)
    assert unreleased == 0
    acc, _ = h.flow_accumulation(dirs.ravel(), *dirs.shape)
    assert acc.sum() > 0
    # the pit drains somewhere (not an internal sink)
    assert dirs[4, 4] < 8


def test_flat_with_nodata_outlet_is_acyclic():
    z = np.zeros((30, 30), np.float32)
    z[0:3, 0:3] = np.nan  # "open sea" in a corner
    dirs = h.condition_and_route(z, 50.0)
    acc, unreleased = h.flow_accumulation(dirs.ravel(), *dirs.shape)
    assert unreleased == 0
    assert dirs[0, 0] == h.NODATA
    assert (dirs[np.isfinite(z)] != h.NODATA).all()
    # every valid cell eventually reaches an outlet
    outlets = dirs.ravel() == h.OUTLET
    assert acc.ravel()[outlets].sum() == np.isfinite(z).sum()


def test_whole_polygon_watershed_covers_both_valleys():
    z = _two_valleys()
    dirs = h.condition_and_route(z.copy(), 50.0)
    nr, nc = dirs.shape
    bottom = nr - 2
    left, right = bottom * nc + 5, bottom * nc + 15
    up_left = _upstream(dirs, [left])
    up_right = _upstream(dirs, [right])
    both = _upstream(dirs, [left, right])
    assert up_left and up_right and not (up_left & up_right)
    assert both == up_left | up_right
    # the valley-floor cell drains its whole valley (interior cells west of the
    # ridge, far enough above the outlet row not to drain straight off the grid)
    west = {r * nc + c for r in range(1, bottom - 4) for c in range(1, 10)}
    assert west <= up_left
    assert not (up_left & {r * nc + c for r in range(nr) for c in range(11, nc)})


def test_site_cells_centre_rule_and_narrow_parts():
    grid = Grid(0, 0, 1000, 1000, 50.0)
    wide = box(100, 100, 400, 400)  # 6 x 6 cells by centre rule
    assert len(site_cells(wide, grid)[0]) == 36
    # a 10 m wide "river" polygon contains almost no cell centres, but must still be captured
    river = LineString([(0, 512), (1000, 512)]).buffer(5, cap_style="flat")
    cells, touched = site_cells(river, grid)
    assert touched.all()
    rows = set((cells // grid.ncols).tolist())
    assert len(cells) >= 20 and rows <= {9, 10}
    tiny = box(601, 601, 603, 603)
    assert len(site_cells(tiny, grid)[0]) == 1
    assert len(site_cells(box(5000, 5000, 6000, 6000), grid)[0]) == 0


def test_cells_to_polygon_area():
    grid = Grid(0, 0, 500, 500, 50.0)
    cells = np.array([0, 1, 2, 12, 55, 99], np.int64)
    poly = cells_to_polygon(cells, grid)
    assert shapely.is_valid(poly)
    assert np.isclose(poly.area, len(cells) * 2500.0)


def test_tributary_site_does_not_capture_main_river_at_confluence():
    # Main river flows south down column 10; a tributary channel runs east along
    # row 10 and joins it.  The tributary site polygon just touches the main river.
    n = 21
    r, c = np.mgrid[0:n, 0:n].astype(np.float32)
    z = (n - r) + 3 * np.abs(c - 10)
    z[10, :10] = (n - 10) + 0.5 * (10 - np.arange(10))
    z = z.astype(np.float32)
    dirs = h.condition_and_route(z.copy(), 50.0)
    acc, _ = h.flow_accumulation(dirs.ravel(), n, n)
    grid = Grid(0, 0, n * 50.0, n * 50.0, 50.0)
    y = grid.ymax - 10.5 * 50
    trib = box(2 * 50, y - 5, 10 * 50 + 10, y + 5)  # ends 10 m into the main-river cell
    seeds, touched = site_cells(trib, grid)
    main_cell = 10 * n + 10
    assert main_cell in set(seeds.tolist())
    mark = np.zeros(n * n, np.uint8)
    keep = h.drop_clipped_seeds(dirs.ravel(), acc, n, n, seeds, touched, mark, 3, 5)
    assert not mark.any()
    kept = seeds[keep]
    assert main_cell not in set(kept.tolist())
    up = _upstream(dirs, kept)
    main_upstream = {rr * n + 10 for rr in range(1, 9)}
    assert not (up & main_upstream)
    assert {10 * n + cc for cc in range(3, 10)} <= up  # the tributary itself is kept


def test_open_sea_mask():
    z = np.full((30, 30), 5.0, np.float32)
    z += np.arange(30, dtype=np.float32)[None, :] * 0.1  # sloping land
    z[:, :12] = -1.8  # sea flat inside a coastal tile
    z[:, 0] = np.nan  # open sea (no tile)
    z[10:20, 20:25] = -3.0  # land below sea level, not joined to the sea
    z[2:5, 13:16] = 1.0  # small coastal flat
    sea = h.open_sea_mask(z.ravel(), 30, 30, 100).reshape(30, 30)
    assert sea[:, 1:12].all()
    assert not sea[:, 12:].any()


def test_upstream_does_not_cross_open_sea():
    # A coast running north-south: land in the west, sea flat in the east.
    # A river enters the sea at row 5; a "cliff" site lies on the coast at row 15.
    n = 21
    r, c = np.mgrid[0:n, 0:n].astype(np.float32)
    z = (10 - c) * 2 + np.abs(r - 5) * 0.5
    z[:, 10:] = -1.0
    z[:, -1] = np.nan
    z = z.astype(np.float32)
    dirs = h.condition_and_route(z.copy(), 50.0)
    sea = h.open_sea_mask(z.ravel(), n, n, 10).reshape(n, n)
    assert sea[:, 10:20].all() and not sea[:, :10].any()
    cliff = [15 * n + 9]
    marine = [rr * n + cc for rr in range(n) for cc in range(10, 12)]  # site in the sea along the coast
    up_cliff = _upstream(dirs, cliff, sea)
    up_marine = _upstream(dirs, marine, sea)
    # the cliff site does not gain land whose water only passes it across the sea
    assert all(i % n <= 9 for i in up_cliff)
    assert len(up_cliff) < 15
    # the marine site gains all the land draining into it directly
    land = {rr * n + cc for rr in range(1, n - 1) for cc in range(1, 10)}
    assert land <= up_marine


def test_ne_site_urls():
    from protected_area_watersheds.sources import NE_SITE_URL, SITE_DATASETS

    # SSSI pages use "S" + the hyperlink field, not ref_code
    assert SITE_DATASETS["sssi"].link_field == "hyperlink"
    assert SITE_DATASETS["sssi"].ne_url("1001904") == NE_SITE_URL + "S1001904"
    for k in ("spa", "sac", "ramsar"):
        ds = SITE_DATASETS[k]
        assert ds.link_field == ds.code_field
        assert ds.ne_url("UK0012549") == NE_SITE_URL + "UK0012549"


def _two_inlets():
    """Land in the west (cols 0-14), sea beyond the DEM in the east (cols 15-29).

    Inlet 1 (rows 10-12, cols 5-14) receives river A from the west at its head and
    the land north and south of it along its length. Inlet 2 (rows 22-23, cols 10-14)
    receives the land around it. Returns (dirs, zone) as flat arrays.
    """
    n = 30
    dirs = np.full((n, n), 2, np.uint8)  # south
    dirs[13:22, :] = 6  # north, towards inlet 1
    dirs[24:, :] = 6  # north, towards inlet 2
    dirs[10:13, :5] = 0  # river A: east into the head of inlet 1
    dirs[22:24, :10] = 0  # east into the head of inlet 2
    dirs[:, 14] = h.OUTLET  # coast
    dirs[:, 15:] = h.NODATA  # sea beyond the DEM
    zone = np.zeros((n, n), np.uint8)
    zone[10:13, 5:15] = 1
    zone[22:24, 10:15] = 1
    dirs[zone == 1] = 0  # flat water inside the DEM
    return n, dirs.ravel(), zone.ravel()


def _plume_trace(route, water, n, site, reach):
    from protected_area_watersheds.plume import near_water

    dist = np.zeros(n * n, np.int32)
    queue = np.empty(n * n, np.int32)
    site = np.asarray(site, np.int64)
    near = near_water(site, water, n, n, reach, dist, queue)
    assert not dist.any(), "work buffer must be reset"
    seeds = np.union1d(site, near)
    return _upstream(route.reshape(n, n), seeds)


def test_plume_follows_rivers_seaward_only():
    from protected_area_watersheds import plume

    n, dirs, zone = _two_inlets()
    water, d = plume.seaward_grid(dirs, np.zeros(n * n, np.uint8), zone, n, n, 50.0,
                                  plume_m=100.0, near_m=50.0)
    route = plume.seaward_directions(dirs, water, d, n, n)
    _, unreleased = h.flow_accumulation(route, n, n)
    assert unreleased == 0
    # water in inlet 1 flows down it, towards the sea
    assert d[11 * n + 6] > d[11 * n + 12] > 0

    def cells(rows, cols):
        return [r * n + c for r in rows for c in cols]

    river_a = set(cells(range(10, 13), range(5)))
    north_lower = set(cells(range(10), range(11, 14)))  # drains into inlet 1 near its mouth
    head = cells(range(10, 13), range(5, 7))
    up_head = _plume_trace(route, water, n, head, 5)
    assert river_a <= up_head
    assert not (north_lower & up_head)  # enters downstream of the site
    mouth = cells(range(10, 13), range(13, 15))
    up_mouth = _plume_trace(route, water, n, mouth, 5)
    assert river_a | north_lower <= up_mouth
    # inlet 2 does not receive inlet 1's rivers, which pass it only out at sea
    up_inlet2 = _plume_trace(route, water, n, cells(range(22, 24), range(10, 15)), 5)
    assert not (river_a & up_inlet2)
    assert set(cells(range(24, 30), range(10, 14))) <= up_inlet2


def test_via_sea_flags_land_reaching_site_through_water(tmp_path):
    from protected_area_watersheds import plume
    from protected_area_watersheds import watersheds as w

    n, dirs, zone = _two_inlets()
    water, d = plume.seaward_grid(dirs, np.zeros(n * n, np.uint8), zone, n, n, 50.0,
                                  plume_m=100.0, near_m=50.0)
    arrays = {"d8": dirs, "acc": h.flow_accumulation(dirs, n, n)[0],
              "sea": np.zeros(n * n, np.uint8), "water": water, "wb": zone.astype(np.int16),
              "wet": water,
              "route": plume.seaward_directions(dirs, water, d, n, n)}
    grids = {}
    for k, a in arrays.items():
        grids[k] = tmp_path / f"{k}.npy"
        np.save(grids[k], a)
    grid = Grid(0, 0, n * 50.0, n * 50.0, 50.0)

    def cell_box(r0, r1, c0, c1):
        return box(c0 * 50 + 1, grid.ymax - r1 * 50 + 1, c1 * 50 - 1, grid.ymax - r0 * 50 - 1)

    w._init_worker(grids, grid, 0.0, reach_m=50.0)
    land_site = w.delineate(("k", "c", "n", shapely.to_wkb(cell_box(5, 7, 2, 4))))
    mouth = w.delineate(("k", "c", "n", shapely.to_wkb(cell_box(10, 13, 13, 15))))
    assert not land_site["via_sea"] and land_site["water_bodies"] == ()
    assert mouth["via_sea"] and mouth["water_bodies"] == (1,)
    assert mouth["watershed_cells"] > 100

    # a marine site holding more sea than there is land behind it: its own sea cells are in
    # its direct trace, and must not hide the river that comes in down the inlet
    marine = w.delineate(("k", "c", "n", shapely.to_wkb(cell_box(0, n, 13, n))))
    assert marine["site_cells"] > marine["watershed_cells"] and marine["via_sea"]
    # the same site away from the inlets has only land that drains straight into it
    coast = w.delineate(("k", "c", "n", shapely.to_wkb(cell_box(26, n, 13, n))))
    assert coast["watershed_cells"] and not coast["via_sea"]


def test_lidar_esri_directions_and_window_edges():
    from protected_area_watersheds.lidar import window_directions

    # ESRI D8: 1 E, 2 SE, 4 S, 8 SW, 16 W, 32 NW, 64 N, 128 NE; 0 = no data
    raw = np.array([[64, 1, 4], [16, 0, 1], [8, 4, 2]], np.uint8)
    d = window_directions(raw)
    assert d[1, 1] == h.NODATA
    assert d[0, 0] == h.OUTLET  # north, off the window
    assert d[0, 1] == 0  # east, stays inside
    assert d[1, 2] == h.OUTLET and d[2, 2] == h.OUTLET and d[2, 0] == h.OUTLET
    assert d[0, 2] == 2  # south
    assert d[1, 0] == h.OUTLET  # west, off the window


def _signatures(dirs, bits):
    from protected_area_watersheds.lidar_bands import label_paths

    nr, nc = dirs.shape
    n = dirs.size
    out = np.zeros(n, np.uint64)
    label_paths(dirs.ravel(), nr, nc, np.ones(n, np.uint8), np.zeros(n, np.uint64),
                bits.ravel(), out, np.zeros(n, np.uint8), np.empty(n, np.int32))
    return out


def test_band_refinement_reproduces_full_fine_labelling():
    from protected_area_watersheds.lidar_bands import refine

    f = 10  # fine cells per coarse cell
    rng = np.random.default_rng(1)
    nf = 200
    r, c = np.mgrid[0:nf, 0:nf].astype(np.float32)
    z = (nf - r) * 0.2 + 3 * np.abs(np.sin(c / 31.0)) * 10 + rng.random((nf, nf)) * 2
    z = z.astype(np.float32)
    fine = h.condition_and_route(z.copy(), 1.0)
    coarse_z = z.reshape(nf // f, f, nf // f, f).mean(axis=(1, 3)).astype(np.float32)
    coarse = h.condition_and_route(coarse_z.copy(), 10.0)
    # three "sites" (bits 1, 2, 4), one nested in another
    sites = [(150, 170, 20, 60), (150, 170, 100, 160), (155, 165, 110, 130)]
    bits = np.zeros((nf, nf), np.uint64)
    for k, (r0, r1, c0, c1) in enumerate(sites):
        bits[r0:r1, c0:c1] |= np.uint64(1 << k)
    cbits = bits[f // 2::f, f // 2::f].copy()  # coarse cell centres
    s50 = _signatures(coarse, cbits).reshape(coarse.shape)
    base = (np.repeat(np.repeat(s50, f, 0), f, 1) | bits).ravel()
    ref = _signatures(fine, bits)
    # band: fine cells in coarse cells within 1 coarse cell of a signature change
    edge = np.zeros(s50.shape, bool)
    for dr, dc in [(0, 1), (1, 0), (1, 1), (1, -1)]:
        a = s50[max(dr, 0):, max(dc, 0):s50.shape[1] + min(dc, 0)]
        b = s50[:s50.shape[0] - dr, max(-dc, 0):s50.shape[1] - max(dc, 0)]
        d = a != b
        edge[max(dr, 0):, max(dc, 0):s50.shape[1] + min(dc, 0)] |= d
        edge[:s50.shape[0] - dr, max(-dc, 0):s50.shape[1] - max(dc, 0)] |= d
    band = edge.copy()
    band[1:] |= edge[:-1]; band[:-1] |= edge[1:]
    band[:, 1:] |= band[:, :-1].copy(); band[:, :-1] |= band[:, 1:].copy()
    active = np.repeat(np.repeat(band, f, 0), f, 1).astype(np.uint8).ravel()
    assert 0 < active.mean() < 0.9
    labels, seen, rounds, expanded = refine(fine.ravel(), nf, nf, active, base, bits.ravel())
    assert (base != ref).any()  # the coarse model alone is wrong somewhere
    assert (labels == ref).all()
    assert seen.mean() < 1.0


def test_dtm_enclosed_nodata_filled_edge_nodata_kept():
    from protected_area_watersheds.lidar_dtm import fill_enclosed_nodata

    z = np.full((10, 10), 5.0, np.float32)
    z[4:6, 4:6] = np.nan  # enclosed hole (e.g. a lake without returns)
    z[4, 3] = 2.0  # lowest rim cell
    z[:, 0] = np.nan  # no-data along the edge (sea)
    n = fill_enclosed_nodata(z.ravel(), 10, 10)
    assert n == 4
    assert np.all(z[4:6, 4:6] == 2.0)
    assert np.isnan(z[:, 0]).all()


def test_dtm_breaching_cuts_thin_embankment_instead_of_distant_spill():
    from protected_area_watersheds.lidar_dtm import condition

    # A hollow (5 m) closed by a thin 7 m embankment to the east, beyond which the
    # ground is 4 m, and by a long 6 m sill to the west (the lower spill point).
    z = np.full((21, 41), 9.0, np.float32)
    z[8:13, 15:25] = 5.0  # hollow
    z[8:13, 25] = 7.0  # embankment (one cell)
    z[8:13, 26:41] = np.linspace(4.0, 3.0, 15)  # lower valley east, to the edge
    z[10, 0:15] = 6.0  # long sill channel west to the edge
    z[10, 0] = 1.0
    dirs_fill, _ = condition(z.copy(), breach=False)
    dirs_breach, stats = condition(z.copy(), breach=True, max_dist=10, max_depth=3.0)

    def exit_col(dirs, r, c):  # follow the flow path from (r, c) to its outlet
        while dirs[r, c] < 8:
            d = dirs[r, c]
            r, c = r + h.DROW[d], c + h.DCOL[d]
        return c

    assert exit_col(dirs_breach, 10, 20) == 40  # the hollow drains east through the embankment
    assert exit_col(dirs_fill, 10, 20) == 0  # filling alone sends it west over the sill
    assert stats["breached"] == 1


def test_dtm_open_sea_mask_stops_at_sea_wall():
    from protected_area_watersheds.lidar_dtm import mask_open_sea

    z = np.full((10, 12), 10.0, np.float32)
    z[:, :4] = 1.0  # intertidal sand against the west edge
    z[:, 4] = 8.0  # sea wall
    z[3:7, 5:9] = 2.0  # reclaimed moss behind the wall, below high water
    n = mask_open_sea(z.ravel(), 10, 12, np.float32(4.0))
    assert n == 40
    assert np.isnan(z[:, :4]).all() and (z[3:7, 5:9] == 2.0).all()


def test_culvert_burning_opens_embankment():
    import shapely
    from rasterio.transform import from_origin

    from protected_area_watersheds.culverts import burn_culverts

    # valley floor at 10 m with a 4 m embankment across it (rows 18-22)
    z = np.full((40, 40), 10.0, np.float32)
    z[18:23, :] = 14.0
    tr = from_origin(0, 40, 1, 1)
    line = shapely.LineString([(20.5, 40 - 16.5), (20.5, 40 - 24.5)])
    zl = z.copy()
    assert burn_culverts(zl, tr, lines=[line]) > 0
    # cut 0.5 m below the channel at its ends
    assert (zl[18:23, 20] == 9.5).all() and (zl[18:23, 5] == 14.0).all()
    zp = z.copy()
    assert burn_culverts(zp, tr, points=[shapely.Point(20.5, 40 - 20.5)], radius=5) > 0
    assert (zp[18:23, 20] == 9.5).all() and (zp[18:23, 5] == 14.0).all()


def test_refine_tile_ids_and_helpers():
    from protected_area_watersheds.refine import (
        dilate,
        fill_from_nearest,
        tile_key,
        tile_origin,
    )

    assert tile_origin("SD4570") == (345000, 470000)
    assert tile_origin("TQ3080") == (530000, 180000)
    assert tile_origin("SV9010") == (90000, 10000)
    assert tile_key(*tile_origin("NZ2560")) == (85, 112)
    m = np.zeros((7, 7), bool)
    m[3, 3] = True
    assert dilate(m, 2).sum() == 25
    v = np.zeros((5, 5), np.uint64)
    known = np.zeros((5, 5), bool)
    v[0, 0], known[0, 0] = 3, True
    v[4, 4], known[4, 4] = 5, True
    f = fill_from_nearest(v, known)
    assert f[1, 1] == 3 and f[3, 3] == 5 and f[0, 0] == 3


def test_refine_seed_rule_keeps_rivers_the_50m_model_counts():
    import shapely

    from protected_area_watersheds.refine import WIN, F, _site_seeds, components

    lab, n = components(np.array([[1, 0, 0], [0, 1, 0], [0, 0, 0], [1, 1, 0]], bool))
    assert n == 2 and lab[0, 0] == lab[1, 1] != lab[3, 0]

    size = WIN * F  # a whole window, 1 m cells
    bbox = (0, 0, size, size)
    site = shapely.box(2000, 2000, 2100, 2100)
    rivers = np.zeros((size, size), bool)
    rivers[size - 2050, 2000:2100] = True  # river through the middle
    rivers[size - 2097, 2000:2100] = True  # river 3 m inside the northern edge
    none50 = np.zeros((WIN, WIN), bool)
    all50 = np.ones((WIN, WIN), bool)
    edge_cell = (size - 2097) * size + 2050
    mid_cell = (size - 2050) * size + 2050
    s_none = set(_site_seeds(site, bbox, rivers, none50).tolist())
    s_all = set(_site_seeds(site, bbox, rivers, all50).tolist())
    # a river through the site always seeds it
    assert mid_cell in s_none and mid_cell in s_all
    # an edge-only river seeds it only where the 50 m model says the land drains there
    assert edge_cell not in s_none and edge_cell in s_all


def test_refine_seed_rule_ignores_small_watershed_blob():
    """A tiny site's 50 m watershed covers the ground right next to it, so that
    alone must not make a river clipping its edge count."""
    import shapely

    from protected_area_watersheds.refine import WIN, F, _site_seeds, dilate

    size = WIN * F
    bbox = (0, 0, size, size)
    site = shapely.box(2000, 2000, 2100, 2100)
    rivers = np.zeros((size, size), bool)
    rivers[size - 2097, 1000:3000] = True  # brook along the northern edge, 2 km long
    edge_cell = (size - 2097) * size + 2050
    blob = np.zeros((WIN, WIN), bool)
    blob[WIN - 2100 // F:WIN - 2000 // F, 2000 // F:2100 // F] = True
    blob = dilate(blob, 2)  # the site plus 100 m around it
    upstream = blob.copy()
    upstream[WIN - 2100 // F:WIN - 2050 // F, 1000 // F:2100 // F] = True  # brook west of it too
    assert edge_cell not in set(_site_seeds(site, bbox, rivers, blob).tolist())
    assert edge_cell in set(_site_seeds(site, bbox, rivers, upstream).tolist())


def test_stitch_next_mask_breaks_cycles():
    from protected_area_watersheds.refine import _next_mask

    a = np.packbits(np.array([1, 0, 0, 0, 0, 0, 0, 0], bool))
    b = np.packbits(np.array([0, 1, 0, 0, 0, 0, 0, 0], bool))
    assert _next_mask(a, a, []) is None  # unchanged
    assert _next_mask(b, a, [a]) is b  # first change is taken as is
    # back to a mask already used: a cycle, so take the union of all seen
    u = _next_mask(a, b, [a, b])
    assert np.array_equal(u, a | b)
    assert _next_mask(a, u, [a, b, u]) is None  # the union absorbs further flips


def test_seam_length_counts_only_tile_edges_off_the_50m_boundary():
    import shapely

    from protected_area_watersheds.refine import TILE, _seam_length

    p50 = shapely.box(0, 0, 2 * TILE, TILE)
    # the 1 m answer stops at the edge between tiles (0, 0) and (1, 0): a seam of one tile height
    g = shapely.box(0, 0, TILE, TILE)
    assert abs(_seam_length(g, p50, {(0, 0), (1, 0)}) - TILE) < 1
    assert _seam_length(p50, p50, {(0, 0), (1, 0)}) == 0


def test_exact_windows_join_to_the_whole_grid_answer():
    """Two windows labelled separately and joined through their exits match one labelling
    of the whole grid, including a site whose catchment crosses the window edge."""
    import numpy as np

    from protected_area_watersheds.hydrology import DCOL, DROW
    from protected_area_watersheds.lidar_bands import label_paths, label_paths_core

    rng = np.random.default_rng(3)
    nr, nc = 30, 60
    z = rng.random((nr, nc)) + np.linspace(60, 0, nc)[None, :] + np.abs(np.arange(nr) - 15)[:, None] * 0.5
    dirs = np.full(nr * nc, 8, np.uint8)
    for r in range(nr):
        for c in range(nc):
            best, bd = z[r, c], 8
            for d in range(8):
                rr, cc = r + DROW[d], c + DCOL[d]
                if 0 <= rr < nr and 0 <= cc < nc and z[rr, cc] < best:
                    best, bd = z[rr, cc], d
            dirs[r * nc + c] = bd
    bits = np.zeros(nr * nc, np.uint64)
    bits[np.arange(nr) * nc + 45] = 1  # a site across the right window, fed from the left one
    bits[rng.random(nr * nc) < 0.02] |= 2
    act, base = np.ones(nr * nc, np.uint8), np.zeros(nr * nc, np.uint64)
    full = np.zeros(nr * nc, np.uint64)
    label_paths(dirs, nr, nc, act, base, bits, full, np.zeros(nr * nc, np.uint8), np.empty(nr * nc, np.int32))
    out, ex = np.zeros(nr * nc, np.uint64), np.full(nr * nc, -1, np.int64)
    done, st = np.zeros(nr * nc, np.uint8), np.empty(nr * nc, np.int32)
    for c0, c1 in ((0, 30), (30, 60)):
        label_paths_core(dirs, nr, nc, act, base, bits, 0, nr, c0, c1, out, ex, done, st)

    def sig(i):
        lab = np.uint64(0)
        while True:
            lab |= out[i]
            if ex[i] < 0:
                return lab
            i = int(ex[i])

    joined = np.array([sig(i) for i in range(nr * nc)], np.uint64)
    assert (ex >= 0).any() and (joined == full).all()
    assert (full.reshape(nr, nc)[:, :30] & 1).sum() > 0


def test_member_codes_follows_rings_across_windows():
    from protected_area_watersheds import refine as R

    T, XB = R.TILE, R.XBITS
    n = 4 * T
    y = T - 1 - 10
    e_in = (T << XB) | y  # first cell of window (1,0), on its left column, row 10
    e_far = ((2 * T) << XB) | y  # a cell in a window outside the join
    out0, ex0 = np.zeros(n, np.uint64), np.full(n, -1, np.int64)
    out1, ex1 = np.zeros(n, np.uint64), np.full(n, -1, np.int64)
    rings = {((0, 0), 7): (out0, ex0, 0), ((1, 0), 7): (out1, ex1, 0)}
    codes = np.array([e_in, e_far])
    def outside(i, x, yy):
        return np.asarray(x) >= 2 * T
    out1[int(R._ring_pos(10, 0))] = 1  # in window (1,0) that cell reaches the site
    assert R.member_codes(7, codes, rings, outside).tolist() == [True, True]
    out1[int(R._ring_pos(10, 0))] = 0
    assert R.member_codes(7, codes, rings, outside).tolist() == [False, True]
    # the path goes on into window (2,0), outside the join: base membership there
    ex1[int(R._ring_pos(10, 0))] = e_far
    assert R.member_codes(7, codes, rings, outside).tolist() == [True, True]


def test_gridref_bounds():
    from protected_area_watersheds.dtm_sources import gridref_bounds

    assert gridref_bounds("NT20") == (320000, 600000, 330000, 610000)
    assert gridref_bounds("NT20NE") == (325000, 605000, 330000, 610000)
    assert gridref_bounds("NT2004") == (320000, 604000, 321000, 605000)
    assert gridref_bounds("SH2281") == (222000, 381000, 223000, 382000)


def test_read_dtm_fills_gaps_in_priority_order(tmp_path):
    import rasterio
    from rasterio.transform import from_origin

    from protected_area_watersheds.refine import read_dtm

    def write(path, arr, res):
        with rasterio.open(path, "w", driver="GTiff", height=arr.shape[0], width=arr.shape[1], count=1,
                           dtype="float32", crs="EPSG:27700", nodata=-9999,
                           transform=from_origin(1000, 1010, res, res)) as dst:
            dst.write(arr.astype("float32"), 1)

    first = np.full((10, 10), 5.0)
    first[:, 5:] = -9999  # gap in the east half
    write(tmp_path / "a.tif", first, 1.0)
    second = np.full((20, 20), 7.0)  # 50 cm, everywhere
    second[:, 10:12] = 9.0  # the two 50 cm columns of 1 m column 5
    write(tmp_path / "b.tif", second, 0.5)
    z = read_dtm([tmp_path / "a.tif", tmp_path / "b.tif"], (1000, 1000, 1010, 1010))
    assert (z[:, :5] == 5.0).all()  # the first source wins where it has data
    assert np.allclose(z[:, 5], 9.0) and np.allclose(z[:, 6:], 7.0)


def test_gap_ends_take_coarse_membership():
    """A 1 m path stopping against a hole in the DTM, or against the sea (an estuary head
    or the coast), takes the 50 m answer of the cell where it stops; an outlet at the edge
    of the window is not an end."""
    from protected_area_watersheds.refine import _gap_ends

    n = 6
    dirs = np.zeros((n, n), np.uint8)
    valid = np.ones((n, n), bool)
    nocov = np.zeros((n, n), bool)
    valid[2, 0] = False  # sea (not a coverage gap)
    valid[2, 5] = nocov[2, 5] = False, True  # survey gap
    dirs[~valid] = 255
    dirs[2, 1] = dirs[2, 4] = dirs[5, 3] = 8  # cells draining off the data
    ends = _gap_ends(dirs.reshape(-1), valid.reshape(-1), nocov.reshape(-1), n).reshape(n, n)
    assert ends[2, 4] and ends[2, 1] and not ends[5, 3]
    assert ends.sum() == 2


def test_culvert_is_extended_and_cut_below_the_channel():
    """A culvert mapped only part-way through an embankment still opens it."""
    import shapely
    from rasterio.transform import from_origin

    from protected_area_watersheds.culverts import burn_culverts

    z = np.full((40, 40), 10.0, np.float32)
    z[:, 18:22] = 14.0  # embankment, columns 18-21
    line = shapely.LineString([(19.5, 20.5), (20.5, 20.5)])  # mapped across its crest only
    burn_culverts(z, from_origin(0, 40, 1, 1), lines=[line])
    assert (z[19, 15:25] <= 9.5 + 1e-6).all()


def test_dense_urban_block_enclosed_by_the_watershed_is_added():
    import shapely

    import protected_area_watersheds.refine as R

    g = shapely.box(0, 0, 1000, 1000).difference(shapely.box(400, 400, 600, 600))
    p50 = shapely.box(0, 0, 1000, 1000)
    nr, nc = R.GRID_R * R.CELL // R.DENSITY_CELL, R.GRID_C * R.CELL // R.DENSITY_CELL
    R._A["density"] = np.full((nr, nc), 20.0, np.float32)
    try:
        assert R._fill_urban(g, p50).area == p50.area
        R._A["density"] = np.full((nr, nc), 5.0, np.float32)
        assert R._fill_urban(g, p50).area == g.area
    finally:
        R._A.clear()


def test_exits_into_band_windows_use_the_band_pieces(tmp_path):
    import pyarrow as pa
    import pyarrow.parquet as pq

    from protected_area_watersheds.refine import TILE, _base_member

    # Site 0's 50 m base covers the whole of windows (0, 0) and (1, 0); its 1 m band
    # pieces in (1, 0) cover only the left half of that window, and (0, 0) has none.
    p50 = [shapely.box(0, 0, 2 * TILE, TILE)]
    piece = shapely.box(TILE, 0, TILE + TILE // 2, TILE)
    pq.write_table(pa.table({"site": pa.array([0], pa.int32()), "wkb": pa.array([piece.wkb], pa.binary())}),
                   tmp_path / "1_0.parquet")
    member = _base_member(tmp_path, p50, latest={})
    x = np.array([10, TILE + 10, 2 * TILE - 10])
    y = np.array([10, 10, 10])
    assert member(0, x, y).tolist() == [True, True, False]
    # once the site has an exact labelling in (1, 0), its pieces there are not used
    member = _base_member(tmp_path, p50, latest={((1, 0), 0): "f"})
    assert member(0, x, y).tolist() == [True, True, True]



def test_join_keeps_empty_pieces():
    import shapely

    from protected_area_watersheds.refine import _merge_pieces

    full = shapely.to_wkb(shapely.box(0, 0, 10, 10))
    empty = shapely.to_wkb(shapely.Polygon())
    old = {"site": [1, 2], "wkb": [full, full]}
    out = dict(_merge_pieces(old, {2: empty, 3: full}))
    # site 1 untouched, site 2's joined answer is empty but still recorded, site 3 added
    assert out[1] == full and out[3] == full
    assert shapely.from_wkb(out[2]).is_empty


def test_routed_mask_gives_undrawn_water_its_route(monkeypatch):
    import numpy as np
    import shapely

    import protected_area_watersheds.refine as R

    for k, v in {"GRID_R": 40, "GRID_C": 40, "GRID_TOP": 2000, "GRID_TOPC": 40, "CELL": 50,
                 "TILE": 500, "MARGIN": 50, "WIN": 12}.items():
        monkeypatch.setattr(R, k, v)
    n = 40
    route = np.full(n * n, 6, np.uint8)  # land drains north, away from the water
    water = np.zeros(n * n, np.uint8)
    sea = np.zeros(n * n, np.uint8)
    d8 = np.zeros(n * n, np.uint8)
    # a tidal channel on row 25 draining east: classed as sea (undrawn) up to column 15,
    # drawn water from column 16, where the watershed of a site downstream begins
    for c in range(9, 21):
        route[25 * n + c], water[25 * n + c], sea[25 * n + c] = 0, 1, int(c <= 15)
    # undrawn water on row 22 draining west, away from the site, to an outlet
    for c in range(8, 13):
        route[22 * n + c], water[22 * n + c], sea[22 * n + c] = 4, 1, 1
    route[22 * n + 8] = 254
    rt = {"route": route, "water": water, "sea": sea, "d8": d8}
    geom = shapely.box(16 * 50, 2000 - 27 * 50, 21 * 50, 2000 - 24 * 50)  # rows 24-26, columns 16-20
    key = (1, 1)  # window rows 19-30, columns 9-20
    m = np.zeros((12, 12), bool)
    m[24 - 19:27 - 19, 16 - 9:21 - 9] = True
    out = R._routed_mask(key, geom, m, rt)
    assert out[25 - 19, 0:7].all()  # the undrawn channel upstream of the site joins it
    assert not out[22 - 19, 0:4].any()  # water draining away stays out
    assert (out & ~m).sum() == 7


def test_assembly_leaves_open_sea_out_but_keeps_the_site():
    import shapely

    import protected_area_watersheds.refine as R

    T = R.TILE
    p50 = shapely.box(0, 0, 2 * T, T)  # 50 m watershed over two tiles
    site = shapely.box(T + 100, 100, T + 300, 300)  # a site partly in the sea
    piece = shapely.box(0, 0, T, T)  # the 1 m answer of tile (0, 0): all of it
    sea = shapely.box(T - 500, 0, T, T)  # undrawn water along the tile's east edge
    R._A.clear()
    R._A.update(p50=[p50], sites=[site], parts={0: ([(0, 0)], [shapely.to_wkb(piece)])},
                simplify=0.0, fallback=False, density=None, undrawn={(0, 0): sea})
    try:
        _, wkb, _, _ = R._assemble_site(0)
    finally:
        R._A.clear()
    g = shapely.from_wkb(wkb)
    assert g.contains(site)
    assert not g.intersects(shapely.box(T - 400, 400, T - 100, T - 400))  # sea left out
    assert abs(g.area - (2 * T * T - 500 * T)) < 1.0


def test_routed_mask_on_an_offset_grid(monkeypatch):
    """A grid whose bottom edge is not northing 0 (Scotland's) indexes rows from its top."""
    import protected_area_watersheds.refine as R

    for k, v in {"GRID_R": 40, "GRID_C": 30, "GRID_TOP": 3000, "GRID_TOPC": 60, "CELL": 50,
                 "TILE": 500, "MARGIN": 50, "WIN": 12}.items():
        monkeypatch.setattr(R, k, v)
    nr, nc = 40, 30
    route = np.full(nr * nc, 6, np.uint8)
    water = np.zeros(nr * nc, np.uint8)
    sea = np.zeros(nr * nc, np.uint8)
    d8 = np.zeros(nr * nc, np.uint8)
    for c in range(9, 21):  # undrawn channel on row 25 draining east into the site
        route[25 * nc + c], water[25 * nc + c], sea[25 * nc + c] = 0, 1, 1
    rt = {"route": route, "water": water, "sea": sea, "d8": d8}
    # rows 24-26 (northings 3000 - 27*50 .. 3000 - 24*50), columns 16-20
    geom = shapely.box(16 * 50, 3000 - 27 * 50, 21 * 50, 3000 - 24 * 50)
    key = (1, 3)  # window top northing 2000 + 50 -> row 19; columns 9-20
    m = np.zeros((12, 12), bool)
    out = R._routed_mask(key, geom, m, rt)
    assert out[25 - 19].all() and out.sum() == 12  # the whole channel reaches the site


def test_set_grid_reads_the_region(tmp_path):
    import protected_area_watersheds.refine as R
    from protected_area_watersheds.regions import write_region

    write_region(tmp_path, "scotland")
    try:
        R.set_grid(tmp_path)
        assert (R.GRID_TOP, R.GRID_R, R.GRID_C) == (1230000, 15000, 9800)
        g = R._grid()
        assert (g.nrows, g.ncols, g.ymin) == (15000, 9800, 480000.0)
    finally:
        R.set_grid(tmp_path / "england")  # no region.json: England
    assert (R.GRID_TOP, R.GRID_R, R.GRID_C) == (700000, 14000, 14000)


def test_refine_seed_rule_lets_rivers_pass_under_a_canal():
    """A river crossing a site inside a mapped structure (an aqueduct carrying a canal, a
    long culvert) never seeds it, whatever the 50 m model says; any other river through a
    site (a meadow, a wetland, a lake) seeds it as before, also where a short culvert or
    one covering only part of its way lies in the site."""
    import shapely

    from protected_area_watersheds.refine import PIPED_MIN_M, UNDER_M, WIN, F, _raster, _site_seeds

    size = WIN * F
    bbox = (0, 0, size, size)
    canal = shapely.box(1000, 2000, 3000, 2030)  # 30 m wide, west to east
    rivers = np.zeros((size, size), bool)
    rivers[size - 3000:size - 1000, 2000] = True  # a river from north to south, under it
    cross = (size - 2015) * size + 2000
    all50 = np.ones((WIN, WIN), bool)

    def seeds(site, rivers, line=None, under_min=0.0, cap="round"):
        under = None if line is None else _raster([shapely.LineString(line).buffer(UNDER_M, cap_style=cap)], bbox)
        return set(_site_seeds(site, bbox, rivers, all50, under=under, under_min=under_min).tolist())

    assert cross in seeds(canal, rivers)
    s = seeds(canal, rivers, [(1500, 2015), (2500, 2015)])
    assert cross not in s and cross + 10 not in s  # nor the canal's cells over the river
    assert cross + 100 in s  # the rest of the canal does
    # a meadow the river flows through: a culvert under a track covers part of its way
    meadow = shapely.box(1800, 1700, 2200, 2300)
    inside = (size - 2000) * size + 2000
    assert inside in seeds(meadow, rivers, [(2000, 1900), (2000, 2100)], PIPED_MIN_M, "flat")
    # piped all the way: it passes under the site, unless the site is just a clipped corner
    whole = [(2000, 1650), (2000, 2350)]
    assert inside not in seeds(meadow, rivers, whole, PIPED_MIN_M, "flat")
    strip = shapely.box(1800, 1985, 2200, 2015)
    assert inside in seeds(strip, rivers, whole, PIPED_MIN_M, "flat")
    # a river that flows into a lake through a culvert and ends there is not crossing it
    lake = shapely.box(1900, 2500, 2100, 3100)
    short = rivers.copy()
    short[:size - 2700, 2000] = False  # the river ends in the lake
    end = (size - 2600) * size + 2000
    assert end in seeds(lake, short, [(2000, 2450), (2000, 2700)], PIPED_MIN_M, "flat")


def test_refine_canal_sites():
    """A site is a canal when most of its area lies along an OSM canal."""
    import geopandas as gpd
    import shapely

    from protected_area_watersheds.refine import _canal_sites

    canal = gpd.GeoSeries([shapely.LineString([(0, 0), (1000, 0)])], crs=27700)
    sites = gpd.GeoSeries([shapely.box(100, -15, 900, 15), shapely.box(100, -300, 900, 300),
                           shapely.box(5000, 0, 5100, 100)], crs=27700)
    assert _canal_sites(sites, canal).tolist() == [True, False, False]
    assert not _canal_sites(sites, canal[:0]).any()


def _links(*lines, form="inlandRiver"):
    """Open Rivers style links joined end to end within each line."""
    import geopandas as gpd

    rows = []
    for n, pts in enumerate(lines):
        for k in range(len(pts) - 1):
            rows.append(dict(form=form, flow_direction="in direction", start_node=f"{n}.{k}",
                             end_node=f"{n}.{k + 1}", geometry=shapely.LineString(pts[k:k + 2])))
    return gpd.GeoDataFrame(rows, crs=27700)


def test_stranded_block_followed_down_the_flow_grid():
    """A block upstream of land outside the watershed is stranded; the path's gap is counted
    in 50 m cells and ends at the site."""
    from protected_area_watersheds import stranded

    nr = nc = 40
    d8 = np.full(nr * nc, 2, np.uint8)  # everything flows south
    acc = np.repeat(np.arange(1, nr + 1), nc)
    grid = dict(x0=0, y1=nr * 50, nr=nr, nc=nc, d8=d8, acc=acc, sea=np.zeros(nr * nc, bool), water=None)
    site = shapely.box(500, 0, 1000, 300)
    block = shapely.box(500, 1500, 1000, 2000)
    near = shapely.box(500, 0, 1000, 600)
    geom = shapely.union(block, near)
    assert len(stranded.blocks(geom)) == 2
    gap, meets = stranded.follow_outlet(block, geom, site, grid)
    assert meets == "watershed" and gap == 18  # 1,500 m down to 600 m
    gap, meets = stranded.follow_outlet(block, shapely.union(block, site), site, grid)
    assert meets == "site" and gap > stranded.GAP_CELLS
    # tidal water on the way ends the path there
    grid["sea"] = np.repeat(np.arange(nr) == 20, nc)
    assert stranded.follow_outlet(block, geom, site, grid)[1] == "tidal"


def test_stranded_block_kept_when_its_river_runs_inside_the_site():
    from protected_area_watersheds import stranded

    site = shapely.box(0, 0, 100, 100)
    block = shapely.box(0, 500, 100, 600)
    through = _links([(50, 550), (50, 300), (50, -50)])
    beside = _links([(50, 550), (150, 300), (150, -50)])
    assert stranded.Rivers(through).inside_m(block, site) == 100
    assert stranded.Rivers(beside).inside_m(block, site) == 0
    # flowing the other way, the river never comes down to the site; a canal never counts
    assert stranded.Rivers(through.assign(flow_direction="in opposite direction")).inside_m(block, site) == 0
    assert stranded.Rivers(_links([(50, 550), (50, -50)], form="canal")).inside_m(block, site) == 0


def _flat_grid(n=60, acc=2000):
    return dict(x0=0, y1=n * 50, nr=n, nc=n, acc=np.full(n * n, acc))


def test_river_beside_a_flooded_meadow_is_connected():
    """A river 20 m outside a meadow floods it if the flood zone joins them; one the
    watershed holds already, or that has just left the site, is not counted again."""
    import geopandas as gpd

    from protected_area_watersheds import floodplain, stranded

    meadow = shapely.box(1000, 1000, 1200, 1400)
    slopes = shapely.box(1000, 1000, 1500, 1400)
    rivers = stranded.Rivers(_links([(980, 2000), (980, 1200), (980, 500)]))
    grid = _flat_grid()
    assert floodplain.passing(meadow, slopes, rivers, grid) == [0, 1]
    assert floodplain.passing(meadow, shapely.box(900, 400, 4000, 2100), rivers, grid) == []
    # a watershed far smaller than the river's 5 km2 holds the bank, not the river
    assert floodplain.passing(meadow, shapely.box(900, 400, 1500, 2100), rivers, grid) == [0, 1]
    # nor does it hold a river that runs inside the site; the reach that enters it counts
    inner = shapely.box(960, 1000, 1200, 1400)
    assert floodplain.passing(inner, shapely.box(900, 400, 1500, 2100), rivers, grid) == [0, 1]
    assert floodplain.passing(inner, shapely.box(900, 400, 4000, 2100), rivers, grid) == []
    assert not floodplain.through(inner, 0, rivers, grid) and floodplain.through(inner, 1, rivers, grid)
    assert floodplain.passing(meadow, slopes, rivers, _flat_grid(acc=100)) == []  # 0.25 km2
    zone = gpd.GeoSeries([shapely.box(900, 500, 1150, 2000)], crs=27700)
    used, share = floodplain.flooded(meadow, [0, 1], rivers, zone)
    assert used == [0, 1] and abs(share - 0.75) < 0.03
    # a flood zone the river does not reach (surface water, another river) does not count
    apart = gpd.GeoSeries([shapely.box(1050, 900, 1300, 1500)], crs=27700)
    assert floodplain.flooded(meadow, [0, 1], rivers, apart) == ([], 0.0)
    # the burn leaving a loch passes close to it, but its water has been through the loch
    burn = stranded.Rivers(_links([(1100, 1800), (1100, 1050), (1100, 960), (1300, 940)]))
    assert floodplain.through(meadow, 2, burn, grid) and not floodplain.through(meadow, 1, rivers, grid)


def test_tidal_river_brings_the_land_upstream_only():
    """Beside a tidal reach the trace follows river water down through it: the land above
    the site counts, that draining to the estuary below does not."""
    from protected_area_watersheds import floodplain

    n = 60
    south = np.full(n * n, 2, np.uint8).reshape(n, n)
    route = south.copy()
    route[45, :19], route[45, 20:] = 0, 4  # a row far below the site drains across to the river
    water = np.zeros((n, n), np.uint8)
    water[20:, 19] = 1  # the river is tidal from y = 2,000 m down
    grid = dict(_flat_grid(n), d8=south.reshape(-1), route=route.reshape(-1), sea=np.zeros(n * n, np.uint8),
                water=water.reshape(-1))
    old = floodplain.MIN_KM2
    floodplain.MIN_KM2 = 0.01
    try:
        total, new, tidal = floodplain.new_land(shapely.LineString([(980, 1200), (980, 1000)]),
                                                shapely.box(0, 0, 1, 1), grid, {})
    finally:
        floodplain.MIN_KM2 = old
    assert tidal and total == new == 40 * 0.0025


def test_stretch_leaves_out_a_larger_rivers_cells():
    from protected_area_watersheds import floodplain

    grid = _flat_grid(acc=4000)  # 10 km2
    grid["acc"].reshape(60, 60)[50:, :] = 400_000  # a large river's cells from y = 500 m down
    link = shapely.LineString([(1010, 2900), (1010, 100)])
    got = floodplain.stretch(link, link, grid)
    assert abs(got.bounds[1] - 500) <= 10 and got.bounds[3] == 2900
    assert floodplain.stretch(shapely.LineString([(1010, 300), (1010, 200)]), link, grid).is_empty


def test_twin_channel_counts_with_its_river():
    """A second channel 20 m away that the 50 m grid leaves dry is the same river; a
    crossing stream, a canal and a larger river beside it are not."""
    from protected_area_watersheds import floodplain, stranded

    grid = _flat_grid(acc=4000)  # 10 km2
    links = _links([(1010, 2900), (1010, 100)], [(1030, 2900), (1030, 100)], [(500, 900), (1500, 900)])
    line = shapely.LineString([(1010, 1400), (1010, 800)])
    assert floodplain.twins(line, 0, stranded.Rivers(links), grid).bounds == (1030, 800, 1030, 1400)
    links.loc[1, "form"] = "canal"
    assert floodplain.twins(line, 0, stranded.Rivers(links), grid).is_empty
    grid["acc"].reshape(60, 60)[:, 21] = 400_000  # the cells at x = 1,050-1,100 m: a large river
    links = _links([(1030, 2900), (1030, 100)], [(1055, 2900), (1055, 100)])
    line = shapely.LineString([(1030, 1400), (1030, 800)])
    assert floodplain.twins(line, 0, stranded.Rivers(links), grid).is_empty


def test_side_arm_takes_its_rivers_catchment():
    from protected_area_watersheds import floodplain, stranded

    rivers = stranded.Rivers(_links([(1000, 2900), (1000, 2000), (1000, 100)], [(1000, 2000), (1500, 1500)]))
    rivers.start[2] = rivers.end[0]  # the arm leaves the river where its first link ends
    rivers.into = {}
    for k, b in enumerate(rivers.end):
        rivers.into.setdefault(b, []).append(k)
    grid = _flat_grid(acc=4)
    grid["acc"].reshape(60, 60)[:, 20] = 4000  # the river's column of the flow grid
    assert floodplain.feeder(1, rivers, grid) == (1, 10.0)
    assert floodplain.feeder(2, rivers, grid) == (0, 10.0)


def test_areas_group_close_parts():
    from protected_area_watersheds import floodplain

    a, b, c = shapely.box(0, 0, 100, 100), shapely.box(150, 0, 250, 100), shapely.box(900, 0, 1000, 100)
    crumb = shapely.box(2000, 0, 2010, 10)
    got = floodplain.areas(shapely.multipolygons([a, b, c, crumb]))
    assert sorted(round(g.area) for g in got) == [10000, 20000]


def test_river_site_is_mostly_channel():
    from protected_area_watersheds import floodplain, stranded

    rivers = stranded.Rivers(_links([(0, 0), (0, 2000)]))
    assert floodplain.river_site(shapely.box(-15, 0, 15, 2000), rivers)
    assert not floodplain.river_site(shapely.box(-300, 0, 300, 2000), rivers)


def test_borrowed_labelling_shares_paths_of_another_site(tmp_path):
    from protected_area_watersheds import refine as R

    (tmp_path / "exact").mkdir()
    ex = np.arange(16, dtype=np.int64).reshape(4, 4)
    np.savez(tmp_path / "exact" / "3_4_1_0.npz", sites=np.array([7]), out=np.ones((4, 4), np.uint64), exit=ex)
    ends = ex.copy()
    ends[0, 0] = -1  # a path that ends inside takes its own site's 50 m answer: not shared
    np.savez(tmp_path / "exact" / "5_4_1_0.npz", sites=np.array([7]), out=np.ones((4, 4), np.uint64), exit=ends)
    left = R._borrow(tmp_path, 2, {(3, 4): {9, 8}, (5, 4): {9}, (6, 4): {9}}, workers=1)
    assert left == {(5, 4): {9}, (6, 4): {9}}
    done = R._exact_done(tmp_path)
    got = R._load_exact(done[((3, 4), 9)])
    assert got["sites"].tolist() == [8, 9] and (got["exit"] == ex).all() and not got["out"].any()
    assert done[((3, 4), 7)].name == "3_4_1_0.npz"


def test_river_brings_only_land_the_watershed_lacks():
    from protected_area_watersheds import floodplain

    n = 60
    south = np.full(n * n, 2, np.uint8)  # everything flows south
    grid = dict(_flat_grid(n), d8=south, route=south, sea=np.zeros(n * n, np.uint8), water=None)
    line = shapely.LineString([(980, 1200), (980, 1000)])
    work = {}
    total, new, tidal = floodplain.new_land(line, shapely.box(0, 0, 1, 1), grid, work)
    assert not tidal and total == new == 40 * 0.0025  # one column of cells, from the top down to y = 1,000
    total, new, _ = floodplain.new_land(line, shapely.box(900, 2000, 1000, 3000), grid, work)
    assert total == 0.1 and abs(new - 0.05) < 1e-9


def test_river_name_prefers_the_river_and_keeps_the_welsh_name():
    from protected_area_watersheds.stranded import river_name

    assert river_name("Afon Hafren", "River Severn") == "River Severn (Afon Hafren)"
    assert river_name("Wall Ridge Reach", "River Ouse") == "River Ouse"
    assert river_name("River Thames", "River Isis") == "River Thames"
    assert river_name("Mill Avon", None) == "Mill Avon"
    assert river_name(None, float("nan")) == ""


def test_floodplain_fields_describe_connected_sites_only(tmp_path):
    import geopandas as gpd
    import pandas as pd

    from protected_area_watersheds import publish

    (tmp_path / "refine").mkdir()
    pd.DataFrame({"layer": ["sssi", "sssi", "sac"], "site_code": ["1", "2", "2"]}).to_parquet(
        tmp_path / "refine" / "sites.parquet")
    sheds = [shapely.box(0, 0, 3000, 1000), shapely.box(0, 0, 9000, 9000)]
    g = gpd.GeoDataFrame({"site_code": ["2", "1"], "via_sea": [False, True], "watershed_area_km2": [81.0, 3.0]},
                         geometry=sheds[::-1], crs=27700)
    plain = publish.floodplain_fields(tmp_path, "sssi", g)
    assert not plain.floodplain_river.any() and (plain.flood_rivers == "").all()
    assert (plain.watershed_area_local_km2 == plain.watershed_area_km2).all()
    # site 1 (SSSI 2) had 2 km2, of which 1 is no longer in its watershed; site 2 is the SAC
    gpd.GeoDataFrame({"site": [1, 2], "rivers": ["River Ouse; Old Ouse", ""]},
                     geometry=[shapely.box(8000, 0, 10000, 1000), sheds[0]], crs=27700).to_parquet(
        tmp_path / "refine" / "floodplain_sites.parquet")
    for _ in range(2):  # running it again changes nothing
        g = publish.floodplain_fields(tmp_path, "sssi", g)
        assert list(g.columns) == ["site_code", "via_sea", "floodplain_river", "flood_rivers",
                                   "watershed_area_km2", "watershed_area_local_km2", "geometry"]
        assert g.floodplain_river.tolist() == [True, False]
        assert g.flood_rivers.tolist() == ["River Ouse; Old Ouse", ""]
        assert g.watershed_area_local_km2.tolist() == [1.0, 3.0]
    sac = publish.floodplain_fields(tmp_path, "sac", g[g.site_code == "2"])
    assert sac.floodplain_river.all() and sac.flood_rivers.tolist() == [""]


def test_large_boxes_are_split_without_gaps():
    from protected_area_watersheds.floodplain import _split

    assert _split((0, 0, 4000, 5000)) == [(0, 0, 4000, 5000)]
    got = _split((10, 20, 12010, 5021))
    assert len(got) == 6 and shapely.union_all(shapely.box(*np.array(got).T)).equals(shapely.box(10, 20, 12010, 5021))


def test_region_file_keeps_the_extent_of_a_small_run(tmp_path):
    from protected_area_watersheds.regions import REGIONS, region_of, write_region

    box = (0, 20_000, 165_000, 45_000)
    write_region(tmp_path, "england", box)
    r = region_of(tmp_path)
    assert (r.key, r.bounds) == ("england", box)
    assert [e.name for e in r.extracts] == ["england"]  # the northern extract lies outside
    write_region(tmp_path, "england", box)  # the same run again is fine
    with pytest.raises(RuntimeError):
        write_region(tmp_path, "england", REGIONS["england"].bounds)
    with pytest.raises(RuntimeError):
        write_region(tmp_path, "wales", box)


def test_sites_are_chosen_apart_from_the_extent(tmp_path):
    from protected_area_watersheds.regions import REGIONS, region_of, write_region

    grid, box = (0, 0, 250_000, 100_000), (0, 20_000, 165_000, 45_000)
    assert REGIONS["england"].box() is None  # every site
    assert write_region(tmp_path / "a", "england", grid).box() == grid
    write_region(tmp_path / "b", "england", grid, box)
    r = region_of(tmp_path / "b")
    assert (r.bounds, r.box()) == (grid, box)
    with pytest.raises(RuntimeError):  # a run of other sites needs its own directory
        write_region(tmp_path / "b", "england", grid)
    write_region(tmp_path / "c", "england", None, box)  # the whole grid, a few sites
    assert (region_of(tmp_path / "c").bounds, region_of(tmp_path / "c").box()) == (REGIONS["england"].bounds, box)


def test_prune_with_nothing_cut_off(tmp_path, monkeypatch):
    import geopandas as gpd

    from protected_area_watersheds import stranded

    cols = ["layer", "site_code", "site_name", "site", "watershed_area_km2", "block_km2", "gap_cells", "meets"]
    none = gpd.GeoDataFrame({c: [] for c in cols}, geometry=[], crs=27700)
    monkeypatch.setattr(stranded, "scan", lambda *a, **k: none)
    (tmp_path / "refine").mkdir()
    assert len(stranded.prune(tmp_path, tmp_path)) == 0
    assert not (tmp_path / "refine" / "rebase.parquet").exists()  # nothing was written
    stranded.main(["prune", "--workdir", str(tmp_path), "--outdir", str(tmp_path)])  # and nothing to print


def test_no_flood_maps_are_read_without_sites(tmp_path):
    from protected_area_watersheds import floodplain

    def never(*a):
        """A download that must not happen."""
        raise AssertionError

    got = floodplain._around(never, "england", np.array([], object), 50, tmp_path / "zones")
    assert len(got) == 0 and len(got[got.wet]) == 0 and len(got.geometry) == 0


def test_road_density_counts_only_the_regions_own_extracts(tmp_path):
    import geopandas as gpd

    from protected_area_watersheds import refine
    from protected_area_watersheds.regions import region_of, write_region

    write_region(tmp_path, "england", (0, 20_000, 165_000, 45_000))
    (tmp_path / "refine").mkdir()
    road = gpd.GeoDataFrame({"class": ["residential"], "subtype": ["road"]}, crs=27700,
                            geometry=[shapely.LineString([(100_000, 30_000), (101_000, 30_000)])])
    name = region_of(tmp_path).extracts[0].name
    road.to_parquet(tmp_path / "refine" / f"roads_{name}.parquet")
    once = np.load(refine.road_density(tmp_path)).copy()
    (tmp_path / "refine" / "road_density_100m.npy").unlink()
    road.to_parquet(tmp_path / "refine" / "roads_south.parquet")  # a file another extract was clipped from
    assert once.max() > 0
    np.testing.assert_array_equal(np.load(refine.road_density(tmp_path)), once)


def test_workflow_resumes_retries_and_skips(tmp_path, monkeypatch):
    import json
    import pickle

    from protected_area_watersheds import workflow as wf

    o = wf.Options("england", tmp_path / "w", tmp_path / "out", (0, 20_000, 165_000, 45_000), rounds=2)
    ed = o.workdir / "refine" / "exact"
    calls, fail = [], {"start": 1}

    def fake(cmd):
        """Stand in for a step's process: write what the real one leaves behind."""
        module, args = cmd[2].rsplit(".", 1)[1], cmd[3:]
        calls.append((module, args[0]))
        code = 0
        if fail.get(args[0], 0):
            fail[args[0]] -= 1
            code = 1
        elif args[0] in ("start", "start-rebase", "exact-plan"):
            ed.mkdir(parents=True, exist_ok=True)
            k = len(list(ed.glob("plan*.pkl"))) + 1
            windows = {} if args[0] == "exact-plan" else {(1, k): {}}  # nothing left to catch up
            (ed / f"plan{k}.pkl").write_bytes(pickle.dumps({"tag": k, "windows": windows}))
        elif args[0] == "exact-run":
            path, plan = wf._plan(o.workdir)
            done = ed / path.stem.replace("plan", "done")
            done.mkdir(exist_ok=True)
            for x, y in plan["windows"]:
                (done / f"{x}_{y}.json").write_text("{}")
        elif module == "floodplain":
            import pandas as pd

            pd.DataFrame({"site": []}).to_parquet(o.workdir / "refine" / "floodplain_rivers.parquet")
        return type("R", (), {"returncode": code})()

    monkeypatch.setattr(wf.subprocess, "run", fake)
    monkeypatch.setattr(wf.time, "sleep", lambda s: None)
    wf.run(o, until="join-first")
    assert calls == [("cli", "--region"), ("refine", "start"), ("refine", "start"),  # one retry
                     ("refine", "exact-run"), ("refine", "exact-join")]
    calls.clear()
    wf.run(o)
    did = [a for _, a in calls]
    assert did[0] == "start-rebase"  # finished steps are not repeated
    assert did.count("exact-plan") == 1  # an empty catch-up round ends the rounds
    assert "exact-floodplain" not in did  # no river to add
    assert did[-2:] == ["record", "layers"]
    marks = {p.stem: json.loads(p.read_text())["skipped"] for p in (o.workdir / "steps").glob("*.json")}
    assert set(marks) == {s.name for s in wf.steps(o)}
    assert marks["label-1"] and marks["plan-2"] and marks["flood-plan"] and not marks["label-rebase"]
    calls.clear()
    wf.run(o)
    assert calls == []
    with pytest.raises(RuntimeError):  # another extent needs its own work directory
        from protected_area_watersheds.regions import write_region

        write_region(o.workdir, "england", o.bounds)
        wf.run(wf.Options("england", o.workdir, o.outdir))


def test_provenance_ignores_feature_order_and_finds_changes(tmp_path):
    from protected_area_watersheds import provenance as pv

    a = [{"id": 1, "properties": {"c": "A"}, "geometry": None}, {"id": 2, "properties": {"c": "B"}, "geometry": None}]
    b = [{"id": 9, "properties": {"c": "B"}, "geometry": None}, {"id": 8, "properties": {"c": "A"}, "geometry": None}]
    assert pv._features_sha256(a) == pv._features_sha256(b)
    assert pv._features_sha256(a) != pv._features_sha256(a[:1])
    rec = {"region": "wales", "bounds": [0, 0, 1, 1], "overture_release": "r", "lidar_1m": {},
           "software": {"numpy": "1"}, "inputs": {"x": {"sha256": "1", "bytes": 1}, "y": {"sha256": "2", "bytes": 1}}}
    new = {**rec, "software": {"numpy": "2"}, "inputs": {"x": {"sha256": "1", "bytes": 1}, "z": {"sha256": "2", "bytes": 1}}}
    assert pv.compare(rec, rec) == []
    assert [n for n, _ in pv.compare(rec, new)] == ["y", "z", "numpy"]


def test_check_finds_faults_and_compares_layers(tmp_path):
    import shutil

    import geopandas as gpd

    from protected_area_watersheds import check

    src = Path(__file__).resolve().parents[1] / "outputs" / "ramsar_watersheds.parquet"
    if not src.exists():
        pytest.skip("published layers not in this checkout")
    good = check.check_layer(src)
    assert all(good.values()), good
    for d in ("a", "b"):
        (tmp_path / d).mkdir()
        for k in check.LAYERS:
            shutil.copy(src, tmp_path / d / f"{k}_watersheds.parquet")
    g = gpd.read_parquet(src)
    g.loc[0, "geometry"] = g.geometry[0].buffer(-200)
    g = g.drop(index=1)
    g.loc[len(g) + 1] = g.iloc[1]  # a site twice
    g.to_parquet(tmp_path / "b" / "ramsar_watersheds.parquet")
    bad = [k for k, v in check.check_layer(tmp_path / "b" / "ramsar_watersheds.parquet").items() if not v]
    assert "has each site once" in bad and "names its sources and licence" in bad
    assert "gives the area of each watershed" in bad
    g.drop_duplicates("site_code").to_parquet(tmp_path / "b" / "ramsar_watersheds.parquet")
    t = check.compare(tmp_path / "a", tmp_path / "b")
    r = t[t.layer == "ramsar"].status.value_counts().to_dict()
    assert r["differs"] == 1 and r["only in first"] == 1
    assert (t[t.layer == "sac"].status == "same").all()


def test_share_links_only_files_that_cover_the_new_run(tmp_path):
    """The culvert and road files of a run of a small area are cut to that area, so a larger run
    must fetch its own; the national downloads are always shared."""
    from protected_area_watersheds import workflow as wf
    from protected_area_watersheds.regions import part_of, write_region

    small, wide = (0, 20000, 165000, 45000), (0, 0, 250000, 100000)

    def run(name, *region):
        """A work directory holding the shareable files of a finished run."""
        d = tmp_path / name
        write_region(d, *region)
        for f in ("raw/terr50_gagg_gb.zip", "refine/osm_canals_gb.parquet", "refine/osm_culverts_england.parquet",
                  "refine/roads_england.parquet", "refine/roads_north.parquet"):
            (d / f).parent.mkdir(parents=True, exist_ok=True)
            (d / f).touch()
        return d

    def linked(src, name, *region):
        """The files that a new run of ``region`` links from ``src``."""
        d = tmp_path / name
        wf.share(src, d, part_of(*region))
        return {p.name for p in d.rglob("*") if p.is_symlink()}

    national = {"terr50_gagg_gb.zip", "osm_canals_gb.parquet"}
    south = {"osm_culverts_england.parquet", "roads_england.parquet"}
    part, full = run("part", "england", small), run("full", "england")
    assert linked(part, "a", "england", wide) == national
    assert linked(part, "b", "england") == national
    assert linked(part, "c", "england", small) == national | south
    assert linked(full, "d", "england", wide) == national | south
    assert linked(full, "e", "wales") == national | south
    # Scotland cuts its southern files from England's, so it needs those of the whole of England
    assert linked(full, "f", "scotland") == national | south | {"roads_north.parquet"}
    assert linked(part, "g", "scotland") == national


def test_a_layer_without_sites_keeps_the_field_types():
    """A small area may hold no Ramsar site: the empty layer must not turn the whole numbers of
    the others into decimals when the four are joined."""
    import geopandas as gpd
    import pandas as pd

    from protected_area_watersheds.pipeline import _typed

    def layer(n):
        """A 50 m layer of ``n`` sites, as the pipeline builds it."""
        return _typed(gpd.GeoDataFrame({
            "designation": "SSSI", "site_code": [str(i) for i in range(n)], "ne_url": ["u"] * n,
            "site_area_ha": [1.5] * n, "site_cells": [6] * n, "clipped_cells": [0] * n, "estuaries": [""] * n,
            "watershed_cells": [9] * n, "via_sea": [False] * n, "watershed_area_km2": [0.1] * n},
            geometry=[box(0, 0, 1, 1)] * n, crs=27700))

    some, none = layer(3), layer(0)
    assert (some.drop(columns="geometry").dtypes == none.drop(columns="geometry").dtypes).all()
    both = pd.concat([some, none], ignore_index=True)
    assert (both.dtypes == some.dtypes).all()
