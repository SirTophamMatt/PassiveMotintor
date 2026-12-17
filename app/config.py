# Passive Monitor — Copyright (c) 2026 SirTophamMatt. All rights reserved.
"""Configuration handling.

Settings (including EM-COP credentials) live in config.json next to the app.
That file is gitignored and is created on first save from the Settings page.
"""
import copy
import json
import logging
import os
import sys
import threading

log = logging.getLogger(__name__)

if getattr(sys, "frozen", False):
    # Running as a PyInstaller bundle. Writable files (config, db, log) live
    # next to the .exe; read-only bundled files (assets) live in _MEIPASS.
    BASE_DIR = os.path.dirname(sys.executable)
    BUNDLE_DIR = sys._MEIPASS
else:
    BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    BUNDLE_DIR = BASE_DIR

# In a container/server deployment, point writable state (config.json,
# unified_monitor.db, log, backups) at a mounted volume via UM_DATA_DIR so it
# survives redeploys. Bundled read-only assets stay in BUNDLE_DIR.
_DATA_DIR = os.environ.get("UM_DATA_DIR")
if _DATA_DIR:
    os.makedirs(_DATA_DIR, exist_ok=True)
    BASE_DIR = _DATA_DIR

CONFIG_FILE = os.path.join(BASE_DIR, "config.json")

# EM-COP access is SWITCHED OFF (2026-12-17, owner's instruction): nothing in
# the app may open a session to EM-COP. The power scraper never starts (boot
# autostart, Admin Start, the watchdog's restart and its start-once-credentials-
# appear all refuse), the scraper refuses to log in even if constructed, and the
# EM-COP quick-launch refuses. While it is off, power data is history only: the
# "current" readers in modules/power/data.py return nothing, so the last
# outages collected are never shown as live.
# A CODE constant, not a config.json key, on purpose: a deployed config.json
# that the Settings page has ever saved carries power.autostart=true, which
# would override any default. Turning EM-COP back on is a deliberate code change.
EMCOP_ENABLED = False

EMCOP_DISABLED_MESSAGE = ("EM-COP access is switched off: power outage "
                          "information is no longer collected from EM-COP.")


def emcop_enabled():
    """Whether anything may contact EM-COP (see EMCOP_ENABLED)."""
    return bool(EMCOP_ENABLED)

# The old projects live one level above the unified_monitor folder.
LEGACY_ROOT = os.path.dirname(BASE_DIR)

