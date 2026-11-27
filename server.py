"""courtfinder: tennis-court dryness, stdlib HTTP server.

GET /api/geocode?zip=43201
GET /api/courts?zip=43201&radius=5      (radius in miles, 0.5-25)
Everything else is served from ./static.
"""
import json
import os
import re
import sys
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import model
import sources

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
MAX_RADIUS_MI = 25


def courts(zipcode, radius_mi):
    g = sources.geocode_zip(zipcode)
    radius_m = radius_mi * 1609.344
    els = sources.fetch_osm(g["lat"], g["lon"], radius_m)
    sites = model.build_sites(els, g["lat"], g["lon"], radius_m)

    cells = sorted({(round(s["lat"] * 20) / 20, round(s["lon"] * 20) / 20) for s in sites})
    wx = dict(zip(cells, sources.fetch_weather(cells))) if cells else {}
    now = time.time()
    out, pending = [], 0
    for s in sites:
        topo = sources.topo_lookup(s["lat"], s["lon"], s["pitches"])
        if topo is None:
            pending += 1
        w = wx[(round(s["lat"] * 20) / 20, round(s["lon"] * 20) / 20)]
        r = model.simulate(s, w, topo, now)
        out.append(dict(
            id=s["id"], name=s["name"], parent=s["parent"], lat=round(s["lat"], 6), lon=round(s["lon"], 6),
            dist_mi=s["dist_mi"], n_courts=s["n_courts"], surface=s["cls"],
            surface_label=model.SURF[s["cls"]]["label"], surface_tag=s["surface_tag"],
            surface_assumed=s["surface_assumed"], covered=s["covered"], lit=s["lit"], access=s["access"], cost=s["cost"], cost_inferred=s["cost_inferred"], cost_why=s["cost_why"],
            shade_objects=dict(trees=sum(o["kind"] in ("tree", "tree_row") for o in s["shade_objs"]),
                               woods=sum(o["kind"] == "wood" for o in s["shade_objs"]),
                               buildings=sum(o["kind"] == "building" for o in s["shade_objs"])),
            topo=topo, utc_offset=w["utc_offset"], tz=w["tz"], osm=s["osm"], **r))
    return dict(place=g, radius_mi=radius_mi, generated=int(now), topo_pending=pending, courts=out)


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=STATIC, **kw)

    def log_message(self, fmt, *args):
        sys.stderr.write("%s %s\n" % (self.log_date_time_string(), fmt % args))

    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        super().end_headers()

    def _json(self, code, obj):
        body = json.dumps(obj, separators=(",", ":")).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _index(self):
        # Stamp asset URLs with their mtime: Cloudflare rewrites Cache-Control to 4 h, so
        # versioned URLs are what make a deploy show up immediately.
        html = open(os.path.join(STATIC, "index.html")).read()
        for f in ("app.js", "style.css"):
            v = int(os.path.getmtime(os.path.join(STATIC, f)))
            html = html.replace(f'"{f}"', f'"{f}?v={v}"')
        body = html.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        if u.path in ("/", "/index.html"):
            return self._index()
        if not u.path.startswith("/api/"):
            return super().do_GET()
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        z = q.get("zip", "")
        if not re.fullmatch(r"\d{5}", z):
            return self._json(400, {"error": "Enter a 5-digit US ZIP code."})
        try:
            if u.path == "/api/geocode":
                return self._json(200, sources.geocode_zip(z))
            if u.path == "/api/courts":
                try:
                    r = float(q.get("radius", "5"))
                except ValueError:
                    return self._json(400, {"error": "bad radius"})
                r = min(max(r, 0.5), MAX_RADIUS_MI)
                return self._json(200, courts(z, r))
            return self._json(404, {"error": "not found"})
        except sources.NotFound as e:
            return self._json(404, {"error": str(e)})
        except Exception as e:
            traceback.print_exc()
            return self._json(502, {"error": f"Upstream data source failed ({type(e).__name__}). Try again in a minute."})


def main():
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "8095"))
    srv = ThreadingHTTPServer((host, port), Handler)
    print(f"courtfinder on http://{host}:{port}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
