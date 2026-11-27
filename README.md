# courtfinder

**Is the tennis court dry yet?** Live at https://courtfinder.dubbus.com

Enter a ZIP and a radius; get every tennis court nearby ranked by how dry it is right now, when it will
be dry, and when the next rain hits. Each court gets an hourly drying simulation from the last 3 days of
rain through the forecast, using sun position vs. the trees around the court, the slope of the ground
(1 m lidar elevation), and the court surface. Courts are colour-coded free / paid / private.

Python stdlib only (no pip deps); frontend is vanilla JS + Leaflet (unpkg, SRI-pinned). MIT licensed.

## Data
| What | Source | Cache |
|---|---|---|
| ZIP → lat/lon | zippopotam.us | forever |
| Courts, surface, lights, access, containing park/school/club | OpenStreetMap via **QLever** SPARQL (`qlever.dev/api/osm-planet`, libspatialjoin) | 7 days |
| Trees / tree rows / woods within 35 m (shade) | same, second spatial join | 7 days |
| Rain, radiation (direct + diffuse), wind, VPD, dew point, cloud, soil moisture, precip probability | Open-Meteo, past 3 days + 3-day forecast, hourly | 20 min |
| Slope, aspect, low-spot depth | USGS 3DEP 1 m (EPQS), 9 points around each court; Copernicus 90 m fallback | forever |

Overpass was dropped (overloaded: 15-50 s per query). ohsome's geometry endpoints return 403.
QLever quirks: OPTIONALs right after `SERVICE spatialSearch:` trip an assertion, so the court join
sits in a sub-SELECT. Buildings can't be joined (OOM on the public instance), so shade = trees only.

## Access colours
Green = free, red = paid, yellow = private. From OSM `access` / `fee` on the courts, else on the park/club
containing them (`cost_class` in model.py). Courts inside a `club` count as private; no tags at all = free,
shown with a "?" and outlined badge since it's a guess.

## Model (model.py)
Hourly water balance per court site from 72 h ago through the forecast: rain (×run-on for low spots)
+ dew on clear calm nights − runoff/ponding (slope, depression) − drainage (clay/grass) − evaporation
(radiation term with per-hour shade from real sun position vs mapped trees, + Penman wind×VPD term).
Status thresholds per surface (hard / clay / grass / turf). Untagged surface → hard (flagged "?").

## Run / deploy
```
PORT=8095 python3 server.py            # local, http://127.0.0.1:8095
./deploy/deploy.sh                      # rsync to the server + systemd user unit `courtfinder`
```
Production sits behind a Cloudflare Tunnel; the server binds to loopback only.
