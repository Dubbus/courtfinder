# courtfinder

**Is the tennis court dry yet?** Live at https://courtfinder.dubbus.com

Enter a ZIP and a radius; get every tennis court nearby ranked by how dry it is right now, when it will
be dry, and when the next rain hits. Each court gets an hourly drying simulation from the last 3 days of
rain through the forecast, plus a per-court puddle map (how much of the playing area is under water, and where), using sun position vs. the trees around the court, the slope of the ground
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

## Puddles (puddles.py)
Overall dryness isn't enough: a court can be dry except for a puddle on the baseline. Each court's OSM outline
gets a 1 m grid, aligned to its long axis, sampled from USGS 3DEP lidar (`getSamples`, 1000 points/request).
- **Real sags:** priority-flood fill of the smoothed surface; fill depth > 3 mm is a basin, filled from the
  cells that drain into it (D8 routing) and overflowing off the court.
- **Birdbaths:** 2-3 mm dips are below lidar accuracy (~6-9 mm noise around the court's plane), so they're
  estimated per cell from what lidar *can* see: where the court flattens below its ~0.8-1% build fall
  (5x5 local slope) and where sheet flow converges (flow accumulation). Wetted area shrinks with
  sqrt(volume), so puddles dry out in finite time; they evaporate faster on warm dark pavement.

Output: % of the playing area (inside the doubles lines) under water per court, hourly, when it clears,
and a per-court map. "Playable" = surface dry or damp and < 1% puddle cover. The birdbath numbers are
calibrated by judgement, not against observations.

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
