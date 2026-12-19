"""Effect of carving OSM ditches and drains into the 1 m DTM on watersheds of ditch-rich sites.
Usage: python scripts/experiments/ditch_carve_test.py "Site name|layer;..." DEPTH_M BASE_DIR
(BASE_DIR holds work/ from a full run and final12/; results go to BASE_DIR/ditch_carve.)

For each test site: one region (watershed bounds + margin), conditioned as in the published
run (culverts, crossings, OS Open Rivers burned 5 m, breach + fill), then again with OSM
ditch/drain lines lowered by DEPTH m first. Each cell is in the watershed if its 1 m path
meets the site's seed cells; a path reaching the region frame, a survey gap or 50 m water
takes the published watershed there. Writes a GeoPackage of gains and losses.
"""
import sys, time, json, numpy as np, pandas as pd, geopandas as gpd, shapely
from pathlib import Path
from numba import njit
from rasterio import features
from rasterio.transform import from_origin
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'src'))
from protected_area_watersheds import refine as R, culverts
from protected_area_watersheds.hydrology import DROW, DCOL, NODATA
from protected_area_watersheds.lidar_dtm import condition

S = Path(sys.argv[3]) if len(sys.argv) > 3 else Path('.'); WD = S / 'work'; OUT = S / 'ditch_carve'
OUT.mkdir(exist_ok=True)
O = Path(__file__).resolve().parents[2] / 'outputs'
MARGIN = 750
DEPTH = float(sys.argv[2]) if len(sys.argv) > 2 else 1.0

@njit(cache=True)
def member(dirs, nr, nc, active, base, seed, state, stack):
    # state: 0 unknown, 1 in, 2 out
    for c0 in range(nr * nc):
        if state[c0] != 0 or active[c0] == 0:
            continue
        top = 0; i = c0; lab = 2
        while True:
            if active[i] == 0:
                lab = 1 if base[i] else 2; break
            if state[i] != 0:
                lab = state[i]; break
            stack[top] = i; top += 1
            if seed[i]:
                lab = 1; break
            d = dirs[i]
            if d >= 8:
                lab = 2; break
            ri = i // nc; ci = i - ri * nc
            rr = ri + DROW[d]; cc = ci + DCOL[d]
            if rr < 0 or rr >= nr or cc < 0 or cc >= nc:
                lab = 2; break
            i = rr * nc + cc
        for t in range(top):
            state[stack[t]] = lab
    return state

def raster(geoms, bbox, all_touched=False):
    return R._raster(list(geoms), bbox, all_touched)

