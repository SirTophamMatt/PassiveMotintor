# Passive Monitor — Copyright (c) 2026 SirTophamMatt. All rights reserved.
"""Builds the Dash application: shell layout, routing, theme, auth, health."""
import logging
import os
import secrets

import flask
from dash import Dash, Input, Output, State, dcc, get_asset_url, html

# Set by run_desktop.py so the app renders a custom frameless title bar
# (with window controls) instead of relying on the OS chrome.
DESKTOP = os.environ.get("UM_DESKTOP") == "1"

from app import auth, database, feedback_ui, shell, sound_alerts
from app.config import BASE_DIR, BUNDLE_DIR
from app.pages import (admin, analytics as analytics_page,
                       briefing as briefing_page, feed, fire, flood,
                       fire_wall, flood_wall, news_wall, storm_wall,
                       fdr as fdr_page, fire_danger, importer_page, incidents, intel,
                       opsum as opsum_page,
                       map_key, overview,
                       pager as pager_page,
                       power,
                       replay as replay_page, roads as roads_page,
                       settings, stage_wall, station, stats as stats_page,
                       storm as storm_page, timeline as timeline_page,
                       unified as unified_page, wall as wall_page, weather)

log = logging.getLogger(__name__)

# path -> (label, module). Public pages first, then admin-only pages.
PUBLIC_PAGES = [
    ("/", "Overview", overview),
    # Second in the nav on purpose: after the at-a-glance Overview, the next
    # question an operator asks is "what changed since I last looked?".
    ("/feed", "Intelligence Feed", feed),
    # Third on purpose: Overview is the glance, the Feed is what changed, and
    # this is the thing you actually stand up and deliver from.
    ("/briefing", "Briefing", briefing_page),
    # Counts for the reporting period: 24 h to 06:00, financial year, event.
    ("/stats", "Incident Statistics", stats_page),
    # Full-screen, navigation-free view for an operations-room screen.
    (shell.WALL_PATH, "Wall Display", wall_page),
    # Flood scenario wall: rotates through the gauges at/above Minor.
    (shell.FLOOD_WALL_PATH, "Flood Wall", flood_wall),
    # Fire scenario wall: map-first, focused on one area of operation at a time.
    (shell.FIRE_WALL_PATH, "Fire Wall", fire_wall),
    # The fire wall, rotating only through the incidents the viewer picked.
    (shell.STAGE_WALL_PATH, "Stage Board", stage_wall),
    # Storm scenario wall: weather-related SES jobs linked into areas of operation.
    (shell.STORM_WALL_PATH, "Storm Wall", storm_wall),
    # Newsroom-style wall: BREAKING / UPDATE! takeovers from the Intelligence Feed.
    (shell.NEWS_WALL_PATH, "Newsroom", news_wall),
    ("/map", "Unified Map", unified_page),
    # Every incident on record; significant ones have their own replay.
    (incidents.PATH, "Incidents", incidents),
    # After the live map: same layers, same renderers, moved back in time.
    ("/replay", "Event Replay", replay_page),
    # The same events as lanes over time: what led to what.
    (timeline_page.PATH, "Event Timeline", timeline_page),
    ("/flood", "Flood Monitor", flood),
    ("/fire", "Fire / Incidents", fire),
    # CFA ratings and Total Fire Bans, district by day. Corrections and the
    # workbook stay behind the Intel password (/intel/fdr).
    (fire_danger.PATH, "Fire Danger Season", fire_danger),
    ("/weather", "Weather Warnings", weather),
    ("/storm", "Storm Tracker (Alpha)", storm_page),
    ("/roads", "Road Disruptions", roads_page),
    ("/pager", "CFA Pager", pager_page),
    ("/power", "Power Outages", power),
    # Renders its own password gate (like /admin), so it is deliberately NOT in
    # RESTRICTED — that mechanism is for admin-only pages.
    ("/intel", "Intel Tool", intel),
]
ADMIN_PAGES = [
    ("/admin", "Admin", admin),
    ("/analytics", "Analytics", analytics_page),
    ("/settings", "Settings", settings),
    ("/import", "Import Data", importer_page),
]
ALL_PAGES = PUBLIC_PAGES + ADMIN_PAGES

# Pages that require an admin session to view. The Admin page is not listed
# because it renders its own login form when unauthenticated.
RESTRICTED = {"/analytics", "/settings", "/import"}


