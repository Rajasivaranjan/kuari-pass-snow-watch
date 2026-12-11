# Kuari Pass Snow Watch: project notes

The working reference for this project: how it works, what was decided and why, what changed when, and what is
still open. README.md explains how to install and run the app. This file is the memory behind it.

**Keep it current.** Whenever something changes, update this file in the same commit: add a line to the change
log, and update the decisions and open items if they moved.

Last updated: 11 Dec 2026

---

## At a glance

| | |
| :--- | :--- |
| Live site | https://rajasivaranjan.github.io/kuari-pass-snow-watch/ |
| Repository | https://github.com/Rajasivaranjan/kuari-pass-snow-watch (public, branch `main`) |
| Run locally | `python3 app.py serve`, then open http://127.0.0.1:8765 |
| Build the hosted copy | `python3 app.py build-static --out _site --refresh-hours 3` |
| Tests | `python3 -m unittest discover -s tests` (54 tests, all passing on 11 Dec 2026) |
| Replace the trek route | `python3 app.py import-trail path/to/track.kml` (writes `web/trail.json`) |
| Stack | Python standard library only (server, SQLite, PNG decoding). Plain JavaScript page, Leaflet 1.9.4 vendored |

The app is a snow forecast and checking tool for the six campsites of the Kuari Pass trek (Chamoli, Uttarakhand).
The page has five tabs: **Snow forecast**, **Hourly**, **Conditions** (IMD warnings, alerts, packing list, rainfall,
official SACHET alerts), **Satellite** and **Map**.

## The campsites

Positions and heights are the campsite waypoints of the recorded GPS track `kuaripass_latest_2025.kml` (moved
there on 11 Dec 2026; before that, five of the six were 0.9 to 2.7 km off the trail). Defined in
`snow_watch/campsites.py`. Forecasts, alerts and every satellite reading use these points.

| Day | Campsite (id) | Lat, lon | Height | GPS waypoint used |
| :--- | :--- | :--- | :--- | :--- |
| 1 & 6 | Karchi / Joshimath Base (`karchi_base`) | 30.4854, 79.6084 | 2,259 m | Karchi gaon |
| 2 | Akhrotghetta / Gulling (`akhrotghetta_gulling`) | 30.4696, 79.6022 | 2,842 m | Akrot ghetta campsite |
| 3 | Khullara Campsite (`khullara`) | 30.4601, 79.5862 | 3,384 m | Khullara campsite |
| 4 (summit) | Kuari Pass Summit (`kuari_pass_summit`) | 30.4458, 79.5759 | 3,821 m | Kuari Top |
| 4 & 5 | Tali Forest Camp (`tali`) | 30.4742, 79.5727 | 3,340 m | Tali campsite |
| 5 (exit) | Gorson Bugyal / Auli (`gorson_auli`) | 30.4966, 79.5802 | 3,498 m | Gorson Bugyal |

Route order on the trek: Karchi, Akhrotghetta, Khullara, summit, Tali, Gorson Bugyal, then down to Auli.

## How it works

### Code map

| File | What it does |
| :--- | :--- |
| `app.py` | Command line: `serve`, `check`, `watch`, `build-static`, `import-trail` |
| `snow_watch/providers.py` | Open-Meteo forecasts (all models), polite retries, TLS fallback for Indian government sites |
| `snow_watch/imd.py` | IMD district warnings, nowcast, Joshimath forecast, rainfall, NDMA SACHET alerts |
| `snow_watch/alerts.py`, `service.py` | Alert rules and the refresh cycle |
| `snow_watch/satellite.py` | Daily NASA views, Sentinel-2, Sentinel-1 wet snow, Landsat, and the image proxy |
| `snow_watch/trail.py` | KML to `web/trail.json` (the trek route on the map) |
| `snow_watch/static_site.py` | Builds the hosted copy; the publish gate; page versioning |
| `snow_watch/server.py` | Local web server and REST API |
| `web/forecast.html/.js/.css` | The page. `web/map.js` is the Map tab |
| `.github/workflows/pages.yml` | Builds and publishes the site, and books the next update |
| `.github/scripts/needs_rebuild.py` | Says whether the live data is old enough to rebuild |

### Forecast models (all through Open-Meteo, no key)

