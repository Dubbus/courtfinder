"""Where puddles form on a court, and how much of the playing area they cover.

Static part (once per court, cached forever):
  1. Lay a 1 m grid over the court's OSM outline, aligned with its long axis.
  2. Sample USGS 3DEP 1 m lidar elevation at every cell (getSamples, <=1000 points/request).
  3. Real sags: priority-flood fill the 3x3-smoothed surface (water exits at the outline);
     fill depth > 3 mm = a basin that holds water.
  4. Puddle-prone spots: lidar can't see 2-3 mm birdbaths, but it does show where a court
     flattens out (5x5 local slope) and where sheet flow converges (D8 flow accumulation).
     Each cell gets a birdbath depth, a max wetted share and an inflow multiplier from those.

Dynamic part (every request, hourly): rain x runoff share x inflow multiplier fills each cell's
birdbath storage; water evaporates only from the wetted share, so puddles shrink slowly.
Lidar basins fill from their contributing area and overflow off the court.
"""
import heapq
import math

DOUBLES_HALF_LEN = 23.77 / 2
DOUBLES_HALF_WID = 10.97 / 2
NOISE_FLOOR_M = 0.003
VISIBLE_MM = 1.0          # water deeper than this counts as a puddle
MAX_CELLS = 2000


# ---------------------------------------------------------------- geometry
def frame(poly):
    """Local court frame: a along the long axis, b across, metres. poly = [(lon, lat), ...]."""
    if len(poly) > 1 and poly[0] == poly[-1]:
        poly = poly[:-1]
    if len(poly) < 3:
        return None
    lon0 = sum(p[0] for p in poly) / len(poly)
    lat0 = sum(p[1] for p in poly) / len(poly)
    kx = 111320.0 * math.cos(math.radians(lat0))
    ky = 111320.0
    xy = [((lo - lon0) * kx, (la - lat0) * ky) for lo, la in poly]
    best, th = -1, 0.0
    for i in range(len(xy)):
        (x1, y1), (x2, y2) = xy[i], xy[(i + 1) % len(xy)]
        d = math.hypot(x2 - x1, y2 - y1)
        if d > best:
            best, th = d, math.atan2(y2 - y1, x2 - x1)
    ux, uy = math.cos(th), math.sin(th)
    vx, vy = -uy, ux
    loc = [(x * ux + y * uy, x * vx + y * vy) for x, y in xy]
    amin, amax = min(p[0] for p in loc), max(p[0] for p in loc)
    bmin, bmax = min(p[1] for p in loc), max(p[1] for p in loc)
    return dict(lon0=lon0, lat0=lat0, kx=kx, ky=ky, u=(ux, uy), v=(vx, vy), loc=loc,
                amin=amin, amax=amax, bmin=bmin, bmax=bmax, angle=math.degrees(th))


def _inside(pt, poly):
    x, y = pt
    c = False
    for i in range(len(poly)):
        (x1, y1), (x2, y2) = poly[i], poly[i - 1]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            c = not c
    return c


def grid_points(poly, step=1.0):
    """Cells inside the outline: returns (frame, nx, ny, [(idx, lon, lat)]) or None."""
    f = frame(poly)
    if not f:
        return None
    nx = max(1, int(math.ceil((f["amax"] - f["amin"]) / step)))
    ny = max(1, int(math.ceil((f["bmax"] - f["bmin"]) / step)))
    if nx * ny > MAX_CELLS or nx < 6 or ny < 4:
        return None
    (ux, uy), (vx, vy) = f["u"], f["v"]
    cells = []
    for j in range(ny):
        for i in range(nx):
            a = f["amin"] + (i + 0.5) * step
            b = f["bmin"] + (j + 0.5) * step
            if not _inside((a, b), f["loc"]):
                continue
            x, y = a * ux + b * vx, a * uy + b * vy
            cells.append((j * nx + i, f["lon0"] + x / f["kx"], f["lat0"] + y / f["ky"]))
    return f, nx, ny, cells


