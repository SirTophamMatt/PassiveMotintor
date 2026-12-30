# Unified Monitor

One dashboard combining **Flood Monitor** (BoM Victorian river-gauge scraping),
**Power Outages** (EM-COP outage scraping), and **EM-COP quick-launch**. Single codebase
runs as both a desktop window and a web server.

## Stack
Python 3.11 · Dash 2.17 / Plotly · pandas · Selenium + webdriver-manager · BeautifulSoup/lxml ·
pywebview (desktop) · waitress (web) · SQLite (WAL). Deps in `requirements.txt`. Needs Google
Chrome installed for the power scraper / EM-COP launch (chromedriver auto-managed via `~/.wdm`).

## Run
- Web: `python run_web.py [--host H --port P]` (waitress)
- Desktop: `python run_desktop.py` (pywebview window over a localhost server)
- Setup: `python -m venv .venv` → activate → `pip install -r requirements.txt`
- Tests: `pip install -r requirements-dev.txt` → `python -m pytest` (from `unified_monitor/`).
  Tests redirect `UM_DATA_DIR` to a temp dir in `tests/conftest.py` **at import time**, so a run
  can never touch the real `unified_monitor.db`.
- Build .exe: `.\build_exe.ps1` (uses `PassiveMonitor.spec`) → `dist\PassiveMonitor\PassiveMonitor.exe`.
  When frozen, config/db/log are written next to the .exe.

## Layout
- `run_web.py` / `run_desktop.py` — entry points
- `app/factory.py` — Dash app, routing, theme
- `app/collector.py` — background collection threads (run independent of the UI)
- `app/database.py` — single SQLite `unified_monitor.db` (WAL)
- `app/config.py` — `config.json` load/save
- `app/importer.py` + `app/pages/importer_page.py` — legacy data import
- `app/modules/{flood,power,emcop}/` — `scraper.py` + `data.py` per module
- `app/briefing.py` — operational briefing model (UI-free; the `/briefing` page and the briefing
  PDF both render from it)
- `app/chrome.py` — shared Chrome/ChromeDriver startup (power scraper + EM-COP launch)
- `app/history.py` — generic entity state-change journal (what makes Event Replay possible)
- `app/replay.py` — historical reconstruction for `/replay` (UI-free)
- `app/feedback.py` (model, UI-free) + `app/feedback_ui.py` (the shell widget) —
  bug reports and suggestions; `app/mailer.py` — SMTP sending; `app/geoip.py` — coarse
  visitor geolocation from a truncated IP
- `app/fire_areas.py` — fire wall model: burn-area shape history/change + areas of operation;
  `app/fire_demo.py` — the in-memory simulated scenario behind `/wall/fire/test`
- `app/modules/fdr/` + `app/pages/fdr.py` — Fire Danger Ratings / TFB Intel tool (see `FDR.md`)
- `app/storm_areas.py` — storm wall model: weather-related incidents linked into areas of
  operation; `app/storm_demo.py` — the simulated storm behind `/wall/storm/test`
- `app/modules/power/outages.py` — outage IDs: one per EM-COP outage, matched cycle to cycle,
  its localities linked; `app/localities.py` — suburb/locality boundaries + name matching
- `app/opsum.py` (model) + `app/opsum_pptx.py` (renderer) + `app/pages/opsum.py` — the Intel
  Tool's State Operational Summary builder; template `seed/opsum_template.pptx`
- `app/pages/` — one file per page (overview, flood, power, importer_page, settings)
- `assets/style.css` — light/dark theme
- `tests/` — pytest suite + HTML fixtures (`tests/fixtures/`); not shipped in the Docker image

## Conventions
- **Credentials** (EM-COP user/pass) live only in `config.json`, written via the Settings page.
  Never hardcode secrets; `config.json` is gitignored.
- **Code → git; data → local.** `.gitignore` excludes `config.json`, `*.db*`, `*.csv`, `*.log`,
  `backups/`. The DB regenerates on first run; legacy history loads via the Import Data page.
- **Never delete `unified_monitor.db`** — it holds all the user's collected events (flood data is
  namespaced by `event`, all events persist and stay selectable). When cleaning up test artifacts
  only remove `*.db-wal`, `*.db-shm`, `*.log` — never the `.db`. On startup `init_db` snapshots the
  DB to `backups/` (keeps last 15) as insurance.
- **One SQLite DB** for all modules. Flood readings are stamped with their **true BoM
  observation time** (parsed from the summary table; backfill uses the history page's full
  datetime) and **de-duped** on (event, station, timestamp, height) — re-scraping the same
  reading adds nothing. A `flood_heartbeat` row is written every cycle (continuity proof).
- **Flood outlier guard:** each scrape drops a reading that jumps more than
  `MAX_HEIGHT_JUMP_M` (50 m) from a station's last known good height, or exceeds the
  `MAX_PLAUSIBLE_HEIGHT_M` (900 m) ceiling when the station has no history — this kills BoM
  garbage spikes (a 2 m gauge briefly reporting ~1000 m) before storage/graphs. The check is
  RELATIVE, so datum-referenced reservoir gauges (steadily hundreds of m) are never touched.
  See `_reject_spikes` in `modules/flood/scraper.py`.
- **Flood near-flood backfill:** when a station is at/within 90% of its minor level, its
  per-station BoM history page (`.tbl.shtml`) is fetched once so graphs show a trend
  immediately. Backfilled stations are tracked in-process to avoid re-fetching.
- **Collection runs in background threads**, not in render callbacks — closing the UI tab does
  not stop collection.
- Power scraper runs a **visible** Chrome with automation-fingerprint suppression (EM-COP
  detects headless and drops the session). `power.headless` in config can re-enable headless
  if that ever changes. It keeps the EM-COP login tab parked and loads the outage dashboard
  in a **second tab**, because navigating the session tab away from EM-COP drops auth.
- BoM flood data is public (no auth). Melbourne timezone for power timestamps.

## Current status
**EM-COP access is switched OFF (2026-12-17)** — see the section of that name below. Power
outages are no longer collected; everything else is unaffected.

Both modules work. The power `forbidden.seam` blocker was resolved in mid-2026 — power
scraping populates KPIs again. Power occasionally needs a human to sign into EM-COP and
acknowledge system messages; this is handled **out-of-band** in a separate browser (the
scraper's own Chrome runs headless under Xvfb on the server, with no in-tool interaction).
If a session drops, the scraper re-logs-in on the next cycle.

## Web deployment (built mid-2026 — see DEPLOY.md / unified-monitor-web-deployment memory)
- **Always-on collection.** `run_web.py` → `create_app(autostart=True)` → `collector.autostart()`
  starts flood and power on boot (config `flood.autostart` / `power.autostart`, both default true;
  power log-and-skips until EM-COP creds are set). Flood collects continuously under the fixed
  `LIVE_EVENT="live"` bucket — no per-event collection any more.
- **Public dashboards + admin login.** Overview / Flood / Power are public read-only; Start/Stop,
  Settings, Import, tags and export live on `/admin` behind an admin password (`app/auth.py`,
  env `UM_ADMIN_PASSWORD` or config hash; `UM_SECRET_KEY` for the session cookie). Desktop build
  is implicitly admin.
- **Event tags = date ranges** (`event_tags` table, `app/tags.py`): a tag (name + start + end) slices
  flood+power by timestamp for viewing and export; old named events auto-migrate to tags on first
  start. Tags are **editable after the fact** on Admin (`tags.update_tag` / `end_tag_now`) — rename,
  move the dates, clear the end date to reopen as ongoing, or **End now** to close an event that was
  started while it was already running. The edit form carries optional `HH:MM` time boxes because
  a date on its own normalises to whole-day bounds, which would otherwise round an exact end time
  out to 23:59:59 on the next save. **Export** (`app/export.py`) → one XLSX per tag/range. **Overview briefing PDF**
  (`app/reporting.py`, kaleido+reportlab).
- **Hosting:** Dockerfile (Chrome+Xvfb via `docker-entrypoint.sh`) + docker-compose (app+Caddy,
  `./data:/data` volume) + Caddyfile (auto-HTTPS). `UM_DATA_DIR` points writable state at the volume.
  `/health` returns JSON + 200/503 for uptime monitors.

## Watchdog + notifications (built 2026-07-04)
- `app/watchdog.py` — `supervisor` daemon thread (started with web autostart): every 60s
  restarts stalled/dead collectors (rate-limited 4/hr each; respects the admin's explicit
  stop via `manager.flood_wanted()/power_wanted()`; auto-starts power once creds appear)
  and sends alerts on state CHANGES only: customers-off crossing low/high thresholds (+
  recovery), stations entering/escalating/clearing flood levels, new collector errors,
  watchdog restarts. State is in-process; `/health` exposes a `watchdog` block.
- `app/notify.py` — webhook sender (Slack/Teams `{"text"}`, Discord `{"content"}` auto-detected).
  Config `notify.webhook_url` + per-kind toggles, set on the Settings page; test button on Admin.
- Flood levels seed (`seed/Flood Levels.xlsx`) reloads on EVERY boot (source of truth);
  admin can re-import manually from the Import page.

## Station detail pages + LFG impacts (built 2026-07-05)
- **Gauge pages:** every gauge is clickable (flood-page graph cards + table station names,
  overview flooding cards) → `/flood/station/<station_key>` (`app/pages/station.py`).
  Page shows a **linear flood-gauge stick** (Plotly: class bands, current water level,
  hoverable impact markers), the station history graph (7/30/90d/all), severity-coloured
  **watch points & expected impacts** table (rows the water has reached are flagged), and a
  **Gauge Briefing PDF** button (`reporting.build_station_pdf`).
- **LFG impact data:** `seed/lfg_impacts.json` — height→impact rows extracted from the
  VICSES Local Flood Guide PDFs in `../LFG/` (86 guide tables, 77 BoM stations, ~540 rows).
  Reloaded into the `gauge_impacts` table on every boot (same policy as flood levels).
  `seed/lfg_extract_tool.py` is the one-off extraction script — re-run it if the LFG folder
  gets new guides (it contains hand-checked per-file overrides; unmatched/scanned guides are
  documented there). Guides with no BoM gauge (urban flash-flood LFGs) are intentionally absent.

## Fire / Incidents module (built 2026-07-12)
- **Source:** the public VicEmergency GeoJSON feed (`emergency.vic.gov.au/public/osom-geojson.json`,
  no auth, served **gzip** — decompress the raw bytes). All live incidents + community warnings
  state-wide. `app/modules/fire/{scraper,data}.py`, page `app/pages/fire.py`, route `/fire`.
- **Model:** upsert each feature into `fire_incidents` on its stable feed `id`; an event that
  drops out of the feed (or goes Safe/Complete) is marked `resolved=1`, never deleted. A per-cycle
  `fire_timeseries` row holds KPI counts + doubles as the heartbeat. Planned-burn boundary polygons
  (`feedType == "burn-area"`, ~60/cycle) are **skipped** — static plan data, not events. All other
  categories are kept; the page presents fire first via the category filter.
- **Feed quirks handled:** warning level lives in `category1` (Advice / Watch and Act / Emergency
  Warning); `cap.event`/`cap.severity` carry the hazard + severity; geometry is a mix of
  Point/Polygon/GeometryCollection (marker uses a vertex **centroid**); datetimes mix `Z` and
  `+10:00` (normalised to one local-time seconds string — same pandas-NaT lesson as flood);
  `sizeFmt` is sometimes a **list** (`['63 ha']`) so free-text fields are scalar-coerced before
  binding.
- **Wiring:** always-on collector (`fire.interval_minutes`=3, `fire.autostart`=true), watchdog
  supervision + `fire_alert` notifications (new/escalated warnings and new fires in
  `fire_alerts.alert_categories`, default `["Fire"]`; `notify.on_fire_alert`), `/health` exposes
  `fire_running`/`fire_last_heartbeat`/`fire_last_error`, Overview gets Active-Fires /
  Emergency-Warnings / Watch-&-Act KPIs + a fire map + collector line. The warning levels are
  **never summed into one card** (2026-08-10) — the two levels ask for different actions, so a
  combined figure lets either one over-represent the other.

## Fire module — polygon rendering + burn scars (built 2026-07-12)
- **Geometry stored + rendered.** `fire_incidents.geometry` holds the raw GeoJSON (non-Point
  geometries only; points stay as centroid markers). `_ensure_column` migration adds the column
  to pre-existing DBs. `fire.py:_map_figure` draws filled polygon overlays per kind via
  `mapbox_layers` (magic-underscore, so map style/zoom are preserved), markers on top.
- **Burn areas** (`feedType == "burn-area"`, sourceOrg VIC/DELWP): confirmed to be **historical
  DELWP burn-area footprints** (named, past-dated, big polygons — ~60/cycle), NOT planned-burn
  *incidents*. Now stored (no longer skipped) and excluded from live counts/table/alerts
  (`active_incidents`/`latest_counts` filter `feed_type != 'burn-area'`); surfaced only via
  `data.burn_areas()` and the Fire page **"Show burn areas (historical)"** toggle (default off).

## Fire module — polish pass (built 2026-07-12)
- **Warning-polygon render fix.** VicEmergency wraps a warning's area in a `GeometryCollection`
  (Point + Polygon); Mapbox GL can't fill a GeometryCollection, so `fire.py:_polygons` flattens
  each geometry to its Polygon/MultiPolygon parts before building the fill layer. Warning areas
  now render.
- **Warning vs incident separation.** `_kind` resolves every `feed_type == "warning"` row to one
  of the three AWS levels (via `_WARNING_ALIASES`: Evacuation→Emergency, Community
  Information→Advice); incidents are Fire or Other. Map `category_orders` + KPIs keep warnings
  and incidents grouped apart.
- **Per-kind map layer toggles.** The Filters panel's "Map layers" checklist toggles each kind
  (Emergency / Watch & Act / Advice / Fire / Other incidents) plus historical burn areas on the
  map; the table always lists the full category-filtered set. Default = all but burn areas.
- **AWS-styled legend.** `_aws_legend()` renders a licence-clean key using AWS colours + the
  warning-triangle motif (Plotly's own legend is hidden). The markers themselves are now real
  icons with no Mapbox token — see **Map iconography** (2026-10-28).

## Warning areas on every map (updated 2026-09-30)
- **One style, every map.** `fire.warning_area_layers()` builds the warning-area layers for both map
  paths: the Fire page's own `_map_figure` (also the classic Overview and the fire PDF) and
  `unified.render_fire` (the unified map, Replay, both walls, the console Overview). Per warning
  level: a fill at `WARNING_FILL_OPACITY` (0.35, was 0.2–0.25) plus a separate **line** layer of
  `WARNING_LINE_WIDTH` (2 px; was 3 px, eased 2026-09-30) — Plotly/MapLibre fill layers cannot have a thick border, so the
  outline is its own layer over the same GeoJSON. Incident and burn-area fills are unchanged.
- **No centre dot on an area warning** (`fire.hidden_point`): the dot read as another incident. An
  invisible (opacity 0) marker stays at the centre so it is still hoverable; a warning with NO area
  keeps its visible dot. On the unified map a legend-only placeholder trace keeps a solid swatch
  (an opacity-0 trace would show a faded one).
- **New warnings breathe for `PULSE_SECONDS` (180) after `first_seen`.** Each gets its own
  fill+line pair named `wd-pulse:<epoch-ms deadline>`. Plotly cannot animate a layer, so
  `assets/map_pulse.js` finds those layers on every map (MapLibre id =
  `plotly-layout-layer-<subplot uid>-<index in layout.map.layers>`) and drives `fill-opacity` /
  `line-width` directly on the MapLibre map at ~20 fps until the deadline; Plotly re-applies its
  paint on each figure update and the next tick overrides it. The server stops emitting the pulse
  layer after the window, so a page left open settles on its next refresh. Reduced-motion
  browsers get a steady bold area instead. The collector runs every 3 min and pages refresh every
  30–60 s, so a warning is usually seen breathing for about 2 of its 3 minutes.
- Browser-testing note: in the sandbox the map never finishes loading unless EVERY non-local
  request is answered (abort them; fulfil OSM tiles with a PNG) — only then do the plotly layers
  exist in the MapLibre style. Tests: `tests/test_warning_areas.py`.

## Calm graphs — no flicker on refresh (built 2026-09-30)
- **Cause, measured:** every page refreshes on a timer and dcc.Graph passes each new figure to
  `Plotly.react`. For a map, Plotly then removes and re-adds EVERY MapLibre layer and source even
  when the figure is byte-identical (~44 layers / 48 sources per refresh on `/map`) — that rebuild
  was the flicker, and most refreshes change nothing (the server's figure JSON is identical tick to
  tick). In a hidden tab MapLibre's render loop pauses, so queued `Plotly.react` calls piled up and
  flushed one redraw at a time on return — the "loads everything since I last looked" effect.
- **Fix, site-wide in one file:** `assets/graph_calm.js` wraps `Plotly.react` (dcc.Graph looks it up
  on `window` at call time, so every graph on every page is covered). Per graph it keeps an FNV
  hash of the incoming figure JSON (hashed BEFORE drawing — Plotly decodes arrays in the object it
  is given); an identical update is skipped, and while `document.hidden` only the LATEST update is
  kept and drawn once on `visibilitychange`. A graph's first draw always goes through (dcc.Graph
  binds events after it). It installs via a `window.Plotly` setter so the wrapper exists before the
  first draw — polling installed it too late, and the first refresh then redrew for nothing.
  `gd.__wdLast` (first / draw / skip) records the last decision for diagnosis.
- **Maps keep the viewer's pan/zoom (`keepView`, 2026-10-01).** `uirevision` did NOT hold a
  MapLibre map: a wheel-zoomed map snapped back to the page default on every real data change
  (measured on /map, /fire, /roads, both walls, the Overview, /weather — several of which never set
  uirevision at all). The wrapper now remembers every view a figure has REQUESTED per map subplot
  (`gd.__wdViews`) and swaps any previously-seen request for the map's live center/zoom/bearing/
  pitch; only a never-requested view moves the map. It must be a seen-SET, not "last request":
  dcc.Graph echoes the user's own zoom back through `Plotly.react`, so comparing with the last
  request made the default look new again and the map still reset. Verified in Chromium: zoom + pan
  survive a genuine server update (theme toggle) and a data change on every map page.
- **Not changed:** a figure that genuinely changes still rebuilds the map's layers (Plotly
  behaviour). The flood wall's ring moves every rotation, so its map redraws on rotation by design.
- Tests: `tests/test_graph_calm.py` (static; behaviour was verified in Chromium: identical
  refreshes skip, hidden updates collapse to one draw with the newest figure).

## Weather module — BoM warnings (Phase 2a, built 2026-07-12)
- **Source:** `api.weather.bom.gov.au/v1` (public JSON behind the BoM website; no auth,
  undocumented so parse defensively). `app/modules/weather/{scraper,data}.py`, page
  `app/pages/weather.py`, route `/weather`. Uses `urllib` (not requests) — same as fire.
- **Warnings:** `GET /warnings`, filtered to `state == "VIC"`, upserted into `weather_warnings`
  on the BoM `id`; a warning no longer live (or past expiry) is marked `active=0`, kept.
  `warning_group_type` (major/moderate/minor/severe) drives severity colour + KPIs. Timestamps
  normalised to one local-seconds format (pandas-NaT lesson). Endpoints proven: `/warnings`,
  `/locations?search=`, `/locations/{geohash6}/observations` (`rain_since_9am` mm),
  `/locations/{geohash}/forecasts/daily` (rain amount/chance).
- **Wiring:** always-on collector (`weather.interval_minutes`=10, `weather.autostart`=true; gentle
  on BoM), watchdog supervision + `weather_alert` notifications (new/upgraded warnings, cleared),
  `/health` `weather_running`/`weather_last_heartbeat`/`weather_last_error`, Overview "BoM
  Warnings" KPI + collector line, Admin Start/Stop + autostart.
- **BoM level hidden from UI:** `warning_group_type` (major/minor) is stored + used internally
  (sort order, alert upgrade detection) but NOT displayed — it would be confused with the flood
  gauge's Minor/Moderate/Major classification.
- **Warning detail + history:** each cycle also fetches `/warnings/{id}` (full HTML `message`;
  severe-weather bodies embed base64 images). Latest text is stored on `weather_warnings.message`;
  every reissue (same id, new `issue_time`) is appended to `weather_warning_updates` (unique on
  warning_id+issue_time) so development can be replayed. Detail page `/weather/warning/<id>`
  (`weather.warning_detail_layout`, routed in factory) renders the message in a **sandboxed
  iframe** (images show inline) with a **version selector**; the warnings table links to it.
- **Schema ready for 2b:** `weather_locations` (town/catchment -> geohash cache) and
  `rainfall_observations` (rain_since_9am + forecast per location, de-duped) tables exist but are
  not yet populated.