def run(site_name, layer):
    pub = gpd.read_parquet(O / f'{layer}_watersheds.parquet')
    row = pub[pub.site_name == site_name].iloc[0]
    sites = R._W['sites']
    si = np.where((sites.site_code.values == row.site_code) & (sites.layer.values == layer))[0]
    geom = sites.geometry.values[si[0]]
    b = row.geometry.bounds
    x0 = int((b[0] - MARGIN) // 50 * 50); y0 = int((b[1] - MARGIN) // 50 * 50)
    x1 = int(-(-(b[2] + MARGIN) // 50) * 50); y1 = int(-(-(b[3] + MARGIN) // 50) * 50)
    bbox = (x0, y0, x1, y1); H, W = y1 - y0, x1 - x0
    tiles = [(tx, ty) for tx in range(x0 // 5000, (x1 - 1) // 5000 + 1) for ty in range(y0 // 5000, (y1 - 1) // 5000 + 1)
             if (tx, ty) in INDEX]
    for t in tiles:
        for attempt in range(40):
            if DL.path(t).exists():
                break
            try:
                DL.fetch(t, INDEX[t], land=None if isinstance(INDEX[t], str) else R._tile_land(WD, t))
            except R.TileNotReady:
                time.sleep(30)
    zips = [DL.path(t) for t in tiles if DL.path(t).exists()]
    z0 = R.read_dtm(zips, bbox)
    nocov0 = np.isnan(z0)
    # 50 m grids of the region
    r0, c0 = R.GRID_N - y1 // 50, x0 // 50; h50, w50 = H // 50, W // 50
    d8 = np.asarray(R._W['d8'][r0:r0 + h50, c0:c0 + w50]); sea = np.asarray(R._W['sea'][r0:r0 + h50, c0:c0 + w50])
    land50 = (d8 < 8) & (sea == 0)
    up = lambda a: np.repeat(np.repeat(a, 50, 0), 50, 1)
    sea1 = up(~land50) & (nocov0 | (z0 <= R.SEA_LEVEL))
    nocov = nocov0 & ~sea1
    water50 = np.asarray(R._W['water'][r0:r0 + h50, c0:c0 + w50]) != 0 if R._W.get('water') is not None else np.zeros_like(land50)
    rv = __import__('pyogrio').read_dataframe(R._W['rivers_gpkg'], layer='watercourse_link', columns=['form'], where="form <> 'canal'", bbox=bbox)
    rivers = raster(rv.geometry.values, bbox, True)
    river50 = rivers.reshape(h50, 50, w50, 50).any(axis=(1, 3))
    pubm = raster([row.geometry], bbox)
    site50 = raster([row.geometry], bbox).reshape(h50, 50, w50, 50).mean(axis=(1, 3)) >= 0.5
    seeds = R._site_seeds(geom, bbox, rivers, site50, river50)
    ditches = WW.iloc[np.sort(WW.sindex.query(shapely.box(*bbox)))]
    ditches = ditches[ditches.waterway.isin(['ditch', 'drain'])]
    dmask = raster(ditches.geometry.values, bbox) & ~rivers
    res = {}
    for case in ('baseline', 'ditches'):
        z = z0.copy()
        tr = from_origin(x0, y1, 1, 1)
        for k in ('osm', 'bridge', 'cross'):
            culverts.burn_culverts(z, tr, lines=R._in_bbox(R._W[k], bbox))
        culverts.burn_culverts(z, tr, points=R._in_bbox(R._W['ro'], bbox))
        if case == 'ditches':
            sel = dmask & np.isfinite(z); z[sel] -= np.float32(DEPTH)
        dirs, st = condition(z, rivers, R.BURN_DEPTH, breach=True, sea_mask=sea1)
        del z
        dirs = dirs.reshape(-1); valid = dirs != NODATA
        active = valid.astype(np.uint8)
        active[up(water50).reshape(-1)] = 0
        active[gap_ends(dirs, valid, nocov, H, W)] = 0
        fr = np.zeros((H, W), bool); fr[0, :] = fr[-1, :] = fr[:, 0] = fr[:, -1] = True
        active[fr.reshape(-1)] = 0
        base = (pubm | (up(water50) & raster([row.geometry.buffer(200)], bbox))).reshape(-1)
        seed = np.zeros(H * W, np.bool_); seed[seeds] = True
        state = member(dirs, H, W, active, base, seed, np.zeros(H * W, np.uint8), np.empty(H * W, np.int64))
        m = np.where(active != 0, state == 1, base).reshape(H, W)
        m[nocov & ~pubm] = False
        m |= raster([geom], bbox)
        res[case] = m
        del dirs, state, active
    bm, dm = res['baseline'], res['ditches']
    gain, loss = dm & ~bm, bm & ~dm
    def km2(a): return round(a.sum() / 1e6, 3)
    iou = lambda a, b: round((a & b).sum() / max((a | b).sum(), 1), 4)
    def polys(a, what):
        if not a.any(): return []
        return [{'site_name': site_name, 'layer': layer, 'change': what, 'geometry': shapely.geometry.shape(g)}
                for g, v in features.shapes(a.astype(np.uint8), mask=a, transform=from_origin(x0, y1, 1, 1))]
    rec = {'site': site_name, 'layer': layer, 'published_km2': round(row.watershed_area_km2, 2),
           'baseline_km2': km2(bm), 'ditches_km2': km2(dm), 'gained_km2': km2(gain), 'lost_km2': km2(loss),
           'iou_baseline_vs_published': iou(bm, pubm), 'iou_ditches_vs_baseline': iou(dm, bm),
           'ditch_km_in_region': round(shapely.length(ditches.geometry.values).sum() / 1e3, 1),
           'tiles': len(tiles), 'region_km': (round(W / 1e3, 1), round(H / 1e3, 1))}
    out = polys(gain, 'gained') + polys(loss, 'lost')
    return rec, out, (bm, dm, bbox)

def gap_ends(dirs, valid, nocov, H, W):
    ends = (valid & (dirs >= 8)).reshape(H, W)
    gap = nocov | ~valid.reshape(H, W)
    near = np.zeros_like(gap)
    for dr in (-1, 0, 1):
        for dc in (-1, 0, 1):
            if dr or dc:
                near[max(dr, 0):H + min(dr, 0), max(dc, 0):W + min(dc, 0)] |= gap[max(-dr, 0):H + min(-dr, 0), max(-dc, 0):W + min(-dc, 0)]
    return (ends & near).reshape(-1)

if __name__ == '__main__':
    R._init(str(WD), str(S / 'final12'))
    import pickle
    INDEX = pickle.load(open(WD / 'refine' / 'windows.pkl', 'rb'))['index']
    DL = R.Downloads(OUT / 'tiles', pause=2.0)
    WW = pd.concat([gpd.read_parquet(WD / 'refine' / f'waterways_{n}.parquet') for n in ('england', 'north')], ignore_index=True)
    WW = gpd.GeoDataFrame(WW, geometry='geometry', crs=27700)
    tests = [l.split('|') for l in sys.argv[1].split(';')]
    for name, layer in tests:
        t = time.time()
        rec, polys, _ = run(name, layer)
        rec['seconds'] = round(time.time() - t)
        print(json.dumps(rec), flush=True)
        with open(OUT / f'results_{DEPTH}.jsonl', 'a') as f: f.write(json.dumps(rec) + '\n')
        if polys:
            g = gpd.GeoDataFrame(polys, crs=27700); g['area_m2'] = g.area
            g.to_file(OUT / f'changes_{DEPTH}.gpkg', layer='changes', driver='GPKG', mode='a' if (OUT / f'changes_{DEPTH}.gpkg').exists() else 'w')
