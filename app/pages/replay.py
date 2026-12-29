# Passive Monitor — Copyright (c) 2026 SirTophamMatt. All rights reserved.
"""Event Replay (public, read-only): how did the situation develop?

Pick an event tag, drag a timestamp, and see the map, the KPIs and the
Intelligence Feed as they stood at that moment. Built for after-action review,
training and event reconstruction.

Two things this page is careful about:

* **It never fetches.** Every frame comes from stored data (`app.replay`), so
  scrubbing or playing back cannot put load on BoM or VicEmergency, and a
  replay of last month is not quietly coloured by today's feed.
* **It never overstates what it can rebuild.** Per-entity incident/road/power
  state only exists from the day the change journal started; the coverage
  banner says so for the selected event rather than letting a partial
  reconstruction pass as a complete one.

The map is drawn by the *same* renderers as the live Unified Map
(`unified.map_figure` with a historical `source`), so the two can never drift
apart visually.
"""
import logging
from datetime import timedelta
from urllib.parse import parse_qs

import flask
from dash import ALL, Input, Output, State, ctx, dcc, html

from app import replay as replay_data
from app import replay_export
from app import ui
from app.pages import fire as fire_page
from app.pages import unified

log = logging.getLogger(__name__)

# Slider granularity. Five minutes is finer than any collector's cadence, so
# nothing is skipped, without giving the slider tens of thousands of stops.
STEP_MINUTES = 5
# One UI tick per second represents this many minutes of event time at 1x.
PLAY_MINUTES_PER_TICK = 5
TICK_MS = 1000
SPEEDS = [1, 2, 4]

# Opening zoom for a significant event: its fire and the towns around it.
INCIDENT_ZOOM = 10

SEVERITY_COLOUR = {3: "#d62728", 2: "#ff7f0e", 1: "#e6c700", 0: "#5b8def"}

# The whole event as one self-contained HTML player (`app.replay_export`):
# opened in a tab it plays entirely in the browser, downloaded it plays from
# a laptop with no server.
EXPORT_ROUTE = "/replay/export"


# The unified map's layers, with its "Fire & warnings" split in two, plus burn
# areas, which the live map does not offer.
LAYER_OPTIONS = [
    {"label": unified._layer_label("wd-warn-watchact-other", "Warnings"),
     "value": "warnings"},
    {"label": unified._layer_label("wd-inc-fire", "Fires & incidents"),
     "value": "fire"},
    {"label": html.Span([" ", html.Span("■", style={
        "color": fire_page.BURN_COLOUR, "fontSize": "17px", "lineHeight": 1,
        "margin": "0 6px 0 3px"}), "Burn areas"]), "value": "burn"},
] + unified.LAYER_OPTIONS[1:]
DEFAULT_LAYERS = unified.DEFAULT_LAYERS + ["warnings", "burn"]


def split_warnings(layers, source):
    """(map layers, source) with VicEmergency warnings and incidents switched
    separately. The map draws both from its one "fire" layer."""
    warnings, incidents = "warnings" in layers, "fire" in layers

    def filtered(key):
        df = source(key)
        if key != "fire" or warnings == incidents or df is None or df.empty:
            return df
        is_warning = df.apply(fire_page._kind, axis=1).isin(fire_page.WARNING_KINDS)
        return df[is_warning == warnings]
    on = [k for k in layers if k not in ("warnings", "fire")]
    return on + (["fire"] if warnings or incidents else []), filtered