def _titlebar():
    """Custom frameless title bar for the desktop build. The left region is a
    pywebview drag area; the right buttons call the window-control JS API
    (wired up in assets/titlebar.js)."""
    return html.Div([
        html.Div([
            html.Img(src=get_asset_url("watchdesk-favicon.svg"), alt="",
                     className="tb-logo"),
            html.Span("Watchdesk", className="tb-title"),
        ], className="tb-drag pywebview-drag-region"),
        html.Div([
            html.Div("–", id="win-min", className="win-btn",
                     title="Minimize", **{"data-win": "min"}),
            html.Div("□", id="win-max", className="win-btn",
                     title="Maximize", **{"data-win": "max"}),
            html.Div("✕", id="win-close", className="win-btn win-close",
                     title="Close", **{"data-win": "close"}),
        ], className="tb-controls"),
    ], className="titlebar")


def _shell_layout():
    children = [
        dcc.Location(id="url"),
        dcc.Store(id="theme-store", data=True, storage_type="local"),
        # One shell-wide tick drives the sidebar incident log + news ticker.
        dcc.Interval(id="live-tick", interval=20_000, n_intervals=0),
        # Opt-in alert sounds (off by default, remembered per browser).
        *sound_alerts.components(),
    ]
    if DESKTOP:
        children.append(_titlebar())
    # Console layout header; hidden by CSS unless that layout is chosen.
    children.append(shell.console_header())
    children.append(html.Div([
        html.Div([
            html.Div([
                # Two lockups, one per theme (cream wordmark on dark, navy on
                # light); CSS shows whichever matches the active theme so the
                # swap needs no callback.
                html.Img(src=get_asset_url("watchdesk-lockup-dark.svg"),
                         alt="Watchdesk", className="brand-mark brand-dark"),
                html.Img(src=get_asset_url("watchdesk-lockup-light.svg"),
                         alt="Watchdesk", className="brand-mark brand-light"),
            ], className="brand"),
            html.Nav(id="main-nav", className="nav"),
            html.Div([
                html.Div("VicEmergency feed", className="side-log-title"),
                html.Div(id="sidebar-live-log"),
            ], className="side-log"),
        ], className="sidebar"),
        html.Div(id="page-content", className="content"),
    ], className="body-row"))
    # Sounds / Display / theme: rendered once, docked by CSS into whichever
    # layout is showing (sidebar foot or console top bar).
    children.append(shell.controls())
    children.append(html.Div(id="news-ticker", className="ticker ticker-hidden"))
    # Feedback lives in the shell, not on a page: a bug is reported from
    # wherever it was found, and the form records that page automatically.
    children.append(feedback_ui.button())
    children.append(feedback_ui.modal())
    root_class = shell.root_class(True, shell.DEFAULT_LAYOUT,
                                  shell.DEFAULT_SCHEME, None, desktop=DESKTOP)
    return html.Div(children, id="app-root", className=root_class)


def _login_required_panel():
    return html.Div([
        html.H2("Admin only"),
        html.P("This page requires an admin session."),
        dcc.Link("Go to the Admin login", href="/admin", className="btn btn-primary"),
    ])


def setup_logging():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[
            logging.StreamHandler(),
            logging.FileHandler(os.path.join(BASE_DIR, "unified_monitor.log"),
                                encoding="utf-8"),
        ],
    )

    # Route otherwise-uncaught exceptions to the log file too, so a crash is
    # diagnosable from unified_monitor.log and not only the console/terminal.
    import sys
    import threading

    def _log_uncaught(exc_type, exc, tb):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc, tb)
            return
        logging.getLogger("uncaught").critical(
            "Uncaught exception", exc_info=(exc_type, exc, tb))

    sys.excepthook = _log_uncaught
    if hasattr(threading, "excepthook"):
        threading.excepthook = lambda a: _log_uncaught(
            a.exc_type, a.exc_value, a.exc_traceback)


def _fdr_last_success():
    try:
        from app.modules.fdr import store as fdr_store
        return fdr_store.last_success()
    except Exception:
        return None


