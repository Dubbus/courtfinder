"""Court dryness model.

Each court site carries a water depth W (mm) held on its surface (and, for clay/grass, in the
top layer). An hourly water balance runs from 72 h ago (archived model weather) through the
forecast:

    W += rain + dew
    W -= runoff / drainage   (slope and the court's height vs its surroundings)
    W -= evaporation         (Penman-style: radiation term + wind x vapour-pressure-deficit term)

The radiation term uses direct + diffuse sunlight for that hour, cut by shade computed from the
sun's actual position and the trees/buildings OpenStreetMap has next to the court.
"""
import math
import time

import puddles

from sources import bearing_deg, dist_m

# ---------------------------------------------------------------- surfaces
SURF_CLASS = {
    "asphalt": "hard", "concrete": "hard", "acrylic": "hard", "hard": "hard", "paved": "hard",
    "tartan": "hard", "decoturf": "hard", "plexipave": "hard", "rubber": "hard", "laykold": "hard",
    "paving_stones": "hard", "tarmac": "hard",
    "clay": "clay", "artificial_clay": "clay", "har-tru": "clay", "red_clay": "clay",
    "green_clay": "clay", "fast_dry": "clay", "dirt": "clay", "earth": "clay", "ground": "clay",
    "grass": "grass",
    "artificial_turf": "turf", "artificial_grass": "turf", "carpet": "turf", "synthetic": "turf",
    "acrylic_turf": "turf",
}

# film: water a surface holds as a sheen before it runs off (mm)
# store: extra water a porous layer absorbs (clay / grass)
# drain: rate the porous layer drains to its base (mm/h)
# evap: evaporation efficiency vs open water
# dry / damp / wet: status thresholds on W (mm)
SURF = {
    "hard":  dict(label="Hard court", film=0.30, store=0.0, drain=0.0, evap=1.00, albedo=0.12,
                  dry=0.03, damp=0.15, wet=0.30),
    "clay":  dict(label="Clay", film=0.30, store=5.0, drain=0.45, evap=0.70, albedo=0.20,
                  dry=0.8, damp=1.8, wet=3.5),
    "grass": dict(label="Grass", film=0.40, store=3.0, drain=0.30, evap=0.60, albedo=0.23,
                  dry=0.5, damp=1.4, wet=2.6),
    "turf":  dict(label="Artificial turf", film=0.30, store=1.2, drain=1.20, evap=0.80, albedo=0.10,
                  dry=0.15, damp=0.5, wet=1.0),
}
STATUS_ORDER = ["dry", "damp", "wet", "puddles", "frozen", "indoor"]


def surface_class(tag):
    if not tag:
        return "hard", True  # most US public courts are hard; flag as assumed
    for part in tag.lower().replace(",", ";").split(";"):
        c = SURF_CLASS.get(part.strip())
        if c:
            return c, False
    return "hard", True


# ---------------------------------------------------------------- sun position (NOAA approx.)
def sun_position(ts, lat, lon):
    """Returns (azimuth deg from north, elevation deg) for unix time ts."""
    jd = ts / 86400.0 + 2440587.5
    n = jd - 2451545.0
    L = (280.460 + 0.9856474 * n) % 360
    g = math.radians((357.528 + 0.9856003 * n) % 360)
    lam = math.radians(L + 1.915 * math.sin(g) + 0.020 * math.sin(2 * g))
    eps = math.radians(23.439 - 0.0000004 * n)
    ra = math.atan2(math.cos(eps) * math.sin(lam), math.cos(lam))
    dec = math.asin(math.sin(eps) * math.sin(lam))
    gmst = (18.697374558 + 24.06570982441908 * n) % 24
    ha = math.radians((gmst * 15 + lon) % 360) - ra
    la = math.radians(lat)
    el = math.asin(math.sin(la) * math.sin(dec) + math.cos(la) * math.cos(dec) * math.cos(ha))
    az = math.atan2(-math.sin(ha), math.tan(dec) * math.cos(la) - math.sin(la) * math.cos(ha))
    return (math.degrees(az) + 360) % 360, math.degrees(el)


# ---------------------------------------------------------------- OSM -> sites
def _is_covered(tags):
    return tags.get("indoor") in ("yes", "room", "area") or tags.get("covered") in ("yes", "roof") \
        or "building" in tags