## Overview briefing PDF (updated 2026-08-10)
`reporting.build_overview_pdf` now also includes fire + weather + rainfall: KPI rows for Active
Fires / Emergency Warnings / Watch & Act / Advice / BoM Warnings / Flood Warnings / AWS Rain
Stations + Wettest since 9am (the warning levels are listed separately — same reasoning as the
Overview cards; Advice is carried here so the level breakdown fills the label/value grid); text
tables of **Active BoM Warnings**, **Active Fire Warnings** (coloured level, separate
from) **Active Fire Incidents** (Met excluded), and **AWS Rainfall — wettest stations** (tables, so
they render even where kaleido can't).

## Fire trend chart (updated 2026-07-12)
`fire.py:_trend_figure` splits the old mixed "All active" line into **Incidents** (= total_active −
warnings) vs **Warnings** (= emergency+watch_act+advice) totals, plus Fires and the three
warning-level lines, colour-matched to the map kinds.

## Analytics (built 2026-07-12; visitor geolocation added 2026-08-24)
- **Self-hosted, no third-party trackers.** `app/analytics.py` + `page_views` table. Views are
  logged from the URL-change `route` callback (Dash is an SPA, so no per-page GET) via
  `analytics.record_view`. A visitor is counted by a **daily salted hash of IP+User-Agent**
  (`UM_SECRET_KEY` salt), which rotates daily. `/_dash*`, `/assets`, `/health` ignored.
- **Admin page `/analytics`** (`app/pages/analytics.py`, in RESTRICTED): views/visitors KPIs
  (24h/7d/30d), a daily views+visitors trend, a top-pages bar (public views only), plus the
  geography block below.
- See **Visitor geolocation** for what is stored about where visitors are, and why the page copy
  had to change when it landed.

## BoM warning areas — traced from the warning map (built 2026-10-25)
- **BoM publishes the DRAWN area of a thunderstorm / severe weather warning only as a picture.**
  Probed live on the server 2026-10-25 (`seed/bom_polygon_probe.py`, re-runnable): the API detail,
  `fwo/IDV21033.xml`, the FTP `.amoc.xml` and `.cap.xml` carry 0 coordinates — the CAP `<area>` is
  two `AMOC-AreaCode` geocodes (VIC_PW004/PW005). VicEmergency republishes the warning (`AU/BOM`,
  category1 `Met`, id `IDV21033/<hash>`) with the WHOLE forecast districts' polygons — ~44,700 km²
  where BoM drew ~16,300.
- **`app/modules/weather/warning_area.py`** traces the one PNG embedded (base64) in each issue's
  `message`. BoM's map is true Mercator, so calibration is 3 numbers (px/deg + x/y offset) fitted
  per image to the town dots (exact blue `DOT_RGB`, `TOWNS` list), starting from the reference
  frame (`REF_*`, 707 px wide) scaled by width. Used only with ≥ `MIN_TOWNS` (8) matched at RMS ≤
  `MAX_RMS_PX` (2) — a re-framed/restyled map is REFUSED (`uncalibrated`), never traced against the
  wrong frame. Reference image: 41/42 towns at 0.58 px (1 px ≈ 1.3 km). The fill is one exact
  yellow (`FILL_RGB` 255,220,0 — a screenshot shifts it, so the tolerance is wide), morph-closed over labels/lines; the legend swatch is dropped as the one
  component filling its bounding box (`contourArea` runs through pixel centres — compare with
  `(w-1)(h-1)`, or a small swatch slips through). ~45 ms per image. `bom-map-v2` (2026-10-25): v1 took the fill colour from a screenshot and found "no area" on every real map.
- **Storage `weather_warning_areas`**, one row per (warning_id, issue_time, `METHOD`) whatever the
  outcome — `status` traced / no_map / uncalibrated / no_area / error, plus towns matched + RMS.
  The collector traces each NEW issue in `_store_detail`; `backfill` (50/cycle) covers issues stored
  earlier and a `METHOD` bump. Never fatal to the cycle.
- **Shown:** `weather.data.current_warning_areas()` = the newest traced issue per active warning;
  when it couldn't be traced, VicEmergency's districts as a FALLBACK (`area_source` = districts,
  faint + dashed, labelled "drawn area not available"). Unified map layer **`bomwarn`** ("BoM
  warning areas", default on — so also /wall, the newsroom and console Overview); `render_fire` no
  longer fills Met district polygons (the Met marker stays). Replay (`replay.bomwarn_at`) draws the
  area of the issue current AT the moment (traced only; a later untraced issue is not covered by an
  earlier area). `/weather` "Warning areas": map, per-warning source line, GeoJSON download, and a
  live URL **`/weather/warning-areas.geojson`** (public, `application/geo+json`) QGIS can load.
- **Shapefile export for EM-COP (2026-10-25).** EM-COP's "load a shape file as a data layer" form
  takes .shp / .shx / .dbf / .prj (+ optional .sld), one file per box, and shows imported
  shapefiles UNSTYLED. `app/shapefile_export.py` (pyshp, pure Python) writes zipped layers:
  WGS84 `.prj`, rings wound per the shapefile spec (outer clockwise, holes anticlockwise, via
  shapely `orient`), ASCII-only attributes, an `.sld`, and a README.txt naming each box.
  `/weather`: "Shapefile for EM-COP (.zip)" = TWO layers, `bom_warning_areas` (traced) and
  `bom_warning_districts` (fallback) — unstyled in EM-COP they would look identical in one layer;
  each warning line also links its OWN zip, one layer named `<id>_drawn` / `<id>_districts`.
  Routes `/weather/warning-areas.zip` and `/weather/warning-areas/<id>.zip` (id must match
  `[A-Za-z0-9]{1,20}`, 404 otherwise). `/storm` gains the same for impact areas
  (`storm_data.impact_shapefile`). Verified by reading back with GDAL (pyogrio, test skipped when
  it is not installed): Polygon, EPSG:4326, all fields. Not yet tried in EM-COP itself.
  Tests: `tests/test_shapefile_export.py`.
- Not done: a second fill colour if BoM adds one (e.g. "very dangerous" areas), the area on the
  warning detail page / storm wall / briefing PDF. Tests: `tests/test_warning_area.py`.

## Weather module — rainfall (Phase 2b, built 2026-07-12)
- **Locations derived from flood gauges.** `ensure_locations()` (one-time seed) extracts a town
  from each gauge name via `weather_data.gauge_town` (handles "... at X", "Downstream of X",
  strips "(HG)"/"(TW)"), resolves it to a BoM geohash via `/locations?search=`, and caches it in
  `weather_locations`. Coords come from **decoding the geohash** (`_geohash_decode`) — no extra
  API call. Capped by `weather.max_rainfall_locations` (default 40) for politeness.
- **Rainfall polling.** `fetch_rainfall` polls `/observations` (`rain_since_9am`) +
  `/forecasts/daily` (today's max mm + chance) per location each cycle into `rainfall_observations`
  (de-duped on location+timestamp). Wired into `fetch_weather_data` after warnings.
- **Weather page** gains a Rainfall section: a map coloured by rain-since-9am and a table
  (location / catchment / rain / forecast / chance), plus a "wettest" summary line.
- **Gauge overlay (the payoff).** `station._add_rainfall_overlay` matches a gauge to its town's
  rainfall (`data.location_for_gauge`) and draws rain-since-9am on a **secondary y-axis** of the
  station history graph — only when there's actual rain in the window (dry periods stay clean).
- Not done: rainfall on the station **PDF** (vector `_trend_drawing`), per-catchment rollups.

## AWS rainfall network (Phase 2b+, built 2026-07-12)
- **Source:** all ~101 VIC Automatic Weather Stations in **one request** to BoM's state obs page
  (`vic/observations/vicall.shtml`). `app/modules/weather/aws.py`. Cells selected by `headers`-id
  suffix (`-rainsince9am`, `-datetime`) so it's reorder-proof; WMO id from each station's link.
  Coords aren't on the page — back-filled a few/cycle from per-station JSON into `aws_stations`.
- **Storage:** every reading in `rainfall_aws`, **de-duped on (wmo, obs_time)** — so polling more
  often than BoM updates (~30 min) never adds rows. Volume ≈ 4,850 rows/day, ~1.77M/yr (~250 MB/yr,
  cadence-independent). Retention: keep everything.
- **9am reset → event totals:** the raw rain-since-9am counter is stored; totals for any window are
  `data.aws_event_total` = sum of **positive increments** (a drop = the 9am reset, post-reset value
  is fresh rain). Reset-proof across any number of 9am boundaries. `_window_total` unit-verified.
- **Dedicated `rainfall` collector** (15-min, `rainfall.autostart`; own start/stop/restart in
  `collector.py`, watchdog supervision, `/health` `rainfall_running`) + an Admin **"Fetch now"**
  button (`manager.fetch_rainfall_now`).
- **Tagged like flood/power:** `rainfall_aws.timestamp` slices by `event_tags`; export
  (`app/export.py`, Admin Rainfall checkbox) adds **Rainfall Event Totals** (reset-proof) + **AWS
  Rainfall Readings** sheets.

## AWS weather observations (Phase A, built 2026-08-10)
Expanded the rain-only AWS collector into the full BoM observation set. **Same one statewide page
fetch per cycle** — every new field came out of HTML already being downloaded, so BoM load is
unchanged.
- **Fields:** air temp, apparent temp, dew point, RH, delta-T, wind dir/speed/gust, MSL pressure,
  rain since 9am, plus the daily highest gust (direction / km/h / time).
- **Parsing by `headers` id suffix, not column position** (`FIELD_MAP` in `weather/aws.py`).
  Each `<td>` lists the ids of the header cells it belongs to (`tMAL-wind-spd-kmh`); the `tMAL`
  regional prefix varies so only the suffix is stable. The **leading `-` in each suffix is load-
  bearing**: it's what stops `-tmp` matching `-apptmp`/`-lowtmp`/`-hightmp` and `-wind-dir`
  matching `-highwind-dir`. Suffixes are matched longest-first. Reordered/added/removed columns
  therefore cannot shift a value into the wrong field — covered by `vicall_reordered.html`.
- **Deliberately not stored:** the `-kts` cells (unit duplicates of km/h) and `-lowtmp`/`-hightmp`
  (daily temperature extremes).
- **Combined value+time cells.** BoM prints the daily max gust as one string, `4602:40pm` = 46 km/h
  at 02:40pm. Split by a regex anchored at BOTH ends requiring a **two-digit hour**, so the greedy
  value backtracks to the only whole-valid split (4602 → 460 → 46). BoM always zero-pads the hour;
  if that ever changes the match fails and the cell is read as a plain number, losing the time
  rather than storing a wrong value.
- **`-` means NULL, never 0.** A missing gust is not a calm night and a missing rain total is not a
  dry day. `_MISSING` normalises BoM's blank markers to None; a malformed value drops only its own
  field, and a station that throws mid-parse is skipped alone (`_parse_station_row` is wrapped) so
  one bad station never costs the state's other ~103 observations.
- **Storage: additive migration, table NOT renamed.** The 12 weather columns were added to
  `rainfall_aws` via the existing `_ensure_column` pattern (canonical list =
  `database.AWS_WEATHER_COLUMNS`). Every rainfall query, event total, export and Intelligence Feed
  detection kept working untouched and **no historical row was rewritten** — pre-Phase-A rows have
  NULL weather, which is the honest answer: it was never observed. `UNIQUE(wmo, obs_time)` holds.
- **Data API** (`weather/data.py`): `latest_aws_observations()` (newest row per station + registry
  coords), `aws_observation_history(wmo, start, end)`, `aws_weather_summary()`.
  `latest_aws_rainfall()` is now the rainfall-shaped *view* of the same query — identical columns
  and wettest-first order, so existing callers are unaffected.
- **Staleness guard:** `aws_weather_summary` only considers stations reporting within
  `AWS_STALE_HOURS` (6), so a dead station can't be published as the state's current warmest or
  windiest; the excluded count is shown on the page. The *daily* max gust is a since-midnight
  summary, so it deliberately still reads every station's latest row.
- **Weather page** "AWS Weather Observations": KPI row (strongest gust / lowest RH / warmest /
  wettest, each with its station), a **metric selector** (Rainfall · Wind Gust · Temperature · RH)
  that recolours a fixed station set — non-reporting stations stay on the map in grey so coverage
  is always visible — a full hover per station, ranked **Significant Observations**, and a table
  (Station · Temp · RH · Wind · Gust · Rain · Pressure · Observed). Numeric columns stay numeric
  with units in the header so native sort orders 9.0 below 10.1 instead of lexically.
- **Observations, not warnings.** No severity is assigned and no threshold invented; the page
  carries a standing caveat that these are raw, non-quality-controlled BoM observations.
- **Unified map** gains an optional "Weather observations (gusts)" layer, **off by default**
  (~104 stations would bury the hazard layers) and filtered to gusts ≥ 40 km/h. Reuses the
  existing `aws_stations` coords — no new geocoding.
- **Tests** (`tests/`, pytest — dev-only via `requirements-dev.txt`, excluded from the image):
  parser fixtures for normal / missing pressure / missing gust / missing temperature / reordered
  columns / malformed values / calm / no-obs-time, the value+time split, one-bad-station
  isolation, the additive migration on a pre-migration database (columns added, history intact,
  idempotent), de-dup, and the reset-proof event total re-checked against a migrated DB.
  `python -m pytest` from `unified_monitor/`.

## Storm tracker module (built 2026-07-21)
- **Ported from the standalone `../../storm Tracker` project**, reworked: NO Selenium. BoM
  publishes each radar frame as a transparent echo-only PNG at a deterministic URL
  (`reg.bom.gov.au/radar/{radar_id}.T.{YYYYMMDDHHMM}.png`, ~5-min cadence); the scraper
  probes the last 16 minute-stamps (skipping ones already in `storm_frames` — de-dup on the
  frame's OWN BoM timestamp, fixing the old fetch-time duplicate-frame bug) and processes new
  ones. Static map underlay (`/products/radar_transparencies/{radar_id}.{background,topography,
  locations}.png`) fetched once per radar, cached in memory.
- **CV pipeline** (`app/modules/storm/processing.py`): pixels matched to the standard 15-level
  BoM rain-rate palette (±30/channel; rain-free frames arrive as grayscale+alpha so
  `decode_frame` normalises every channel layout) — the old terrain/ocean/legend exclusion
  heuristics are gone because the echo layer has nothing else on it. Contours ≥90 px with
  fill-ratio ≥0.12 become cells; score = mean level ×4 + max level ×2.5 + capped area term;
  strong = level ≥12 (red), moderate = ≥8 (yellow). Palette bands NOT yet verified against a
  real storm (built on a rain-free day) — tune `PALETTE_TOLERANCE`/thresholds when one hits.
- **Tracking** (`tracker.py`): globally-nearest matching (not first-come greedy), cells coast
  3 missed frames before dropping (old code re-identified a cell after 1 miss), speed in real
  km/h from frame timestamps × km/px (radar id's last digit encodes zoom: …1=512 km range,
  2=256, 3=128, 4=64; frames 512 px), heading as compass bearing with circular-mean smoothing.
- **Storage:** `storm_frames` (processed-frame de-dup), `storm_cells` (one row per cell per
  frame), `storm_alerts` (change-only: first moderate/strong or escalation — never one row
  per frame a cell persists), `storm_timeseries` (per-cycle KPIs + heartbeat). Annotated
  composite frames (underlay + echoes + contours/tails/arrows/+30 min dashed prediction) go to
  `{BASE_DIR}/storm_frames/annotated_{radar}_{stamp}.png`, last 24 kept, gitignored.
- **Page `/storm`:** radar loop animated CLIENT-side (30 s server callback fills a
  `dcc.Store` with the frame list; a clientside callback cycles the `<img>` src at 650 ms with
  a hold on the newest frame — no server round-trip per animation tick). Frames served by a
  Flask route (`/storm-frames/<file>`, filename-regex-guarded). Plus active-cells table
  (speed/bearing as cardinal), alert log, per-cell intensity trend.
- **Multi-radar** (added 2026-07-21): `storm.radar_ids` is a LIST — every listed radar is
  tracked each cycle (per-radar tracker/underlay/frames; cells stored with their radar_id;
  legacy single `radar_id` string still accepted). Defaults: IDR023 (Melbourne 128 km) +
  IDR313 (Albany WA 128 km) + IDR143 (Mt Gambier 128 km — covers SW Victoria; site `IDR14`
  -37.75,140.77 added to `RADAR_SITES` 2026-07-22). The /storm page has a radar dropdown for
  the loop; tables mix radars with a Radar column. The tracked radar list is now
  editable from the **Settings page** ("Storm Radars", comma-separated) — it warns
  if a radar's site has no coords (cells won't georeference). NOTE: a Settings save
  writes the full merged config to config.json, so editing radars via the UI is the
  supported way to change them on a live deploy (a code-default change to
  `radar_ids` is overridden once config.json exists).
- **Wiring:** always-on collector (`storm.interval_minutes`=5, autostart), watchdog
  supervision + change-only `storm_alert` webhooks (new/intensifying
  moderate+ cells, strong cells clearing; weak never notifies), `/health`
  `storm_running`/`storm_last_heartbeat`/`storm_last_error`, Overview "Storm Cells (strong)"
  KPI + collector line, Admin start/stop/autostart panel. Deps: `opencv-python-headless`.
- **Amalgamation + impact areas (added 2026-07-21):** echo fragments within ~2×`CLUSTER_GAP_PX`
  (6 px = 6 km at 128 km zoom) are morphologically CLOSEd into one cell before contouring —
  a ragged band reads as a handful of cells, not dozens (live Albany: 13 → 5). Cell area is
  the REAL echo pixel count, not the merged hull. Annotation decluttered: weak = thin outline
  only; moderate/strong get the full product — fitted ellipse swept along the motion vector,
  hulled into a translucent **impact-area polygon** (BoM-tracker ellipse × NWS warning-polygon
  hybrid), dashed projected ellipse at +30 min, one compact label.
- **Merge/split hysteresis (added 2026-07-21):** echoes hovering around the cluster gap used
  to flap between one-storm and many-storms every frame, wrecking speed/bearing. Now dual
  thresholds with memory: new clusters form at `CLUSTER_GAP_PX` (6), but a coarse region
  (`CLUSTER_SPLIT_GAP_PX` 14) whose footprint was exactly ONE tracked cell last frame stays
  one cell until its parts truly separate; previously-separate cells are never force-merged.
  The previous frame's footprint label image round-trips scraper→detect_cells
  (`footprint_labels`/`_prev_labels`). Plus: centroids are reflectivity-WEIGHTED (track the
  core, not the outline), frame displacements implying >`MAX_SPEED_KMH` (160) are rejected
  from the motion estimate, and big merged complexes get an area-scaled match radius.
- **Georeferencing + GeoJSON export:** `RADAR_SITES` (scraper) maps IDRxx prefix → site
  lat/lon (Melbourne, Albany built in; extend via config `storm.radar_sites`);
  `px_to_latlon` is an equirectangular approx around the site. `storm_cells` gains
  latitude/longitude + `impact_geojson` (a full GeoJSON Feature per moderate/strong cell,
  lon/lat ring, properties incl. speed/bearing/valid_from; `_ensure_column` migrates old
  DBs). `/storm` "Impact areas (GeoJSON)" button downloads the active FeatureCollection —
  loads straight into geojson.io / QGIS / EM-COP.
- **Storm Briefing PDF** (`reporting.build_storm_pdf`, button on /storm): headline counts, a
  "How to read this briefing" legend (colour-coded STRONG/MODERATE/WEAK classes tied to BoM
  palette levels + a glossary of Score/Area/Movement/Position/Impact area), the tracked-cells
  table (severity-first, georeferenced position + fitted motion), active impact areas
  (with lon/lat bounds; full polygons via the GeoJSON button), the latest annotated frame per
  radar (reads the on-disk PNGs, so NO kaleido needed), and the change-only alert log.
- **Alerts table readability (2026-09-25):** the `/storm` Alerts table was the one DataTable never
  given `ui.table_styles`, so it rendered light text on Dash's default white table. It is now
  themed, and `storm.alert_rows` reshapes rows for reading — `Fri 25 Sep 05:29`, class in
  capitals and colour (strong red + tinted row, moderate amber; darker amber in light mode),
  `new_cell`/`escalation` as "New cell"/"Intensified", detail left-aligned and wrapping.
- Not done: palette tuning against a live *severe* storm, storm cells on the fire/unified
  map (lat/lons now exist), storm cells in the XLSX export, impact-area history playback.

## Shell live widgets: sidebar incident log + news ticker (built 2026-07-21)
- `app/ticker.py`, rendered in the SHELL (`factory._shell_layout`, all pages), one 20 s
  `live-tick` interval drives both. STATELESS: everything derives from stored feed
  timestamps, so restarts neither re-fire old items nor drop active ones.
- **Sidebar log** (below the nav): last 14 VicEmergency *incidents* (not warnings/burn
  areas) newest-first — kind-coloured dot, HH:MM first_seen, category, location. Each row is
  React-keyed by its feed id; `incident_log` tracks shown ids in `_seen_incident_ids` and
  tags only genuinely-new rows with `side-log-new`, which triggers the CSS `feed-slot-in`
  animation (grows from height 0 at the top pushing the rest down, slides in from above with a
  fading accent glow) exactly once. Boot backlog seeds the set silently (no mass-animate);
  honours prefers-reduced-motion.
- **News ticker** (fixed bottom bar, CSS marquee, `.content` gets bottom padding):
  timestamped NEW triggers — new BoM warnings, new VicEmergency community warnings, and
  flood gauges CROSSING into flood (crossing reading's own obs time is the stamp; a gauge
  that has never been below minor doesn't count as a crossing). Items expire after
  `TICKER_WINDOW_MINUTES` (5). **Pinned open + red** (`ticker-emergency`) while a
  VicEmergency Emergency Warning (incl. Evacuate) or a BoM warning whose text carries the
  Standard Emergency Warning Signal (SEWS) is active — those items show the whole time
  they're active. Hidden entirely when empty. Scroll speed scales with item count.

## Roads module — VicRoads disruptions (built 2026-07-22)
- **Source:** the Transport Victoria **"Unplanned Disruptions - Road" v3** API
  (`api.opendata.transport.vic.gov.au/api/opendata/roads/disruptions/unplanned/v3`,
  DoT-managed *and* local-council roads, refreshed ~60s). Bound to the v3 OpenAPI
  (`seed/` copy of the spec is the reference). Needs a **free API key** (request
  via the Data Exchange Platform, https://data-exchange.vicroads.vic.gov.au/) sent
  in the **`KeyId`** header; the endpoint is the config default so only the key is
  needed. Both live in config (`roads.feed_url` / `roads.api_key`, set on the
  Settings page). Until the key is set the collector **log-and-skips** — a fresh
  deploy never crashes (same shape as power without EM-COP creds).
  `app/modules/roads/{scraper,data}.py`, page `app/pages/roads.py`, route `/roads`.
- **Response shape (v3):** an envelope `{meta, data: <FeatureCollection>, links}`
  — features are at `data.features` (`scraper._features_of` also tolerates a bare
  FeatureCollection/list). Paging follows `meta.total_pages` (`page`/`limit`,
  default page size 100; `roads.page_limit` forces a size, `roads.max_pages` caps
  the loop). Geometry is Point or LineString. The map **highlights the impacted
  road**: LineString disruptions render as coloured `go.Scattermapbox` line traces
  (closures red/width 5, other amber/width 3, hover keeps the road identifiable);
  only Point-only disruptions (no road segment in the feed) fall back to a marker
  dot. (`_map_figure`/`_line_segments`/`_hover` in `pages/roads.py`.)
- **Model:** upsert each feature into `road_disruptions` on its per-feature `id`
  (falls back to `impactId`/`eventId`); a disruption that drops out (road reopened)
  is marked `resolved=1`, never deleted. Properties are partly nested: road name
  from `closedRoadName`/`declaredRoadName`/`reference.localRoadName`, LGA from
  `reference.localGovernmentArea`, direction from `impact.direction`, lanes from
  `numberLanesImpacted`/`roadAccessType`, type from `eventType`+`eventSubType`.
  `is_closure` (see `_is_closure`) = live full closure: NOT `eventLocationStatus`
  Reopened/Inactive, NOT a partial/lane/reduced/shoulder `roadAccessType`, and
  either a `closedRoadName` is set or "clos" appears in access-type/event-type.
  A per-cycle `road_timeseries` row holds KPI counts + doubles as the heartbeat.
  Datetimes (`created`/`lastUpdated`/`endTime`) normalised to one local-seconds
  format (same pandas-NaT lesson as flood/fire). The v3 `reference` block's
  `closedRoadSESRegion`/`closedRoadTransportRegion` are stored (`ses_region`/
  `transport_region`; `_ensure_column` migrates existing DBs); SES Region shows in
  the page table for the SES grouping angle.
- **Type breakdown + filter** (built 2026-08-10): `disruption_type` is stored as
  `"eventType, eventSubType"`, so `data.split_type` treats everything before the
  first `", "` as the PRIMARY type (`_TYPE_SQL` does the same split in SQLite for
  the whole-table aggregate — keep the two in step). `type_breakdown` feeds a
  **stacked bar** on `/roads` (one bar per type, split full-closure vs other,
  sub-type counts in the hover) so "how many flooding disruptions, and how many of
  those actually close the road" is one read. The **Disruption type** multi-select
  filters map + chart + table together via `filter_types`; its options come from
  `type_options()`, which spans **resolved rows too** (labelled `Flooding (4
  active)`) so the list is the dataset's full catalogue of types rather than only
  what happens to be live. The v3 spec does NOT enumerate eventType — it is free
  text — so the list can only be derived from collected data.
- **Wiring:** always-on collector (`roads.interval_minutes`=3, autostart), watchdog
  supervision + change-only `roads_alert` webhooks (new full closures + reopenings;
  partial/lane disruptions never notify), `/health` exposes
  `roads_running`/`roads_last_heartbeat`/`roads_last_error`, Settings gains a
  "Road Disruptions (VicRoads)" panel + a "Road closure alerts" notify toggle.
- Not done: road disruptions on the unified/fire map + Overview KPI; the
  cross-layer correlation backlog item ("road cuts near rising gauges") can now
  join `road_disruptions` geometry against flood gauges via a shapely/STRtree pass.

## Unified map (built 2026-07-22)
- **One map, every located layer, toggleable.** `app/pages/unified.py`, route `/map`
  (2nd nav item, public). A single `go.Figure` assembled from per-layer builders,
  each reading straight from its module's data layer and REUSING the fire/roads
  render helpers so styling matches the per-hazard pages: **Fire** (kind-coloured
  markers + area fills via `fire._fill_layer`), **Roads** (highlighted line
  segments + point dots via `roads._line_segments`/`_hover`), **Storm** (cells
  sized by area + impact-polygon fills from `storm.impact_featurecollection`),
  **Power** (geocoded outage markers sized by customers-off), **Rainfall** (AWS
  stations with rain-since-9am, off by default). A `dcc.Checklist` toggles layer
  groups and Plotly's legend isolates individual traces.
- **View is pinned across refreshes** — by `assets/graph_calm.js` `keepView`, not by
  `uirevision="unified-map"` (which turned out not to hold a MapLibre map; see Calm graphs). Uses `ui.MAP_CONFIG` for scroll-wheel zoom like every other map.
- **Flood gauges are intentionally excluded** — still no lat/lons (BoM KiWIS
  backlog item); a note on the page says so rather than faking positions.
- Fill layers are attached via `layout.mapbox.layers` (built INTO the mapbox dict,
  not a second `update_layout`, so the style/center/zoom aren't clobbered).

## Flood gauge coordinates + flood layer (built 2026-07-22)
- **The BoM flood feed carries no lat/lons**, so flood gauges couldn't be mapped.
  Fixed by matching our flood-warning gauge NAMES to **BoM Water Data Online
  (KiWIS `getStationList`)** station names, which do carry coordinates.
- **`seed/gauge_coords_tool.py`** — re-runnable matcher (like `lfg_extract_tool.py`).
  Fetches KiWIS (national; filtered to a VIC bbox — kept generous ON PURPOSE so
  NSW-administered **Murray border gauges** aren't dropped), normalises away the
  watercourse word + `@`/`at`, then matches exact → token-subset → fuzzy and writes
  **`seed/gauge_coords.json`** with a confidence flag + the matched KiWIS name/number
  for audit. Current result: **359/467 (77%)** — 182 high, 141 medium, 36 low;
  108 unmatched (reservoirs/retarding basins/`(Upstream)` variants) written with
  null coords for hand-filling. NOTE: the flood-warning station number on the BoM
  page (e.g. 582015) is NOT the KiWIS/AWRC number (Biggara = 401012) — they don't
  cross-reference, so matching is by NAME.
- **`gauge_coords` table** (station_key PK + lat/lon + kiwis_no/name + confidence),
  reloaded on boot from the seed via `importer.ensure_gauge_coords_seed()` — same
  source-of-truth policy as flood_levels / LFG impacts. Only matched gauges stored.
- **`flood.data.map_gauges()`** joins the latest reading per gauge to its coords and
  classifies it (Major/Moderate/Minor/Below via `classify_station`).
- **Flood layer on `/map`** (`unified._flood_layer`): gauge markers coloured by class
  (red/orange/yellow), below-level gauges as small blue dots for network context;
  a "Gauges ≥ Minor" KPI. Default on. To refresh coords, re-run the tool (on the
  server it fetches KiWIS live) and redeploy.

## Event Replay — /replay + the state journal (Phase C, built 2026-08-11)
Reconstructs what Passive Monitor knew at any past moment: *what did we know at 14:30, and how
did this develop between 06:00 and 18:00*. Built for after-action review, training and event
reconstruction.

### The state-change journal (`app/history.py`, `entity_state_history`)
The problem Replay could not have been built without solving first: **half the modules keep no
history.** Flood readings, storm cells and AWS observations are one row per observation, so their
past is a query. Fire incidents, road disruptions, per-location power outages and weather warnings
are UPSERTs — one row per entity, overwritten in place — so their past was simply gone.
- **A change journal, NOT a snapshot table.** A row is written only when an entity's material
  state differs from its last recorded state (sha1 over canonical JSON, `active` included in the
  hash so a resolution is always a change). At a 60-second poll a snapshot table would write
  ~1,440 rows/entity/day; a real incident produces a handful over its whole life. Verified against
  the live VicEmergency feed: cycle 1 wrote 82 rows, cycle 2 (105 features, all upserted) wrote
  **0**.
- **Canonicalisation matters more than it looks.** Keys are sorted and NaN is normalised to None —
  NaN never equals itself, so an unnormalised float would make every comparison a change and
  quietly turn the journal back into a snapshot table.
- **Tombstones.** A resolved entity gets a final `active=0` row, so replay distinguishes *hadn't
  happened yet* / *was happening* / *was over* — three answers a table of current rows collapses
  into one.
- **Effective vs recorded time.** `effective_ts` is the SOURCE's time (the feed's `updated`, BoM's
  `issue_time`); `recorded_at` is when we noticed. The feed's update stamp is deliberately NOT in
  the hash — it moves on every republish and would write a row every cycle.
- **Reconstruction is SQL.** `state_at()` is a `ROW_NUMBER() OVER (PARTITION BY entity_key ORDER BY
  effective_ts DESC)` filtered to `rn = 1`; batch de-dup lookups use one window-function query for
  the whole cycle rather than N per-entity `ORDER BY … LIMIT 1` calls — the exact query shape that
  took the VPS down in the 2026-08-09 projection incident.
- **Collector hooks are change-only and never fatal.** Each scraper journals what the cycle touched
  (`WHERE last_seen = now`, bookkeeping every source already maintains) so entities the
  resolve-sweep just closed get their tombstone in the same pass. Every hook is wrapped: a journal
  failure logs and never breaks collection.
- **It never invents the past.** `history_availability` stamps when each source started journalling,
  written once so the claimed window can never drift. Nothing is backdated.

### What replays from where (`app/replay.py`)
A deliberate split, not an accident: **KPIs reach further back than the map can.**
- **Already-historical sources** — `flood_observations`, `storm_cells`, `rainfall_aws`, and every
  module's per-cycle KPI timeseries — are read directly. They predate the journal, so KPIs and
  flood/storm/AWS layers replay correctly for events from long before it existed. Duplicating them
  into the journal would be pure waste.
- **UPSERT sources** — fire, roads, power, weather warnings — come from the journal.
- Stale-reading cutoffs (`STALE_READING_HOURS`, 24 h) stop a gauge that fell silent in March being
  painted on an August replay; KPI lookups ignore rows older than 6 h so a dead collector reads as
  **"—" not "0"** — *we weren't looking* is a different answer from *nothing was happening*.
- `coverage_note()` states the limits verbatim for the selected event. An event starting before the
  journal is described as **partial**, never as a full reconstruction.

### The map refactor (the important one)
`app/pages/unified.py` layer builders were `_fire_layer(on)` — fetching current state internally.
They are now **pure renderers** `render_fire(df)` … `render_wind(df)`, plus a `RENDERERS` registry
and `map_figure(on, dark, source=live_source, …)`. The live map passes `live_source`; Replay passes
`replay.frame_source(t)`. **One renderer, two clocks** — no copied map code, and the two maps
cannot drift apart. Storm impact polygons now come from the frame's own `impact_geojson` column
rather than a fresh `impact_featurecollection()` call, so a replayed frame draws the polygons that
existed *then*. `map_figure` also injects an empty `Scattermapbox` when a frame has no traces —
without it Plotly falls back to bare numbered axes, and a quiet moment is the normal case in replay.

### The page
Event selector (from `event_tags`; ongoing events replay to now) · coverage banner · 5-minute
slider with `updatemode="drag"` · `◀ 15m` / Play / Pause / `15m ▶` / 1×·2×·4× · historical KPI row ·
replay map with the Unified Map's own layer toggles · Intelligence timeline as the narrative spine,
click-to-seek, with the entry nearest the selected moment highlighted. Playback advances 5 min of
event time per 1 s tick × speed, **auto-pauses at the end**, and the `dcc.Interval` is disabled
whenever not playing so an idle page does no work. Timeline context lines are off: they would be
resolved against *today's* layers, which is wrong for a historical moment.
**Replay never fetches.** Everything comes from stored data — scrubbing and playback put zero load
on BoM or VicEmergency.

### Tests
`tests/test_history.py` (31) + `tests/test_replay.py` (30): change-only suppression, key-order and
NaN normalisation, the full appear→grow→escalate→resolve lifecycle, inclusive timestamp boundaries,
resolved entities leaving the map at the right moment (and still being known to have existed),
multiple entities reconstructed independently, source isolation, state keys never shadowing journal
columns, the availability stamp never drifting, event/ongoing-event windows, historical KPIs moving
with the slider, "—" vs "0", stale-gauge exclusion, coverage honesty, and a guard that a regression
reaching for live data would leave the replay map empty.

## Replay export — downloadable debrief player (built 2026-10-08)
- **One self-contained .html per event** (`app/replay_export.py` + template `app/replay_player.html`):
  the event's data, the player and Plotly itself (`plotly.offline.get_plotlyjs`, ~4.7 MB) inline,
  so it plays from disk with no server. `/replay` gains **Open fast player** (`/replay/export/<tag
  id>`) and **Download replay (.html)** (`?download=1`, attachment). Public like /replay; built once
  and cached 10 min per tag (`CACHE_SECONDS`, one lock so a room pressing Download builds it once).
- **Why:** the /replay page round-trips the server for a new map on every slider step. The player
  binary-searches each entity's CHANGE list in the browser — measured 60 fps at 15 min/sec in
  Chromium. Speeds 1 min/s … 3 h/s (default 15 min/s), a range-input scrub bar with the
  Major/Critical feed entries marked on it, ±15 m / ±1 h, keyboard (Space, arrows, Shift+arrows,
  Home/End).
- **Data shape:** time = whole minutes from the tag start; an entity = `[[t, active, …], …]`
  (state at the start clamped to t=-1, then every journal change). Geometries de-duplicated into
  one table and rounded to 4 dp (~11 m). Stored text goes through `_safe_json` (`<`, `>`, `&`,
  U+2028/9 escaped) so nothing in a feed can close the `<script>`.
- **Contents:** VicEmergency warnings + incidents (journal; burn areas left out), **weather-related
  roads only** — the flood wall's rule: cause flooding / weather / trees (`roads.data.causes_of`)
  AND started during the event (state `start_time`, else first journal row) — BoM warnings as a
  list, power customers-off series (6 h staleness → "—"), the Intelligence Feed timeline (click to
  seek), and **flood gauges**: every gauge on the map with its class CHANGES (a gauge silent 24 h
  goes to "no data"), plus a height graph with class lines for every gauge that reached Minor
  DURING the event (12 h lead-in shown, event window shaded), grouped by river = the BoM
  `catchment` column, most severe river first. The graph cursor is a positioned div
  (`xaxis.l2p`), not a relayout, so 60 graphs cost nothing per frame; graphs are drawn lazily
  (IntersectionObserver). Click a gauge on the map → its graph; click a graph → seek there.
- **Two MapLibre traps, both handled in the template:**
  1. **Opened from file://, Chrome will not start a MODULE worker**, and MapLibre (inside
     Plotly 3) runs one — the map never loads, silently. A shim before Plotly restarts it as a
     classic worker (its bundle's only module syntax is the trailing `export{…}`). Over http(s)
     nothing changes. `test_player_runs_maplibre_from_disk` guards it.
  2. **A tile style that cannot load never finishes loading**, and a `Plotly.react` during style
     load ("Style is not done loading") leaves the map blank. The player starts on `white-bg`,
     probes one OSM tile and only then switches to streets (offline: stays plain, the other
     basemaps marked offline); map draws are serialised (`commitMap`).
- Times are wall-clock local held as "UTC" in the browser so Plotly's date axes and the labels
  agree whatever time zone the viewer's laptop is in.
- **Counts + filters (2026-10-09).** Warning cards lead with what the dashboard RECORDED at the
  time (`fire_timeseries`, same source as /replay's KPIs) with "N on map" beneath — the map is a
  reconstruction, the timeseries is what people saw. Incidents carry agency (`agency_of`) and a
  type (`incident_type`: category1, plus category2 for fires — "Fire – Burn Off"); the player
  filters incidents by both, with **planned burns and burn-offs off by default** (spring feeds
  carry hundreds, which swamped a flood debrief's incident count). Warnings are never filtered.
- **Power:** outages on the map (journal POWER, coords filled from `geocode_cache`) and graphs —
  statewide customers off (`power_timeseries`) plus the 12 worst-hit locations (step lines from
  the journal), same cursor/seek as the flood graphs.
- **No strobing (2026-10-09).** Warning/incident areas are NOT Plotly `layout.map.layers`: Plotly
  removes and re-adds every layout layer + source on each `Plotly.react`, and the frames in between
  had no areas, so playback strobed. The player owns fixed MapLibre layers (`FILL_LAYERS`, ids
  `rp-fill-*`/`rp-line-*`, inserted below the first `plotly-trace-layer-`) and only `setData`s them
  when their geometry set changes (`syncFills`, re-added on `styledata` after a basemap switch).
  Measured: areas present on every animation frame of playback.
- **Options behind one button (2026-10-09):** map layers, basemap, theme and the incident
  agency/type filters live in a `⚙ Options` popover in the sticky controls bar (closes on ✕,
  Escape or a click outside; keys typed inside it never drive playback), so the map and the
  timeline sit side by side.
- **Timeline spans the event (2026-10-09):** `intel_feed.entries` returns NEWEST first, so one capped
  query kept only an event's last hours (a 9-day flood exported a timeline starting on day 8).
  `replay_export.timeline` reads a day at a time — up to `TIMELINE_MAJOR_PER_DAY` (60) Major/Critical
  then `TIMELINE_NOTABLE_PER_DAY` (30) Notable per day, de-duplicated by entry id.
- **Diagnosis:** `/replay/export/diagnose/<tag>?at=YYYY-MM-DD HH:MM` (admin, plain text) puts the
  recorded counts beside the journal's reconstruction by feed type / level / type / agency.
- Tests: `tests/test_replay_export.py`.

- **Burn areas (2026-12-24)**, on `/replay` and in the player: layer `burn` / "Burn areas", on by
  default, brown, under everything, every burn area published at that moment (older footprints
  included; the hover gives name, hectares, date). Shapes come from `fire_area_history`
  (`replay.burn_areas_between`), so a perimeter grows as it was re-mapped and disappears when it left the
  feed (`fire_incidents.last_seen` once resolved). They stay out of every incident count. Recorded
  only since the fire wall was built (2026-10-08): `coverage_note` says so for an earlier event.
  `/map` does not offer the layer.
- **Warning toggles (2026-12-24).** Plotly's own legend toggle was lost on every tick and never reached
  the area fills. In the player the legend now drives the same `on` switches as Options
  (`legendClick` / `setLayers`; a layer switched off stays in the legend, greyed) and a **Warnings on
  map** box in the controls bar switches all three levels. On `/replay` the "Fire & warnings" layer is
  split into **Warnings** and **Fires & incidents** (`split_warnings`), and its legend is not clickable.
  Hiding warnings never changes the counts.

## Event Timeline — /timeline (built 2026-12-29)
- **What led to what in one event** (public, Map menu; model `app/event_timeline.py`, UI-free; page
  `app/pages/timeline.py`). Lanes over one clock: BoM warnings (tick = reissue), community warnings by
  level, rain (wettest station per bucket), gauges that reached Minor, active fires, SES requests,
  weather-related road closures, Major/Critical feed entries. `/timeline?event=<tag id>` opens one.
- **The marker** moves by slider, a click on the chart (goes to that item's START) or a change in the
  list; the cards say what was known then. "—" = not being recorded then, never 0. Warning levels and
  flood classes are never summed. Warning cards are the RECORDED counts (`fire_timeseries`); the lane is
  the journal's reconstruction, so the two can differ.
- Reuses `replay_export` (journal, roads rule, feed), `stats` (SES = RFA, duplicates removed). Statewide,
  also for a significant event's tag. Lanes are capped (8 / 10 / 10 rows) and say what is left out; an
  event over `MAX_DAYS` (45) shows its last 45 days. Buckets 1 h / 3 h / 1 day at 7 / 21 days.
- **Flood query:** goes `flood_levels` -> the station/timestamp expression index. The unary `+` in
  `LOWER(TRIM(..)) = +l.station_key` is load-bearing: comparing with a TEXT column stops SQLite using the
  index and it scans every reading (a test checks the plan). 0.07 s for 4 days in 1.4 M readings.
- Cached per event for all viewers: 10 min, 2 min while ongoing (the page refreshes every 2 min).
- One callback draws the figure AND sets the slider, so the marker cannot be stale; moving it is a `Patch`
  of `layout.shapes[0]` (line) and `layout.annotations[0]` (time tag) — keep both first.
- **Look = the agreed mockup (2026-12-29).** Lane name + subtitle in the left margin, names and levels as
  text on the bars, peaks labelled instead of y axes, captions in What changed (`_captions`, critical first,
  4 rows; the rest hover), then "At … we knew" in words (`knew`) with the statewide counts on one line.
  Chips Weather / Rivers / Response / Fires (Fires off by default) switch lanes; community warnings and What
  changed always show. No zoom. Label fitting assumes `PLOT_PX`, which `.tl-chart`'s min-width guarantees:
  change them together. The chart scrolls sideways below that width. Warning colours stay the app's own.
- **Download (2026-12-29):** `/timeline/export/<tag id>` (`?download=1` saves it) = one self-contained .html,
  ~5 MB, plays offline (`app/timeline_export.py` + `app/timeline_player.html`): play / speeds, slider, keys,
  chips, light/dark. The chart is `timeline.figure` with EVERY lane, both themes; the player takes switched-off
  lanes out and restacks (lane titles carry `name=<lane>`; row order = `LANES`). The words are `knew` / `_counts`
  worked out per stop in Python, never re-implemented in JS, so file and page cannot disagree. Stops = 5-min grid
  (coarser past `MAX_STEPS`) + everything clickable. `at_moment` / `gauges_at` bisect because of this.
- Tests: `tests/test_event_timeline.py`, `tests/test_timeline_export.py`. Not done: power lane (collection is
  off), a PDF/PNG export, narrowing an event to an area.

## Significant events — /incidents (built 2026-12-29)
- **`/incidents`** (public, Map menu; `app/pages/incidents.py`, model `app/incident_events.py`): every
  incident on record (warnings, burn areas and Total Fire Bans excluded), 50 a page, newest first, with
  started / finished / duration. An **admin** presses **Mark significant**; everyone gets **▶ Replay**
  (`/replay?event=<tag id>`, read by `open_linked_event`). The callback re-checks auth.
- **It is an ordinary event tag** with `event_tags.incident_id` set (unique; hand-made tags keep NULL),
  so Replay, the player, exports, Stats and Admin's tag list work unchanged.
- **Start** = the earlier of the feed's `created` and our `first_seen`, stored when tagged. **Finish is
  never stored**: `tags._with_finish` fills it on read for `list_tags` / `get_tag`, so the event ends when
  the incident closes and reopens if it does. An end set in Admin wins from then on.
- **Finish comes from the journal** (`history.closed_times`: the first inactive state since it was last
  active), NOT `last_seen`, which keeps moving while a "Safe" incident stays in the feed. `last_seen` is
  the fallback for incidents closed before the journal existed.
- **Linked fires are one event** (first start to last finish, tagged once). A link made AFTER tagging
  moves the finish but not the stored start.
- The replay map opens on the incident (`event_window()["focus"]`, zoom 10). It uses `meta.wdFocus`
  because `graph_calm.keepView` ignores a view it has seen before. All layers and the timeline stay statewide.
- **Local trap:** Plotly 6 asks for `<symbol>-15`, so no map draws its `wd-…` icons on a machine with
  Plotly 6 (this repo's old venv has 6.9). Plotly 7 asks for the plain name and draws them.
- Tests: `tests/test_incident_events.py`.

## Journal timing fix (2026-10-09)
- **Two writer faults found via the replay export.** `effective_ts` was the feed's `updated`, which
  does NOT move when an entity merely drops out of the feed or reappears after a blip. So (1) every
  drop-out tombstone was backdated to the entity's last edit, and (2) a reappearance hashed to its
  own earlier row at the same `effective_ts` and hit `idx_entity_hist_unique` — silently ignored,
  leaving a live warning "over" until its next reissue. `record_state` now never stamps a change at
  or before the entity's last row's time; such changes are stamped when noticed. Batch lookups
  return `(hash, effective_ts)`.
- **Old rows are corrected on read** (`history._corrected`): a tombstone whose `effective_ts`
  equals the previous row's is read at its `recorded_at`. Applied in `state_at` and
  `states_between` (which now return the corrected `effective_ts`), so /replay, the export and the
  Op Summary agree. It only moves times LATER, so the `effective_ts <= ?` prefilter still holds.
  Lost reappearances cannot be recovered. Tests: `tests/test_journal_timing.py`.

## Briefing Mode — /briefing (Phase B, built 2026-08-10)
Answers the three questions actually asked at a briefing — *what matters now · what changed ·
what should I be watching* — and is useful **on its own, before anyone generates a PDF**.
- **One model, two surfaces.** `app/briefing.py` `build_briefing_snapshot()` returns plain
  dataclasses (`Kpi`, `Change`, `Warning`, `Consequence`, `WatchPoint`, `SourceStatus`) with no
  Dash components and no reportlab flowables. `app/pages/briefing.py` and
  `reporting.build_briefing_pdf(snapshot)` BOTH render from it, so the printed pack can never
  disagree with the screen it came from. The page passes its own snapshot to the PDF builder
  rather than letting it rebuild.
- **No LLM anywhere.** Every sentence is assembled from stored values by fixed rules — same data
  in, same briefing out, every number traceable to a row.
- **Derived ≠ observed.** `WatchPoint.kind` is `OBSERVED` or `PROJECTION`; projections carry
  `flood_trend.DISCLAIMER` and render with a different badge in both surfaces. An extrapolated
  ETA is never presentable as a BoM forecast.
- **Sections:** current situation · significant changes · active warnings · emerging consequences ·
  watch points · weather observations · data freshness. Window selector 30 m / 1 h / 3 h / 6 h /
  12 h (default 1 h), Refresh, Export PDF, Copy briefing text (`dcc.Clipboard` over a hidden
  `briefing_text()` render), and a standing "Generated at" stamp.
- **Warning levels are never summed.** One Emergency Warning and two Advices need different
  responses, so a combined total would let either misrepresent the other. Flood gauges likewise
  report ≥ Minor / ≥ Moderate / ≥ Major as cumulative counts (`flood_data.flooding_breakdown`,
  which uses the MAX(timestamp) GROUP BY rather than reading 1.4M observations into pandas).
- **Advice cap.** During a widespread flood there are routinely 20+ Advices, all saying "Stay
  Informed"; printing them all pushes the Emergency Warnings off the page. Capped at
  `ADVICE_LIMIT` (5) with the omitted count stated explicitly.
- **BoM `group_type` is deliberately not shown as a "level"** — it reads minor/moderate/major and
  would be mistaken for the flood gauge classification (the Weather page omits it for the same
  reason). VicEmergency splits by level; BoM splits by warning TYPE. group_type still sorts.
- **Emerging Consequences is a geographic CLUSTER, not "a change plus its surroundings."** The
  first cut deduped each change against its own context lines and could never fire — the feed
  already appends that context to every entry. What it does now: cluster significant changes by
  `intel.context_radius_km`, keep only clusters spanning **two or more hazards**, and add the
  standing cross-layer context beneath. That is the thing the per-hazard views genuinely cannot
  show. The briefing therefore reads the feed with `with_context=False`, so a change carries only
  what it measured and no fact appears under two headings.
- **`intel_feed.entries()` gained `since`/`until`** so the window is anchored to the briefing's own
  reference time instead of a rolling "hours ago".
- **Data freshness is a first-class section**, and the stale banner sits directly under the PDF
  masthead: if a source is dead that must be known before anything below it is read. A source is
  stale at `3 ×` its configured interval (floor 10 min) and reports `never` when it has never run —
  silence is itself the finding. **A briefing must never let old data look current.**
- **`as_of=None` means live.** The model takes a reference clock rather than calling
  `datetime.now()` internally, which is what will let Phase C generate a briefing for a past
  moment. Until the state journal exists, state sections are live and the snapshot says so
  (`state_is_live=True`) instead of implying the KPIs are historical.
- **Degrades per section.** Every section is wrapped: a module that throws contributes nothing and
  is reported, rather than taking the briefing down.
- **PDF** reuses `_masthead` / `_page_furniture` / the newly module-level `_simple_table` (lifted
  out of `build_overview_pdf` so the reports can't drift into two table styles). Tables and text
  only — **no kaleido**, so the briefing still builds where the chart renderer is broken.
- **Tests:** `tests/test_briefing.py` (38) + `tests/test_briefing_pdf.py` (12) — no-data state,
  per-window change filtering, severity-then-recency ordering, warning-level separation and the
  Advice cap, cluster/no-cluster consequences, observed-vs-projection labelling, staleness, one
  broken module not taking the briefing down, `as_of`, PDF with every section empty, `&`/`<` in
  BoM titles, and an Overview-PDF regression guard for the `_simple_table` refactor.

## Intelligence Feed (built 2026-08-09)
- **The "what changed" layer.** Every other page answers *what is happening*; `/feed`
  (`app/pages/feed.py`, 2nd nav item, public) answers **what changed, by how much, how
  fast**. An entry is a time + a headline stating the movement + the numbers under it:
  `12:43 — Walwa fire increased 38 ha` / `214 → 296 ha since 12:05` / `Watch and Act
  remains current` / `3 road disruptions within 10 km`.
- **Engine `app/intel_feed.py`.** Detector pass reads every module's stored data and
  writes one `intel_events` row per *significant* change — change-only, like
  `storm_alerts` and the watchdog. Detectors: fire area growth + warning
  escalation/downgrade, flood class crossings + rise rate, statewide & per-location
  power moves, storm cell intensification, BoM warning new/reissue/cancel, road
  closure/reopen, AWS rainfall bursts. Each detector is isolated in a try/except so a
  broken source can't take the feed down.
- **THE KEY CONSTRAINT: `fire_incidents` / `power_outages` / `road_disruptions` are
  UPSERTs and keep no past values**, so "214 → 296 ha since 12:05" is impossible from
  them alone. `intel_metrics` (entity, metric, value, ts) fills that gap — a row is
  written ONLY when a value changes, so it stays proportional to change, not to poll
  rate. Sources that already keep history (`flood_observations`, `power_timeseries`,
  `storm_cells`, `rainfall_aws`) are diffed straight out of their own tables and need
  no metric rows.
- **Restart/replay safe.** `ts` is the SOURCE time the change became true (not detection
  time), detectors only look back `intel.lookback_minutes` (180), and
  `idx_intel_events_dedup` is UNIQUE on (hazard, entity, metric, kind, ts) — so a repeat
  pass, an overlapping cycle or a mid-event restart can never duplicate or re-fire an
  entry. A metric with no prior value emits nothing, so cold start seeds silently with
  no special-case flag. Continuing trends (rising gauge, growing outage, rain burst) are
  rate-limited by `intel.repeat_suppress_minutes`; a gauge that just crossed a class
  does NOT also emit "rising quickly" (the crossing entry carries the same numbers).
- **Cross-layer context is NOT stored** — the "3 road disruptions within 10 km" /
  "Watch and Act remains current" lines are resolved at READ time from current data
  (`_nearby_lines`, `_own_warning_line`, radius `intel.context_radius_km`), so an
  entry's context stays true as the situation develops. This is the long-standing
  cross-layer-correlation backlog item, landed. The haversine is **vectorised** on
  purpose: it runs per rendered entry × every located row of every layer, every 20 s.
- **Wiring:** own `intel` collector (`intel.interval_seconds`=60, autostart; fetches
  nothing, so it is cheap and started LAST in `autostart()`), watchdog supervision,
  `/health` `intel_running`/`intel_last_entry`/`intel_last_error`, Admin panel with
  Start/Stop/**Detect now** (runs inline), Overview gets a compact **"What changed"**
  panel (top 5, context skipped for speed) + an "Intelligence feed" collector line.
- **Name clash to remember:** `/intel` is the pre-existing password-gated *Intel Tool*
  (burnt-area chart generator). The feed is `/feed`; the engine is `app/intel_feed.py`,
  the page `app/pages/feed.py`.
- Thresholds all live under the config `intel` block (fire ha/%, flood m/hr, power
  customers/%, rain mm, windows, suppression).
- Not done: feed entries in the briefing PDFs / XLSX export, webhook notifications for
  feed entries (the watchdog already notifies separately — wiring both would
  double-notify), regional power rollup ("Gippsland outages") — `power_outages` has no
  region field, only a location string + geocode, so the statewide + per-location split
  is what is honest today.

## Flood rate-of-rise intelligence + projection verification (built 2026-08-09)
- **`app/modules/flood/trend.py`.** Turns "this gauge is at Minor" into rate, acceleration,
  threshold distance, a projected arrival window and catchment rainfall:
  `Rising rapidly · +0.30 m/hr over the last 90 minutes · 0.45 m below Moderate ·
  Moderate potentially reached 15:20–16:10 · 38 mm rain in the Broken Catchment`.
- **Maths.** Rate = OLS slope over `flood.trend_window_minutes` (180; gauges report every
  ~15 min so that is ~12 points). Acceleration compares the fitted slope of the recent half
  against the earlier half — far stabler on noisy gauge data than a quadratic's second
  derivative, and it yields the "Rate increasing / Steady / Rate easing" label directly.
  ETA point estimate holds the current rate; the RANGE comes from the slope's standard error
  plus, when accelerating, the earlier arrival implied by solving
  `d = rt + ½at²`. Acceleration only ever moves the EARLY bound, never the point estimate.
- **It refuses to project more often than it projects**, on purpose: fewer than
  `trend_min_readings` (4), a span under 30 min, a rate below `trend_min_rate_m_hr` (0.02 —
  otherwise dividing a distance by noise yields a confident-looking lie), or an arrival past
  `trend_max_horizon_hours` (12) all return a reason instead of a time.
- **Range floor.** On a smoothly-rising gauge the residuals vanish, the slope's standard
  error collapses and the window would tighten to a few minutes on a multi-hour projection.
  `trend_min_range_pct` (20%) floors the half-width at a share of the lead time, so vagueness
  scales with reach.
- **Target.** Next flood class above the current height; once past Major it falls through to
  the next **Local Flood Guide impact height**, which is what matters operationally from
  there (`target_kind` = class | impact). Many gauges have NaN class levels in the BoM seed,
  so this fallback fires more than you would expect.
- **Catchment rainfall** comes from the **AWS network** by radius
  (`trend_rainfall_radius_km` 50), NOT `rainfall_observations` — that table is seeded for a
  handful of towns (3 locations / 24 rows live), while `aws_stations` has all 103 with
  coordinates. Totals reuse the reset-proof positive-increment sum, and the **wettest** nearby
  station is reported rather than the mean (an average over a wide radius hides the cell
  actually driving the rise).
- **VERIFICATION — the back-check.** Every projection is written to `flood_projections` when
  it is made (unique on station+target+observed_at+method, so the detector can run as often
  as it likes without inflating the sample). `verify_projections` later scores each one
  against the observations that followed: `reached` (with signed `error_minutes` and whether
  it landed inside the quoted window), `not_reached` once past `eta_late` +
  `projection_grace_hours`, or `receded` when the river turned over instead — a different
  kind of miss, worth separating. `accuracy_summary` reports hit rate, in-window share,
  median absolute error and bias, bucketed by lead time and by target. `method` is a version
  tag (`linear-se-v1`) so changing the maths does not silently pollute the historical score.
- **The track record is published next to the projection** — a per-gauge panel on the station
  page and a statewide panel on `/flood`, both public. An ETA that cannot show its own hit
  rate is asking to be taken on trust.
- **`DISCLAIMER` travels with every ETA** (station page, feed entry, briefing PDF): "Trend
  projection — not an official flood forecast." The one genuinely dangerous output here is an
  extrapolated arrival time read as BoM hydrology, so the caveat is structural, not optional.
- **Wiring:** `run_projection_cycle` runs at the top of every intel detector pass (before the
  detectors, so a flood entry quotes the projection made from the same reading), gated to
  gauges within 20% below minor or already in flood. Station page gains a "Rate of rise"
  panel, a measurements-used table (with per-step change, which is what makes "Rate
  increasing" legible) and a projection cone on the history graph. The Intelligence Feed's
  flood entries carry acceleration / distance / ETA / rainfall lines, and `_trend_rate_text`
  makes the trend fit the SINGLE source of the displayed rate (the feed used to quote its own
  60-min window while the station page quoted the 180-min fit — two numbers for one gauge).
  The gauge briefing PDF carries the same block, disclaimer and track record.
- Config lives under `flood` (`trend_*`, `projection_grace_hours`).
- Not done: rainfall-informed projection (rain is shown as context, it does not feed the
  maths), per-catchment routing, projections for gauges with no class levels AND no LFG
  impacts, an accuracy trend over time, calibrating `trend_min_range_pct` from the observed
  in-window rate once real events have accumulated.

## POSTMORTEM — the projection cycle took the VPS down (2026-08-09, fixed same day)
- **What happened.** Shipping the flood trend work wedged the production server. The intel
  detector ran `run_projection_cycle` on its 60-second pass; at production scale one pass
  measured **103 s** (and worse with the original 500-verification cap), so the thread never
  finished before the next was due. It pegged a core and thrashed the disk alongside the
  Chrome/Xvfb power scraper. It degraded over time rather than failing immediately, because
  the cost scales with the backlog of pending projections.
- **Root cause: `LOWER(TRIM(station_name))` is not sargable.** Every per-gauge lookup in the
  app matches on it (`station_latest`, `station_history`, `trend.analyse`,
  `verify_projections`). No plain index on `station_name` can serve that expression, so
  SQLite scanned the whole table every time — ~390 ms per lookup at 1.4M rows, and the cycle
  issues hundreds per pass. It was invisible locally because the dev DB is 69k rows (21 ms),
  20x smaller.
- **Fix 1 — expression index.** `idx_flood_obs_station_ts ON flood_observations
  (LOWER(TRIM(station_name)), timestamp)`. SQLite indexes expressions, so the existing
  queries became sargable with no code change: 390 ms -> 0.1 ms, measured cycle 103.6 s ->
  3.1 s. It lives in `SCHEMA` (not `_ensure_column`) because `init_db` replays the whole
  schema on every boot, so existing DBs pick it up automatically; ~2-4 s to build on 1.4M
  rows. This also speeds up every gauge detail page.
- **Fix 2 — the cycle runs on its own slower clock.** `intel.projection_interval_seconds`
  (300) gated via `_projection_due`. Gauges only report every ~15 min, so running it every
  60 s repeated identical work against unchanged data. In-process state, so a restart runs it
  once immediately.
- **Fix 3 — bounded verification.** `intel.projection_verify_limit` (100, was a hardcoded
  500) so a backlog is worked off steadily instead of in one unbounded burst.
- **The lesson for anything new on the intel pass:** it runs every 60 s against tables that
  grow forever. Before adding work there, check the query plan against a PRODUCTION-SIZED
  table — `EXPLAIN QUERY PLAN` showing `SCAN` on `flood_observations`, `rainfall_aws` or
  `storm_cells` is a wedged server waiting to happen, and the dev DB is far too small to
  reveal it.

## POSTMORTEM — the VPS was CPU-limited by its host (2026-12-29, fixed 2026-12-30)
- **What happened.** `run_web.py` sat at ~170% CPU and Hostinger throttled the VPS. Over 100% is possible
  under the GIL because SQLite releases it while it scans. Measured on a synthetic 5-month DB (3 M flood
  readings, 15,000 road disruptions); the shares on the real server were not measured.
- **Cause 1, with nobody watching: `intel_feed._detect_roads`** queried `intel_metrics` twice for EVERY road
  disruption ever stored, each on a new connection: 56 s of CPU on a 60 s pass. Now one query
  (`_metric_prev_all`) and finished roads are skipped: 0.19 s. `_detect_weather` likewise.
- **Cause 2, per open tab: "latest reading per gauge" as `MAX(timestamp) ... GROUP BY station_name`** reads the
  whole of `flood_observations` (1.5 s). The ticker did it on every tab's 20 s tick, on every page. Use
  **`flood.data.latest_readings()`**, which seeks through the expression index (7 ms, same answers); a test bans
  the old query. `idx_flood_obs_ts` (timestamp) serves "every gauge since T". `flooding_station_count` loaded
  every reading into pandas (7.4 s).
- **`app/shared_cache.shared(seconds)`**: one result for all viewers. Used by the ticker + sidebar log, the sound
  events and the /fire and /roads trend history. Anything on a timer that is the same for every tab belongs in it.
- **Trend charts** sent every 3-minute cycle ever recorded (13 MB per viewer per minute on /fire).
  `ui.thin_history`: the last day in full, older as the peak of each bucket. `power_data.load_timeseries(last=)`.
- **Rule for timers:** cost must not grow with stored history or with open tabs. Per-row queries over an UPSERT
  table that is never pruned (`road_disruptions`, `fire_incidents`) are as bad as a table scan.
- **Live profile after deploying (2026-12-30): 21% of one core**, from ~170%. What was left: `storm.active_cells`
  grouped every cell ever tracked (now windowed inside the subquery) and the fire wall re-parsed the same burn-area
  shapes every 45 s (`fire_areas.metric_from_text` / `texts_overlap` remember them).
- **Second live profile (25%):** the intel pass was the largest left. `WHERE time >= ? ORDER BY key, time` makes
  SQLite walk the WHOLE table by the key index; write `ORDER BY +key, time`. And `_metric_record` could stamp a
  returning BoM warning before its "cancelled" row, writing a copy every pass forever (now never earlier than the
  last; old copies are removed on boot).
- `/admin/cpu?seconds=20` says what is busy on the real server. Tests: `tests/test_cpu_cost.py`.

## Feedback form — bug reports & suggestions (built 2026-08-24)
- **Shell-level, not a page.** `app/feedback_ui.py` mounts a floating **Feedback** button and its
  modal in `factory._shell_layout`, so a bug is reported from wherever it was found and the form
  records that page itself. Model is `app/feedback.py` (UI-free, like `briefing`/`replay`); the
  Admin queue renders from the same module.
- **Stored FIRST, emailed second.** `submit()` writes the `feedback_reports` row, then mails, then
  writes `email_status` back (`sent` / `failed` / `skipped` + `email_error`). A report therefore
  survives an unconfigured, throttled or dead SMTP server — the reporter still gets their
  reference and Admin can **Resend**. Mail-then-store would lose submissions exactly when the
  system is already unhealthy, which is when bug reports matter most.
- **Reference IDs** look like `WD-BUG-260824-4XKQ` (`WD-SUG-…` for suggestions): kind, date, and
  four random chars from an alphabet with **no I/O/0/1** — the characters people mistype when
  reading a reference off a screen. No sequence number, so volume isn't leaked. Uniqueness is the
  table's UNIQUE index; `submit()` retries the ref (only the ref) up to 5 times on collision.
- **Email** goes out via `app/mailer.py` — **stdlib `smtplib`, no new dependency**. Settings under
  `smtp` in config.json (Settings page); the password may instead come from `UM_SMTP_PASSWORD`,
  which is what the container deployment should use so the mounted config.json holds no secret.
  Security follows the port unless overridden (`auto` → SSL on 465, STARTTLS otherwise).
  `mailer.send` returns `(ok, error)` and never raises. **Reply-To is the reporter**, so hitting
  Reply answers them rather than the app.
- **Public form, so it is bounded:** `feedback.max_per_hour` (5) per **truncated network**, which
  throttles one abusive host while a whole office behind one NAT still gets a workable allowance;
  0 disables it. Field lengths are capped at the model boundary, not just in the form, because the
  values arrive from a public page.
- **Admin queue** (`/admin`, "Feedback — N new, N open, N closed"): full message text (a bug report
  exists to be read), status filters, Open/Close, Resend, and a standing pill saying whether a
  report submitted *right now* would actually be emailed — that failure is otherwise silent, since
  the form keeps accepting reports happily while none of them reach a mailbox.
- **Dash gotchas this cost, worth remembering:**
  - **A callback whose Input component does not exist never fires.** The receipt's Close button was
    first built inside the dynamically-rendered receipt; with it missing at first render the entire
    open/close/submit callback was inert and the button did nothing. Every control the callback
    listens to now exists from the first render and is hidden with `style`.
  - **One callback, not one per button.** Open / close / submit all write the same outputs, so
    splitting them would need `allow_duplicate` on ten outputs; `ctx.triggered_id` dispatches.
  - **NULL TEXT read back through pandas is NaN, which is TRUTHY**, so
    `row.get("reporter_name") or "Anonymous"` rendered the literal string **"nan"** in the Admin
    queue. `feedback.normalise()` (`v != v` catches NaN without importing pandas) is applied on
    every read-back path, including `resend()` — otherwise a NULL reporter email becomes a
    Reply-To of "nan". Same trap as the collectors' NaT normalisation.
- **GitHub issues (added 2026-09-26)** — a second delivery channel, same store-first shape:
  `app/github_issues.py` (stdlib `urllib`, never raises, returns `(ok, url_or_error)`) opens
  one issue per report after the row exists; `github_status` / `github_error` /
  `github_issue_url` columns (`_ensure_column`) record the outcome. Token ONLY from the
  `UM_GITHUB_TOKEN` env var (fine-grained, this repo, Issues read/write) — never config.json;
  compose passes it through. Repo + switches under `feedback.github_*` (Settings page).
  **Written for a repo that may be public:** the reporter's email and network are never in
  an issue, their name only with `github_include_name`; the message sits in a code fence
  longer than any backtick run in it and one-line fields go through `plain()` (escaped,
  `@` broken with a zero-width space) so a public form cannot @-mention people, link or
  embed anything. Labels `feedback` + `bug`/`enhancement`; a 422 on labels retries without
  them. Admin: GitHub delivery pill, **Check GitHub connection** (reads the repo — never a
  test issue — and says whether it is PUBLIC), per-report issue link or **Send to GitHub**
  (`resend_github` refuses once an issue exists, so no duplicates). Tests:
  `tests/test_feedback_github.py`.
- **Tests:** `tests/test_feedback.py` (25) — reference shape/alphabet/uniqueness, validation, the
  store-survives-email-failure guarantee, skipped-vs-failed, severity dropped for suggestions,
  truncation not rejection, the per-network rate limit (and that a second network is unaffected),
  Reply-To, message headers, status transitions, resend, and the NaN round-trip.

## Visitor geolocation (built 2026-08-24)
- **Truncate, then look up.** `app/geoip.truncate` removes the host part of every client address
  before it is stored, sent to a provider, or used as a cache key: IPv4 → /24
  (203.0.113.47 → 203.0.113.0), IPv6 → /48. That is where GA and Matomo anonymise: enough to
  resolve a city and group traffic by network, not enough to identify a subscriber. **No full IP is
  ever written to disk.** `page_views` gained `ip_prefix` + `country`/`country_code`/`region`/`city`
  via `_ensure_column`, so existing rows keep NULLs and report as "Unknown" rather than vanishing.
- **`truncate` is also the input validation.** `X-Forwarded-For` is attacker-controlled; anything
  that is not a parseable address returns `""`, so no arbitrary text reaches the DB or a provider
  URL.
- **The lookup is never in the render path.** `resolve_async` returns whatever is cached and queues
  a miss for a single daemon worker, so the FIRST view from a new network stores no location and
  every later one carries it — the `/analytics` note says so explicitly rather than quietly
  under-reporting. `ip_geo_cache` is keyed on the prefix (one lookup covers a whole /24); failures
  are cached for `RETRY_AFTER_HOURS` (24) so a provider outage costs one request per network per
  day, and private/loopback ranges are cached as `private` so a LAN or desktop deployment stops
  asking. The queue is bounded (500); overflow is dropped and requeues on the next view.
- **Provider is config, not code**: `geo.provider_url` with `{ip}` substituted, mapped through
  `geoip.FIELD_MAP`. Default **ip-api.com** — no key, 45 req/min — whose free tier is **HTTP-only
  and non-commercial**; point the URL elsewhere and adjust the map to change provider.
  `geo.enabled=false` keeps view counts and resolves nothing.
- **It signals a miss in the BODY with HTTP 200** (`{"status": "fail"}`), so an error-code-only
  check would cache every miss as a success. Checked explicitly.
- **`203.0.113.x` is never geolocated.** The RFC 5737 documentation range is `is_private` to
  Python's `ipaddress`, so it short-circuits — fine for illustrating truncation in docs, wrong as a
  test fixture for resolution (the tests use `81.2.69.0`). Same for every local run: localhost
  truncates to `127.0.0.0` and caches as `private`, so **nothing resolves in development**.
- **`/analytics` gained a geography block**: an OSM point map (no Mapbox token, like every other
  map here), a by-country bar, a top-cities table, and a busiest-networks table with the ISP —
  which is what answers the question the country chart cannot: *is this an audience or a crawler?*
  Points are the network's city centre, never a visitor's position, and the page says so.
- **The page's privacy copy was rewritten, not left alone.** It previously told visitors "no IP
  addresses or personal data are stored", which stopped being true; the schema comment and
  `app/analytics.py` docstring were corrected for the same reason. A dashboard that misstates what
  it collects is a worse bug than a wrong chart.
- **Tests:** `tests/test_geoip.py` (26) — truncation of v4/v6, rejection of spoofed/junk headers,
  two hosts on one /24 being indistinguishable, public-vs-reserved classification, provider
  mapping, body-level misses, network errors, failure expiry vs permanent successes, a guard that
  `resolve_async` makes **no** blocking call, private-range caching, and the analytics wiring
  (truncated-only storage, the full address appearing nowhere in the table, aggregates, and a
  geolocation failure never breaking navigation).

## Power scraper — "Chrome instance exited" on the server (fixed 2026-09-20)
- **Symptom.** Overview shows `Power — Last error: session not created: Chrome instance exited.
  Examine ChromeDriver verbose log to determine the cause.` Every cycle fails; flood/fire/weather
  are unaffected because they are pure `requests`.
- **What that message means.** Chrome started and died before chromedriver could attach. The
  reason is never in the Selenium traceback — it is in chromedriver's verbose log, which the old
  code never asked for. Three causes fit this deployment, and the fix addresses all three:
  1. **No X display.** The scraper runs a *visible* Chrome (EM-COP fingerprints headless), so it
     needs Xvfb. The old inline `CMD` backgrounded Xvfb once and never watched it. A container
     restart reuses the writable layer, so `/tmp/.X99-lock` from the previous boot was still
     there and Xvfb refused to start — the app came up fine, Chrome had nowhere to draw.
  2. **A profile still locked.** Every session used Chrome's default profile
     (`/root/.config/google-chrome`). A Chrome left behind by a failed cycle keeps its
     SingletonLock, and the next Chrome exits on startup until something clears it by hand.
  3. **OOM.** Chrome killed by the cgroup limit mid-startup looks identical from the outside;
     only the chromedriver log (now kept) and `dmesg` distinguish it.
- **Fix.** `docker-entrypoint.sh` clears the stale lock, starts Xvfb, and restarts it if it dies
  (`wait` reaps it, so a crashed Xvfb is not left as a zombie); the app only starts once the X
  socket exists. `_init_driver` gives each session a throwaway `--user-data-dir` (removed in
  `stop()`), refuses to start with a clear message when a visible Chrome has no `DISPLAY`, and
  always runs chromedriver with `--verbose` into `$UM_DATA_DIR/chromedriver.log` (trimmed at
  2 MB), whose tail is appended to the error the Overview shows.
- **Diagnosing the next one:** `docker compose exec app cat /data/chromedriver.log`,
  `docker compose exec app pgrep -a chrome | wc -l` (leftovers), `docker compose logs app | grep
  entrypoint` (Xvfb restarts).
- **The EM-COP quick-launch had the same root causes (fixed 2026-09-21).** It built its own
  Chrome with no sandbox switch and no profile isolation, so on the server it could not start a
  browser at all. Both callers now go through **`app/chrome.py`** (`start()` / `release()` /
  `has_display()` / `log_tail()`), which owns the throwaway profile, the verbose driver log and
  the sandbox decision — so the two cannot drift apart on the parts that actually break.
- **`--no-sandbox` is now added only where it is forced** (posix + euid 0, i.e. the container).
  Chrome refuses to sandbox as root and will not start; everywhere else — including the desktop
  build, which previously passed the flag unconditionally — keeps its sandbox. `--disable-dev-shm-usage`
  is gated the same way, being a container concern (compose already sets `shm_size: 1gb`).
- **The launcher now tells the truth about where the window opened.** On the server the browser
  lands inside Xvfb where nobody can see it, so the status says so instead of reporting success —
  it is only useful there as a credentials check. With no display at all it declines up front
  rather than dying inside Selenium. Closed browsers are pruned (`_prune_drivers`) so repeated
  clicks stop leaking a Chrome and its profile per launch.
- **Tests:** `tests/test_chrome.py` (9) — the DISPLAY guard, the log tail and its trim, per-run
  profile isolation, a failed start cleaning up and carrying the log pointer, driver pruning, and
  the launcher refusing rather than crashing with no display. No real browser is started.

## CPU on the VPS — profiler + idle Chrome (2026-10-08)
- **`/admin/cpu?seconds=N`** (admin only, `app/cpu_profile.py`): samples every thread for N s
  (default 10, max 30) and returns plain text with per-thread CPU% from `/proc/self/task/<tid>/stat`,
  plus the most common stacks of each busy thread. Nothing runs until it is requested. Python
  pinned at ~100% is the GIL ceiling, so `top` can't say which collector or callback is to blame;
  this does. Waitress request threads show the Dash callback they are running.
- **Power Chrome idles between cycles.** The dashboard tab is set to `about:blank` once it has been
  read (`_park_dashboard`). Left loaded, it kept polling and software-repainting under Xvfb for the
  whole interval. The session tab is never navigated. chromedriver's default
  `--disable-background-timer-throttling` is removed via `excludeSwitches`, so Chrome can throttle
  the parked session tab in the background.

## CFA Pager module (built 2026-09-24)
- **Source:** `mazzanet.net.au/cfa/pager-cfa.php`, scraped **with the site owner's permission**. One
  plain GET per cycle (`pager.interval_minutes`=4, `pager.autostart`=true), identifying User-Agent,
  nothing else on the site fetched. `app/modules/pager/{parse,scraper,data}.py`, page
  `app/pages/pager.py`, route `/pager` (public).
- **Layout-agnostic parser.** The page markup could NOT be seen when this was built (the dev sandbox
  blocks the host), so `parse.parse_page` identifies each table cell by CONTENT, not position: a
  capcode is 6-9 digits alone, a time cell holds a clock time, the message is the longest remaining
  text, the rest is the alias. It falls back to `capcode time message` text lines when there is no
  table. **If a non-empty page yields 0 messages, the raw HTML is saved to `pager_debug.html` (next
  to the DB, gitignored) and the cycle errors**, so a layout change is visible, not a "quiet night".
  The fixture's TABLE markup is still hand-built (message text is real-format) — replace it with a
  saved copy of the page once one is available.
- **Times** are read day-first (Australian) unless the date leads with a 4-digit year; time-only
  cells are today, or yesterday if that would be >1 h in the future.
- **Storage:** `pager_messages` is append-only, de-duped on `msg_hash` = sha1(capcode | sent time |
  text). The same text to two capcodes is two rows (that is what was paged); an undated message is
  keyed to the day first seen. Parsed fields stored beside the text: `f_number` (`F\d{9,10}`),
  `brigade`, `incident_type`, `priority` (@@ / Hb / QD), `is_escalation`, `make_json`,
  `required_json`, `escalation` (summary). `pager_heartbeat` row per cycle.
- **Real message format** (confirmed from live pages 2026-09-26):
  `@@ALERT 09124 ALARC1 <job text> M 100A C6 (354767) F CMTEL P94 PT31 F260926603 [MTEL]` —
  incident type straight after ALERT (sometimes after a number or an alarm-group token like
  `GLBU1`), job text, map ref + `(grid)`, the **unit list**, the F-number, then the brigade/station
  in **square brackets** (`[FS91_]` = FRV station 91; trailing `_` dropped). Brigade comes from the
  brackets, falling back to the alarm-group token.
- **Units** (`parse.parse_units` / `classify_unit`): tokens walked BACKWARDS from the F-number,
  stopping at the grid ref, a `*` separator or the `F` marker that opens the list, so job text is
  never read as units. CFA appliance = 4-letter brigade + type + number (`COROT1` Corio Tanker 1);
  FRV appliance = type + station + optional letter (`P1A`, `P94`, `PT31`, `AP91`); `C`+brigade
  (`CMTEL`) = a whole brigade paged; anything else unit-shaped is kept as "other" (`AFPR`).
  Types in `UNIT_TYPES`: P Pumper, T Tanker, PT Pumper Tanker, ULT Ultralight, FCV; unknown codes
  keep their code as the label. Stored as `units_json`.
- **Re-parsing:** `parse.PARSER_VERSION` is stored per row (`parser_version`); every cycle
  `scraper.reparse_stale()` re-parses older rows (bounded 5000), so a parser fix corrects history.
  Bump the version whenever `parse_message` output changes.
- **Escalations** (`parse.parse_escalation`, types in `APPLIANCE_TYPES` — add a row to track more):
  `MAKE TANKERS 5` / `MAKE 5 TANKERS` / `MAKE PUMPERS 2 TANKERS 4` / `MAKE UP TANKERS TO 6` are
  make-up requests; `TANKER TRAWT1 REQUIRED` (also REQ/REQD/REQUESTED) is a specific appliance
  request. Types: Tanker, Pumper, Ultralight, Pumper Tanker (two-word types matched first). A MAKE
  segment is stripped before looking for REQUIRED so it is never double-counted; an appliance merely
  mentioned (TANKER ROLLOVER) is not an escalation.
- **Jobs by F-number** (`data.jobs`): any job with a message in the window is shown with ALL its
  messages summarised. The make-up figure is the LATEST per type (MAKE 5 then MAKE 8 → 8); "MAKE +
  paged" names the types where a MAKE request and individual appliance requests coincide on the
  same job; "paged" counts appliances ATTACHED to the job (unit lists + REQUIRED call signs, each
  code once). The Brigade column lists EVERY brigade/station on the job (the [..] brigade first, then
  brigades paged and each appliance's home brigade/FRV station). Jobs show an Appliances column (`Tanker ×2 (COROT1, LARAT1)`); clicking a job
  (Escalations or Jobs table) shows its appliances, brigades paged and full message history.
- **Wiring:** collector + watchdog supervision, `pager_alert` webhook per NEW escalation message
  (grouped per job; first pass after boot seeds silently), Settings notify toggle, Admin
  Start/Stop/Fetch now/autostart, `/health` `pager_running`/`pager_last_heartbeat`/`pager_last_error`.
  Tests: `tests/test_pager.py`.
- Not done: Overview KPI / Unified Map / Intelligence Feed / Briefing integration (no coordinates in
  the messages yet — would need the SVC grid ref or address geocoded), XLSX export, event-tag slicing.

## Alert sounds (built 2026-09-24)
- **Opt-in, per browser, off by default.** Sidebar "Sounds" toggle (`app/sound_alerts.py`,
  shell-level like the ticker); the choice is a `localStorage` `dcc.Store`, so a wall display
  switched on stays on across reloads and nobody else hears anything.
- **Sounds are synthesised, not audio files** (`assets/alert_sounds.js`, `window.WDSounds`):
  detuned stacks, additive partials, FM, filter envelopes, ADSR, a synthetic-reverb + compressor
  bus. Six sounds, most urgent first: `emergency` (VicEmergency Emergency Warning/Evacuate, BoM
  warning carrying SEWS), `escalation` (Watch and Act; a gauge at/above Minor or moving up a
  class), `pager` (CFA pager escalation), `advice` (Advice, new BoM warning), `system` (a collector
  reporting a new error), `resolved` (a warning leaving the feed). None imitate the real SEWS.
- **Server lists what is active; the BROWSER decides what is new.** Each tick the callback returns
  every alertable item with a stable `key` (entity + level, so an escalation is a new key) and an
  `entity`; `assets/alert_sounds_ui.js` keeps a per-page seen-set and plays ONE sound per tick
  (the most urgent). The first snapshot after load/switch-on only seeds, so opening mid-event
  never replays the backlog. Unlike the sidebar log's server-global seen-set, every viewer has
  their own. A `resolvable` entity (warnings only; gauges hover around Minor) that leaves the set
  plays `resolved`.
- **Costs nothing when off:** the callback returns `None` unless the viewer enabled sounds, so the
  flood/warning queries run only for opted-in browsers (`None` also resets the seen-set).
- **Browser autoplay rule:** audio needs a user gesture after every page load. `alert_sounds.js`
  puts `wd-audio-locked` on `<html>` until it is allowed, and the CSS adds "Click anywhere to
  activate" under an enabled toggle, so "on but silent" is visible.
- **Settings panel** (⚙ beside the toggle, added 2026-09-24): a volume slider (0-100, plays a
  preview on release; the label carries the value because a tooltip covers the checklist in a
  210 px sidebar) and per-category switches (`sound_alerts.CATEGORIES` — a category IS its sound
  name, so the browser filters on `event.sound`). Both use Dash `persistence` into localStorage,
  i.e. per browser like the toggle. A switched-off category's events are still marked SEEN, so
  switching it back on never replays what arrived meanwhile. The panel is a popover beside the
  sidebar (upward on phones), not in-flow: the sidebar is a fixed-height column already full.
  A test pins `CATEGORIES` to the `SOUNDS` keys in `alert_sounds.js`.
- **Dash version:** `requirements.txt` says `dash>=2.17`, which currently installs **4.x**
  (Radix-based `dcc.Slider`, no `.rc-slider` classes) — target the slider by `[role=slider]` in
  browser tests.
- The fixed ticker used to cover the bottom of the sticky sidebar (theme button included);
  `.app:has(.ticker:not(.ticker-hidden)) .sidebar` now pads it clear while the ticker shows.
- **"What played" (🕘 beside ⚙, 2026-12-29):** what set off each sound, newest first. Every event
  carries a `title` + page `path`; `onEvents` writes the log where it decides the sound, into the
  `sound-log` store (sessionStorage: per tab, survives a reload, last 50). Less urgent items from the
  same tick are listed as "Also new"; a sound the browser blocked, or at volume 0, says so. ▶ / volume /
  switch-on test sounds are not logged. Collector error TEXT is never sent (public pages).
- Not done: road closures (they churn too often to chime on). Tests: `tests/test_sound_alerts.py`.

## Console layout, wall display + colour schemes (built 2026-09-24)
- **Two shell layouts, per browser.** `app/shell.py`. **Classic** = the original sidebar;
  **Console** = a top bar with grouped menus (Situation / Map / Hazards / Tools — `NAV_GROUPS`;
  an unlisted path falls into Tools so a new page is never unreachable) + a statewide **status
  strip** of clickable counts. Chosen from the **Display** panel (button beside Sounds), stored
  via `persistence="local"` like the sound settings. **Console is the default**
  (`shell.DEFAULT_LAYOUT`, 2026-09-26); an unknown/missing value falls back to it. Both layouts are ALWAYS in the DOM and CSS
  shows one (`layout-classic` / `layout-console` on `#app-root`) — a callback whose Input is
  missing never fires. Sounds / Display / theme are rendered ONCE (`shell.controls()`) and CSS
  docks them into the sidebar foot or the top bar; rendering them twice would duplicate ids.
- **Console Overview.** In the Console layout `/` renders `overview.console_layout()`: active
  warnings (from `briefing._warnings`, so the Advice cap holds) + source freshness | the unified
  map (`unified.map_figure`) | What changed. The route re-renders only `/` when the layout is
  switched, and a layout switch is not recorded as a page view.
- **`app/situation.py`** — the counts behind the strip and the wall. Cached for ALL viewers
  (`CACHE_SECONDS` 45) because `flooding_breakdown` groups the whole of `flood_observations`;
  classic viewers never compute it. Warning levels stay separate chips; an unreadable source is
  "—", never 0.
- **Wall display `/wall`** (`app/pages/wall.py`, public; scenario walls such as `/wall/flood` below): no nav (`wall-mode` hides the sidebar,
  console header and Feedback button; the ticker stays), big tiles, Melbourne clock, one-line
  stale-source banner, the unified map, and a right panel rotating Latest changes → Active
  warnings → Data sources every 15 s. Full-screen button. Sounds stay reachable, faded, bottom right.
- **Colour schemes:** Watchdesk (default) · Midnight · Graphite · Night Ops (warm, low-blue for
  night shifts) · High contrast — each a CSS-variable set for BOTH dark and light
  (`.app.dark.scheme-x` / `.app.light.scheme-x`), so ☀/☾ works in every scheme. `--on-accent`
  is the text colour on accent fills. **Warning colours never change with scheme.** DataTables
  (`ui.table_styles`) now use the CSS variables, so they follow the scheme too. A test pins
  `SCHEMES` to the stylesheet.
- Tests: `tests/test_shell.py`.

## Flood wall — scenario walls (built 2026-09-30)
- **Scenario walls live under `/wall/<name>`.** `shell.is_wall()` gives every one `wall-mode`;
  `wall.header()` is the shared header (brand, **scenario switcher** from `wall.SCENARIOS`, stale
  banner, page controls, full screen, clock — the clock/full-screen ids are shared because only
  one wall is ever on screen). A new scenario = a page module + a `PUBLIC_PAGES` row + a
  `SCENARIOS` row + the path in `NAV_GROUPS` "Situation".
- **`/wall/flood`** (`app/pages/flood_wall.py`, public): rotates through every gauge at/above Minor,
  **1 or 4 per page** (one-gauge view adds the flood-gauge stick and the LFG impacts reached + the
  next one), each card showing height, class thresholds, trend + projection (with the
  not-an-official-forecast wording) and a 48 h graph. Beside it a statewide map with **layer chips
  on the map** (gauges ≥ Minor, gauges below Minor [off by default], road disruptions, Emergency
  Warning, Watch and Act, Advice, incidents) that double as the legend; the gauges on screen are
  ringed. Tiles: Major / Moderate / Minor gauges (exact per class), rising gauges, the three
  warning levels (never summed), road closures. Options (per page, rotation 10–60 s, map on/off)
  and the layer chips persist per browser (`persistence="local"`).
- **Flash-up of new gauges.** Server lists what is flooding; each browser keeps its own seen-set in
  a memory store (`detect_new`), first snapshot only seeds — same shape as the alert sounds. A gauge
  newly at Minor or moving UP a class takes the screen for `TAKEOVER_SECONDS` (60; a lone one in
  the full one-gauge view, a burst up to four), under a pulsing banner in the class colour, then
  keeps a NEW/UP badge for `FLASH_SECONDS` (15 min). The seen-set holds each gauge's PEAK class
  for `QUIET_SECONDS` (30 min), so a gauge hovering on a threshold flashes once, not every cycle.
- **Roads: event tag + causes (2026-09-30).** Options gain an **Event** selector (event tags) and
  **Road causes** (Flooding / Weather-storm / Trees-debris ticked by default, Other off). The Road
  closures tile and the map's road layers then show only ACTIVE disruptions that STARTED inside the
  tag (`roads.data.filter_since`: feed `created`, else `first_seen`) and match a ticked cause;
  nothing ticked = nothing shown. A line on the map (and the tile tooltip) states the filter. The
  map's roads chip is split into **Road closures** (on) and **Other road disruptions** (off).
  Causes are keyword matches (`roads.data.causes_of`, `CAUSES`) because eventType is free text:
  the type is matched as-is, the description only via a "due to / because of / caused by" phrase
  so a road NAME ("Cabbage Tree Road") never counts as a cause. Add keywords there as real feed
  wording turns up.
- **Incidents + agency filter (2026-10-01).** An **Incidents** tile (VicEmergency incidents only —
  never warnings, never burn areas; its own count beside the warning levels, never added to them)
  and an Options **Incident agency** checklist (SES / CFA / FRV / Forest Fire Management / Other,
  all ticked by default; none ticked = none shown) that filters the tile AND the map's incident
  markers — warnings on the map are never filtered by agency. Agency comes from the feed's
  `sourceOrg` (`VIC/SES`, …) via `fire.data.agency_of` (keyword match; unknown → other). With
  exactly one agency ticked the tile reads e.g. "SES incidents". The **Event** option now scopes
  incidents too (started during the tag, same `filter_since`), and the map note reads
  "Roads: … · Incidents: SES · started since …".
- **Cost:** the gauge list (one `GROUP BY station_name` over `flood_observations` + a trend per
  flooding gauge) is cached for all viewers for 45 s, like `situation`. Readings older than 24 h are
  not shown as flooding.
- Sandbox note: with OSM tiles blocked, Plotly's map never finishes loading and dcc.Graph queues
  every later update — the map looks frozen. Stub the tile requests when browser-testing.
- Tests: `tests/test_flood_wall.py`.

## Fire wall — /wall/fire (built 2026-10-08)
- **Map first.** `app/pages/fire_wall.py` (public, a `wall.SCENARIOS` row). The map fills the page and
  rotates its focus through each **area of operation**, plus (optionally) a statewide view; the area in
  focus is a card over the map, every area is listed beside it, and clicking one **pins** the map there
  (▶ Resume rotation). Tiles: fire incidents, areas, the three FIRE-related warning levels (never
  summed), burnt area (ha), areas growing in the window. Options (rotation, statewide in rotation,
  link distance 2/5/10/20 km, change window 1–24 h) and layer chips persist per browser.
- **Priority + skip quiet (2026-12-29):** above the area list, per browser. `fire_wall.rotation()`
  returns (in rotation, out of it): Severity (default) / Warnings only (areas with an Advice, Watch and
  Act or Emergency Warning) / Largest (burnt ha) / Latest update. "Skip areas with no update for 6 h"
  (`QUIET_HOURS`, off by default) uses `OperationArea.updated_at` = newest feed `updated`/`created` of its
  fires, warnings and burn areas, or shape change (attached context does not count; undated = never
  quiet). Watch and Act / Emergency Warning areas are never skipped (`NEVER_QUIET`, user decision: they
  can go 12 h between updates while in force); quiet Advice areas are. Parked areas are
  dimmed at the end of the list, can be pinned, and still take over. The list has no cap any more.
- **CFA pager summary (2026-12-22):** under the area list, F-number / call type / escalation for every
  job paged in the last 24 h (`pager_data.jobs`; all call types, escalated first). Off by default;
  Options "Show CFA pager summary" shows it, per browser. Hidden runs no query. The test run never shows real jobs.
  NB `fiw-pager` is the rotation dots; the CFA panel is `fiw-cfa`.
- **Model `app/fire_areas.py`** (UI-free). `build_areas` makes **one area per fire incident —
  incidents are never grouped** (2026-10-11; it used to union-find nearby fires into one area). Within
  `link_km` (shapely STRtree `dwithin`) of a fire: a fire warning (`is_fire_warning`: "fire"/"burn" in
  event/category/headline) joins EVERY fire it covers (so a warning over two fires is in both areas;
  `events` de-dups it so it takes over once); a moving burn area joins the NEAREST fire only (growth
  counted once). Fire warnings / moving burn areas with no fire nearby still form an area, linked
  among themselves. Other incidents / non-fire warnings / static recent burn areas attach to the
  NEAREST area as context (nearest fire-related member; ties between areas sharing a warning go to
  the nearer fire). A non-fire warning alone is not an area. The Options "link distance" is now the
  attach distance. Focus view = convex hull of the members + 1 km → `focus_view`
  (MapLibre 512-px world, zoom clamped 6–12).
- **Burn-area history `fire_area_history`** — written by the fire collector (`scraper._record_areas`,
  wrapped, never fatal) via `fire_areas.record`: one row per Fire-incident polygon or `burn-area`
  feature each time its SHAPE changes (hash of the polygon parts only — a moved centre point is not
  growth). It starts when it starts: the first shape is a baseline, never "growth".
- **Change.** `area_changes` diffs the newest shape against the shape at the window's start (or the
  first one seen inside it) → **growth = red**, **reduction = blue** (perimeter re-mapped smaller); the
  newest single step, when inside the window, is drawn again as `wd-pulse:<deadline>` layers so
  `assets/map_pulse.js` makes it **breathe** for `fire_wall.PULSE_SECONDS` (600 — longer than a new
  warning's 180 s because a wall is glanced at). Noise filter: a morphological opening of `SLIVER_M`
  (10 m) drops re-digitising slivers, parts under `MIN_CHANGE_HA` (0.5) are dropped. Maths is in a local
  equirectangular projection about Victoria (affine, so differences are exact; area ±~2%).
- **Historical burn areas** (the ~60 DELWP footprints) are only a toggle (off). A burn-area feature
  joins an area when the feed dates it within `BURN_AREA_RECENT_DAYS` (7), and seeds one on its own
  only when its shape moved inside the window — or when it was **newly PUBLISHED** (first seen inside
  the window and dated within the recent days; 2026-10-14). A new burn area gets its own area, a NEW
  badge and a `wd-pulse` breath for `PULSE_SECONDS` (`Member.new_at`, event kind `new_burn`) but is
  **never a takeover** — DEECA publishes planned-burn footprints in batches. NOT yet confirmed against a live fire season whether
  VicEmergency publishes a going fire's perimeter on the incident or as a separate burn-area feature
  — both paths are handled.
- **Takeover** (per browser, first snapshot only seeds — `fire_areas.events`/`detect_new`): a burn-area
  step that GREW, or a Watch and Act / Emergency Warning inside an area (keyed by level, so an
  escalation is new) takes the map for `TAKEOVER_SECONDS` (45) under a pulsing banner, Emergency first,
  then growth; a NEW badge stays on the area card for 15 min. New small fires alone never take over.
- **Growth the polygon diff missed (fixed 2026-10-11).** A fire reported growing 10 → 27 ha got no
  highlight, for two reasons, both fixed:
  1. **Most fires have NO polygon** — a point plus the feed's size text (`sizeFmt`). The wall only
     recorded/diffed polygons, so their growth was invisible. `size_changes` now reads each fire's
     REPORTED size from the state journal (`entity_state_history`, written by the fire collector
     itself; parsed with `intel_feed._parse_ha`) over the window. A polygon-less fire's area/growth
     come from it (a mapped fire is measured by its polygon only, never twice); the card says
     "Reported size 10 ha → 27 ha at 13:42"; a step of ≥ 5 ha and ≥ 10 % (the Intelligence Feed's
     own floor) is a takeover (`size:<id>:<ts>`). **The map draws NOTHING for it (2026-10-14, user
     request): only burn areas the feed publishes are drawn** — the equal-area dashed circle
     (`size_rings` / `size_ring_layers`) that stood in for an unknown perimeter was removed.
  2. **A polygon re-issued under a NEW feed id** was only a baseline. `_link_predecessors` diffs a
     polygon first seen inside the window against the no-longer-current polygon it overlaps most
     (last recorded within `PREDECESSOR_LOOKBACK_HOURS` before the window), `AreaChange.predecessor`.
  Area cards in the list also show the time of the latest change. Test run: Grass Fire Charlie has no
  polygon and grows by reported size only (`fire_demo.CHARLIE_HA`).
- **One fire, one measure (2026-12-22).** DEECA publishes a fire as a POINT with a size ("197.97 Ha.")
  AND its shape as a separate `burn-area` feature (191.5 ha); the wall added them and showed 389 ha.
  A burn area within `FOOTPRINT_KM` (2, same as `stats.BURN_FIRE_KM`) of a fire with reported
  hectares is that fire's footprint: it joins that fire (even if a repeat ESTA record is nearer), is
  drawn, but the REPORTED figure — what VicEmergency shows — is the burnt area. A fire sized only in
  words ("Small") is measured by its footprint. Growth likewise: the reported change, else the
  footprint's, never both.
- **graph_calm.js `wdFocus`.** keepView held a map at any view it had seen before, so rotating BACK to
  an area did not move it. A figure can now send `layout.meta.wdFocus`: the requested view is
  honoured whenever the focus changes; within one focus the viewer's pan/zoom is kept as before.
- **Dash gotcha:** the area list must NOT be an output of a callback that depends on the pin (cards →
  pin → render → list closes a loop). The list has its own callback and the focused card is marked
  client-side (`HIGHLIGHT_JS`, `data-key`). Browser-testing gotcha: with a Python `page.route` stub,
  `time.sleep` stalls every request — use `page.wait_for_timeout`.
- **Cost:** `fire_areas.current` is cached 45 s per (link km, window) for every viewer; history reads
  are bounded to the window (+ one baseline row per polygon). Dep: `shapely>=2` (binary wheels).
- **Test run `/wall/fire/test`** (admin only — fake Emergency Warnings on a public page could be
  screenshotted as real; Admin → Fire collection has the link). `app/fire_demo.py` generates a
  scenario from the clock, entirely IN MEMORY — nothing is written to the DB, so the feed, webhooks,
  ticker and sounds never see it — and hands it to the same `fire_areas.assemble`/`_change_for` the
  live wall uses. An 18-min cycle, one shape per 3 min: TEST Fire Alpha grows east every step, Bravo
  (its own area) is re-mapped smaller at step 3 (blue), the warning over both goes Advice → Watch and Act (step 3) →
  Emergency Warning (step 5), a tree down attaches as context, Grass Fire Charlie is a second area
  and a flood Advice is (correctly) not one. Striped TEST RUN badge + a header line with the step and
  next change. `fire_wall.snapshot()` re-checks `auth.is_admin()` in every callback, so a direct
  POST with `fiw-test=true` still gets live data.
- **`is_fire_warning` reads the hazard fields** (`event`/`category2`) and only falls back to the
  headline when there is no hazard — the test run's "flood Advice (not a fire)" headline exposed it.
- Tests: `tests/test_fire_wall.py`.

## Stage board — /wall/stage (built 2026-12-29)
- **The fire wall, rotating only through what the viewer picked** (public, a `wall.SCENARIOS` row).
  `app/pages/stage_wall.py` is a thin page over `fire_wall.layout(stage=True)`: same component ids and
  callbacks (one wall on screen at a time), so a fire-wall change reaches both. Pool = the fire wall's areas
  of operation, so SES / flood jobs cannot be staged.
- **Add / Remove** beside each area card, **Clear stage** above the list. Picks are per browser (`fiw-picks`,
  localStorage), as are its options: `persistence="stage"` keeps them apart from the fire wall's.
- **Model `app/stage.py`:** a pick holds the ids of the area's FIRES (not the area key, which moves on a link);
  a fireless area is picked by its warning / burn-area ids. Picks matching nothing are listed "No longer active".
- Only staged areas rotate or take the map over; nothing is added automatically. A staged area is never
  skipped as quiet, so "Warnings only" and "Skip quiet" are not offered. Tiles and the map stay statewide.
- **Buttons are NOT Dash Inputs** (list -> button -> picks -> list is a loop): `assets/stage_board.js` sets
  `fiw-pick-click` and a clientside callback updates the picks.
- Tests: `tests/test_stage_wall.py`. Not done: one stage shared by every screen.

## Linked incidents + FY burnt area on the fire wall (built 2026-12-23)
- **Admin -> "Linked incidents (fire wall)"** (`app/pages/admin_links.py`, one auth-checked callback):
  an admin picks active FIRE incidents, and burn areas, that are really one incident. Nothing is
  ever linked automatically. Model `app/incident_links.py`, tables `incident_links` + `incident_link_members`
  (`source_id` is the PK: an incident is in at most one link). Collected data is never touched, so
  unlinking restores what the feed published. Links outlive the incidents (the FY figure needs them);
  a link left with one member, or with no fire, is deleted.
- **Linked burn areas (2026-12-23):** a burn area in a link is that fire's ground at any distance and
  any age while a fire of the link is going (`Member.linked`), so never its own area, never added to
  a reported size, never "planned" in the FY figure. DEECA re-issues a burn area under a new id when
  it re-maps it, so `_follow_remaps` extends the link AT READ TIME to every burn area of the same
  name overlapping a linked (or followed) one: `Link.remaps`, nothing stored.
- **On the wall** linked fires are one area at ANY distance (`build_areas(links=)`, key `link:<id>`,
  name = the link's, else its largest fire) and one in the Fire incidents tile; the card says "1 fire
  (3 linked incidents)". Every record keeps its own marker. **Only the fire wall**: `/fire`,
  `/stats`, the status strip and the feed still count what VicEmergency published.
- **Mode, per link:** `same` (default; one fire published several times) counts the LARGEST record,
  and the others (`OperationArea.uncounted`) add no size, growth or takeover; `sum` (a complex) adds
  them. In `same` a burn-area footprint near ANY record is that fire's own; in `sum` it belongs to the
  NEAREST fire, so it still measures one that has no reported size.
- **Burn areas left out (2026-12-29)**, same Admin panel: a burn area (linked or not) can be left out
  of the hectares, and counted again. Table `burn_area_exclusions`, `incident_links.exclude` / `include` /
  `excluded_ids` (follows re-maps like a link). It is still drawn ("not counted" on its card), adds no
  hectares, growth or takeover, and is out of the FY figure; `/stats` and `/map` are unchanged. Why:
  Enfield's reported 2,078 ha covered two burn areas 2.1 km apart (966 + 1,099 ha), and the second sat
  on its own unsized ESTA record, so it was added again.
- **Burnt area tile:** hover / focus / tap shows `burnt_tip`, how the figure is made up plus the areas
  counted now. If the rule in `fire_areas._area` changes, change that text too.
- **FY to date** (Options "Show financial year to date", per browser, off by default; off runs no
  query): `stats.fy_burnt` — fires STARTED since 1 July, open or closed, at last known size. Burn-area
  footprints and the fires on them (within `BURN_FIRE_KM`) form a cluster counting the LARGER of the
  two, overlapping footprints by their UNION (one burn can be published under two names); `same`
  links count once, `sum` links as their separate fires; planned burns are excluded and stated apart. So the live figure, which can
  include newly published planned burns, may exceed it. Cached 10 min, reset by a link edit. The test
  run never shows it. `burn_areas_started` now matches fires with precomputed points (a FY is every
  burn x every fire).
- Tests: `tests/test_incident_links.py`.

## Storm wall — /wall/storm (built 2026-10-11)
- **The fire wall's layout, the weather side of the picture.** `app/pages/storm_wall.py` (public, a
  `wall.SCENARIOS` row, ids `stw-*`, reuses the `fiw-*` CSS + `fire_wall` helpers): map first, rotating
  focus through each **area of operation** (+ optional statewide view), the area in focus as a card
  over the map, every area as a clickable card beside it (pin / ▶ Resume rotation). Ten tiles:
  incidents (labelled by agency, e.g. "SES incidents"), areas, the three weather-related warning
  levels (never summed), BoM warnings, road closures, customers off, gauges ≥ Minor, strong cells.
- **Model `app/storm_areas.py`** (UI-free). Unlike the fire wall, **incidents LINK**: weather-related
  incidents (`is_weather_incident`: category/event keywords — tree, building, damage, flood, wind …;
  never a warning or a fire) from the selected agencies (**SES only by default**) within `link_km`
  (2/5/10/20, default 5) chain into one area (STRtree `dwithin` + union-find), rebuilt every snapshot,
  so areas grow / merge / split with the event. A weather warning (`is_weather_warning`: hazard
  keywords, never a fire warning) joins EVERY area it is within `link_km` of but never links two (a
  catchment polygon would merge the state); a Watch and Act / Emergency Warning with no incident near
  it gets an area of its own, an Advice does not. Context — roads caused by flooding/weather/trees,
  power outages, gauges ≥ Minor (reading < 24 h), moderate/strong storm cells — attaches to the
  NEAREST incident/standalone-warning anchor within `link_km`, never links. Area name = its busiest
  locality (text after the last comma of the feed location); card shows the other localities, job
  kinds (`Tree Down ×8`), jobs new in the last `NEW_MINUTES` (60), warnings and the impacts line. Focus
  view = hull of incidents + context (not warning polygons) + 1.5 km.
- **Options** (per browser): rotation, statewide, link distance, incident agency checklist,
  "weather-related only" (off = every incident of those agencies), and an **Event** tag — which scopes
  incidents and roads to those that STARTED during it (`scope`, `roads.filter_since`); warnings,
  power, gauges and cells are always what is current. A note on the map states the scope.
- **Takeovers** (per browser, first snapshot seeds): a Watch and Act / Emergency Warning in an area
  (keyed by level, de-duplicated across areas sharing it) and an area's incident count reaching
  `SIZE_STEPS` (5/10/20/50, keyed on its oldest incident) take the map for 45 s; a single new job never
  does.
- **Cost:** `storm_areas.current` cached 45 s per option set; `load_frames` reads each source once
  (isolated — an unreadable source is "—") and the map draws from the snapshot's own frames.
- **Test run `/wall/storm/test`** (admin only, link on Admin → Storm tracking): `app/storm_demo.py`
  builds frames from the clock, in memory, through the same `assemble`. Dandenong Ranges jobs grow
  2/step into one area (takeovers at 5 and 10) under a thunderstorm warning Advice → Watch and Act →
  Emergency, with a tree closure, power outage and strong cell attached; Geelong is a second area with
  a gauge at Minor; a Shepparton flood Watch and Act is a standalone area; a Gippsland Advice, a Bendigo
  rescue and a CFA grass fire are (correctly) not areas.
- Not confirmed against a live storm: the exact SES `category1/2` wording (tune
  `_WEATHER_INCIDENT_RE`) and the `location` format (locality after the last comma).
- Tests: `tests/test_storm_wall.py`.

## Map iconography (built 2026-10-28)
- **One icon set for every marker on every map** (`app/map_icons.py`, 53 icons, original SVG —
  not VicEmergency/BoM artwork). Grammar: SHAPE = kind of thing (triangle warning · circle
  incident · square gauge / power · hexagon radar storm cell · red no-entry disc / amber diamond
  road signs · drop rain / arrow gust), COLOUR = the level/class colour the maps already used
  (unchanged), GLYPH = hazard or incident type. Glyph ink is chosen by luminance (dark on Advice
  yellow / Watch-and-Act orange, white on red). Each icon has a dark halo + white edge so it reads
  on light tiles, dark tiles and over warning fills.
- **How it draws with no Mapbox token.** A Scattermap trace with `marker.symbol="wd-…"` becomes a
  MapLibre symbol layer asking for that image by name; `factory` inlines the SVGs as
  `window.WD_MAP_ICONS` (before `{%config%}`, `</` escaped) and `assets/map_icons.js` rasterises
  them (64 px, pixelRatio 2) and `addImage`s them onto every map — a sweep every 400 ms plus
  `styleimagemissing`. An image added after the layer first asked still draws (verified in
  Chromium), and the sweep re-adds after a basemap switch drops the style's images.
- **Plotly constraints:** icon size = `marker.size / 10` × the image, so `map_icons.marker(sym,
  px=…)` takes CSS px; ONE size per trace (an array becomes NaN) — power buckets by customers
  (`POWER_ICON_STEPS`), rain/gust by band, storm by class; `allowoverlap=True` always (MapLibre
  otherwise hides colliding icons). `marker.symbol` may be a per-point list (one trace per map
  Kind, each point its own type icon); `marker.color` is only the LEGEND swatch (Plotly's legend
  can only draw a dot), so it stays the Kind colour. Gust arrows rotate with `marker.angle` =
  `downwind_degrees` (a northerly points south); a station with no/calm direction gets a round
  gust marker instead of an arrow pointing north.
- **Classifiers:** `incident_icon(row, kind)` (category2 first, then category1; "alarm" is never a
  fire, "Non Structure Fire" is fire-other not structure), `warning_icon(level, row)` via
  `warning_hazard` (event/category2 first, headline only when no hazard — same rule as
  `fire_areas.is_fire_warning`), `gauge_icon`, `rain_icon`/`gust_band`.
- **Where:** every `unified.render_*` (so /map, Replay, every wall, the console Overview), the
  `/fire` page map + its HTML legend, `/roads` (point-only disruptions, and a sign at the middle
  vertex of every highlighted road so a short closure is findable at state zoom), /map layer
  checklist and the wall layer chips. **`/map/key`** (`app/pages/map_key.py`, public, routed in
  factory, linked from /map and the /fire legend) is rendered from the catalogue, so it cannot
  drift from the maps.
- **PDFs:** kaleido never runs the browser script and an unregistered icon draws NOTHING, so
  `reporting._fig_png` calls `map_icons.static_figure(fig)` first — icons back to dots, each point
  keeping its own icon colour.
- **Replay export player (2026-10-28):** each fire-journal state row gains its icon name at index
  9 (`fire_page.marker_icon`, computed at export so the player needs no classifier) and the
  package carries `icons` (name -> SVG, through `_safe_json`). `replay_player.html` rasterises
  them and registers them on its own map (`syncIcons`, after every draw + on `styledata` /
  `styleimagemissing`) — same technique as `assets/map_icons.js`, verified opened from `file://`.
  Area warnings keep an invisible hover marker (a symbol layer cannot take per-point opacity),
  roads get a sign at the longest part's middle vertex, power buckets into three icon sizes,
  and the Options layer list shows each layer's icon.
- **Not converted (deliberately):** the /power page map (size = customers, colour = duration — an
  analytic bubble map), the /weather AWS metric map (continuous colour scale per metric) and the
  /analytics visitor map.
- Tests: `tests/test_map_icons.py` (53).

## Wall map light/dark + sound previews (built 2026-10-22)
- **Every wall's ⚙ Options has a "Map" choice** (`app/basemap.py`, `wall.map_style_option`):
  Light (OSM, the default — what the walls always showed) · Dark (`carto-darkmatter`, token-free) ·
  Follow the page theme · **Melbourne sunrise / sunset** (dark from sunset to sunrise, NOAA solar
  equations, ~1 min accuracy, no dependency; the label quotes today's times). Per browser AND per
  wall (`wall-` / `fw-` / `fiw-` / `stw-` / `nw-map-style`, `persistence="local"`). /wall and
  /wall/news gained an Options popover (`wall.options_menu`) just for it. The switch lands on each
  wall's normal map refresh. `unified.map_figure(basemap=…)` carries the style; labels drawn ON the
  map follow the tiles (`wall.label_colour`), not the page theme. Every other map is unchanged (OSM).
- **Sound preview:** each category in the Sounds ⚙ panel has a ▶ that plays that sound once at the
  current volume, even with sounds switched off. The button sits inside the checkbox label (a click
  on a button in a `<label>` never toggles the box) and is handled by a delegated click listener in
  `alert_sounds_ui.js`, so the click is the user gesture WDSounds needs.
- Tests: `tests/test_basemap.py`.

## Warnings never count as fires (2026-10-08)
- **One definition of a fire:** `fire.data.is_fire(row)` — an INCIDENT (`feed_type` not `warning` /
  `burn-area`) whose `category1` is Fire. Every fire count/sort/label uses it (collector heartbeat
  `active_fires`, `latest_counts`, `classify`, the map `_kind`, the feed's growth wording). A warning
  — any level, any hazard, even one about a fire — is never a fire.
- **No combined totals:** the /fire page's "Total Active" and the Fire PDF's "Total Active Events"
  (incidents + warnings) became **Active Incidents** (`latest_counts()["incidents"]`); the Unified
  Map's "Fire Warnings" card (ALL warnings, flood included, summed) became one card per level. The
  briefing files its warning KPIs under a **Warnings** group, not Fire. Watchdog's start message
  counts incidents and warnings apart; the feed's context line reads "1 active incident, 2 warnings
  current" (it used to count warnings AS incidents).
- **Intelligence Feed `warning` hazard** (`intel_feed.WARNING`, label "Warning", page /fire): warning
  level changes were filed under "fire", so every Advice read as a FIRE entry on the feed, newsroom
  and briefing. `init_db` moves old `metric='warning_level'` rows in `intel_events`/`intel_metrics`
  (idempotent). Briefing consequences don't count "warning" as a second hazard — a fire and its own
  Watch and Act are one hazard at that spot.
- Historical `fire_timeseries.active_fires` rows are as recorded. `app/fire.py` is an old, unrouted
  copy of the Fire page (the live one is `app/pages/fire.py`). Tests: `tests/test_fire_counts.py`.

## Total Fire Bans are not fires (2026-12-03)
- **Found on the first live TFB day:** the fire wall's Burnt area read **4,366,989 ha**. VicEmergency
  publishes each district's TFB as an **incident** with `category1` **Fire** (`sourceFeed`
  `cfa-fdrtfb`, id `tfb/<District>/<dd-mm-yyyy>`, `category2` "Total Fire Ban", status "TOTAL FIRE
  BAN IN FORCE") and the **whole fire district** as its polygon (Mallee ≈ 4.36 M ha). `is_fire` took
  it for a fire, so it was an Active Fire, an area of operation (pulling in every burn area in the
  Mallee), a recorded fire polygon, a sidebar-log incident and a watchdog "🔥 New incident" webhook.
- **Fix:** `fire_data.is_fire_ban(row)` (id prefix / category2 / sourceFeed — works on a feed
  feature, a stored row or a journal state) and its SQL twin `FIRE_BAN_SQL`. The scraper **does not
  store** TFB features (`_is_fire_ban_feature`; the FDR tool already records TFB days from CFA's own
  feed); a row stored before the fix is resolved by the normal sweep. `is_incident`/`is_fire` are
  False for one, and the readers of stored history leave old rows out: `active_incidents` /
  `latest_counts` / `categories`, `fire_areas._FIRE_POLYGON_SQL`, `stats._INCIDENT_SQL`, the ticker
  log, `/api` (`_vic_emergency`), `replay.fire_at` and the replay export. `fire_timeseries` rows
  from that day keep their recorded counts (+1 fire per district under a TFB).
- **Fire Danger Ratings too (2026-12-29).** On the first CATASTROPHIC day the same thing came in under
  another feed: `sourceFeed` `cfa-fdr`, id `fdr/<District>/<dd-mm-yyyy>`, `category2` "Fire Danger
  Rating", status "CATASTROPHIC", one feature for South West + Wimmera + Mallee = **10.8 M ha**.
  `is_fire_ban` / `FIRE_BAN_SQL` now mean either declaration. District shapes already recorded in
  `fire_area_history` are never a burn area's predecessor (`FIRE_BAN_ID_SQL`).
- Real features: `tests/fixtures/osom_tfb_mallee_20261203.json`,
  `osom_fdr_catastrophic_20261229.json`. Tests: `tests/test_fire_ban.py`.
- Not done: a TFB-districts map layer (would need the feature stored somewhere other than
  `fire_incidents`).

## Newsroom wall — /wall/news (built 2026-10-02)
- **The Intelligence Feed as a live TV news desk** (`app/pages/news_wall.py`, public, a `wall.SCENARIOS`
  row). A bit of fun on real data: every word is a stored feed entry or a `situation` count.
- **Desk:** programme bug, TOP STORY (`top_story`: most severe of the newest 15, newest among
  equals) with a map centred on it, a LATEST column, a strip of headline counts (warning levels
  separate, never summed) and a white crawler of the last `CRAWL_HOURS` (6) of entries — its label
  turns red BREAKING while a Critical entry is among the newest 10. The shell ticker is hidden on
  this page (`.app:has(.nw-page) .ticker`); the crawler replaces it.
- **Takeover:** a NEW entry at severity 3 is **BREAKING** (held 15 s), severity 2 **UPDATE!** (10 s)
  — `TAKEOVER`. It zooms up to fill the screen (headline, the entry's lines, a map at
  `STORY_ZOOM` on its position), then shrinks back. Several at once queue, most severe first, at
  most `QUEUE_LIMIT` (4) per refresh; an unshown story expires after 15 min.
- **New is per browser** (`detect_new`, memory store; the first snapshot only seeds — same shape as
  the flood wall and alert sounds), so opening it mid-event replays nothing; **↻ Replay last**
  pushes the latest Critical/Major story on demand.
- **The takeover clock is client-side** (`STAGE_JS`, a 500 ms clientside callback over the queue
  store), so zoom/hold/zoom-out cost the server nothing. The server refreshes every 20 s from a
  feed snapshot cached for all viewers (`CACHE_SECONDS` 20; context lines resolved for the first
  `CONTEXT_LIMIT` entries only). Reduced-motion browsers get no zoom/stripes/crawl animation.
- Tests: `tests/test_news_wall.py`.

## Operational Summary — Intel Tool (Phase 1, built 2026-09-25)
Builds the SCC **State Operational Summary** PowerPoint from a form at `/intel/summary`.
- **Fills the SCC's own deck, never redraws it.** `seed/opsum_template.pptx` is an issued
  summary turned into a template by `seed/opsum_template_tool.py` (one-off, re-run if the SCC
  changes the deck). `app/opsum_pptx.py` fills it: fonts, colours, menu tiles and slide-jump
  links stay the SCC's. Template conventions: a paragraph that is exactly `{{key}}` expands to
  one paragraph per line (keeps that paragraph's bullet/indent/font); other `{{token}}`s are
  replaced inside their run; table cells are `{{key.row.col}}`; pictures named
  `OPS_IMG:<key>` are image slots (upload scaled to fit the frame, centred; an empty slot is
  removed); tables `OPS_GRID:rcc|icc` are recoloured from the slide's own legend table
  (`OPS_GRID_LEGEND`); slides named `OPS_OPTIONAL:<key>` are deleted when switched off, with
  any link to them removed.
- **Template tool decisions.** Source slides 11 (off-season planned burning), 13 (old
  activation) and 14 (hazard highlight) are dropped; the "SCC 4 Day Activation" menu tile
  pointed at 11 and is re-pointed at slide 9. The SCC switches sections off by HIDING slides;
  the template un-hides everything and planned burning / avian influenza / flood snapshot
  are per-summary optional slides instead (planned burning was hidden in the Sept deck).
  The two animated GIFs at the top of the Transport column are SCC easter eggs for whoever
  builds the pack (invisible in the PDF) — deleted by the tool, not an image slot.
- **The committed template is scrubbed — the repo may be public and the deck is Official:
  Sensitive.** The tool blanks every day value, replaces content pictures with placeholders,
  clears notes, and removes comment authors, the co-authoring change log (`changesInfo`:
  every editor's name + tenant id), SharePoint customXml, the MSIP label custom properties,
  core-property names, and hyperlinks no longer in use (Isentia media links carry per-user
  keys). `test_template_is_scrubbed` guards it. **Never commit an issued deck.**
- **Model `app/opsum.py`** (UI-free): `SLIDES` is the single field map the form and the
  renderer share — tests assert every field has a token/slot in the template and every
  template token is a known field, so they cannot drift. Kinds: text / line / table /
  colors (AV workload grid) / grid (RCC/ICC Not Active·Active·Readiness) / image. One draft
  per summary date in `opsum_drafts` (JSON); **Mark issued** also copies it to
  `opsum_versions`. A new date starts from defaults plus every `carry=True` field and the
  optional-slide switches from the most recent earlier summary (↻ in the form). Derived at
  render time: AV day headers (7 days to the summary date), Code 1 headers (7 days to
  date−2), year labels. `normalise()` is the validation for everything the browser sends.
- **Text box syntax:** one line per bullet, two-space indent = sub-bullet (exact source
  indent), `# Heading` (copies the cell's own heading style), blank line = spacer (sized to
  the body text — an empty paragraph otherwise takes the 18 pt default and blows table rows
  up), `**bold**`, `[text](https://…)`. A value with no `**` keeps the template's weight; a
  value that uses `**` sets bold/regular on every segment.
- **Images** are content-addressed (`<data dir>/opsum_images/<sha1>.<ext>`, gitignored),
  type decided by magic bytes (PNG/JPEG/GIF/BMP only — no SVG), 15 MB cap. Served by
  `/intel/summary/image/<sha1>.<ext>`, which re-checks the Intel session (403) and a strict
  filename regex (404).
- **Access.** Same shared password/session flag as `/intel` (`pages/intel.py`: `unlocked()`,
  `body_for(path)`, tab strip + Lock button shared by both Intel pages; the unlock callback
  returns the page you were on). Every callback re-checks the session server-side. On the web
  build the page **stays closed while `UM_INTEL_PASSWORD` is unset** (the default `intel` is
  not good enough for an Official: Sensitive product); the desktop build is exempt.
- **Colours** copied from the source deck: flood Status MINOR `00B050` / MODERATE `ED7D31` /
  MAJOR `FF0000` (text forced black); AV workload ERP escalation = nothing (`E9EBF5`, the
  deck's own fill) / Orange `ED7D31` / Red `FF0000` — the SCC's three levels.
- Dep: `python-pptx` (pure Python). Tests: `tests/test_opsum.py`.
- Phase 2 (auto-fill) is below. **Not done:** CFA TFB/FDR and health.vic alerts fetchers,
  product-availability ticks on the Sources slide (static for now), document intake (upload a
  PDF/DOCX and pick text/images from it), PDF export.

## Operational Summary — auto-fill (Phase 2, built 2026-09-26)
- **`app/opsum_auto.py`** (UI-free): `suggest(d)` → `{key: Suggestion(value, source, as_at,
  note)}` + `{provider: reason}`; `apply(data, sugg, overwrite=False)` fills EMPTY fields /
  table cells only (a table suggestion uses `None` for "no opinion", so RFA cells stay the
  operator's); `unapplied()` names fields typed over. Providers are isolated — one throwing
  costs only its fields; a `LookupError` is a user-facing "not filled: reason".
- **The deck's clocks, not "now".** `opsum.snapshot_time` 08:30 / `opsum.stats_cutoff` 06:00
  (server-local wall time — the container runs `TZ=Australia/Melbourne`, and the page's
  `_today()` deliberately uses the same clock as the data). Warnings + going fires "as at
  0830" are RECONSTRUCTED from the state journal (`history.state_at(FIRE, 08:30)`), so a pack
  built at 09:15 still shows 08:30 — an upgrade at 09:00 does not leak in. Before 08:30 the
  live table is used and the note says so. **A moment the journal does not cover is refused,
  never substituted with live data.** Incident totals = `fire_incidents` with
  `COALESCE(created, first_seen)` in (06:00 yesterday, 06:00 today]; `fire_kind()` maps
  category2 to grass/bush vs structure ("Non-Structure" excluded).
- **Sources are stated per field** (italic line under each "auto" field): VicEmergency is the
  PUBLIC feed and under-reports structure fires, so its totals carry that caveat; RFAs are in
  no feed and are never filled.
- Other providers: BoM warnings (grouped by type as `# Type` headings), roads (closure/other
  counts + up to 6 closures), power (statewide total + locations ≥
  `opsum.power_significant_customers`; refused when >3 h stale), flood snapshot slide (gauges
  ≥ Minor from readings < 24 h old, most severe first, place name via `gauge_town`, trend from
  `flood.trend` rate, outlook only when a projection exists — always with the "not an
  official forecast" wording).
- **External, on demand only** (`app/opsum_sources.py`, the Fill button — never on page load
  or a timer; 10-min cache, `opsum.fetch_timeout_seconds`): BoM **state forecast page**
  (`state.shtml`, fetched like `vicall.shtml`; first "Forecast for …" heading = today,
  "Weather Situation" = synoptic) and **GA earthquakes** WFS GeoJSON (Victoria bbox from the
  geometry; magnitude/time/description from whichever usual property name exists; ≥
  `earthquake_min_magnitude` in `earthquake_hours`). **Both were built without sight of the
  live sources** (sandbox blocks them): an unparseable response is saved to
  `<data dir>/opsum_debug_<name>.*` and reported — check those first if either says "not
  understood".
- **Page:** opening TODAY's summary for the first time runs the internal providers into empty
  fields (status says how many); **Fill from Passive Monitor** runs everything, with "Replace
  what is already typed" to overwrite, and a report of filled / already matching / typed over
  / not filled (with reasons). Every auto field shows an "auto" badge.
- Cost: the flood provider groups `flood_observations` by station (one scan, same shape as
  `flooding_breakdown`) — fine on a click, **do not move it onto a timer**.
- Tests: `tests/test_opsum_auto.py`.

## Incident Statistics — /stats (built 2026-10-13)
- **Counts for a reporting period.** `app/stats.py` (model, UI-free) + `app/pages/stats.py` (public,
  Situation menu). Period filter: **24 h to 06:00** on a date (the SCC stats clock; default = the
  last completed day), **Since 06:00** (in progress), **Financial year** (1 Jul – 30 Jun, back to the
  FY collection started) and **Event** (an event tag; ongoing runs to now).
- **Definitions** (all VicEmergency incidents — warnings and burn areas never count; start =
  `COALESCE(created, first_seen)`, window `(start, end]`, the opsum rule): **RFA** = SES incident
  (`fire.data.agency_of`); **structure fires** CFA + FRV and **grass & scrub/bush fires** CFA +
  FFMVIC/DEECA by `opsum_auto.fire_kind` on category2 (so the page and the Op Summary agree;
  Non-Structure is neither). **Active now**: open incidents, open SES RFAs, open fires (`is_fire`).
- **Cards:** big number + agency split + change vs the previous period (previous 24 h; for a FY
  the SAME SPAN of the prior FY, never a whole year against a part one; none for events) + a
  sparkline. Trend: started per hour (<= 2 days) / per 06:00 day (<= 92 days) / per month; active
  incidents/fires over the period from `fire_timeseries` (peak per hour/day, aggregated in SQL).
  Breakdowns: fires by type x agency, SES RFAs by type and by locality, fires by category.
- **Honesty:** a period that starts before collection is labelled PARTIAL and its comparison is
  dropped; an in-progress period says so; the public-feed caveat (structure fires under-reported)
  sits on the page. Snapshot cached 60 s per period for every viewer.
- **Fire type read from either category (2026-10-13).** FRV structure fires read 0: the first cut
  only counted an incident whose category1 was exactly "Fire" with the type in category2.
  `stats.fire_kind_of` also reads a type published as the category itself ("Structure Fire");
  anything with "alarm" is never a fire. The page's **Classification check** panel lists sourceOrg /
  category1 / category2 exactly as published, with the figure each was counted in — check it first
  when a number looks wrong (the live wording was not visible from the dev sandbox).
- **FRV has no feed of its own (confirmed against the live feed 2026-10-14).** Agencies seen:
  `VIC/CFA` (cfa-incident), `VIC/SES`, `VIC/DEECA`, `AU/BOM` (Met) and `VIC/ESTA`
  (`sourceFeed` esta-cad-event: raw Triple Zero dispatch events, NO agency, `id` `ESTA:<n>`,
  `eventId` `F<n>`). Metro fire jobs arrive only as ESTA events — and ESTA is not only FRV (a
  Boort building fire was ESTA too). Structure fires read `category1` Fire / `category2`
  **Structure Fire** (mostly ESTA) or **Building Fire** (CFA, some ESTA); "Non Structure Fire" is
  neither. `stats.attribute_esta` joins `F<n>` to `pager_messages.f_number` (same F + yymmdd + job
  format). **Mazzanet carries every CFA job and the ex-CFA FRV stations (Dandenong, Boronia …) but
  never the ex-MFB metro stations** (user, 2026-10-14). So: on the pager -> the agency the page
  names (bracketed `[FS35]` = FRV, 4-letter brigade = CFA, else the appliances; a tie stays
  unattributed); NOT on the pager while the pager collector ran within `PAGER_COVER_MINUTES` (30)
  after the job -> **FRV (ex-MFB area)**; not on the pager and no pager cycle then -> **"agency not
  identified (ESTA)"**, still in the totals, never guessed (a CFA job would look the same). The
  Classification check labels each route. Real feed sample: `tests/fixtures/osom_incidents_sample.json`.
- **Duplicates + ESTA event type (2026-10-14, from a copied 24 h of live data).** (1) Every Triple
  Zero call is its own ESTA event, so one fire arrived as up to 5 records (Moonee Ponds, 4 min), plus
  CFA's own record of the same job. `stats.mark_duplicates` merges records of the same kind in the
  same locality within `DUP_WINDOW_MINUTES` (20; was 60, narrowed at the user's request
  2026-10-14) of the previous one (and within `DUP_MAX_KM` 3 when
  both have coords), only when at least one is a raw ESTA event — two CFA-feed jobs stay two. Kept
  record: CFA feed > pager-attributed > earliest. Duplicates are excluded from every count but listed
  under "Not counted" in the card copy and the Classification check. On that day: 67 -> 59.
  (2) ESTA's own type separates the services: CFA jobs are **Building Fire**, ex-MFB FRV jobs
  **Structure Fire** (every paged ESTA Building Fire was a CFA brigade's), so an unpaged ESTA
  Building Fire is CFA (`ESTA_CFA_TYPES`, how = "esta type") — Churchill / Donnybrook had read FRV.
  (3) The not-paged -> FRV inference now applies only to raw `VIC/ESTA` rows: CFA-feed records reuse
  `ESTA:<n>` ids and a CFA job missing from the pager is still CFA's.
- **FFMVIC fires are published late (2026-10-14).** `VIC/DEECA` (deeca-incident) fires are
  `Fire / Bushfire` (classified correctly as grass, FFMVIC) but arrive in the feed a day or two after
  they start, dated by their start (`created` often a bare date -> 11:00 local). The live feed of
  14 Oct carried four, all started 11-12 Oct — so "24 h to 06:00 14 Oct" correctly shows 0 FFMVIC;
  they appear under their start day once published. Counting is by start time, deliberately.
- **Burn areas + reported hectares (2026-10-14).** A **Burn areas** card from VicEmergency
  `feedType == "burn-area"` features (`VIC/DELWP`, `category1`/`category2` "Burn Area" — the feed
  carries NO planned/bushfire type). `burn_areas_started` returns one row per BURN, never an incident:
  - **Re-mapped footprints are merged.** DEECA re-issues a burn's footprint under a NEW id each time
    it re-maps it (one Seacombe burn = ~30 records of 800-950 ha; summing records gave an FY of
    22,353 ha). Records group by name, each within `BURN_GROUP_GAP_DAYS` (30) of the previous; the
    burn's area is the UNION of its shapes; it counts in the period holding its FIRST dated record
    (look-back of the gap so a re-issue never starts a new burn).
  - **Undated records are left out** (`created` NULL — only when we first saw them is known; six
    appeared at collector start) and stated ("N undated not counted").
  - **Planned vs bushfire**: a burn with a fire incident within `BURN_FIRE_KM` (2) of its footprint,
    started 3 days before its first record to 2 days after its last, is that fire's footprint
    (BUSHFIRE) — unless every such incident is itself a planned burn/burn-off. No fire on it =
    PLANNED. Live 14 Oct: Wulgulmerang / Coles Rd / Colquhoun sat 0.1 km from DEECA bushfires; every
    other burn area was 9-133 km from any fire. Fixture `tests/fixtures/osom_burn_areas_sample.json`.
  The grass card's foot gives the feed's REPORTED hectares (`size`, `intel_feed._parse_ha`; "Small"
  etc. are left out, with "N of M fires with a size" stated). The incident copy has a Reported size.
- **Admin copy button per card (2026-10-14).** Admins get a copy icon on each of the 7 cards
  (`dcc.Clipboard` id `{"type": "stats-copy", "key": …}`, keys = `stats.CARD_ROWS`). The text is
  built ON CLICK by a MATCH callback (not shipped with every 60 s refresh — a FY card can be
  thousands of rows) from the same cached snapshot (`Snapshot.rows` / `.active_rows`), so the copy
  is exactly what the card counted: a title line (card · period · count) then tab-separated rows
  (`COPY_COLUMNS`: started, id, F-number, agency, where the agency came from, sourceOrg,
  categories, location, status, open, counted as) — pastes straight into Excel. The callback
  re-checks `auth.is_admin()` (guarded in `tests/test_callback_auth.py`).
- Dash 4 date picker/dropdown are themed by `.stats-filters` CSS (they rendered white in dark mode).
- Tests: `tests/test_stats.py`.

## Fire Danger Ratings — Intel Tool /intel/fdr (built 2026-10-15)
- **Full docs: `FDR.md`** (sources, design, workbook rules, Windows/Docker, limitations).
- **Source:** CFA statewide RSS `cfa/rssfeed/tfbfdrforecast_rss.xml`, **verified live 15 Oct
  2026** (`tests/fixtures/cfa_tfbfdr_live_20261015.xml` + `cfa_central_live_…`): 5 items (today
  + 4); per item a statewide TFB sentence, `District: NO - RESTRICTIONS MAY APPLY` lines,
  `Fire Danger Ratings` + `Bureau of Meteorology forecast issued at: <date> 05:30 AM`, then
  `District: RATING`. **The 5th day has no issue line and is all NO RATING — a placeholder, not
  stored** (`DayFeed.unissued`). The issue time is stored and times amendments
  (`resolve.effective_epoch`). District feeds end every item with "Displays when Total Fire Ban
  in force" (an icon legend) — never a ban; only lines BEFORE the ratings heading are TFB text.
  `html_lines` must not touch real colons ("05:30") — table cells use a \x1f marker. Not yet
  seen live: a TFB YES day, a multi-rating value. `cfa_tfbfdr_sample.xml` is constructed in the
  real markup. Per-district feeds (all 9 URLs confirmed live) are an optional cross-check (`fdr.district_feeds`, off). A
  body with no recognisable ratings is saved to `fdr_debug_<source>.xml` and the run fails.
- **Real workbook** (`Sheet1`): summary table rows 2–8 also names the districts — the header is
  the first district row WITH a Date column (row 11). District columns G–O are NOT CFA's order
  (G Mallee, H Wimmera, I South West, J Northern Country, K North Central, L Central, M North
  East, N W&S Gippsland, O East Gippsland). Dropdowns are x14 extensions on the `List` sheet;
  `Pick Rating….` is a prompt pre-filled in future rows = treated as empty
  (`Layout.placeholders`). YES/NO uppercase. TFB column = "is a TFB declared" (any district).
- **User's conventions (2026-10-15):** a rating that changed during the day → the cell holds
  the LATEST rating (`DistrictDay.latest`, `multi_rating_display="latest"`) and Comments says
  `[FDR] Central: High → Extreme at 13:30 (changed during the day)`; Multi Day ("did the FDR
  change during the day") is YES as soon as a change is confirmed, NO only once the day is
  over. **Future days** are written as CFA's forecast with a `(forecast)` suffix on every
  value + a dated `[FDR] Forecast …` comment: coloured by the sheet's SEARCH-based CF, NOT
  counted by its exact-match COUNTIFs (verified), not logged (`Change.forecast`), replaced
  when the day starts; a suffixed value is the tool's to replace (no log needed). The
  placeholder 5th day gets nothing; a person's value in a future row is left silently.
- **Store (`fdr_*` tables):** change-only revisions per (date, district, source); repeats move
  `last_seen`. Unrecognised values / unclear TFB never supersede good ones; nothing is deleted;
  overrides sit on top (reason required, revocable). Timestamps carry offsets + epoch columns.
- **`fdr/resolve.py` is the single answer** (page, CLI, workbook): confirmed only if seen within
  `confirm_window_hours` (12) of the day; Multi Day = multi-rating value OR an amendment seen
  during the day after `multi_amendment_after` (06:00); Multi NO only when all 9 confirmed single;
  TFB NO only when all 9 confirmed NO — missing is unknown, never NO. Source conflicts → review.
- **Workbook (`fdr/workbook.py`): openpyxl is READ-ONLY.** Writes patch only the target `<c>`
  elements in the sheet XML (+ `fullCalcOnLoad`), copying every other zip part byte-for-byte —
  an openpyxl save drops extension dropdowns etc. (a test proves it). Layout found by headers,
  rows by DATE; formula cells never written; a value this tool didn't write is left alone and
  flagged; temp file → validate → backup (`fdr_backups/`) → atomic replace. Rating cells on a
  multi-rating day: the workbook's own combined dropdown value if it has one, else blank +
  `[FDR]` comment (`multi_rating_display`).
- **CLI** `python -m app.modules.fdr` (fetch/run/update-excel/backfill/validate/inspect/status/
  show/override/flags/export), `fdr.lock`, `fdr.log`, exit 0/1/2/3. `init_db(backup=False)` there
  so a 30-min schedule doesn't rotate out the DB snapshots.
- Collector `fdr` (30 min, autostart), watchdog, `/health` `fdr_running/fdr_last_success/
  fdr_last_error`. Tests: `tests/test_fdr.py`.
- Not done: a live TFB-day fixture; severity-increase alerts; Op Summary TFB/FDR auto-fill.

## Fire danger season — /fire-danger (built 2026-12-30)
- **Every district x every day of CFA ratings, with Total Fire Bans** (public, Hazards menu). Model
  `app/fire_season.py` (UI-free), page `app/pages/fire_danger.py`. Views: Every day / By month (days at Extreme
  or above), and Total Fire Bans only. Seasons are 1 July - 30 June, back to the first collected day.
- **The day's rating is `fdr.resolve`'s answer** (same as the Intel Tool and the workbook): CONFIRMED only, the
  LATEST where it changed during the day (the hover says so). Preliminary / conflict / missing = "Not recorded",
  counted in no total, never shown as No Rating. A correction is marked "Corrected by hand"; its reason is never
  sent to this public page.
- **Did the forecast hold?** The rating CFA was showing at 17:00 (`FORECAST_HOUR`) 1-4 days before, against the
  day's rating; scored only if that revision was still being read within 12 h of that hour. Plus how often a
  district-day at Extreme or above was already forecast there.
- Cached 2 min per season for all viewers. A year (5,000 revisions) builds in ~0.3 s.
- **Plotly trap:** `date - timedelta(hours=12)` drops the hours; axis ranges need datetimes.
- Tests: `tests/test_fire_season.py`. Not done: export, alerts, TFB days on a map.

## Amending a day's FDR / Total Fire Bans (built 2026-12-30)
- **`/intel/fdr` -> "Amend a day"**: all nine districts for one date, a rating and a ban Yes / No each, one
  reason. Only values that differ from what the form loaded are saved, as ordinary `fdr_overrides`; the
  one-value form (Multi Day, comments) is folded under "Amendments in force", where they are revoked.
- The form does NOT reload on the page timer (it would wipe what is typed). Early forecasts are shown but left
  blank, so choosing the same value records it. "Set blank bans to No" fills only the blanks.
- Tests: `tests/test_fdr_amend.py`.

## FDR afternoon issue was thrown away (fixed 2026-12-30)
- CFA stamps the afternoon forecast **"16:00 PM"** (24-hour time WITH PM). `%I` could not read it, so every day
  carrying it looked like the unissued placeholder and was not stored: no forecasts between about 4 pm and the
  next morning, and a rating changed after 1 pm on the day could be missed. `parse.issue_time` now reads it, and
  only a day with NO "issued at" line is a placeholder (`DayFeed.has_stamp`). Real feed:
  `tests/fixtures/cfa_tfbfdr_live_20261230_afternoon.xml`.

## Filling FDR gaps from the workbook (built 2026-12-30)
- **`/intel/fdr` -> Workbook -> "Fill gaps from this workbook"**: ratings, Total Fire Bans and Multi Day are
  read out of an uploaded FDR Daily Statistics workbook (`app/modules/fdr/workbook_import.py`) into their own
  table, `fdr_workbook_values`. The preview says how many it would fill, agree, differ or could not use.
- **`resolve` uses them last:** only where the feed has no confirmed answer (none / preliminary / unrecognised).
  Never over a confirmed feed value or a correction, and never to settle a conflict. If the feed later confirms
  that day, the feed wins. "Remove workbook values" undoes it; importing again replaces the days it holds.
- **TFB districts come from Comments** ("TFB in Mallee and Wimmera"), because the TFB column is only YES / NO.
  Anything beyond district names and joining words is refused and listed, never guessed.
- **The filled workbook names ban districts too**: `[FDR] TFB in Mallee and Wimmera` in Comments (feed and
  corrections only), unless a person's comment already says the same; if it says different districts theirs is
  kept, CFA's is added and the day is flagged for review.
- Future days, the "Pick Rating" prompt and this tool's own "(forecast)" values are not read.
- `workbook.records_for` resolves with `use_workbook=False`, so imported values are never written to a workbook.
- **Never commit a real workbook**; the tests build their own. Tests: `tests/test_fdr_workbook_import.py`.

## Power outage IDs + suburb boundaries (built 2026-11-04)
- **One EM-COP table row = one outage.** The scraper used to split each row into one
  `power_outages` row per locality and keep nothing linking them, so a 12-suburb outage read as
  12 outages each carrying the whole customer count. `scraper.parse_row` now keeps the row
  (locality list from the cell-0 span `title`, customers col 2, type col 4, first seen col 5, ALL
  cells + the `thead` header + row attributes into `cells_json`, because columns 1 and 3 are
  still unknown) and `app/modules/power/outages.py` stores it.
- **IDs:** `power_outage_events` (one row per outage: `outage_ref` `PWR-yymmdd-XXXX` — first-seen
  date + 4 chars, no I/O/0/1, the feedback-ref convention — type, first/last seen, customers +
  peak, `locations_json` now, `all_locations_json` ever, restored/restored_at/duration).
  `power_outages` gains `outage_ref` (`_ensure_column` + `idx_outages_ref`, created after the
  column): every locality row names its outage; a suburb on two outages is two rows.
- **EM-COP publishes no outage id** (none seen), so identity is MATCHED each cycle
  (`outages.match`): same type AND (same first-seen minute + ≥1 shared locality, or ≥
  `SAME_LIST_MIN` (50%) of localities shared — covers a first-seen re-read differently). Pairs are
  taken best-first, one-to-one; equal customers break ties, so two planned jobs in the same
  suburb at the same minute keep separate IDs. Row attributes are NOT used for identity: an
  unseen `id` could be positional (`row-3`) and would cross-wire outages. Unmatched known →
  restored; one listed again within `power.reopen_minutes` (30) keeps its ID (and a locality
  dropped then re-listed within the window gets its own row back). Pre-ID active rows are
  ADOPTED on the first cycle (grouped by `legacy_key` = customers + type + first seen, matched
  like any outage, `outage_ref` set — never duplicated).
- **Counting rule everywhere: `outages.customers_total` / `outage_count` / `group_key`** (ref,
  else the legacy key) — never `len()` or a plain sum of locality rows. Applied to the storm wall
  (`storm_areas.outage_key` delegates; member ids are `power:<ref>:<location>`), the feed's
  "N power outages nearby" context, the Op Summary lines (one per outage with its localities).
- **Journal unchanged in shape, NOT a new source.** `history.POWER` stays keyed by locality —
  adding a source would move `replay.coverage`'s `max(history_starts())` to today and mark every
  older event "partial". A locality on two outages is ONE entity (customers summed) and its state
  gains `outages: [[ref, customers, type, first_seen], …]` (a one-off write per active locality
  at upgrade). `outages.explode_journal` turns a replay frame back into (outage, locality) rows;
  pre-ID journal rows pass through and group by `legacy_key`.
- **Intelligence Feed** power entries are per OUTAGE (entity = ref, "New outage: Belgrave, Tecoma
  +3", detail carries `Outage PWR-…` and the localities), positioned at the mean of its
  localities' geocodes (so they get context; the outage context line is skipped on a power entry
  — it would describe itself). `_reported_by_location` stops an outage that started just before
  the upgrade being announced a second time under its new key.
- **Boundaries `app/localities.py`** → `locality_boundaries` (name, display_name, `name_key`,
  qualifier, lga, simplified GeoJSON at `simplify_m` 50 m + 4 dp, inside point, bbox, km²).
  Reference data: replaced whole in ONE transaction; a load < 50% of what is there is refused
  unless forced (a cut-short download looks exactly like that). **Not committed and not
  verified live — the sandbox reaches no government host.** The server fetches it: on boot while
  the table is empty (`collector.autostart` → `localities.autofetch`, background thread), Admin →
  Power collection → *Download locality boundaries*, or `python -m app.localities fetch|import
  <file>|status|match <names>`. Sources (config `localities`): `arcgis` (default ABS ASGS 2021
  SAL `geo.abs.gov.au/arcgis/rest/services/ASGS2021/SAL/MapServer/0`, `state_code_2021 = '2'`;
  ids first, then `objectIds` batches, GeoJSON asked for with an Esri-JSON fallback converted by
  ring winding), `geojson` (any URL, WFS `numberMatched`/`startIndex` paging — e.g. a Vicmap
  locality WFS), or a file on the Import page (GeoJSON / Esri JSON / .shp / zipped shapefile via
  pyshp). Name/id/LGA/state fields come from candidate lists (`NAME_FIELDS` includes the
  .dbf-truncated `locality_n`; override `localities.name_field`); a state field with unknown
  codes falls back to the Victoria bbox. Projected coordinates (VicGrid/MGA, or a PROJCS .prj)
  are REFUSED with a message, never stored. Unparseable responses → `localities_debug_<name>.txt`.
- **Matching a name** (`localities.resolve`): `normalise` on both sides (case, punctuation,
  postcode, bracketed qualifier, Mt→Mount, St→Saint, Nth/Sth/Pt/Upr/Lwr). A name several
  localities share (ABS qualifies them: "Golden Point (Ballarat - Vic.)"; Vicmap gets the LGA)
  goes to the candidate nearest the outage's OTHER unambiguous localities, else the geocoder's
  point, else it stays `ambiguous` and is not drawn. `attach(df, groups)` adds `locality_id/name/
  status/lat/lon/geometry` to per-locality rows; index + geometry cached, invalidated by the
  table's (count, max id, loaded_at) stamp. `power.data.map_outages()` = active rows + boundaries.
- **Maps.** `unified.render_power` (so /map, Replay, every wall, console Overview): the suburbs
  filled purple (`POWER_COLOUR`; planned fainter + dashed edge), ONE marker per outage (mean of
  its localities, icon bucketed by its customers, `customdata` = ref), invisible hover points on
  each highlighted suburb naming its outage(s), a small dot for a listed locality with no
  boundary so it is never lost. With no boundaries loaded it degrades to markers. Live source
  and `replay.power_at` both attach boundaries (a suburb's shape did not change during the
  event — same reasoning as the geocode fill). The storm wall loads `map_outages` too.
- **/power page:** suburbs filled in their outage's DURATION colour + one bubble per outage; KPIs
  Outages + Localities affected; durations chart per outage (`label · last 4 of ref` keeps
  same-suburb outages apart); an **Outages table** (ID, localities, customers, peak, type, first
  seen, duration, outlined n/m); clicking a row OR a bubble selects it (`power-selected` store) →
  its suburbs outlined black, map framed on them via `meta.wdFocus` (graph_calm keeps the
  viewer's zoom otherwise), detail panel listing every locality with its match status, any
  locality also on another active outage as a link to it, earlier-listed localities, and the
  cells "As published by EM-COP". The Clear button lives in the static layout (hidden) — a
  callback whose Input is missing at first render never fires. Boundary status line names
  unmatched / ambiguous localities so EM-COP's spelling can be checked.
- **Export:** "Power Outages" is now one row per outage (localities as text); the per-locality
  rows (with `outage_ref`) moved to "Power Outage Localities". `/api` power features carry
  `outageRef`.
- Browser check (Chromium, synthetic shapes): selection frames + outlines, links between two
  outages sharing Belgrave, Clear. Sandbox gotcha: a malformed stub tile PNG ("source image could
  not be decoded") stalls MapLibre and every later figure update is queued — the map looks
  frozen. Stub tiles with a real 256×256 PNG.
- Not done: suburbs in the downloadable replay player (it still draws per-location markers from
  the journal), an outage's suburbs in the briefing/Overview PDF tables, the meaning of EM-COP
  columns 1 and 3 (look in `power_table_sample.html`, saved once per run next to the DB), a
  real EM-COP table fixture. Tests: `tests/test_power_outages.py`, `tests/test_localities.py`.

## EM-COP access switched off (2026-12-17)
- **Owner's instruction: the monitor must not go to EM-COP.** `config.EMCOP_ENABLED = False` — a
  CODE constant on purpose, not a config.json key: a deployed config.json the Settings page has
  ever saved carries `power.autostart: true`, which would override any default. Turning it back on
  is a deliberate code change (and the shipped value is pinned by `tests/test_emcop_off.py`).
- **Every path that could reach EM-COP refuses:** `manager.start_power` (Admin Start, boot
  autostart, `restart_power`) returns `EMCOP_DISABLED_MESSAGE` before a scraper is built;
  `power_wanted` is False, so the watchdog neither restarts power nor starts it once credentials
  appear; `PowerScraper.scrape_cycle` / `_init_driver` raise; the quick-launch (`launch_emcop`,
  `_launch`) refuses. Admin's Start is disabled with the reason, the Overview hides the Launch
  EM-COP panel and shows "Power: Switched off", Settings says the stored login is unused.
- **Stored power data is history only.** With nothing collected the last outages stayed
  `restored = 0` forever, so the CURRENT readers (`power.data.latest_totals` → None,
  `active_outages` / `map_outages` / `outage_events` → empty, `api_intel._power()` → [], the feed's
  outage context lines) return nothing: every map, wall, strip, briefing and PDF then shows "—"
  rather than old outages as live. History readers (timeseries, ranges, `outage(ref)`, the journal
  for Replay/export) are unchanged. The /power page states it is switched off, and Power is left
  out of the source-freshness lists (it is no longer a source, so not "stale" everywhere).
- Tests: conftest's autouse `emcop_on` runs the power feature's own tests with it ON (so the
  feature stays correct for the day it returns); `tests/test_emcop_off.py` checks the OFF state.
- `power_debug.html` (a Chrome error page from a failed EM-COP load) was untracked and gitignored.

## Backlog (not started)
Full flood+power PDF *sitrep* (beyond the Overview snapshot) · dedicated flood map PAGE (gauge
lat/longs now exist via `gauge_coords`; flood gauges already render on `/map`) · hand-fill the
~108 unmatched gauge coords in `seed/gauge_coords.json` ·
event timeline/compare · BoM forecast overlay · data retention/archive · deploy pipeline
(GitHub Action + Watchtower) · in-browser file upload on Import page · auto-tagging of events ·
viewer roles + audit log · log rotation/capped backups · power-dependent-customer 24h focus ·
**per-catchment rainfall rollup** (aggregate rainfall_observations by weather_locations.catchment
for a "rain by catchment" summary + a per-catchment total on gauge pages) · rainfall on the
station briefing PDF · cross-layer correlation engine — DONE 2026-08-09 as the Intelligence Feed's read-time
context lines (see above); `/map` remains the shared visual canvas. ·
**Settings-save shouldn't freeze all defaults** (2026-07-22): `settings.save()` calls
`load_config()` (defaults merged with the existing file) then writes the WHOLE thing back to
config.json, so once a deploy has ever saved Settings, every code-default change is silently
overridden on that instance (this is why the IDR143 `radar_ids` default didn't reach the VPS —
had to be set via the new Settings field / a config.json edit). Fix: have `save()` persist only
the fields the form actually controls (load the RAW config.json, update those keys, write back),
so unset keys keep falling through to code DEFAULTS. Touches `app/config.py` (add a raw
load/save-partial helper) + `app/pages/settings.py`.