def _register_health(app):
    """Lightweight health endpoint for uptime monitoring / container checks.

    Returns 200 when the DB is reachable, 503 otherwise, with a JSON body that
    also surfaces whether the collectors are alive and how fresh the flood
    heartbeat is — so a monitor can tell 'web up' from 'still collecting'."""
    @app.server.route("/health")
    def health():
        from app.collector import manager
        from app.modules.flood import data as flood_data

        db_ok = True
        try:
            database.read_df("SELECT 1 AS ok")
        except Exception:
            db_ok = False

        status = manager.status()
        _, last_hb = flood_data.heartbeat_summary()
        from app.modules.fire import data as fire_data
        from app.modules.roads import data as roads_data
        from app.modules.storm import data as storm_data
        from app.modules.weather import data as weather_data
        from app import intel_feed
        _, fire_last_hb = fire_data.heartbeat_summary()
        _, weather_last_hb = weather_data.heartbeat_summary()
        _, storm_last_hb = storm_data.heartbeat_summary()
        _, roads_last_hb = roads_data.heartbeat_summary()
        from app.modules.pager import data as pager_data
        _, pager_last_hb = pager_data.heartbeat_summary()
        intel_last_entry = intel_feed.last_entry_time()
        payload = {
            "status": "ok" if db_ok else "error",
            "db_ok": db_ok,
            "flood_running": status["flood"]["running"],
            "power_running": status["power"]["running"],
            "fire_running": status["fire"]["running"],
            "weather_running": status["weather"]["running"],
            "rainfall_running": status["rainfall"]["running"],
            "storm_running": status["storm"]["running"],
            "roads_running": status["roads"]["running"],
            "pager_running": status["pager"]["running"],
            "fdr_running": status["fdr"]["running"],
            "fdr_last_success": _fdr_last_success(),
            "intel_running": status["intel"]["running"],
            "flood_last_heartbeat": last_hb,
            "fire_last_heartbeat": fire_last_hb,
            "weather_last_heartbeat": weather_last_hb,
            "storm_last_heartbeat": storm_last_hb,
            "roads_last_heartbeat": roads_last_hb,
            "pager_last_heartbeat": pager_last_hb,
            "intel_last_entry": (intel_last_entry.isoformat(
                sep=" ", timespec="seconds") if intel_last_entry else None),
            "flood_last_error": status["flood"].get("last_error"),
            "power_last_error": status["power"].get("last_error"),
            "fire_last_error": status["fire"].get("last_error"),
            "weather_last_error": status["weather"].get("last_error"),
            "storm_last_error": status["storm"].get("last_error"),
            "roads_last_error": status["roads"].get("last_error"),
            "pager_last_error": status["pager"].get("last_error"),
            "fdr_last_error": status["fdr"].get("last_error"),
            "intel_last_error": status["intel"].get("last_error"),
        }
        try:
            from app.watchdog import supervisor
            payload["watchdog"] = {"alive": supervisor.is_alive(),
                                   **supervisor.state}
        except Exception:
            payload["watchdog"] = {"alive": False}
        return flask.jsonify(payload), (200 if db_ok else 503)


def _register_cpu_profile(app):
    """Admin-only: `/admin/cpu?seconds=N` samples every thread for N seconds
    (default 10, max 30) and returns which ones are using CPU and in what code
    — the answer to "the host says python is pegged at 100%"."""
    @app.server.route("/admin/cpu")
    def cpu_profile_route():
        if not auth.is_admin():
            return flask.Response("Admin login required.", status=403,
                                  mimetype="text/plain")
        from app import cpu_profile
        try:
            seconds = float(flask.request.args.get("seconds", 10))
        except ValueError:
            seconds = 10
        return flask.Response(cpu_profile.profile(seconds),
                              mimetype="text/plain")


