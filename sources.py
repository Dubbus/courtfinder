"""External data: zip geocoding, OSM courts + shade objects (QLever), weather, 1 m elevation.

Stdlib only. Everything is cached in a small sqlite file so repeat lookups are cheap
and the free public APIs are not hammered.
"""
import json
import math
import os
import re
import sqlite3
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

UA = "courtfinder/1.0 (+https://courtfinder.dubbus.com)"
DB_PATH = os.environ.get("COURTFINDER_DB", os.path.join(os.path.dirname(__file__), "cache.sqlite3"))

_db_lock = threading.Lock()


def _db():
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.execute("create table if not exists kv (k text primary key, v text, exp real)")
    return con


def cache_get(key):
    with _db_lock:
        con = _db()
        try:
            row = con.execute("select v, exp from kv where k=?", (key,)).fetchone()
        finally:
            con.close()
    if row and (row[1] is None or row[1] > time.time()):
        return json.loads(row[0])
    return None


def cache_put(key, value, ttl=None):
    with _db_lock:
        con = _db()
        try:
            con.execute("insert or replace into kv values (?,?,?)",
                        (key, json.dumps(value), time.time() + ttl if ttl else None))
            con.commit()
        finally:
            con.close()


def http_json(url, data=None, timeout=30):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


class NotFound(Exception):
    pass


# ---------------------------------------------------------------- geocoding
def geocode_zip(zipcode):
    key = f"zip:{zipcode}"
    hit = cache_get(key)
    if hit:
        return hit
    try:
        d = http_json(f"https://api.zippopotam.us/us/{zipcode}", timeout=15)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise NotFound(f"Unknown ZIP code {zipcode}")
        raise
    p = d["places"][0]
    out = {"zip": zipcode, "lat": float(p["latitude"]), "lon": float(p["longitude"]),
           "place": f'{p["place name"]}, {p["state abbreviation"]}'}
    cache_put(key, out)
    return out