* **Alert models:** ECMWF IFS 25 km (`ecmwf_ifs025`), GFS (`gfs_seamless`), ICON (`icon_seamless`). Only these
  three drive the safety alerts, so adding a comparison model never changes an alert.
* **Comparison models:** ECMWF 9 km, ECMWF AI (AIFS), GEM, JMA, Météo-France, Google WeatherNext 3 and WeatherNext 2.
* WeatherNext comes from Open-Meteo's ensemble endpoint (`ensemble-api.open-meteo.com/v1/ensemble`) as the mean
  of many runs. Averaging smooths peaks, and it has no gusts, snow depth or freezing level.
* 10 models x 6 camps = 60 forecasts per build. A healthy build reports `forecasts_loaded: 60/60`.
* Busy servers: HTTP 429, 500, 502, 503, 504 and network errors are retried after 5, 15 and 30 seconds,
  honouring `Retry-After`.

### IMD and NDMA SACHET (no PDFs are parsed)

* District warnings: `mausam.imd.gov.in/imd_latest/contents/districtwise-warning_mc.php?id=14` (and `&day=Day_2`
  to `Day_5`). Chamoli is area id 549; the colour and text come from the map's `areas` data and its balloon text.
* Nowcast: `districtwisewarnings_mc.php?id=14`. Joshimath pilgrimage forecast and the rainfall page are also read.
* The top banner chip shows the most serious IMD colour for today or any coming day ("IMD Yellow: Heavy Snow
  tomorrow (Thu 10 Dec)").
* SACHET: the Uttarakhand RSS feed (last 10 alerts), then each alert's CAP XML. Each alert is tagged Active now,
  Coming up or Expired using the viewer's clock.
* SACHET's TLS certificate chain is incomplete. Requests go through `providers._open_url`, which retries with a
  fallback CA bundle. Verification is never turned off.

### Satellites (`snow_watch/satellite.py`, no logins)

* **Daily views, 500 m** (NASA GIBS): VIIRS on NOAA-20 / NOAA-21, then MODIS Aqua / Terra as fallbacks. The NDSI
  snow tile is decoded to say snow / no snow / cloud per camp. Last 7 days.
* **Sentinel-2, 10 m** (Microsoft Planetary Computer): newest 3 scenes in 12 days that cover the whole view box.
  ESA's scene classification gives snow and cloud shares within about 500 m of each camp. A scene is
  **cloud-free** (`clear`) when under 5% of the view is cloud (mountain shadow doesn't count). If none of the 3
  is cloud-free, the latest cloud-free scene from the last 45 days is added (`older_clear`). The catalogue's
  tile-wide cloud cover (40% or less) pre-filters the candidates and at most 4 are checked over the trek.
* **Sentinel-1 radar, wet snow** (Planetary Computer `sentinel-1-rtc`), added 11 Dec 2026:
  * Sees through cloud and in the dark. About one pass every 4 days: orbit 63 descending (about 06:12 IST),
    orbits 56 and 129 ascending (about 18:08 and 18:17 IST). Only Sentinel-1D has appeared so far.
  * A pass is kept only if its footprint polygon covers all six camps (the slanted strips make the bbox
    misleading). Orbit 165 misses the camps and is skipped.
  * Each pass is compared with the pass on the same orbit nearest 15 October (window 1 Oct to 5 Nov) of the
    season. Drop in backscatter, mean of VV and VH, smoothed 3 x 3 on a 380 x 352 grid (about 76 m pixels),
    of 3 dB or more means wet snow (simplified Nagler & Rott 2016). Radar shadow and layover are masked.
  * Outputs: a wet-snow share for the area and for about 1 km around each camp (wet 25%+, some 5 to 25%,
    none under 5%, "can't tell" if most of the window is unusable) and a blue overlay PNG.
  * Wording rule: dry, cold snow is nearly invisible to this radar, so the app says "no wet snow", never "no snow".
    Frozen ground can also darken the radar, so dawn passes are less reliable than evening ones.
* **Landsat 8/9, 30 m** (NASA HLS): last 3 weeks, in a collapsed section.

### Map tab (`web/map.js`)

* Esri satellite or topographic base map, a red flag per campsite, and a picture on top, chosen from groups:
  Sentinel-2 (natural colour or snow in blue), Sentinel-1 (wet snow in blue or radar picture), and the latest
  daily view. Default: the **latest cloud-free** Sentinel-2 scene, snow in blue (falls back to the newest
  Sentinel-2 scene). Every Sentinel-2 entry shows "cloud-free" or its cloud %, and the legend names any newer
  cloudy pictures that were skipped.
* The trek route is the recorded GPS track from `web/trail.json`: main trail Karchi to Auli (16.3 km) plus the
  summit loop (Khullara to Kuari Top 2.8 km, Kuari Top to the ridge 1.7 km, Jhandi Top to Tali 3.0 km), and 39
  trail points. Both can be switched off. If `trail.json` is missing, the map falls back to straight lines
  between camps.
* The Sentinel-1 overlay sits in its own pane so it stays under the trail and the flags.

## Hosting and the 3-hour refresh

GitHub Pages only serves files, so `.github/workflows/pages.yml` builds a static copy and publishes it.

1. **check:** on the hourly backup timer it rebuilds only if the live data is 150+ minutes old. Pushes and manual
   runs always build.
2. **build:** runs the tests, then `build-static`. The **publish gate** (`keep_live_copy`) refuses to publish a
   build that loaded fewer forecasts than the live page, unless the live copy is already 6+ hours old.
3. **deploy:** publishes to Pages.
4. **next:** waits in the environment `refresh-timer` (178 min) after a publish, or `retry-timer` (58 min) if
   nothing was published, then starts the workflow again. That chain is what keeps the 3-hour rhythm.

Details worth knowing:

* GitHub's own cron proved unreliable (it fired once in about 25 hours), hence the self-booking chain. The hourly
  cron at minute 41 UTC is only a backup.
* Only the newest booking survives (`concurrency: pages-next`, cancel in progress). "Cancelled" runs in the
  Actions history are replaced bookings, which is normal. A run showing `next=waiting` is the booking timer.
* Safety fuse: if a timer is misconfigured and the run is under 45 minutes old, it will not book another run.
* Each run also re-enables the workflow, so GitHub's 60-day inactivity switch-off never applies.
* Page versioning: each build fingerprints the page files and names them `map.js?v=...` in `index.html`;
  `config.js` carries `page_version`. The hosted page's Reload button (and returning to a tab after 5+ minutes)
  reloads the whole page when a newer version was published. Before this, open tabs kept running old code.
* Force an update: Actions tab, "Publish snow page", Run workflow. Or `gh workflow run pages.yml --ref main`.
* Check freshness: `curl -s https://rajasivaranjan.github.io/kuari-pass-snow-watch/config.js` shows
  `generated_at`.

## Decisions and the reasons for them

* **Alerts come only from three core models.** Comparison models are for reading the spread, not for safety calls.
* **Never publish a worse forecast.** A partial build on 8 Dec (39 of 48 forecasts failed with HTTP 503 and TLS
  timeouts) led to the retries plus the publish gate.
* **Self-booking timer chain instead of trusting cron** (8 Dec), because cron runs were being skipped for hours.
* **Honest satellite wording.** "Can't tell" instead of guessing under cloud or shadow; radar says "no wet snow",
  never "no snow".
* **Sentinel-1 reference from October on the same orbit**, because backscatter depends strongly on viewing
  geometry, and mid-October is after the monsoon and usually before the winter snow at camp heights.
* **One slice per Sentinel-1 pass** (the one covering all camps) rather than stitching slices, to keep it simple.
  A dark edge in the picture is "outside this pass".
* **GPS track as the source of truth** for the route and the campsite positions (11 Dec). The raw KML is kept
  out of git because its descriptions hold recording times; only the converted `web/trail.json` is published.
* **IMD warning chip looks ahead**, so a Yellow warning for tomorrow shows today.
* **Units: snow in cm, rain in mm** (the user chose this on 11 Dec over converting everything to one unit).
  Rule: never show a bare snow or rain number. Snow values carry "cm", rain values carry "mm" (and the word
  "rain" where there is room), table brackets say "(12 mm)", and wherever both appear the page adds the note
  "Snow in cm, rain in mm (as IMD reports it). The water in 1 mm of rain would make about 0.7 cm of fresh
  snow." (0.7 cm per mm is Open-Meteo's ratio, also used by `precipType`.) IMD's measured rainfall is water in
  mm. Use `fmtCm` for snow and `fmtMm` for rain in `web/forecast.js`.
* **The map opens on the latest cloud-free Sentinel-2 picture**, not simply the newest (11 Dec was 99.9% cloud
  over the trek while 8 Dec was clear). Snow in blue stays the default view.

## Working rules

* Commit with the repository's local git identity (already configured); don't change the global git config.
* Push with: `git -c credential.helper= -c 'credential.helper=!gh auth git-credential' push -q origin main`.
* Commit messages end with a `Co-Authored-By:` line when Claude wrote the change.
* Never commit `snow_watch.db`, `_site/`, `legacy_dashboard/` or the raw `kuaripass_latest_2025.kml`.
* Run the tests before pushing, then check that the Pages run's build and deploy jobs succeeded.
* After a code change on the hosted page, one hard refresh (Cmd+Shift+R / Ctrl+Shift+R) may be needed in a tab
  that was opened before 11 Dec 2026, 8 pm; after that, updates arrive by themselves.

## Change log

| Date | Change |
| :--- | :--- |
| 7 Dec 2026 | First version: snow page (models x days grid, recent snowfall), IMD extras, satellite check, GitHub Pages hosting |
| 7 Dec 2026 | Open-Meteo retry on HTTP 429; ECMWF 9 km and ECMWF AI (AIFS) added; map opens on the newest Sentinel-2 snow view |
| 8 Dec 2026 | Reliable 3-hour refresh: retries for busy servers, publish gate, self-booking timer chain |
| 8 Dec 2026 | SACHET alerts tagged Active now, Coming up or Expired |
| 9 Dec 2026 | Top banner shows upcoming IMD warnings, not only today's colour |
| 9 Dec 2026 | Google WeatherNext 3 and WeatherNext 2 added (60 forecasts per build) |
| 11 Dec 2026 | Sentinel-1 radar wet-snow monitoring in the Satellite and Map tabs |
| 11 Dec 2026 | Recorded GPS trek route and 39 trail points on the map; `import-trail` command |
| 11 Dec 2026 | Page versioning, so open tabs and browser caches pick up new code |
| 11 Dec 2026 | Campsites moved to their GPS positions and heights; project notes started |
| 11 Dec 2026 | Map opens on the latest cloud-free Sentinel-2 picture; cloud cover shown on every Sentinel-2 option |
| 11 Dec 2026 | Snow and rain units made consistent: every amount labelled (snow cm, rain mm), units note under the grids |

## Open items and ideas

* **SACHET location-wise alerts (not started).** The user reported the app wasn't getting the right data from
  sachet.ndma.gov.in. On 9 Dec the check showed the app matched SACHET (no active alerts near the trek). The
  website's API `FetchLocationWiseAlerts?lat=&long=&radius=` could query each campsite directly. Waiting for the
  user to describe what they see on SACHET before building it.
* **Trail on satellite pictures:** the Satellite tab images show camp dots but not the trek route yet.
* **Simulated demo scenarios** in `providers.py` still use 2,370 m as the base height for their temperature lapse
  rate. Only affects the practice scenarios.
* **Sentinel-1 edge cases:** a pass between 1 and 5 November can be its own reference, so it gets no wet-snow map.
  For July to October passes the reference is the previous October.

## Troubleshooting

* **"The data isn't updating."** Open the Actions tab. A run waiting on `next` is normal. If no run has published
  for 6+ hours, check the two environments under Settings > Environments (`refresh-timer` 178 min,
  `retry-timer` 58 min) and look at the last build log for HTTP errors.
* **"A new feature doesn't show."** Hard refresh once. Then compare `page_version` in the live `config.js` with
  the one the page is running (`window.SNOW_WATCH_STATIC.page_version` in the browser console).
* **"Fewer than 60 forecasts."** Usually Open-Meteo returning 503 for a while. The gate keeps the previous copy
  live; the next run usually recovers.
* **Certificate errors from SACHET or IMD** on a new machine: install `certifi`, or check that Homebrew's
  OpenSSL CA bundle exists; `_open_url` uses them as fallbacks.