def create_app(autostart=False):
    setup_logging()
    database.init_db()

    # Load bundled reference data (flood levels) if the table is empty, so a
    # fresh deployment classifies flooding without a manual import.
    from app import importer
    importer.ensure_flood_levels_seed()
    importer.ensure_lfg_impacts_seed()
    importer.ensure_gauge_coords_seed()

    app = Dash(
        __name__,
        suppress_callback_exceptions=True,
        title="Watchdesk",
        assets_folder=os.path.join(BUNDLE_DIR, "assets"),
    )
    # Dash auto-discovers assets/favicon.ico (raster, every browser) and emits
    # it via {%favicon%}. Append the brand SVG after it so modern browsers pick
    # the vector and stay crisp on high-DPI screens. Patching the default index
    # rather than replacing it keeps whatever Dash's template does next.
    app.index_string = app.index_string.replace(
        "{%favicon%}",
        '{%favicon%}\n        <link rel="icon" type="image/svg+xml" '
        f'href="{get_asset_url("watchdesk-favicon.svg")}">')
    # The map icon set, inlined ahead of the asset scripts so
    # assets/map_icons.js can register it on every map (app/map_icons.py).
    from app import map_icons
    app.index_string = app.index_string.replace(
        "{%config%}",
        "<script>window.WD_MAP_ICONS=%s;</script>\n            {%%config%%}"
        % map_icons.catalogue_json().replace("</", "<\\/"))

    app.layout = _shell_layout()

    # Secret key for the admin session cookie. Prefer a stable key from the
    # environment so sessions survive restarts; otherwise generate an ephemeral
    # one (admins just re-log-in after a restart).
    app.server.secret_key = os.environ.get("UM_SECRET_KEY") or secrets.token_hex(32)

    _register_health(app)
    _register_cpu_profile(app)

    # Read-only spatial API (GeoJSON) for external mapping clients — God's Eye
    # View consumes it. A plain Flask route like /health, so it sits outside the
    # Dash page router and its admin gating. There is no write path here: every
    # route is a GET that only reads.
    from app import api_intel
    api_intel.register(app)

    @app.callback(Output("main-nav", "children"),
                  Output("console-nav", "children"),
                  Input("url", "pathname"))
    def render_nav(pathname):
        items = [(path, label) for path, label, _ in PUBLIC_PAGES]
        if auth.is_admin():
            items += [(path, label) for path, label, _ in ADMIN_PAGES]
        else:
            items.append(("/admin", "Admin"))
        sidebar = [dcc.Link(label, href=path, className="nav-link",
                            id=f"nav-{label}") for path, label in items]
        return sidebar, shell.render_console_nav(items, pathname)

    @app.callback(Output("page-content", "children"),
                  Input("url", "pathname"),
                  Input("display-layout", "value"))
    def route(pathname, layout):
        from dash import ctx, no_update

        from app import analytics
        if ctx.triggered_id == "display-layout":
            # Switching layout only changes what "/" renders; re-rendering any
            # other page would throw away its filters for nothing, and it is
            # not a page view.
            if pathname != "/":
                return no_update
        else:
            analytics.record_view(pathname, is_admin=auth.is_admin())
        if pathname == "/" and layout == shell.LAYOUT_CONSOLE:
            return overview.console_layout()
        # Dynamic station detail pages: /flood/station/<station_key>
        if pathname and pathname.startswith("/flood/station/"):
            return station.layout(station.key_from_path(pathname))
        # Intel Tool's Operational Summary builder (behind the Intel gate).
        if pathname == opsum_page.PATH:
            return opsum_page.layout()
        if pathname == fdr_page.PATH:
            return fdr_page.layout()
        # Fire wall test run: simulated fires, admins only (see app/fire_demo.py).
        if pathname == shell.FIRE_WALL_TEST_PATH:
            return (fire_wall.layout(test=True) if auth.is_admin()
                    else fire_wall.test_locked())
        # Storm wall test run: a simulated storm, admins only (app/storm_demo.py).
        if pathname == shell.STORM_WALL_TEST_PATH:
            return (storm_wall.layout(test=True) if auth.is_admin()
                    else storm_wall.test_locked())
        # The map key (every icon/line/area the maps draw); linked from the maps.
        if pathname == map_key.PATH:
            return map_key.layout()
        # Warning detail/history pages: /weather/warning/<id>
        if pathname and pathname.startswith(weather.WARNING_PATH):
            return weather.warning_detail_layout(weather.warning_id_from_path(pathname))
        for path, _, module in ALL_PAGES:
            if pathname == path:
                if path in RESTRICTED and not auth.is_admin():
                    return _login_required_panel()
                return module.layout()
        return html.Div([html.H2("Not found"),
                         html.P(f"No page at {pathname}.")])

    @app.callback(
        Output("theme-store", "data"),
        Input("theme-toggle", "n_clicks"),
        State("theme-store", "data"),
        prevent_initial_call=True)
    def toggle_theme(_, dark):
        return not dark

    @app.callback(Output("app-root", "className"),
                  Input("theme-store", "data"),
                  Input("display-layout", "value"),
                  Input("display-scheme", "value"),
                  Input("url", "pathname"))
    def apply_theme(dark, layout, scheme, pathname):
        return shell.root_class(dark, layout, scheme, pathname, desktop=DESKTOP)

    for _, _, module in ALL_PAGES:
        module.register_callbacks(app)
    station.register_callbacks(app)
    opsum_page.register_callbacks(app)
    fdr_page.register_callbacks(app)

    from app import ticker
    ticker.register_callbacks(app)
    feedback_ui.register_callbacks(app)
    sound_alerts.register_callbacks(app)
    shell.register_callbacks(app)

    if autostart:
        from app.collector import manager
        manager.autostart()
        # Watchdog + threshold alerting for the always-on deployment: restarts
        # stalled collectors and sends webhook notifications on state changes.
        from app.watchdog import supervisor
        supervisor.ensure_started()

    return app