def layout():
    return html.Div([
        html.H2("Event Replay"),
        html.Div([
            html.Div([
                html.H4("Event"),
                dcc.Dropdown(id="replay-event", className="dropdown",
                             placeholder="Select a tagged event…",
                             options=[{"label": label, "value": value}
                                      for label, value in
                                      replay_data.event_options()]),
                dcc.Link("Replay one incident: mark it on the Incidents page",
                         href="/incidents", className="map-key-link"),
                html.Div(id="replay-event-meta", className="muted",
                         style={"marginTop": "8px", "fontSize": "12px"}),
            ], className="panel link-filters"),
            html.Div([
                html.H4("Layers"),
                dcc.Checklist(id="replay-layers", options=LAYER_OPTIONS,
                              value=DEFAULT_LAYERS,
                              labelStyle={"display": "block"}),
            ], className="panel"),
        ], className="panel-row"),

        html.Div([
            html.Div([
                html.Strong("Fast player / debrief file"),
                html.Div("The whole event in one file that plays in the browser — "
                         "smooth scrubbing, up to 3 hours per second, flood graphs "
                         "for every river in flood, weather-related roads only. "
                         "Download it to play offline in a debrief.",
                         className="muted", style={"fontSize": "12px"}),
            ], style={"flex": "1 1 320px"}),
            html.A("Open fast player", id="replay-open-player", href="#",
                   target="_blank", className="btn",
                   style={"marginRight": "6px", "pointerEvents": "none",
                          "opacity": 0.5}),
            html.A("Download replay (.html)", id="replay-download", href="#",
                   className="btn",
                   style={"pointerEvents": "none", "opacity": 0.5}),
        ], className="panel", style={"display": "flex", "gap": "8px",
                                     "alignItems": "center", "flexWrap": "wrap",
                                     "marginTop": "10px"}),

        html.Div(id="replay-coverage", className="muted",
                 style={"margin": "10px 0", "fontSize": "12px",
                        "fontStyle": "italic"}),

        html.Div([
            html.Div([
                html.Div(id="replay-selected-time",
                         style={"fontSize": "22px", "fontWeight": "600"}),
                html.Div(id="replay-position", className="muted",
                         style={"fontSize": "12px"}),
            ], style={"minWidth": "220px"}),
            html.Div([
                html.Button("◀ 15m", id="replay-back", n_clicks=0,
                            className="btn", style={"marginRight": "6px"}),
                html.Button("▶ Play", id="replay-play", n_clicks=0,
                            className="btn", style={"marginRight": "6px"}),
                html.Button("Pause", id="replay-pause", n_clicks=0,
                            className="btn", style={"marginRight": "6px"}),
                html.Button("15m ▶", id="replay-forward", n_clicks=0,
                            className="btn", style={"marginRight": "14px"}),
                dcc.RadioItems(id="replay-speed",
                               options=[{"label": " %dx" % s, "value": s}
                                        for s in SPEEDS],
                               value=1, inline=True,
                               labelStyle={"marginRight": "10px"}),
            ], style={"display": "flex", "alignItems": "center",
                      "flexWrap": "wrap"}),
        ], style={"display": "flex", "gap": "24px", "alignItems": "center",
                  "flexWrap": "wrap", "margin": "6px 0"}),

        dcc.Slider(id="replay-slider", min=0, max=1, step=STEP_MINUTES, value=0,
                   marks={}, tooltip={"placement": "bottom"},
                   updatemode="drag"),

        # Disabled unless playing, so an idle page does no work at all.
        dcc.Interval(id="replay-tick", interval=TICK_MS, disabled=True),
        dcc.Store(id="replay-playing", data=False),

        html.Div(id="replay-kpis", className="kpi-row",
                 style={"marginTop": "12px"}),

        html.Div([
            html.Div(dcc.Graph(id="replay-map", style={"height": "70vh"},
                               config=ui.MAP_CONFIG),
                     className="graph-card", style={"flex": "3 1 640px"}),
            html.Div([
                html.H4("Intelligence timeline", style={"marginTop": 0}),
                html.Div("Click an entry to jump the replay to that moment.",
                         className="muted", style={"fontSize": "12px"}),
                html.Div(id="replay-timeline",
                         style={"maxHeight": "62vh", "overflowY": "auto",
                                "marginTop": "8px"}),
            ], className="panel", style={"flex": "1 1 320px"}),
        ], style={"display": "flex", "gap": "12px", "flexWrap": "wrap",
                  "marginTop": "12px"}),
    ])