def _height(tags, kind):
    for k in ("height", "est_height"):
        try:
            return float(str(tags[k]).split()[0])
        except (KeyError, ValueError):
            pass
    if "building:levels" in tags:
        try:
            return float(tags["building:levels"]) * 3.2 + 1
        except ValueError:
            pass
    return {"tree": 12, "tree_row": 11, "wood": 16, "building": 7}[kind]


def build_sites(elements, lat0, lon0, radius_m):
    pitches, shade, parents, roads = [], [], [], []
    for e in elements:
        t = e.get("tags", {})
        c = e.get("center") or ({"lat": e["lat"], "lon": e["lon"]} if "lat" in e else None)
        if t.get("leisure") == "pitch" and "tennis" in t.get("sport", ""):
            if c and "bounds" in e:  # use the polygon's own centroid for distance
                pass
            if c and dist_m(lat0, lon0, c["lat"], c["lon"]) <= radius_m:
                pitches.append((e, c))
        elif t.get("natural") == "tree":
            shade.append(dict(kind="tree", lat=c["lat"], lon=c["lon"], half=4.0, h=_height(t, "tree"),
                              evergreen=t.get("leaf_cycle") == "evergreen" or t.get("leaf_type") == "needleleaved"))
        elif t.get("natural") in ("tree_row", "wood") or t.get("landuse") == "forest" or "building" in t:
            kind = "building" if "building" in t else ("tree_row" if t.get("natural") == "tree_row" else "wood")
            b = e.get("bounds")
            if not (b and c):
                continue
            half = 0.5 * math.hypot(dist_m(b["minlat"], b["minlon"], b["minlat"], b["maxlon"]),
                                    dist_m(b["minlat"], b["minlon"], b["maxlat"], b["minlon"]))
            shade.append(dict(kind=kind, lat=c["lat"], lon=c["lon"], half=min(half, 60), h=_height(t, kind),
                              evergreen=t.get("leaf_type") == "needleleaved" or t.get("leaf_cycle") == "evergreen",
                              bounds=b))
        elif "highway" in t and c:
            roads.append((t["name"], c["lat"], c["lon"]))
        elif e.get("bounds") and t.get("name"):
            parents.append((t["name"], e["bounds"], t))

    # cluster pitches: same surface class + cover, centers within 45 m
    info = []
    for e, c in pitches:
        t = e.get("tags", {})
        cls, assumed = surface_class(t.get("surface"))
        info.append(dict(id=f'{e["type"][0]}{e["id"]}', lat=c["lat"], lon=c["lon"], tags=t, cls=cls,
                         assumed=assumed, covered=_is_covered(t), poly=e.get("poly")))
    parent = list(range(len(info)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for i in range(len(info)):
        for j in range(i + 1, len(info)):
            a, b = info[i], info[j]
            if a["cls"] == b["cls"] and a["covered"] == b["covered"] and \
                    dist_m(a["lat"], a["lon"], b["lat"], b["lon"]) < 45:
                parent[find(i)] = find(j)
    groups = {}
    for i in range(len(info)):
        groups.setdefault(find(i), []).append(info[i])

    sites = []
    for g in groups.values():
        la = sum(p["lat"] for p in g) / len(g)
        lo = sum(p["lon"] for p in g) / len(g)
        extent = max([17.0] + [dist_m(la, lo, p["lat"], p["lon"]) + 17 for p in g])
        name = next((p["tags"]["name"] for p in g if p["tags"].get("name")), None)
        pname = next((p["tags"]["_parent"] for p in g if p["tags"].get("_parent")), None) \
            or _parent_name(la, lo, parents)
        if not name:
            if pname:
                name = pname
            else:
                road = min(roads, key=lambda r: dist_m(la, lo, r[1], r[2]), default=None)
                name = f"Courts off {road[0]}" if road and dist_m(la, lo, road[1], road[2]) < 150 else "Tennis courts"
            pname = None
        tags = [p["tags"] for p in g]
        access = next((t["access"] for t in tags if t.get("access") in ("private", "customers", "members", "permissive")), None)
        cost, cost_inferred, cost_why = cost_class(tags)
        near = []
        for s in shade:
            d = _edge_dist(la, lo, s)
            if d < extent + 30:
                near.append(dict(s, b=bearing_deg(la, lo, s["lat"], s["lon"]),
                                 d=max(0.0, dist_m(la, lo, s["lat"], s["lon"]))))
        sites.append(dict(
            id=min(p["id"] for p in g), name=name, parent=pname, lat=la, lon=lo,
            dist_mi=round(dist_m(lat0, lon0, la, lo) / 1609.344, 2), n_courts=len(g),
            cls=g[0]["cls"], surface_tag=next((t.get("surface") for t in tags if t.get("surface")), None),
            surface_assumed=all(p["assumed"] for p in g), covered=g[0]["covered"],
            lit=any(t.get("lit") == "yes" for t in tags), access=access, cost=cost, cost_inferred=cost_inferred, cost_why=cost_why, extent=extent, shade_objs=near,
            osm=[p["id"] for p in g], pitches=[(p["id"], p["poly"]) for p in g]))
    sites.sort(key=lambda s: s["dist_mi"])
    return sites


PRIVATE_ACCESS = {"private", "members", "no", "permit", "students"}
PUBLIC_ACCESS = {"yes", "public", "permissive", "destination", "designated"}


def cost_class(tags):
    """'private' (yellow) / 'paid' (red) / 'free' (green) from OSM access + fee on the courts,
    falling back to the park/club they sit in. Returns (class, inferred?, reason)."""
    acc = next((t["access"] for t in tags if t.get("access")), None)
    fee = next((t["fee"] for t in tags if t.get("fee")), None)
    src = "court"
    if acc is None and fee is None:
        acc = next((t["_parent_access"] for t in tags if t.get("_parent_access")), None)
        fee = next((t["_parent_fee"] for t in tags if t.get("_parent_fee")), None)
        src = "venue"
    kind = next((t["_parent_kind"] for t in tags if t.get("_parent_kind")), None)
    acc = (acc or "").lower()
    fee = (fee or "").lower()
    if acc in PRIVATE_ACCESS:
        return "private", False, f"{src} access={acc}"
    if acc == "customers" or (fee and fee not in ("no", "none", "free", "0")):
        return "paid", False, f"{src} " + (f"fee={fee}" if fee and fee != "no" else "access=customers")
    if kind == "club":
        return "private", True, "inside a club (members)"
    if fee in ("no", "none", "free") or acc in PUBLIC_ACCESS:
        return "free", False, f"{src} " + (f"fee={fee}" if fee else f"access={acc}")
    return "free", True, "no access or fee tags; assumed public"


def _parent_name(la, lo, parents):
    best = None
    for name, b, t in parents:
        if b["minlat"] <= la <= b["maxlat"] and b["minlon"] <= lo <= b["maxlon"]:
            area = (b["maxlat"] - b["minlat"]) * (b["maxlon"] - b["minlon"])
            if best is None or area < best[0]:
                best = (area, name)
    return best[1] if best else None


def _edge_dist(la, lo, s):
    b = s.get("bounds")
    if not b:
        return dist_m(la, lo, s["lat"], s["lon"]) - s["half"]
    cla = min(max(la, b["minlat"]), b["maxlat"])
    clo = min(max(lo, b["minlon"]), b["maxlon"])
    return dist_m(la, lo, cla, clo)


def shade_fraction(site, az, el, month):
    """Fraction of the court shaded from direct sun at this sun position."""
    if el <= 0:
        return 1.0
    R = site["extent"]
    reach = 1.0 / math.tan(math.radians(max(el, 2)))
    leafless = month in (11, 12, 1, 2, 3) and site["lat"] > 23
    total = 0.0
    for o in site["shade_objs"]:
        diff = abs((o["b"] - az + 180) % 360 - 180)  # object is on the sun's side of the court?
        d = o["d"]
        if d < o["half"]:  # court inside/under the object's footprint (e.g. woods polygon bbox)
            ang_ok = True
            along = 1.0
        else:
            ang_ok = diff < math.degrees(math.atan2(o["half"] + R, d))
            shadow_end = o["h"] * reach + o["half"]
            along = max(0.0, min(1.0, (shadow_end + R - d) / (2 * R)))
        if not ang_ok or along <= 0:
            continue
        width = min(1.0, (2 * o["half"]) / (2 * R)) * max(0.0, math.cos(math.radians(min(diff, 89))))
        f = width * along
        if o["kind"] != "building":
            f *= 0.75  # canopy lets some light through
            if leafless and not o["evergreen"]:
                f *= 0.4
        total += f
    return min(0.95, total)


# ---------------------------------------------------------------- water balance
def simulate(site, wx, topo, now=None):
    now = now or time.time()
    h = wx["hourly"]
    T = h["time"]
    n = len(T)
    i0 = max(i for i in range(n) if T[i] <= now)
    S = SURF[site["cls"]]

    slope = topo["slope"] if topo else 0.01
    dep = topo["depression_m"] if topo else 0.0
    # ponding: flat or sunken courts hold puddles; well-crowned ones (>=1% slope) shed water
    flat = max(0.0, 1 - slope / 0.01)
    pond_cap = 0.15 + 1.1 * flat + max(0.0, min(dep, 0.5)) * 4.0     # mm
    pond_drain = 0.3 + 6.0 * slope                                   # mm/h sheet flow
    runon = 1.0 + max(0.0, min(dep, 0.5)) * 1.5                      # low spots collect neighbours' runoff

    def g(name, i, default=0.0):
        v = h.get(name, [None] * n)[i]
        return default if v is None else v

    W = 0.0
    if S["store"]:
        sm = g("soil_moisture_0_to_1cm", 0, 0.25)
        W = S["store"] * max(0.0, min(1.0, (sm - 0.15) / 0.3))
    wser, shser = [], []
    rain_raw, evap_open, coef = [], [], []
    month = time.gmtime(now).tm_mon
    for i in range(n):
        ts = T[i] + 1800  # mid-hour
        az, el = sun_position(ts, site["lat"], site["lon"])
        shade = 1.0 if site["covered"] else shade_fraction(site, az, el, month)
        temp = g("temperature_2m", i, 10)
        p_raw = g("precipitation", i)
        p = p_raw * runon
        # share of rain that ends up as standing water: hard courts shed nearly all of it;
        # porous surfaces only once their top layer is saturated
        if site["covered"]:
            k_pud = 0.0
        elif not S["store"]:
            k_pud = 0.95
        else:
            k_pud = 0.9 if W >= 0.85 * S["store"] else (0.15 if site["cls"] == "turf" else 0.08)
        W += 0 if site["covered"] else p
        # drainage / runoff
        if S["store"]:
            if W > S["dry"]:
                W -= min(W - S["dry"], S["drain"])
            W = min(W, S["store"] + S["film"] + pond_cap)
        cap = S["store"] + S["film"]
        if W > cap:
            excess = min(W - cap, pond_cap)
            W = cap + max(0.0, excess - pond_drain)
        # evaporation
        rad = g("diffuse_radiation", i) * (1 - 0.35 * shade) + g("direct_radiation", i) * (1 - shade)
        e_rad = rad * (1 - S["albedo"]) * 0.6 * 3600 / 2.45e6
        vpd_hpa = g("vapour_pressure_deficit", i) * 10
        u2 = g("wind_speed_10m", i) * 0.75 * (1 - 0.4 * min(shade, 1))
        e_aero = 0.26 * (1 + 0.54 * u2) * vpd_hpa / 24
        E = S["evap"] * (e_rad + e_aero)
        # shallow water on dark pavement runs warm, so it evaporates faster than open water
        E_pud = (rad * 0.94 * 0.6 * 3600 / 2.45e6 + e_aero) * (1.3 if site["cls"] == "hard" else 1.0)
        if temp < 0:
            E *= 0.2
            E_pud *= 0.2
        rain_raw.append(p_raw)
        evap_open.append(E_pud)
        coef.append(k_pud)
        W = max(0.0, W - E)
        # dew: clear calm nights cool the surface below the dew point
        if not site["covered"] and el < 0:
            cc = g("cloud_cover", i, 50) / 100
            t_surf = temp - 3.0 * (1 - cc) * (1 - 0.5 * min(u2 / 4, 1))
            if t_surf < g("dew_point_2m", i, -50):
                W += 0.03 * (1 - 0.6 * min(len(site["shade_objs"]) / 10, 1))
        wser.append(W)
        shser.append(shade if el > 0 else None)

    def status_at(i):
        w = wser[i]
        if site["covered"]:
            return "indoor"
        if w > S["dry"] and g("temperature_2m", i, 10) < 0.5:
            return "frozen"
        if w <= S["dry"]:
            return "dry"
        if w <= S["damp"]:
            return "damp"
        if site["cls"] == "hard" and w > S["film"] + 0.25:
            return "puddles"
        if w <= S["wet"] or site["cls"] == "hard":
            return "wet"
        return "puddles"

    st = status_at(i0)
    span = S["damp"] * 2
    score = 100 if site["covered"] else round(100 * (1 - min(max(wser[i0] - S["dry"], 0) / span, 1)))
    dry_at = None
    if st not in ("dry", "indoor"):
        for i in range(i0 + 1, n - 1):
            if status_at(i) == "dry" and status_at(i + 1) == "dry":
                dry_at = T[i]
                break
    next_rain = next((dict(t=T[i], mm=round(g("precipitation", i), 1), prob=g("precipitation_probability", i, None))
                      for i in range(i0 + 1, n) if g("precipitation", i) >= 0.3
                      and (g("precipitation_probability", i, None) or 100) >= 30), None)
    last_rain = next((T[i] for i in range(i0, -1, -1) if g("precipitation", i) >= 0.2), None)
    rain24 = sum(g("precipitation", i) for i in range(max(0, i0 - 23), i0 + 1))
    rain72 = sum(g("precipitation", i) for i in range(0, i0 + 1))

    # sunny-hours shade summary for today (daylight hours of the local day)
    day = [s for s, t in zip(shser, T) if s is not None and abs(t - T[i0]) < 12 * 3600]
    shade_day = round(sum(day) / len(day), 2) if day else None

    # ---- puddles, per court
    courts = []
    tc = (topo or {}).get("courts", {})
    for pid, poly in site.get("pitches", []):
        an = tc.get(pid)
        r = puddles.simulate(an, rain_raw, evap_open, coef, i0, flat_hint=flat)
        clear_at = None
        if r["pct"][i0] >= 1:
            clear_at = next((T[i] for i in range(i0 + 1, n) if r["pct"][i] < 1), None)
        courts.append(dict(id=pid, pct=r["pct"][i0], pct_series=r["pct"], clear_at=clear_at, sub_wet=r["sub_wet"],
                           map=None if not an else dict(nx=an["nx"], ny=an["ny"], ac=an["ac"], bc=an["bc"],
                                                         mask=an["mask"], inplay=an["inplay"], grid=r["grid"],
                                                         slope=an["slope"], lines=not an["traced_at_lines"],
                                                         angle=an["angle"])))
    courts.sort(key=lambda c: c["pct"])
    film_ok = status_at(i0) in ("dry", "damp", "indoor")
    clear = sum(1 for c in courts if c["pct"] < 1) if film_ok else 0
    pud_series = [round(max(c["pct_series"][i] for c in courts), 1) for i in range(n)] if courts else [0] * n
    pud_clear_at = None
    if courts and pud_series[i0] >= 1:
        pud_clear_at = next((T[i] for i in range(i0 + 1, n) if pud_series[i] < 1), None)

    lo, hi = max(0, i0 - 24), min(n, i0 + 49)
    series = dict(
        t=T[lo:hi], w=[round(x, 3) for x in wser[lo:hi]],
        p=[round(g("precipitation", i), 2) for i in range(lo, hi)],
        pp=[g("precipitation_probability", i, None) for i in range(lo, hi)],
        st=[STATUS_ORDER.index(status_at(i)) for i in range(lo, hi)],
        pud=pud_series[lo:hi],
        now=i0 - lo)
    return dict(status=st, score=score, water_mm=round(wser[i0], 2), dry_at=dry_at, next_rain=next_rain,
                last_rain=last_rain, rain_24h=round(rain24, 1), rain_72h=round(rain72, 1),
                shade_now=shser[i0], shade_today=shade_day, temp_c=g("temperature_2m", i0, None),
                wind_ms=g("wind_speed_10m", i0, None), cloud=g("cloud_cover", i0, None),
                rh_vpd=g("vapour_pressure_deficit", i0, None),
                soil=g("soil_moisture_0_to_1cm", i0, None) if S["store"] else None,
                pond_cap_mm=round(pond_cap, 2), thresholds=dict(dry=S["dry"], damp=S["damp"], wet=S["wet"]),
                puddle_courts=[{k: v for k, v in c.items() if k != "pct_series"} for c in courts],
                courts_clear=clear, puddle_max=pud_series[i0] if courts else 0,
                puddle_clear_at=pud_clear_at, puddle_mapped=sum(1 for c in courts if c["map"]),
                series=series)