DEFAULTS = {
    "emcop": {
        "username": "",
        "password": "",
        "login_url": "https://cop.em.vic.gov.au/sadisplay/nicslogin.seam",
        "power_url": "https://cop.em.vic.gov.au/sadisplay/poweroutages/",
        "after_login_url": "https://app.prod.cop.em.vic.gov.au/sadisplay/feeds/vic-incident-admin/index.html",
    },
    "flood": {
        "interval_minutes": 5,
        # Web deployment is always-on: start flood collection automatically
        # when the server boots (run_web.py). Ignored by the desktop build.
        "autostart": True,
        # --- rate-of-rise intelligence (app/modules/flood/trend.py) ---
        # Window the rise rate is fitted over. Gauges report every ~15 min, so
        # 180 min is ~12 readings — enough to fit a slope and its uncertainty
        # without smearing a genuine surge into the preceding flat hours.
        "trend_window_minutes": 180,
        "trend_min_readings": 4,
        # Below this the gauge is called Steady and NO ETA is offered —
        # dividing a threshold distance by a near-zero rate produces a
        # confident-looking number built on noise.
        "trend_min_rate_m_hr": 0.02,
        "trend_rapid_rate_m_hr": 0.25,      # headline "Rising rapidly"
        # Never project further out than this: straight-line extrapolation
        # stops meaning anything long before the arithmetic stops working.
        "trend_max_horizon_hours": 12,
        # Minimum half-width of the quoted ETA window, as a percentage of the
        # lead time. On a smoothly-rising gauge the fitted slope's standard
        # error collapses and the range would tighten to a few minutes on a
        # multi-hour projection — precision this method has not earned.
        "trend_min_range_pct": 20,
        # Catchment rainfall context: AWS stations within this radius of the
        # gauge, accumulated over this window (reset-proof totals).
        "trend_rainfall_radius_km": 50,
        "trend_rainfall_window_hours": 24,
        # How long past the late bound to keep waiting before a projection is
        # scored as not_reached.
        "projection_grace_hours": 3,
    },
    "fire": {
        # VicEmergency incident/warning feed. Public, no credentials; always-on.
        "interval_minutes": 3,
        "autostart": True,
    },
    "weather": {
        # BoM warnings + rainfall (api.weather.bom.gov.au). Public, no creds.
        # Kept gentle on BoM: warnings + rainfall every 10 min.
        "interval_minutes": 10,
        "autostart": True,
        # Cap on rainfall locations polled per cycle (derived from flood gauge
        # towns). Each polls 2 endpoints, so this bounds load on BoM.
        "max_rainfall_locations": 40,
    },
    "rainfall": {
        # BoM AWS rainfall network (~101 VIC stations) via the state obs page,
        # one request per cycle. Dedup on BoM's obs time bounds storage.
        "interval_minutes": 15,
        "autostart": True,
    },
    "storm": {
        # BoM radar storm-cell tracker. Each entry is a BoM product id whose
        # last digit encodes zoom (…1=512 km, 2=256, 3=128, 4=64); frames are
        # published ~every 5 min, so 5-min polling catches each new frame.
        # Every listed radar is tracked each cycle (cells/frames are stored
        # per radar). IDR023 = Melbourne 128 km, IDR313 = Albany WA 128 km,
        # IDR143 = Mt Gambier 128 km (covers SW Victoria — Portland/Warrnambool).
        "radar_ids": ["IDR023", "IDR313", "IDR143"],
        "interval_minutes": 5,
        "autostart": True,
        # Site coords for radars beyond the built-ins (app/modules/storm/
        # scraper.py RADAR_SITES), keyed by IDRxx prefix: {"IDR68": [lat, lon]}.
        # Needed to georeference cells / impact polygons for that radar.
        "radar_sites": {},
    },
    "roads": {
        # VicRoads / Transport Victoria "Unplanned Disruptions - Road" API
        # (GeoJSON, DoT + council roads). Unlike the fire/BoM feeds this one
        # needs a free API key: request it via the Data Exchange Platform
        # (https://data-exchange.vicroads.vic.gov.au/) then set feed_url + api_key
        # here (or on the Settings page). Until BOTH are set the collector
        # log-and-skips — nothing crashes on a fresh deploy.
        #   feed_url: the v3 "Unplanned Disruptions - Road" endpoint (default below)
        #   api_key : sent in the "KeyId" request header
        "feed_url": ("https://api.opendata.transport.vic.gov.au"
                     "/api/opendata/roads/disruptions/unplanned/v3"),
        "api_key": "",
        "interval_minutes": 3,
        "autostart": True,
        # Server-side paging (API params 'page'/'limit'). page_limit 0 = use the
        # API default page size (100) and follow meta.total_pages; set a positive
        # value to force a page size. max_pages caps the paging loop.
        "page_limit": 0,
        "max_pages": 20,
    },
    "fdr": {
        # Fire Danger Ratings + Total Fire Bans (Intel Tool, app/modules/fdr).
        # CFA's statewide RSS: today + 3 days, all nine districts.
        "state_feed_url": "https://www.cfa.vic.gov.au/cfa/rssfeed/tfbfdrforecast_rss.xml",
        # Per-district feeds as a cross-check (9 extra requests per run; all nine
        # URLs confirmed live 2026-10-15). Off: they repeat the statewide feed.
        "district_feeds": False,
        "district_feed_url": "https://www.cfa.vic.gov.au/cfa/rssfeed/{slug}-firedistrict_rss.xml",
        "interval_minutes": 30,
        "timeout_seconds": 30,
        "autostart": True,
        # A day's forecast is CONFIRMED (written as the day's record) only if
        # it was still being published within this many hours before the day
        # began, or during it.
        "confirm_window_hours": 12,
        # Multi Day from an amendment during the day; one noticed before this
        # local time finalises the day's forecast instead.
        "multi_from_amendment": True,
        "multi_amendment_after": "06:00",
        # Workbook. Path on THIS machine (CLI/Windows, or a file on the server
        # volume); the Intel page also fills an uploaded copy.
        "workbook_path": "",
        "workbook_sheet": "",          # "" = find the sheet by its headers
        "auto_update_workbook": False,  # update workbook_path after each run
        # A rating that changed during the day: latest (the rating in force at
        # the end of the day; Comments records the earlier one and when it
        # changed) | auto (the workbook's own combined value, else blank for
        # review) | highest | combined | review
        "multi_rating_display": "latest",
        "combined_separator": "/",
        # TFB column = "is a Total Fire Ban declared?": any (YES if any
        # district) | districts (names) | count | auto (detect from the sheet)
        "tfb_mode": "any",
        # Days not yet started: write CFA's current forecast, every value
        # suffixed so it reads as provisional and is not counted by the
        # summary COUNTIFs; replaced by the confirmed value once the day starts.
        "forecast_days": True,
        "forecast_suffix": " (forecast)",
        "backup_dir": "",              # "" = <data dir>/fdr_backups
        "backups_keep": 30,
    },
    "pager": {
        # CFA pager messages from Mazzanet (scraped with the site owner's
        # permission). One GET per cycle; overlap between reads is de-duped.
        "url": "https://mazzanet.net.au/cfa/pager-cfa.php",
        "interval_minutes": 4,
        "timeout_seconds": 30,
        "autostart": True,
    },
    "power": {
        "interval_seconds": 60,
        "max_new_geocodes_per_cycle": 10,
        # EM-COP fingerprints headless Chrome and drops the session, so the
        # scraper runs a visible browser window by default.
        "headless": False,
        # Seconds to wait after a successful login before opening the dashboard,
        # letting the session fully establish (avoids a forbidden.seam bounce).
        "post_login_seconds": 8,
        # Start power collection on server boot too. Safe before credentials
        # are set: start_power() checks credentials_set() and simply logs and
        # skips if they are missing, so nothing crashes on a fresh deploy.
        "autostart": True,
        # Outage identity (app/modules/power/outages.py): an outage that drops
        # out of EM-COP's table and comes back within this many minutes keeps
        # its ID instead of being restored and re-issued as a new outage.
        "reopen_minutes": 30,
    },
    # Suburb / locality boundaries (app/localities.py) — the shapes the power
    # map highlights for each outage. Reference data, loaded once on the
    # server (Admin → Power → Download locality boundaries, or automatically on
    # boot while the table is empty) and kept until replaced.
    "localities": {
        # Download on boot when no boundaries are loaded yet. One request
        # sequence per boot; a failure is logged and shown on Admin.
        "autofetch": True,
        # "arcgis" = an ArcGIS REST layer (default: ABS ASGS 2021 Suburbs and
        # Localities). "geojson" = any URL returning a GeoJSON FeatureCollection
        # (e.g. a Vicmap Admin locality-polygon WFS GetFeature with
        # outputFormat=application/json).
        "source": "arcgis",
        "arcgis_url": ("https://geo.abs.gov.au/arcgis/rest/services/"
                       "ASGS2021/SAL/MapServer/0"),
        "arcgis_where": "state_code_2021 = '2'",
        "geojson_url": "",
        # Property holding the locality name. Blank = detect it (see
        # localities.NAME_FIELDS).
        "name_field": "",
        "batch_size": 100,
        "timeout_seconds": 60,
        # Shapes are simplified to about this many metres before storing —
        # invisible at suburb zoom, and it keeps a map of several hundred
        # affected suburbs light enough to refresh every minute.
        "simplify_m": 50,
    },
    "opsum": {
        # Operational Summary (Intel Tool) auto-fill — app/opsum_auto.py.
        # The deck reports warnings / going fires "as at 0830" and incident
        # totals for the "24 hours to 0600"; both are local wall-clock times.
        "snapshot_time": "08:30",
        "stats_cutoff": "06:00",
        # Power: an outage below this many customers is not "significant".
        "power_significant_customers": 1000,
        # Flood snapshot slide: at most this many gauges (the table has 5).
        "flood_max_gauges": 5,
        # External sources, fetched only when someone presses "Fill" (never on
        # a timer). BoM's state forecast page is fetched the same way as the
        # AWS page (vicall.shtml); GA's feed is its public WFS GeoJSON.
        "bom_forecast_url": "http://www.bom.gov.au/vic/forecasts/state.shtml",
        "ga_quakes_url": ("https://earthquakes.ga.gov.au/geoserver/earthquakes/wfs?"
                          "service=WFS&version=1.0.0&request=GetFeature&"
                          "typeName=earthquakes:earthquakes_seven_days&"
                          "outputFormat=application/json"),
        "earthquake_hours": 48,
        "earthquake_min_magnitude": 2.5,
        "fetch_timeout_seconds": 10,
    },
    "intel": {
        # Intelligence Feed change detector (app/intel_feed.py). Reads only
        # already-collected data, so it is cheap and can run often.
        "interval_seconds": 60,
        "autostart": True,
        # How far back a pass will look for changes. Bounds the work AND stops
        # a restart re-announcing yesterday; the unique dedup index does the
        # rest. Raise it if a collector is down for long stretches.
        "lookback_minutes": 180,
        # Radius for the cross-layer context lines ("3 road disruptions within
        # 10 km") shown under each entry.
        "context_radius_km": 10,
        # A fire must grow by BOTH this many hectares and this percentage
        # before it is worth an entry (the feed reports movement, not noise).
        "fire_min_growth_ha": 5.0,
        "fire_min_growth_pct": 10,
        # Window the gauge rise rate is measured over, and the rate at which a
        # gauge that has NOT crossed a class still earns "rising quickly".
        "flood_rate_window_minutes": 60,
        "flood_rise_m_per_hr": 0.15,
        # Statewide outage trend: compared against this many minutes ago, and
        # reported only when both the absolute and percentage moves are big.
        "power_window_minutes": 30,
        "power_min_delta": 500,
        "power_min_pct": 25,
        # Customers a single location's outage must move by to earn an entry.
        "power_location_min_delta": 300,
        # AWS rainfall burst: mm accumulated (reset-proof) inside the window.
        "rain_window_minutes": 60,
        "rain_burst_mm": 10.0,
        # A continuing trend (rising gauge, growing outage, rain burst) re-fires
        # at most once per this many minutes.
        "repeat_suppress_minutes": 30,
        # The flood projection cycle runs on its OWN, slower clock rather than
        # on every detector pass. Gauges only report every ~15 min, so running
        # it every 60 s repeated the same work with no new input — and on a
        # large DB that work is heavy enough to overrun the interval entirely.
        "projection_interval_seconds": 300,
        # Hard ceiling on verifications resolved per cycle, so a backlog is
        # worked off steadily instead of in one unbounded burst.
        "projection_verify_limit": 100,
    },
    "alerts": {
        "high_customers_off": 20000,
        "low_customers_off": 10000,
    },
    "fire_alerts": {
        # Alert on new incidents of these categories (case-insensitive) in
        # addition to any new/upgraded community warning.
        "alert_categories": ["Fire"],
    },
    "notify": {
        # Incoming-webhook URL (Slack / Teams / Discord). Empty = disabled.
        "webhook_url": "",
        # auto = detect Discord from the URL, otherwise send {"text": ...}.
        "webhook_format": "auto",
        "on_power_alert": True,
        "on_flood_alert": True,
        "on_fire_alert": True,
        "on_weather_alert": True,
        "on_storm_alert": True,
        "on_roads_alert": True,
        "on_pager_alert": True,
        "on_watchdog": True,
        # Master pause: when true, suppress ALL notifications (the admin test
        # button still works — it uses force=True). Toggled from the Admin page.
        "paused": False,
    },
    "smtp": {
        # Outbound email (app/mailer.py), used by the feedback form. Empty host
        # = disabled: reports are still stored, just not emailed. The password
        # may instead come from UM_SMTP_PASSWORD, which is preferred for a
        # container deployment.
        "host": "",
        "port": 587,
        # auto = implicit TLS on port 465, STARTTLS everywhere else.
        # "ssl" / "starttls" force it; "none" is for a localhost relay only.
        "security": "auto",
        "username": "",
        "password": "",
        "from_address": "",
        "from_name": "Watchdesk",
        # Default recipient; feedback.recipient overrides it for reports.
        "to_address": "",
    },
    "feedback": {
        # Where bug reports and suggestions are emailed.
        "recipient": "WatchdeskMonitor@mattlamont.me",
        "email_enabled": True,
        # Submissions allowed per truncated network per hour. The form sits on
        # a public page with no login, so something has to bound it; 0 disables
        # the limit.
        "max_per_hour": 5,
        # Also open a GitHub issue per report (app/github_issues.py). Needs the
        # UM_GITHUB_TOKEN environment variable; without it this is skipped.
        # The reporter's email is never put in an issue (the repo may be
        # public); their name only when github_include_name is on.
        "github_enabled": True,
        "github_repo": "SirTophamMatt/PassiveMotintor",
        "github_labels": ["feedback"],
        "github_include_name": False,
    },
    "geo": {
        # Coarse visitor geolocation (app/geoip.py). The client IP is TRUNCATED
        # before it is stored or sent anywhere -- see that module for why.
        # False = keep counting visitors, resolve no locations.
        "enabled": True,
        # {ip} is replaced with the truncated address. ip-api.com needs no key
        # (45 req/min) but its free tier is HTTP-only and non-commercial; swap
        # in a keyed provider here and adjust geoip.FIELD_MAP if that matters.
        "provider_url": "http://ip-api.com/json/{ip}?fields=status,message,country,countryCode,regionName,city,lat,lon,org",
        "timeout_seconds": 5,
    },
    "web": {
        # Admin password hash set from the Admin page. The UM_ADMIN_PASSWORD
        # environment variable, if set, takes precedence over this.
        "admin_password_hash": "",
    },
}

_lock = threading.Lock()


def _merge(base, override):
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def load_config():
    with _lock:
        if os.path.exists(CONFIG_FILE):
            try:
                # utf-8-sig tolerates a BOM if the file was edited in Notepad/PowerShell
                with open(CONFIG_FILE, "r", encoding="utf-8-sig") as f:
                    return _merge(DEFAULTS, json.load(f))
            except (OSError, json.JSONDecodeError) as e:
                log.error("Could not read config.json (%s); using defaults", e)
        return copy.deepcopy(DEFAULTS)


def save_config(cfg):
    with _lock:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)


def credentials_set(cfg=None):
    cfg = cfg or load_config()
    return bool(cfg["emcop"]["username"] and cfg["emcop"]["password"])
