# courtfinder

https://courtfinder.dubbus.com: ZIP → radius → tennis courts, ranked by how dry they are right now.
Python stdlib only (no pip deps); frontend is vanilla JS + Leaflet (unpkg, SRI-pinned).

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
PORT=8095 python3 server.py            # local
./deploy/deploy.sh                      # rsync to chumbusdev ~/courtfinder, user unit `courtfinder`
```
Tunnel ingress lives in ~/Projects/dubbus-hosting/chumbusdev/config.yml.
