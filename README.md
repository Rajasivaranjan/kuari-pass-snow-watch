# Kuari Pass Snow Watch & Alert App

A multi-model Himalayan snow condition monitor and alert console for the **Kuari Pass Trek** campsites ([Indiahikes Quick Itinerary](https://indiahikes.com/kuari-pass#quick-itinerary)) in Chamoli, Uttarakhand.

## Monitored Campsites & Waypoints

| Itinerary Day | Campsite / Waypoint | Elevation | Terrain Exposure |
| :--- | :--- | :--- | :--- |
| Day 1 & 6 | Karchi / Joshimath Base | 2,259 m (7,411 ft) | Valley |
| Day 2 | Akhrotghetta / Gulling | 2,842 m (9,324 ft) | Forest |
| Day 3 | Khullara Campsite | 3,384 m (11,102 ft) | Alpine Meadow |
| Day 4 (Summit) | Kuari Pass Summit | 3,821 m (12,536 ft) | Exposed Ridge |
| Day 4 & 5 | Tali Forest Camp | 3,340 m (10,958 ft) | Forest |
| Day 5 Exit | Gorson Bugyal / Auli | 3,498 m (11,476 ft) | Alpine Meadow |

## Data Sources

### Weather models (via Open-Meteo, campsite `elevation` passed for terrain-adjusted values)
- **Core models** (used for the forecast **and** the safety alerts):
  ECMWF IFS 0.25° (`ecmwf_ifs025`), NOAA GFS Seamless (`gfs_seamless`), DWD ICON Seamless (`icon_seamless`).
- **Comparison models** (shown in the forecast grids only, never used for alerts):
  ECMWF IFS HRES at its full ~9 km resolution (`ecmwf_ifs`), ECMWF's AI model AIFS (`ecmwf_aifs025_single`; no snow
  depth or gusts), GEM (`gem_seamless`, Canada), JMA (`jma_seamless`, Japan), Météo-France ARPEGE (`meteofrance_seamless`),
  and Google DeepMind's AI models WeatherNext 3 (`google_weathernext3_ensemble_mean`) and WeatherNext 2
  (`google_weathernext2_ensemble_mean`). Open-Meteo serves the WeatherNext models from its ensemble API
  (`ensemble-api.open-meteo.com/v1/ensemble`); the app uses the mean of all runs (64 for WeatherNext 2), which has no gusts,
  snow depth or freezing level and smooths out peaks.
  Their horizons differ (Météo-France ~4 days, ICON ~7, GEM/JMA ~10, ECMWF models/GFS/WeatherNext ~15); missing days show as "—".
- **15-day forecast + last 7 days.** Each request adds `past_days=7`; the response is split at midnight IST, so daily
  totals cover whole local days; the alert windows look ahead from the current hour. Past days are *model estimates of what fell*,
  not measurements. Daily totals are summed from hourly values so every model's day runs midnight-to-midnight IST
  (ECMWF's own daily sums run 21:00–21:00 IST).

### IMD (India Meteorological Department) and NDMA
- District warning for Chamoli (today): official API when `IMD_BEARER_TOKEN` is set, otherwise the public IMD
  Dehradun district-warning page, then the NDMA SACHET feed (which now serves an HTML list; both formats are read).
- Extras on the **Conditions** tab (`snow_watch/imd.py`, public pages, cached, fail soft):
  5-day district warnings with hazards, the 3-hour nowcast, IMD's 7-day forecast for Joshimath town, the measured
  Chamoli district-average rainfall (IMD shows only the latest day, so the app stores one value per day in SQLite),
  and SACHET CAP alerts from the last 7 days whose polygon contains a campsite.
- IMD station observations (Joshimath city weather, AWS/ARG network, `mausam.imd.gov.in/api`) need a login or an
  IP whitelist and are **not** used.

### Satellites (`snow_watch/satellite.py`, no login or API key)
- **Sentinel-2 L2A, 10 m** (Microsoft Planetary Computer): newest scenes covering the trek (a pass about every
  5 days, ~10:50 IST). ESA's scene classification gives the snow / cloud share around each campsite.
- **Daily views, ~500 m** (NASA GIBS): NOAA-20 / NOAA-21 VIIRS, then Aqua / Terra MODIS as fallbacks. The NDSI
  snow-cover tile is decoded with the standard library to label each campsite *snow / no snow / hidden by cloud*.
- **Landsat 8/9, 30 m** (NASA HLS via GIBS, scenes found through NASA CMR): about every 8 days.
- **Sentinel-1 radar, wet snow** (Planetary Computer `sentinel-1-rtc`, terrain-corrected backscatter): sees
  through cloud and in the dark, a pass about every 4 days (~06:10 or ~18:10 IST). Only passes whose footprint
  covers all six campsites are kept. Each pass is compared with the October pass on the same orbit (nearest
  15 Oct, as the snow-free reference). Following Nagler & Rott (2016, simplified), the mean drop in VV and VH
  backscatter, smoothed over 3 x 3 pixels of about 76 m, of 3 dB or more marks **wet (melting) snow**. Radar
  shadow and layover in the reference are left out. The result is a wet-snow share for the area and for about
  1 km around each campsite, plus a blue overlay. Dry, cold snow is nearly invisible to C-band radar, so the app
  always says "no wet snow", never "no snow". Frozen ground can also lower the backscatter, so dawn passes are
  less reliable than evening ones.

## The Web Page

`python3 app.py serve` serves the snow page at the root URL (also `/forecast`), with four tabs:
- **Snow forecast**: a 7-day summary, the 15-day *models × days* grid (Total and Available-days columns,
  Snowfall / Temperature toggle, rain in brackets), and the same grid for **Recent snowfall** (last 7 days).
- **Hourly**: the next 72 hours, and the estimated freezing line vs. the campsite.
- **Conditions**: the IMD warning and 5-day outlook, our alerts with what to do, the packing list, estimated snow
  on the ground, IMD's Joshimath forecast, measured rainfall and recent official alerts.
- **Satellite**: a models-vs-satellites cross-check per campsite, Sentinel-2 snow maps, Sentinel-1 radar wet-snow
  maps, daily NASA/NOAA pictures and Landsat scenes.
- **Map**: an Esri base map (satellite or topographic) with a red flag and label on every campsite, the recorded
  GPS trek route with its trail points (water, viewpoints, landmarks), and the latest real satellite picture on top (Sentinel-2 at 10 m in natural colour or "snow in blue",
  Sentinel-1 "wet snow in blue" or the radar picture, or the daily NASA/NOAA view and snow map), with an
  opacity slider to compare with the base map.
  Uses [Leaflet 1.9.4](https://leafletjs.com/) (BSD-2), vendored in `web/vendor/leaflet/` (files match the
  official SRI hashes). Esri basemap tiles are free for non-commercial use with attribution; check
  [Esri's terms](https://www.esri.com/en-us/legal/terms/full-master-agreement) before any commercial use.

Links keep the campsite and tab, e.g. `http://127.0.0.1:8765/?camp=khullara#satellite`.

The trek route on the map comes from `web/trail.json`. To replace it with another recorded track (KML, e.g. from
Google Earth or a GPS app), run `python3 app.py import-trail path/to/track.kml`. It keeps each track (pieces that
join are merged, simplified to about 2 m) and each named waypoint with its height. Descriptions, which often hold
recording times, are left out.
The earlier dashboard is kept, unserved, in `legacy_dashboard/`.

## Quick Start (Zero External Dependencies — Python 3.10+)

### 1. Start the Web Dashboard
```bash
python3 app.py serve --open
```
Open `http://127.0.0.1:8765` in your browser. The first visit to the Satellite tab can take up to ~30 s while
NASA and Planetary Computer images are fetched; they are cached afterwards (the server also warms the cache at start
and on every auto-refresh).

To seed the dashboard with a built-in storm simulation (useful offline or to test alert thresholds):
```bash
python3 app.py serve --demo western_disturbance --open
```

### 2. One-Shot CLI Snow Check
```bash
# Live ECMWF + GFS + ICON + IMD check
python3 app.py check

# Built-in scenario simulation
python3 app.py check --demo western_disturbance
python3 app.py check --demo rain_to_snow_transition
python3 app.py check --demo clear_window
```

### 3. Continuous Background Watch Daemon
```bash
python3 app.py watch --interval 1800
```

### Optional: Enable Official IMD API
Register at [https://api.imd.gov.in](https://api.imd.gov.in) and export your bearer token before launching:
```bash
export IMD_BEARER_TOKEN="your_jwt_token_here"
python3 app.py serve
```

## Alert Rules Evaluated

- **Fresh Snow Watch (24h)** & **Heavy Snowfall Warning (24h)**
- **72h Multi-Day Snow Storm Warning**
- **Blizzard & Whiteout Risk** (high wind gusts + blowing snow on exposed ridges/meadows)
- **Deep Snowpack Advisory** (microspikes, gaiters & snow-basket poles advisory)
- **Freezing-Line Drop & Icing Risk** (0°C isotherm crossing campsite elevation with precipitation)
- **Subzero Wind-Chill Advisory**
- **ECMWF / GFS / ICON Model Divergence Watch** (alerts when models disagree significantly)
- **IMD Chamoli District Warning** (`YELLOW` / `ORANGE` / `RED`)

Alerts are evaluated on the three core models only. All thresholds, webhook URLs (Slack/Discord/ntfy/custom JSON),
and macOS Notification Center alerts can be configured live via **⚙ Alert settings** in the page footer.

## Hosting on GitHub Pages

GitHub Pages can only serve files, not run the Python server, so the repository includes a GitHub Actions
workflow (`.github/workflows/pages.yml`) that runs `python app.py build-static` about every 3 hours (and on every
push or a manual "Run workflow"). The build fetches the forecasts, IMD information and satellite pictures and
publishes them with the page, at `https://<user>.github.io/<repository>/`.

GitHub's own timer (`schedule`) turned out to be unreliable for this repository: it ran once in 25 hours. So
every build books the next one: the workflow's last job (`next`) waits in a GitHub *environment* with a wait
timer, 3 hours after a published build or 1 hour after one that wasn't, without keeping a runner busy, and then
starts the workflow again. A newer booking (for example from a push) cancels an older one that is still waiting,
so there is only ever one, and the Actions tab shows it as a run that is "Waiting". A safety fuse stops the chain
rather than looping if the timer is missing. The hourly `schedule` stays as a backup: when GitHub does run it,
`.github/scripts/needs_rebuild.py` reads when the published data was made and rebuilds (restarting the chain)
only if it is 150 minutes old or more.

Weather services have busy spells (HTTP 503, timeouts). Requests are retried after 5, 15 and 30 seconds, and if a
build still loads fewer forecasts than the live page has, it is not published: the complete live page stays up
and it tries again an hour later (the run shows a warning). Once the live page is more than 6 hours old, a
partial build is published anyway, since stale data is worse than gaps.

The hosted copy is read-only: it shows the latest build (the page says when), its **Reload** button loads the
newest published data, and alert settings, push notifications and practice scenarios need the local server.
IMD's measured rainfall history is carried from one build to the next through `data/imd_rainfall.json`.

To set it up: push the repository to GitHub, then **Settings → Pages → Build and deployment → Source:
GitHub Actions**; in **Settings → Environments** create `refresh-timer` with a wait timer of 178 minutes and
`retry-timer` with 58 minutes; then run the workflow once from the **Actions** tab to start the chain. Free GitHub accounts can publish Pages
from public repositories. GitHub pauses scheduled workflows in public repositories after 60 days without
activity; each booked update re-enables the workflow through GitHub's API, which resets that clock.
If it ever does stop, re-enable it from the Actions tab.

To try a build locally: `python3 app.py build-static --out _site`, then serve `_site` with any static file server.

## HTTP API

| Method | Path | What it returns |
| :--- | :--- | :--- |
| GET | `/api/status` | Latest snapshot: per-campsite models (15-day `daily`, 7-day `past_daily`, 96 h `hourly`), alerts, IMD warning, `imd_extras` |
| POST | `/api/refresh` | Fetch now (`{"mode": "live"}` or `{"mode": "simulated", "scenario": "..."}`) |
| GET | `/api/satellite` | Daily satellite views, Sentinel-2 scenes with per-campsite snow/cloud %, Sentinel-1 passes with per-campsite wet-snow %, Landsat scenes |
| GET | `/api/satellite/image?source=…&kind=photo\|snow&date=…\|item=…` | Cached, allow-listed image proxy (fixed boxes only) |
| GET / POST | `/api/rules` | Alert thresholds and notification settings |
| GET | `/api/alerts`, `/api/history`, `/api/campsites`, `/api/health` | As before |

## Notes

- Some Indian government servers (e.g. `sachet.ndma.gov.in`) send an incomplete TLS certificate chain. When the
  default trust store cannot verify one, the app retries with certifi or Homebrew's OpenSSL CA bundle. Certificate
  verification is never turned off.
- External services are cached in memory (IMD pages 20 min–3 h, satellite analyses 20 min–24 h, Sentinel-2 and
  Sentinel-1 images and wet-snow maps until evicted) to keep requests polite.

## Running Tests
```bash
python3 -m unittest discover -s tests -v
```