# ---------------------------------------------------------------- geometry helpers
def dist_m(lat1, lon1, lat2, lon2):
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def bearing_deg(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def offset(lat, lon, north_m, east_m):
    return (lat + north_m / 111320.0, lon + east_m / (111320.0 * math.cos(math.radians(lat))))


# ---------------------------------------------------------------- OpenStreetMap (via QLever)
# QLever (open source, University of Freiburg) serves the whole OSM planet as SPARQL with a
# spatial-join index, so a radius query over every tennis court on Earth takes about a second.
QLEVER = "https://qlever.dev/api/osm-planet"
_qlever_sem = threading.Semaphore(3)
_PREFIX = """PREFIX osmkey: <https://www.openstreetmap.org/wiki/Key:>
PREFIX geo: <http://www.opengis.net/ont/geosparql#>
PREFIX ogc: <http://www.opengis.net/rdf#>
PREFIX spatialSearch: <https://qlever.cs.uni-freiburg.de/spatialSearch/>
"""


def _sparql(query):
    data = urllib.parse.urlencode({"query": _PREFIX + query}).encode()
    req = urllib.request.Request(QLEVER, data=data, headers={
        "User-Agent": UA, "Accept": "application/sparql-results+json"})
    last = None
    with _qlever_sem:
        for attempt in range(3):
            try:
                with urllib.request.urlopen(req, timeout=90) as r:
                    d = json.loads(r.read().decode())
                return [{k: v["value"] for k, v in b.items()} for b in d["results"]["bindings"]]
            except Exception as e:
                last = e
                time.sleep(1.5 * (attempt + 1))
    raise last


def _courts_subquery(lat, lon, radius_m):
    # Wrapped in a sub-SELECT: QLever trips an assertion when OPTIONALs follow the SERVICE directly.
    return f"""{{ SELECT ?osm ?wkt WHERE {{
    BIND("POINT({lon:.6f} {lat:.6f})"^^geo:wktLiteral AS ?center)
    SERVICE spatialSearch: {{
      _:a spatialSearch:algorithm spatialSearch:libspatialjoin ; spatialSearch:joinType spatialSearch:within-dist ;
          spatialSearch:left ?center ; spatialSearch:right ?wkt ; spatialSearch:maxDistance {int(radius_m)} ;
          spatialSearch:payload spatialSearch:all .
      {{ ?osm osmkey:leisure "pitch" ; osmkey:sport "tennis" ; geo:hasGeometry/geo:asWKT ?wkt . }}
    }} }} }}"""


_NUM = re.compile(r"(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)")
PARENT_RANK = {"club": 0, "sports_centre": 0, "stadium": 1, "park": 2, "recreation_ground": 2, "common": 2,
               "community_centre": 3, "school": 4, "college": 4, "university": 4}


def _geom(wkt):
    pts = [(float(b), float(a)) for a, b in _NUM.findall(wkt)]  # WKT is "lon lat"
    la = [p[0] for p in pts]
    lo = [p[1] for p in pts]
    b = {"minlat": min(la), "maxlat": max(la), "minlon": min(lo), "maxlon": max(lo)}
    if len(pts) > 1 and pts[0] == pts[-1]:
        pts = pts[:-1]
    return {"lat": sum(la[:len(pts)]) / len(pts), "lon": sum(lo[:len(pts)]) / len(pts)}, b


def fetch_osm(lat, lon, radius_m):
    """Tennis pitches in the radius (with tags and the park/school/club containing them),
    plus trees and woods within 35 m of them (for shade). Returned in an Overpass-like shape."""
    key = f"osm4:{lat:.3f},{lon:.3f},{int(radius_m)}"
    hit = cache_get(key)
    if hit:
        return hit
    sub = _courts_subquery(lat, lon, radius_m)
    q_courts = f"""SELECT ?osm ?wkt ?sport ?surface ?name ?lit ?access ?indoor ?covered ?fee ?pname ?pkind ?pfee ?paccess WHERE {{
  {sub}
  OPTIONAL {{ ?osm osmkey:sport ?sport }} OPTIONAL {{ ?osm osmkey:surface ?surface }} OPTIONAL {{ ?osm osmkey:name ?name }}
  OPTIONAL {{ ?osm osmkey:lit ?lit }} OPTIONAL {{ ?osm osmkey:access ?access }}
  OPTIONAL {{ ?osm osmkey:indoor ?indoor }} OPTIONAL {{ ?osm osmkey:covered ?covered }} OPTIONAL {{ ?osm osmkey:fee ?fee }}
  OPTIONAL {{
    {{ ?p ogc:sfContains ?osm ; osmkey:leisure ?pkind ; osmkey:name ?pname .
       FILTER(?pkind IN ("park","sports_centre","recreation_ground","common","stadium")) }}
    UNION {{ ?p ogc:sfContains ?osm ; osmkey:amenity ?pkind ; osmkey:name ?pname .
       FILTER(?pkind IN ("school","college","university","community_centre")) }}
    UNION {{ ?p ogc:sfContains ?osm ; osmkey:club ?c ; osmkey:name ?pname . BIND("club" AS ?pkind) }}
    OPTIONAL {{ ?p osmkey:fee ?pfee }} OPTIONAL {{ ?p osmkey:access ?paccess }}
  }}
}}"""
    q_shade = f"""SELECT DISTINCT ?o ?owkt ?kind ?h ?leaf ?ltype WHERE {{
  {sub}
  SERVICE spatialSearch: {{
    _:b spatialSearch:algorithm spatialSearch:libspatialjoin ; spatialSearch:joinType spatialSearch:within-dist ;
        spatialSearch:left ?wkt ; spatialSearch:right ?owkt ; spatialSearch:maxDistance 35 ;
        spatialSearch:payload spatialSearch:all .
    {{ {{ ?o osmkey:natural ?kind . FILTER(?kind IN ("tree", "tree_row", "wood")) }}
       UNION {{ ?o osmkey:landuse "forest" . BIND("wood" AS ?kind) }}
       ?o geo:hasGeometry/geo:asWKT ?owkt .
       OPTIONAL {{ ?o osmkey:height ?h }} OPTIONAL {{ ?o osmkey:leaf_cycle ?leaf }} OPTIONAL {{ ?o osmkey:leaf_type ?ltype }} }}
  }}
}}"""
    with ThreadPoolExecutor(2) as ex:
        f1, f2 = ex.submit(_sparql, q_courts), ex.submit(_sparql, q_shade)
        rows = f1.result()
        try:
            shade_rows = f2.result()
        except Exception:
            shade_rows = None  # shade is a refinement; don't fail the lookup over it

    pitches = {}
    for r in rows:
        if "tennis" not in r.get("sport", "tennis"):
            continue
        typ, oid = r["osm"].rsplit("/", 2)[-2:]
        e = pitches.get(r["osm"])
        if e is None:
            c, b = _geom(r["wkt"])
            poly = None
            if r["wkt"].startswith("POLYGON"):
                ring = r["wkt"][r["wkt"].index("((") + 2:].split(")")[0]
                poly = [[float(a), float(b_)] for a, b_ in _NUM.findall(ring)]
            tags = {"leisure": "pitch", "sport": r.get("sport", "tennis")}
            for k in ("surface", "name", "lit", "access", "indoor", "covered", "fee"):
                if r.get(k):
                    tags[k] = r[k]
            e = pitches[r["osm"]] = {"type": typ, "id": int(oid), "tags": tags, "center": c, "bounds": b,
                                     "_rank": 99, "poly": poly}
        if r.get("pname"):
            rank = PARENT_RANK.get(r.get("pkind"), 5)
            if "tennis" in r["pname"].lower():
                rank -= 1
            if rank < e["_rank"]:
                e["_rank"] = rank
                e["tags"]["_parent"] = r["pname"]
                e["tags"]["_parent_kind"] = r.get("pkind")
                for k, src in (("_parent_fee", "pfee"), ("_parent_access", "paccess")):
                    e["tags"].pop(k, None)
                    if r.get(src):
                        e["tags"][k] = r[src]
    els = []
    for e in pitches.values():
        e.pop("_rank")
        els.append(e)
    for r in shade_rows or []:
        typ, oid = r["o"].rsplit("/", 2)[-2:]
        c, b = _geom(r["owkt"])
        tags = {"natural": r["kind"]}
        for k, src in (("height", "h"), ("leaf_cycle", "leaf"), ("leaf_type", "ltype")):
            if r.get(src):
                tags[k] = r[src]
        els.append({"type": typ, "id": int(oid), "tags": tags, "center": c, "bounds": b})
    cache_put(key, els, ttl=(7 * 86400) if shade_rows is not None else 3600)
    return els


# ---------------------------------------------------------------- weather
HOURLY = ["temperature_2m", "dew_point_2m", "precipitation", "precipitation_probability",
          "snowfall", "cloud_cover", "shortwave_radiation", "direct_radiation",
          "diffuse_radiation", "wind_speed_10m", "vapour_pressure_deficit",
          "soil_moisture_0_to_1cm", "is_day"]


def fetch_weather(cells):
    """cells: list of (lat, lon) grid-cell centers. Returns list of hourly dicts.
    past_days=3 gives the model's archived hours for the recent past (the 'history' the
    surface has been through) and forecast_days=3 the outlook."""
    out = [None] * len(cells)
    todo = []
    for i, (la, lo) in enumerate(cells):
        hit = cache_get(f"wx:{la:.2f},{lo:.2f}")
        if hit:
            out[i] = hit
        else:
            todo.append(i)
    for chunk in (todo[i:i + 50] for i in range(0, len(todo), 50)):
        params = {
            "latitude": ",".join(f"{cells[i][0]:.3f}" for i in chunk),
            "longitude": ",".join(f"{cells[i][1]:.3f}" for i in chunk),
            "hourly": ",".join(HOURLY), "past_days": 3, "forecast_days": 3,
            "wind_speed_unit": "ms", "timeformat": "unixtime", "timezone": "auto",
        }
        d = http_json("https://api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode(params), timeout=40)
        if isinstance(d, dict):
            d = [d]
        for i, w in zip(chunk, d):
            rec = {"utc_offset": w.get("utc_offset_seconds", 0), "tz": w.get("timezone_abbreviation", ""),
                   "hourly": w["hourly"]}
            cache_put(f"wx:{cells[i][0]:.2f},{cells[i][1]:.2f}", rec, ttl=20 * 60)
            out[i] = rec
    return out


# ---------------------------------------------------------------- elevation / topology
RING_M = 18  # sample distance from the court center for slope
SAMPLES_URL = "https://elevation.nationalmap.gov/arcgis/rest/services/3DEPElevation/ImageServer/getSamples"


def usgs_samples(points):
    """USGS 3DEP elevations (m) for [(lat, lon)], 1 m lidar where available. 1000 points/request."""
    out, best_res = [], None
    for k in range(0, len(points), 1000):
        chunk = points[k:k + 1000]
        geom = json.dumps({"points": [[round(lo, 7), round(la, 7)] for la, lo in chunk],
                           "spatialReference": {"wkid": 4326}})
        body = urllib.parse.urlencode({"geometry": geom, "geometryType": "esriGeometryMultipoint",
                                       "returnFirstValueOnly": "true",
                                       "interpolation": "RSP_BilinearInterpolation", "f": "json"}).encode()
        last = None
        for attempt in range(3):
            try:
                d = http_json(SAMPLES_URL, data=body, timeout=60)
                break
            except Exception as e:
                last = e
                time.sleep(1 + attempt)
        else:
            raise last
        if "samples" not in d:
            raise RuntimeError(str(d.get("error"))[:200])
        # samples come back keyed by locationId (index into the multipoint)
        vals = [None] * len(chunk)
        res = None
        for smp in d["samples"]:
            try:
                v = float(smp["value"])
            except (TypeError, ValueError):
                continue
            if v > -1000:
                vals[smp["locationId"]] = v
                res = smp.get("resolution", res)
        if res is not None:
            best_res = res if best_res is None else min(best_res, res)
        out.extend(vals)
    return out, best_res


def _openmeteo_elev(points):
    url = "https://api.open-meteo.com/v1/elevation?" + urllib.parse.urlencode({
        "latitude": ",".join(f"{p[0]:.6f}" for p in points),
        "longitude": ",".join(f"{p[1]:.6f}" for p in points)})
    return http_json(url, timeout=20)["elevation"]


_topo_pool = ThreadPoolExecutor(max_workers=6)
_topo_inflight = set()
_topo_lock = threading.Lock()


def topo_key(lat, lon):
    return f"topo3:{lat:.5f},{lon:.5f}"


def compute_topo(lat, lon, pitches):
    """Ring of 9 points for site slope/low-spot, plus a 1 m grid over each court outline
    (puddles.analyze). pitches: [(id, poly or None)]."""
    import puddles
    ring_pts = [(lat, lon)]
    for k in range(8):
        a = math.radians(k * 45)
        ring_pts.append(offset(lat, lon, RING_M * math.cos(a), RING_M * math.sin(a)))
    grids = []
    for pid, poly in pitches:
        g = puddles.grid_points(poly) if poly else None
        grids.append((pid, g))
    all_pts = list(ring_pts)
    for _, g in grids:
        if g:
            all_pts.extend((la, lo) for _, lo, la in g[3])
    source, res = "USGS 3DEP", None
    try:
        elev, res = usgs_samples(all_pts)
        if res:
            source = f"USGS 3DEP {res:g} m"
        if any(e is None for e in elev[:9]):
            raise RuntimeError("no lidar here")
    except Exception:
        try:
            elev = _openmeteo_elev(ring_pts) + [None] * (len(all_pts) - 9)
            source = "Copernicus 90 m (coarse)"
        except Exception:
            return None
    ring = elev[1:9]
    c = elev[0]
    gn = sum(ring[k] * math.cos(math.radians(k * 45)) for k in range(8)) / (4 * RING_M)
    ge = sum(ring[k] * math.sin(math.radians(k * 45)) for k in range(8)) / (4 * RING_M)
    out = {"elev_m": round(c, 2), "slope": round(math.hypot(gn, ge), 4),
           "aspect_deg": round((math.degrees(math.atan2(-ge, -gn)) + 360) % 360),
           "depression_m": round(sum(ring) / 8 - c, 3), "source": source, "courts": {}}
    pos = 9
    fine = source.startswith("USGS") and (res or 99) <= 2
    for pid, g in grids:
        if not g:
            continue
        f, nx, ny, cells = g
        e = elev[pos:pos + len(cells)]
        pos += len(cells)
        if fine:
            an = puddles.analyze(f, nx, ny, cells, e)
            if an:
                out["courts"][pid] = an
    return out


def topo_lookup(lat, lon, pitches):
    """Cached topology, or None while it is being fetched in the background."""
    key = topo_key(lat, lon)
    hit = cache_get(key)
    if hit:
        return hit
    with _topo_lock:
        if key in _topo_inflight:
            return None
        _topo_inflight.add(key)

    def job():
        try:
            t = compute_topo(lat, lon, pitches)
            if t:
                cache_put(key, t, ttl=None if t["source"].startswith("USGS") else 86400)
        except Exception:
            import traceback
            traceback.print_exc()
        finally:
            with _topo_lock:
                _topo_inflight.discard(key)
    _topo_pool.submit(job)
    return None