def _marks(window):
    """~8 readable marks across the event, whatever its length."""
    total = int(window["duration"].total_seconds() // 60)
    if total <= 0:
        return {0: window["start"].strftime("%H:%M")}
    count = 8
    step = max(STEP_MINUTES, (total // count // STEP_MINUTES or 1) * STEP_MINUTES)
    long_event = window["duration"] > timedelta(days=1)
    marks = {}
    offset = 0
    while offset <= total:
        when = window["start"] + timedelta(minutes=offset)
        marks[offset] = when.strftime("%d %b" if long_event else "%H:%M")
        offset += step
    marks[total] = (window["start"] + timedelta(minutes=total)).strftime(
        "%d %b" if long_event else "%H:%M")
    return marks


def _timeline(entries, selected):
    """The Intelligence Feed as the event's narrative spine."""
    if not entries:
        return html.Div("No intelligence events recorded in this period.",
                        className="muted")
    rows = []
    for index, entry in enumerate(entries):
        ts = entry["ts"]
        is_near = ts is not None and abs((ts - selected).total_seconds()) <= 300
        rows.append(html.Button([
            html.Div([
                html.Span(ts.strftime("%d %b %H:%M") if ts else "—",
                          style={"fontWeight": "600"}),
                html.Span(entry["severity_label"], className="feed-badge",
                          style={"background": SEVERITY_COLOUR.get(entry["severity"]),
                                 "marginLeft": "8px"}),
            ]),
            html.Div(entry["headline"], style={"fontSize": "12px"}),
        ],
            id={"type": "replay-seek", "index": index},
            n_clicks=0,
            className="replay-seek" + (" replay-seek-active" if is_near else ""),
        ))
    return html.Div(rows)


def _export_links(tag_id):
    """(open href, download href, style) for the export buttons."""
    if not tag_id:
        off = {"pointerEvents": "none", "opacity": 0.5}
        return "#", "#", {"marginRight": "6px", **off}, off
    base = "%s/%s" % (EXPORT_ROUTE, int(tag_id))
    return base, base + "?download=1", {"marginRight": "6px"}, {}


def _event_from_search(search):
    """The event id in '?event=12' (the Incidents page's Replay link), or None."""
    value = parse_qs((search or "").lstrip("?")).get("event", [""])[0]
    return int(value) if value.isdecimal() and value.isascii() else None


def _view(window):
    """Where the map opens: on the incident for a significant event, else the
    whole state."""
    if not window["focus"]:
        return {"uirevision": "replay-map"}
    lat, lon = window["focus"]
    return {"center": {"lat": lat, "lon": lon}, "zoom": INCIDENT_ZOOM,
            "uirevision": "replay-map-%s" % window["id"]}


def _focus_key(window):
    """assets/graph_calm.js moves the map when this changes and otherwise keeps
    the viewer's own pan and zoom: so choosing another event moves it, and
    playing one never does."""
    return "incident-%s" % window["id"] if window["focus"] else "state"


def file_response(export, tag_id, what):
    """An event's self-contained .html, opened or (?download=1) saved. Shared
    with the Event Timeline. `export(tag_id)` gives (filename, html) or None."""
    try:
        result = export(tag_id)
    except Exception:
        log.exception("%s export failed for event %s", what, tag_id)
        return flask.Response("%s export failed — see the server log." % what,
                              status=500, mimetype="text/plain")
    if result is None:
        return flask.Response("Event not found.", status=404, mimetype="text/plain")
    name, body = result
    resp = flask.Response(body, mimetype="text/html")
    if flask.request.args.get("download"):
        resp.headers["Content-Disposition"] = 'attachment; filename="%s"' % name
    resp.headers["Cache-Control"] = "private, max-age=300"
    return resp


def register_callbacks(app):
    @app.server.route("%s/<int:tag_id>" % EXPORT_ROUTE)
    def replay_export_file(tag_id):
        return file_response(replay_export.export, tag_id, "Replay")

    @app.server.route("%s/diagnose/<int:tag_id>" % EXPORT_ROUTE)
    def replay_export_diagnose(tag_id):
        from app import auth
        if not auth.is_admin():
            return flask.Response("Admin login required.", status=403,
                                  mimetype="text/plain")
        return flask.Response(
            replay_export.diagnose(tag_id, flask.request.args.get("at")),
            mimetype="text/plain")

    @app.callback(
        Output("replay-event", "value"),
        Input("url", "search"),
        State("url", "pathname"))
    def open_linked_event(search, pathname):
        from dash import no_update
        event = _event_from_search(search) if pathname == "/replay" else None
        return no_update if event is None else event

    @app.callback(
        Output("replay-open-player", "href"),
        Output("replay-download", "href"),
        Output("replay-open-player", "style"),
        Output("replay-download", "style"),
        Input("replay-event", "value"))
    def export_links(tag_id):
        return _export_links(tag_id)

    @app.callback(
        Output("replay-slider", "min"),
        Output("replay-slider", "max"),
        Output("replay-slider", "marks"),
        Output("replay-slider", "value"),
        Output("replay-event-meta", "children"),
        Output("replay-coverage", "children"),
        Output("replay-playing", "data", allow_duplicate=True),
        Input("replay-event", "value"),
        prevent_initial_call="initial_duplicate")
    def choose_event(tag_id):
        if not tag_id:
            return (0, 1, {}, 0, "Select an event to replay.",
                    "", False)
        window = replay_data.event_window(tag_id)
        if not window:
            return 0, 1, {}, 0, "Event not found.", "", False
        total = int(window["duration"].total_seconds() // 60)
        meta = html.Div([
            html.Div(window["name"], style={"fontWeight": "600",
                                            "fontSize": "14px"}),
            html.Div("Start: %s" % window["start"].strftime("%d %b %Y %H:%M")),
            html.Div("End: %s%s" % (
                window["end"].strftime("%d %b %Y %H:%M"),
                "  (ongoing — replays to now)" if window["ongoing"] else "")),
            html.Div("Duration: %s"
                     % replay_data.format_duration(window["duration"])),
        ])
        # Selecting a new event always stops playback: leaving it running would
        # start scrubbing through an event nobody asked to watch.
        return (0, max(total, 1), _marks(window), 0, meta,
                replay_data.coverage_note(window["start"]), False)

    @app.callback(
        Output("replay-playing", "data"),
        Output("replay-tick", "disabled"),
        Input("replay-play", "n_clicks"),
        Input("replay-pause", "n_clicks"),
        Input("replay-slider", "value"),
        State("replay-slider", "max"),
        State("replay-playing", "data"),
        prevent_initial_call=True)
    def toggle_play(_play, _pause, value, maximum, playing):
        trigger = ctx.triggered_id
        if trigger == "replay-play":
            # Replaying from the very end would sit there doing nothing.
            playing = not (value is not None and maximum and value >= maximum)
        elif trigger == "replay-pause":
            playing = False
        elif value is not None and maximum and value >= maximum:
            playing = False        # auto-pause at the end of the event
        return bool(playing), not bool(playing)

    @app.callback(
        Output("replay-slider", "value", allow_duplicate=True),
        Input("replay-tick", "n_intervals"),
        Input("replay-back", "n_clicks"),
        Input("replay-forward", "n_clicks"),
        State("replay-slider", "value"),
        State("replay-slider", "max"),
        State("replay-speed", "value"),
        prevent_initial_call=True)
    def advance(_tick, _back, _forward, value, maximum, speed):
        value = value or 0
        maximum = maximum or 0
        trigger = ctx.triggered_id
        if trigger == "replay-back":
            step = -15
        elif trigger == "replay-forward":
            step = 15
        else:
            step = PLAY_MINUTES_PER_TICK * int(speed or 1)
        return max(0, min(maximum, value + step))

    @app.callback(
        Output("replay-slider", "value", allow_duplicate=True),
        Input({"type": "replay-seek", "index": ALL}, "n_clicks"),
        State("replay-event", "value"),
        prevent_initial_call=True)
    def seek_to_event(clicks, tag_id):
        from dash import no_update

        if not tag_id or not clicks or not any(clicks):
            return no_update
        trigger = ctx.triggered_id
        if not trigger:
            return no_update
        window = replay_data.event_window(tag_id)
        if not window:
            return no_update
        entries = replay_data.timeline(window["start"], window["end"])
        index = trigger["index"]
        if index >= len(entries):
            return no_update
        ts = entries[index]["ts"]
        if ts is None:
            return no_update
        offset = int((ts - window["start"]).total_seconds() // 60)
        total = int(window["duration"].total_seconds() // 60)
        return max(0, min(total, offset))

    @app.callback(
        Output("replay-selected-time", "children"),
        Output("replay-position", "children"),
        Output("replay-kpis", "children"),
        Output("replay-map", "figure"),
        Output("replay-timeline", "children"),
        Input("replay-slider", "value"),
        Input("replay-event", "value"),
        Input("replay-layers", "value"),
        Input("theme-store", "data"))
    def render(offset, tag_id, layers, dark):
        dark = bool(dark)
        layers = layers if layers is not None else DEFAULT_LAYERS
        if not tag_id:
            empty = unified.map_figure([], dark, source=lambda _k: None,
                                       uirevision="replay-map")
            return ("—", "Select an event to begin.", [], empty,
                    html.Div("No event selected.", className="muted"))

        window = replay_data.event_window(tag_id)
        if not window:
            empty = unified.map_figure([], dark, source=lambda _k: None,
                                       uirevision="replay-map")
            return ("—", "Event not found.", [], empty, html.Div())

        selected = window["start"] + timedelta(minutes=int(offset or 0))
        selected = min(selected, window["end"])

        kpis = [ui.kpi_card(k["label"], k["value"])
                for k in replay_data.historical_kpis(selected)]
        on, source = split_warnings(layers, replay_data.frame_source(selected))
        figure = unified.map_figure(on, dark, source=source, **_view(window))
        # A legend click lasted only until the next step and left the areas
        # drawn; the Layers checkboxes hold.
        figure.update_layout(legend=dict(itemclick=False, itemdoubleclick=False),
                             meta={"wdFocus": _focus_key(window)})
        entries = replay_data.timeline(window["start"], window["end"])
        position = "%s into the event · %s of %s" % (
            replay_data.format_duration(selected - window["start"]),
            selected.strftime("%d %b"),
            replay_data.format_duration(window["duration"]))
        return (selected.strftime("%d %b %Y  %H:%M"), position, kpis, figure,
                _timeline(entries, selected))