# ---------------------------------------------------------------- static analysis
def analyze(f, nx, ny, cells, elev):
    """cells/elev aligned lists. Returns a compact, JSON-able description of the court."""
    z = [None] * (nx * ny)
    for (idx, _, _), e in zip(cells, elev):
        if e is not None:
            z[idx] = e
    valid = [k for k in range(nx * ny) if z[k] is not None]
    if len(valid) < 0.6 * len(cells) or len(valid) < 20:
        return None

    def nbrs(k):
        j, i = divmod(k, nx)
        for dj in (-1, 0, 1):
            for di in (-1, 0, 1):
                if di == 0 and dj == 0:
                    continue
                jj, ii = j + dj, i + di
                if 0 <= jj < ny and 0 <= ii < nx:
                    yield jj * nx + ii, (1.4142 if di and dj else 1.0)
                else:
                    yield None, 1.0

    # 3x3 smoothing over valid neighbours
    zs = [None] * (nx * ny)
    for k in valid:
        vals = [z[k]] + [z[n] for n, _ in nbrs(k) if n is not None and z[n] is not None]
        zs[k] = sum(vals) / len(vals)

    # plane fit -> court's own slope
    n = len(valid)
    ma = sum(k % nx for k in valid) / n
    mb = sum(k // nx for k in valid) / n
    mz = sum(zs[k] for k in valid) / n
    saa = sum((k % nx - ma) ** 2 for k in valid) or 1
    sbb = sum((k // nx - mb) ** 2 for k in valid) or 1
    ga = sum((k % nx - ma) * (zs[k] - mz) for k in valid) / saa
    gb = sum((k // nx - mb) * (zs[k] - mz) for k in valid) / sbb
    slope = math.hypot(ga, gb)

    # priority flood: water exits at the outline
    filled = [None] * (nx * ny)
    seen = [False] * (nx * ny)
    pq = []
    for k in valid:
        if any(m is None or z[m] is None for m, _ in nbrs(k)):
            heapq.heappush(pq, (zs[k], k))
            seen[k] = True
    while pq:
        h, k = heapq.heappop(pq)
        filled[k] = h
        for m, _ in nbrs(k):
            if m is not None and z[m] is not None and not seen[m]:
                seen[m] = True
                heapq.heappush(pq, (max(zs[m], h), m))
    depth = [0.0] * (nx * ny)
    for k in valid:
        d = (filled[k] or zs[k]) - zs[k]
        depth[k] = d if d > NOISE_FLOOR_M else 0.0

    # basins = connected depression cells
    basin_of = [-1] * (nx * ny)
    basins = []
    for k in valid:
        if depth[k] > 0 and basin_of[k] < 0:
            bid = len(basins)
            stack, members = [k], []
            basin_of[k] = bid
            while stack:
                c = stack.pop()
                members.append(c)
                for m, _ in nbrs(c):
                    if m is not None and depth[m] > 0 and basin_of[m] < 0:
                        basin_of[m] = bid
                        stack.append(m)
            basins.append(members)

    # D8 routing of every cell to a basin (or off the court)
    dest = {}

    def route(k):
        path = []
        while True:
            if basin_of[k] >= 0:
                r = basin_of[k]
                break
            if k in dest:
                r = dest[k]
                break
            path.append(k)
            best, bk = 0.0, None
            for m, dist in nbrs(k):
                if m is None or z[m] is None:
                    if best == 0.0 and bk is None:
                        bk = -1  # can leave over the edge
                    continue
                drop = (zs[k] - zs[m]) / dist
                if drop > best:
                    best, bk = drop, m
            if bk is None or bk == -1:
                r = -1
                break
            k = bk
            if len(path) > nx * ny:
                r = -1
                break
        for p in path:
            dest[p] = r
        return r

    contrib = [0] * len(basins)
    for k in valid:
        r = route(k)
        if r >= 0:
            contrib[r] += 1

    ac = ((f["amin"] + f["amax"]) / 2 - f["amin"])
    bc = ((f["bmin"] + f["bmax"]) / 2 - f["bmin"])
    traced_at_lines = (f["amax"] - f["amin"]) < 26.5 and (f["bmax"] - f["bmin"]) < 13
    inplay = []
    for k in range(nx * ny):
        j, i = divmod(k, nx)
        ok = z[k] is not None and (traced_at_lines or (abs(i + 0.5 - ac) <= DOUBLES_HALF_LEN + 0.5
                                                         and abs(j + 0.5 - bc) <= DOUBLES_HALF_WID + 0.5))
        inplay.append("1" if ok else "0")
    # puddle-prone cells: local slope over a 5x5 window (~4 m baseline beats the lidar noise)
    # and D8 flow accumulation (sheet flow converging toward the low edge / swales)
    loc_slope = {}
    for k in valid:
        j, i = divmod(k, nx)
        pts = [(ii - i, jj - j, z[jj * nx + ii]) for jj in range(max(0, j - 2), min(ny, j + 3))
               for ii in range(max(0, i - 2), min(nx, i + 3)) if z[jj * nx + ii] is not None]
        if len(pts) < 6:
            loc_slope[k] = slope
            continue
        mx_ = sum(p[0] for p in pts) / len(pts)
        my_ = sum(p[1] for p in pts) / len(pts)
        mz_ = sum(p[2] for p in pts) / len(pts)
        sxx = sum((p[0] - mx_) ** 2 for p in pts) or 1
        syy = sum((p[1] - my_) ** 2 for p in pts) or 1
        gx = sum((p[0] - mx_) * (p[2] - mz_) for p in pts) / sxx
        gy = sum((p[1] - my_) * (p[2] - mz_) for p in pts) / syy
        loc_slope[k] = math.hypot(gx, gy)
    rcv = {}
    for k in valid:
        best, bk = 0.0, None
        for m, dist in nbrs(k):
            if m is not None and z[m] is not None:
                drop = (zs[k] - zs[m]) / dist
                if drop > best:
                    best, bk = drop, m
        rcv[k] = bk
    acc = {k: 1 for k in valid}
    for k in sorted(valid, key=lambda q: -zs[q]):
        if rcv[k] is not None:
            acc[rcv[k]] += acc[k]
    lslope = [round(loc_slope[k], 5) if k in loc_slope else None for k in range(nx * ny)]
    accl = [acc.get(k) for k in range(nx * ny)]

    return dict(
        nx=nx, ny=ny, ac=round(ac, 2), bc=round(bc, 2), angle=round(f["angle"], 1),
        mask="".join("1" if z[k] is not None else "0" for k in range(nx * ny)),
        inplay="".join(inplay), slope=round(slope, 4),
        lslope=lslope, acc=accl,
        traced_at_lines=traced_at_lines,
        basins=[dict(cells=b, depth_mm=[round(depth[c] * 1000, 1) for c in b], contrib=contrib[i])
                for i, b in enumerate(basins)])


# ---------------------------------------------------------------- dynamic simulation
def _wet_cells(depths_sorted, vol):
    """depths_sorted: basin cell depths (mm), deepest first. vol: mm*cells of water.
    Returns (level above basin bottom, per-cell water depth list in the same order)."""
    if vol <= 0:
        return 0.0, [0.0] * len(depths_sorted)
    d1 = depths_sorted[0]
    lo, hi = 0.0, d1
    for _ in range(30):
        h = (lo + hi) / 2
        v = sum(max(0.0, h - (d1 - d)) for d in depths_sorted)
        if v < vol:
            lo = h
        else:
            hi = h
    h = (lo + hi) / 2
    return h, [max(0.0, h - (d1 - d)) for d in depths_sorted]


def cell_params(local_slope, acc):
    """Birdbath depth (mm), max share of the cell they cover, and run-on multiplier.
    Courts are built with ~0.8-1% fall; only where the surface flattens below that do
    birdbaths get deep and wide. Converging sheet flow (high accumulation) adds a little."""
    fl = min(1.0, max(0.0, (0.008 - local_slope) / 0.006))   # 0 at >=0.8% fall, 1 at <=0.2%
    conv = min(1.0, (acc - 1) / 15)
    return (round(1.0 + 2.0 * fl, 1), round(0.01 + 0.15 * fl * fl + 0.04 * conv, 3),
            round(min(3.0, math.sqrt(acc)), 1))


def simulate(an, rain, evap, coef, i0, flat_hint=0.3):
    """an: analyze() output, or None (no outline or no lidar: one average cell, using flat_hint).
    rain/evap/coef: hourly lists (mm/h, open-water evaporation mm/h, share of rain that stands).
    Returns dict(pct=[% of playing area under water, per hour], grid=coverage code per cell at i0)."""
    n = len(rain)
    groups = {}
    if an:
        inplay = [c == "1" for c in an["inplay"]]
        n_play = sum(inplay) or 1
        for c in range(an["nx"] * an["ny"]):
            if an["lslope"][c] is None:
                continue
            key = cell_params(an["lslope"][c], an["acc"][c])
            g = groups.setdefault(key, dict(d=key[0], fmax=key[1], m=key[2], S=0.0, cells=[], play=0))
            g["cells"].append(c)
            g["play"] += inplay[c]
        basins = []
        for b in an["basins"]:
            order = sorted(range(len(b["cells"])), key=lambda q: -b["depth_mm"][q])
            basins.append(dict(cells=[b["cells"][q] for q in order], depths=[b["depth_mm"][q] for q in order],
                               cap=sum(b["depth_mm"]), contrib=b["contrib"], vol=0.0))
    else:
        inplay, n_play, basins = None, 1, []
        d, fm, m = cell_params(0.008 - 0.006 * flat_hint, 4)
        groups[0] = dict(d=d, fmax=fm, m=m, S=0.0, cells=[], play=1)
    glist = list(groups.values())
    pct, grid_now, any_now = [], None, False
    for t in range(n):
        p, e, k = rain[t], evap[t], coef[t]
        cover = 0.0
        for g in glist:
            # bowl-shaped birdbaths: wetted area ~ sqrt(volume), so they shrink and vanish in
            # finite time (about 2 x depth / evaporation rate) instead of lingering forever
            cap = g["d"] * g["fmax"] / 2                      # mm of water, averaged over the cell
            g["S"] = min(cap, g["S"] + p * k * g["m"])
            g["S"] = max(0.0, g["S"] - e * g["fmax"] * math.sqrt(g["S"] / cap))
            g["f"] = g["fmax"] * math.sqrt(g["S"] / cap)      # share of the cell under water
            cover += g["f"] * g["play"]
        basin_water = {}
        for b in basins:
            b["vol"] = min(b["cap"], b["vol"] + p * k * b["contrib"])
            _, w = _wet_cells(b["depths"], b["vol"])
            b["vol"] = max(0.0, b["vol"] - e * sum(1 for x in w if x > 0))
            _, w = _wet_cells(b["depths"], b["vol"])
            for c, x in zip(b["cells"], w):
                if x > VISIBLE_MM:
                    basin_water[c] = x
        if basin_water:
            fcell = {c: g["f"] for g in glist for c in g["cells"]}
            for c in basin_water:
                if inplay[c]:
                    cover += 1 - fcell.get(c, 0.0)
        pct.append(round(100 * min(1.0, cover / n_play), 1))
        if t == i0:
            any_now = pct[-1] >= 1
            if an:
                codes = ["0"] * (an["nx"] * an["ny"])
                for g in glist:
                    code = "0" if g["f"] < 0.03 else str(1 + min(7, int((g["f"] - 0.03) * 30)))
                    for c in g["cells"]:
                        codes[c] = code
                for c in basin_water:
                    codes[c] = "9"
                grid_now = "".join(codes)
    return dict(pct=pct, grid=grid_now, sub_wet=any_now)
