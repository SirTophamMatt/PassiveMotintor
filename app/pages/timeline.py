# Passive Monitor — Copyright (c) 2026 SirTophamMatt. All rights reserved.
"""Event Timeline (public, read-only): what led to what in one event.

Every source of a tagged event as a lane over the same hours, with a marker the
viewer moves (slider, a click on the chart, or a change in the list) and the
figures as they stood at that moment. Model: `app.event_timeline`.
"""
import logging
import re
from datetime import timedelta

import plotly.graph_objects as go
from dash import ALL, Input, Output, Patch, State, ctx, dcc, html, no_update
from plotly.subplots import make_subplots

from app import event_timeline as model
from app import intel_feed, replay as replay_data, ui
from app.pages import fire as fire_page
from app.pages import replay as replay_page

log = logging.getLogger(__name__)

PATH = "/timeline"
REFRESH_MS = 120_000
LIST_LIMIT = 12

LANES = [("bom", "BoM warnings"), ("warnings", "Community warnings"),
         ("rain", "Rain"), ("gauges", "River gauges"), ("fires", "Active fires"),
         ("ses", "SES requests"), ("roads", "Road closures"),
         ("changes", "What changed")]
SERIES = "#4e8fd9"        # reads on both themes; never a warning colour
BOM = "#7d8ba0"
CLASS_NAMES = {1: "Minor", 2: "Moderate", 3: "Major"}
CLASS_COLOURS = {1: "#e6c700", 2: "#ff7f0e", 3: "#d62728"}
ROW_PX, COLUMN_PX, MARKER_PX, GAP_PX = 24, 84, 34, 40
MARGIN_L, MARGIN_R = 210, 24
MIN = 60_000              # ms in a minute


def layout():
    return html.Div([
        html.H2("Event Timeline"),
        html.Div([
            html.Div([
                html.H4("Event"),
                dcc.Dropdown(id="tl-event", className="dropdown",
                             placeholder="Select a tagged event…",
                             options=[{"label": label, "value": value} for label, value
                                      in replay_data.event_options()]),
                html.Div(id="tl-meta", className="muted",
                         style={"marginTop": "8px", "fontSize": "12px"}),
            ], className="panel link-filters"),
            html.Div([
                html.H4("Lanes"),
                dcc.Checklist(id="tl-lanes",
                              options=[{"label": " " + n, "value": k} for k, n in LANES],
                              value=[k for k, _ in LANES], persistence=True,
                              persistence_type="local", className="tl-lanes"),
            ], className="panel"),
        ], className="panel-row"),
        # Chart and slider scroll sideways together on a phone; the slider is
        # inset by the chart's own margins, so its handle sits under the marker.
        html.Div(html.Div([
            dcc.Graph(id="tl-graph", figure=_empty(True, "Select an event to begin."),
                      config={"displaylogo": False, "displayModeBar": "hover"}),
            html.Div(dcc.Slider(id="tl-slider", min=0, max=1,
                                step=replay_page.STEP_MINUTES, value=0, marks=None,
                                updatemode="mouseup"),
                     className="tl-slider",
                     style={"padding": "0 %dpx 0 %dpx" % (MARGIN_R, MARGIN_L)}),
        ], className="tl-chart"), className="graph-card tl-scroll"),
        html.Div([
            html.H3(id="tl-when", style={"margin": "0"}),
            html.A("See this event on the map", id="tl-replay", href="/replay",
                   className="map-key-link"),
        ], className="tl-head"),
        html.Div(id="tl-kpis", className="kpi-row tl-kpis"),
        html.Div([
            html.H4("Latest changes up to this moment", style={"marginTop": 0}),
            html.Div(id="tl-changes"),
        ], className="panel"),
        dcc.Interval(id="tl-tick", interval=REFRESH_MS),
    ])


# --------------------------------------------------------------------------- #
# Figure
# --------------------------------------------------------------------------- #
def _empty(dark, text):
    fig = ui.apply_theme(go.Figure(), dark)
    fig.update_layout(height=260)
    fig.update_xaxes(visible=False)
    fig.update_yaxes(visible=False)
    fig.add_annotation(text=text, showarrow=False, x=0.5, y=0.5,
                       xref="paper", yref="paper", font_size=14)
    return fig


def _short(text, n=30):
    # Feed text goes into Plotly labels, which render tags: drop the brackets.
    text = re.sub(r"[<>]", "", str(text)).strip()
    return text if len(text) <= n else text[:n - 1].rstrip() + "…"


def _shown(m, key):
    """(rows drawn, rows left out) for the lanes with one row per thing."""
    cap = {"bom": model.MAX_BOM, "warnings": model.MAX_WARNINGS,
           "gauges": model.MAX_GAUGES}[key]
    return m[key][:cap], max(0, len(m[key]) - cap)


def _per(bucket):
    return {60: "hour", 1440: "day"}.get(bucket, "%d hours" % (bucket // 60))


def _title(m, key):
    per = _per(m["bucket"])
    title = {
        "bom": "BoM warnings <i>(a tick is a reissue)</i>",
        "warnings": "Community warnings, by level",
        "rain": "Rain, mm per %s at the wettest station" % per,
        "gauges": "River gauges that reached Minor",
        "fires": "Active fires, statewide",
        "ses": "SES requests per %s, statewide" % per,
        "roads": "Road closures open <i>(flooding, weather, trees)</i>",
        "changes": "What changed <i>(major and critical feed entries)</i>",
    }[key]
    if key in ("bom", "warnings", "gauges"):
        more = _shown(m, key)[1]
        if more:
            title += " · %d more not shown" % more
    return title


def _has_data(m, key):
    if key == "fires":
        return bool(m["recorded"])
    if key == "rain":
        return any(r[1] is not None for r in m["rain"])
    if key == "roads":
        return any(n for _, n in m["roads"])
    if key == "changes":
        return any(c["sev"] >= intel_feed.MAJOR for c in m["changes"])
    return bool(m[key])


def figure(m, lanes, dark, minute):
    keys = [k for k, _ in LANES if k in (lanes or [])]
    if not keys:
        return _empty(dark, "No lanes selected.")
    heights = [ROW_PX * max(len(_shown(m, k)[0]), 1) + 8 if k in ("bom", "warnings", "gauges")
               else MARKER_PX if k == "changes" or not _has_data(m, k) else COLUMN_PX
               for k in keys]
    plot = sum(heights) + GAP_PX * (len(keys) - 1)
    fig = make_subplots(rows=len(keys), cols=1, shared_xaxes=True,
                        row_heights=heights,
                        vertical_spacing=GAP_PX / plot if len(keys) > 1 else 0,
                        subplot_titles=[_title(m, k) for k in keys])
    fig.update_annotations(x=0, xanchor="left", font_size=13)

    def at(t):
        return m["start"] + timedelta(minutes=t)

    def when(t):
        return at(t).strftime("%a %d %b %H:%M")

    def bars(row, spans, colour, name=None):
        """spans: [(y, t0, t1, hover)]; a click seeks to the bar's start."""
        fig.add_trace(go.Bar(
            orientation="h", y=[s[0] for s in spans], base=[at(s[1]) for s in spans],
            x=[(s[2] - s[1]) * MIN for s in spans], width=0.72,
            marker=dict(color=colour, line_width=0), showlegend=False,
            customdata=[s[1] for s in spans],
            hovertext=["%s<br>%s to %s" % (s[3], when(s[1]), when(s[2])) for s in spans],
            hoverinfo="text", textposition="inside",
            # Plotly shrinks a label to fit; one that would be unreadable is left
            # to the hover (about 1,000 px of plot, 7 px a letter).
            text=[name if name and (s[2] - s[1]) / m["minutes"] * 1000 > 7 * len(name)
                  else "" for s in spans],
            insidetextanchor="start", textangle=0,
            textfont=dict(size=11, color="#ffffff" if colour == CLASS_COLOURS[3]
                          else "#111111")), row=row, col=1)

    def rows_axis(row, names):
        fig.update_yaxes(tickmode="array", tickvals=list(range(len(names))),
                         ticktext=[_short(n) for n in names], showgrid=False,
                         range=[len(names) - 0.5, -0.5], row=row, col=1)

    def scale(row, values):
        top = max([v for v in values if v is not None] or [0])
        fig.update_yaxes(range=[0, max(top, 1) * 1.08], row=row, col=1)

    def columns(row, buckets, unit):
        """buckets: [(t, value, extra)]"""
        scale(row, [b[1] for b in buckets])
        half = m["bucket"] / 2
        fig.add_trace(go.Bar(
            x=[at(b[0] + half) for b in buckets], y=[b[1] for b in buckets],
            width=m["bucket"] * MIN * 0.86, marker=dict(color=SERIES, line_width=0),
            showlegend=False, customdata=[b[0] for b in buckets],
            hovertext=["%s: %s %s%s" % (when(b[0]), b[1], unit, b[2]) for b in buckets],
            hoverinfo="text"), row=row, col=1)

    for row, key in enumerate(keys, 1):
        if not _has_data(m, key):
            fig.update_yaxes(visible=False, range=[0, 1], row=row, col=1)
            fig.add_trace(go.Scatter(x=[at(m["minutes"] / 2)], y=[0.5], mode="text",
                                     text=["None recorded"], showlegend=False,
                                     hoverinfo="skip"), row=row, col=1)
        elif key == "bom":
            shown, _ = _shown(m, key)
            bars(row, [(i, a, b, _short(w["title"], 90)) for i, w in enumerate(shown)
                       for a, b, _v in w["spans"]], BOM)
            ticks = [(i, t) for i, w in enumerate(shown) for t in w["reissues"]]
            fig.add_trace(go.Scatter(
                x=[at(t) for _, t in ticks], y=[i for i, _ in ticks], mode="markers",
                marker=dict(symbol="line-ns", size=10,
                            line=dict(width=2, color="#ffffff")),
                customdata=[t for _, t in ticks], showlegend=False,
                hovertext=["Reissued %s" % when(t) for _, t in ticks],
                hoverinfo="text"), row=row, col=1)
            rows_axis(row, [w["title"] for w in shown])
        elif key == "warnings":
            shown, _ = _shown(m, key)
            for level in fire_page.WARNING_KINDS:
                spans = [(i, a, b, "%s: %s" % (level, _short(w["title"], 90)))
                         for i, w in enumerate(shown)
                         for a, b, v in w["spans"] if v == level]
                if spans:
                    bars(row, spans, fire_page.KIND_COLOURS[level], level)
            rows_axis(row, [w["title"] for w in shown])
        elif key == "gauges":
            shown, _ = _shown(m, key)
            for cls, name in CLASS_NAMES.items():
                spans = [(i, a, b, "%s: %s (peak %.2f m, %s)" % (
                              _short(g["name"], 90), name, g["peak"], when(g["peak_t"])))
                         for i, g in enumerate(shown)
                         for a, b, v in g["spans"] if v == cls]
                if spans:
                    bars(row, spans, CLASS_COLOURS[cls], name)
            rows_axis(row, [g["name"] for g in shown])
        elif key == "rain":
            columns(row, [(t, mm, " at %s" % _short(name)) for t, mm, name in m["rain"]
                          if mm is not None], "mm")
        elif key == "ses":
            counts = [0] * ((m["minutes"] - 1) // m["bucket"] + 1)
            for t in m["ses"]:
                counts[min(max(t, 0) // m["bucket"], len(counts) - 1)] += 1
            columns(row, [(i * m["bucket"], n, "") for i, n in enumerate(counts)], "requests")
        elif key == "roads":
            steps = m["roads"] + [[m["minutes"], m["roads"][-1][1]]]
            scale(row, [n for _, n in steps])
            _line(fig, row, steps, at, when, "closures open", step=True)
        elif key == "fires":
            fires = _with_gaps(m["recorded"])
            scale(row, [n for _, n in fires])
            _line(fig, row, fires, at, when, "active fires")
        elif key == "changes":
            entries = [c for c in m["changes"] if c["sev"] >= intel_feed.MAJOR]
            fig.add_trace(go.Scatter(
                x=[at(c["t"]) for c in entries], y=[0.5] * len(entries), mode="markers",
                marker=dict(size=11, color=[replay_page.SEVERITY_COLOUR.get(c["sev"])
                                            for c in entries]),
                customdata=[c["t"] for c in entries], showlegend=False,
                hovertext=["%s<br>%s" % (when(c["t"]), _short(c["h"], 120))
                           for c in entries], hoverinfo="text"), row=row, col=1)
            fig.update_yaxes(visible=False, range=[0, 1], row=row, col=1)

    ui.apply_theme(fig, dark)
    grid = "rgba(255,255,255,0.09)" if dark else "rgba(0,0,0,0.09)"
    fig.update_yaxes(gridcolor=grid, zeroline=False, fixedrange=True, nticks=4)
    fig.update_xaxes(range=[m["start"], m["end"]], type="date", gridcolor=grid,
                     tickformat="%H:%M\n%a %d %b", showticklabels=False)
    fig.update_xaxes(showticklabels=True, row=len(keys), col=1)
    fig.update_xaxes(showticklabels=True, side="top", row=1, col=1)
    # The first lane's title sits above the top time axis.
    fig.layout.annotations[0].update(yshift=40)
    fig.update_layout(
        barmode="overlay", height=plot + 128, dragmode="zoom",
        margin=dict(l=MARGIN_L, r=MARGIN_R, t=84, b=44),
        # Lanes in the key: a zoom kept per axis would land on another lane.
        uirevision="timeline-%s-%s" % (m["id"], "-".join(keys)),
        font_size=12, shapes=[_marker(at(minute), dark)])
    return fig


def _marker(when, dark):
    return dict(type="line", xref="x", yref="paper", x0=when, x1=when, y0=0, y1=1,
                line=dict(width=2, color="#ffffff" if dark else "#1b1f24"))


def _line(fig, row, points, at, when, unit, step=False):
    fig.add_trace(go.Scatter(
        x=[at(p[0]) for p in points], y=[p[1] for p in points], mode="lines",
        line=dict(color=SERIES, width=2, shape="hv" if step else "linear"),
        fill="tozeroy", fillcolor="rgba(78,143,217,0.18)", showlegend=False,
        customdata=[p[0] for p in points],
        hovertext=["%s: %s %s" % (when(p[0]), p[1], unit) for p in points],
        hoverinfo="text"), row=row, col=1)


def _with_gaps(recorded, max_points=1500):
    """[t, fires] inside the event, broken where the collector wasn't running."""
    rows = [r for r in recorded if r[0] >= 0]
    step = max(1, len(rows) // max_points)
    out, last = [], None
    for i, r in enumerate(rows):
        gap = last is not None and r[0] - last > model.RECORDED_STALE
        if gap:
            out.append([last + 1, None])
        if gap or i % step == 0 or i == len(rows) - 1:
            out.append([r[0], r[2]])
        last = r[0]
    return out


# --------------------------------------------------------------------------- #
# The moment
# --------------------------------------------------------------------------- #
def _cards(k):
    """One card per figure; warning levels and flood classes are never summed."""
    def v(key):
        return "—" if k[key] is None else "{:,}".format(k[key])

    def c(key, colour):
        return colour if k[key] else None
    return [
        ui.kpi_card("Emergency Warnings", v("emergency"),
                    c("emergency", fire_page.KIND_COLOURS["Emergency Warning"])),
        ui.kpi_card("Watch and Act", v("watch_act"),
                    c("watch_act", fire_page.KIND_COLOURS["Watch and Act"])),
        ui.kpi_card("Advice", v("advice"), c("advice", fire_page.KIND_COLOURS["Advice"])),
        ui.kpi_card("BoM Warnings", v("bom")),
        ui.kpi_card("Major Gauges", v("major"), c("major", CLASS_COLOURS[3])),
        ui.kpi_card("Moderate Gauges", v("moderate"), c("moderate", CLASS_COLOURS[2])),
        ui.kpi_card("Minor Gauges", v("minor"), c("minor", CLASS_COLOURS[1])),
        ui.kpi_card("Active Fires", v("fires")),
        ui.kpi_card("SES Requests So Far", v("ses")),
        ui.kpi_card("Road Closures Open", v("roads")),
    ]


def _changes(m, minute):
    entries = [c for c in m["changes"] if c["t"] <= minute][-LIST_LIMIT:]
    if not entries:
        return html.Div("No changes recorded by this moment.", className="muted")
    return [html.Button([
        html.Span((m["start"] + timedelta(minutes=c["t"])).strftime("%a %d %b %H:%M"),
                  style={"fontWeight": "600"}),
        html.Span(c["label"], className="feed-badge",
                  style={"background": replay_page.SEVERITY_COLOUR.get(c["sev"]),
                         "margin": "0 8px", "padding": "1px 7px",
                         "borderRadius": "4px"}),
        html.Span(c["h"]),
    ], id={"type": "tl-seek", "index": i, "t": c["t"]}, n_clicks=0,
        className="replay-seek") for i, c in enumerate(reversed(entries))]


def _meta(m):
    lines = ["%s to %s%s" % (m["start"].strftime("%d %b %Y %H:%M"),
                             m["end"].strftime("%d %b %Y %H:%M"),
                             " (ongoing)" if m["ongoing"] else "")] + m["notes"]
    return [html.Div(line) for line in lines]


def next_minute(m, new_event, value, maximum):
    """The marker after a redraw: the opening minute for a new event; else where
    it was, following "now" if it was at the end of an ongoing event."""
    if new_event or value is None:
        return model.opening_minute(m)
    if m["ongoing"] and value >= (maximum or 0):
        return m["minutes"]
    return min(max(value, 0), m["minutes"])


def register_callbacks(app):
    @app.callback(
        Output("tl-event", "value"),
        Input("url", "search"),
        State("url", "pathname"))
    def open_linked_event(search, pathname):
        event = replay_page._event_from_search(search) if pathname == PATH else None
        return no_update if event is None else event

    # One callback draws the chart AND places the slider, so the marker drawn
    # into a new figure is always the slider's own position.
    @app.callback(
        Output("tl-graph", "figure"),
        Output("tl-graph", "style"),
        Output("tl-slider", "max"),
        Output("tl-slider", "value"),
        Output("tl-meta", "children"),
        Output("tl-replay", "href"),
        Input("tl-event", "value"),
        Input("tl-lanes", "value"),
        Input("theme-store", "data"),
        Input("tl-tick", "n_intervals"),
        State("tl-slider", "value"),
        State("tl-slider", "max"))
    def draw(tag_id, lanes, dark, _tick, value, maximum):
        dark = bool(dark)
        m = model.current(tag_id) if tag_id else None
        if m is None:
            text = "Event not found." if tag_id else "Select an event to begin."
            return (_empty(dark, text), {"height": "260px"}, 1, 0, "", "/replay")
        if ctx.triggered_id == "tl-tick" and not m["ongoing"]:
            return (no_update,) * 6
        # maximum is 1 until an event has been drawn.
        minute = next_minute(m, ctx.triggered_id == "tl-event" or maximum == 1,
                             value, maximum)
        fig = figure(m, lanes, dark, minute)
        return (fig, {"height": "%dpx" % fig.layout.height}, m["minutes"],
                minute, _meta(m), "/replay?event=%d" % m["id"])

    @app.callback(
        Output("tl-graph", "figure", allow_duplicate=True),
        Output("tl-when", "children"),
        Output("tl-kpis", "children"),
        Output("tl-changes", "children"),
        Input("tl-slider", "value"),
        Input("tl-graph", "style"),
        State("tl-event", "value"),
        State("tl-lanes", "value"),
        prevent_initial_call="initial_duplicate")
    def moment(value, _style, tag_id, lanes):
        m = model.current(tag_id) if tag_id else None
        if m is None:
            return no_update, "", [], html.Div("No event selected.", className="muted")
        minute = min(max(int(value or 0), 0), m["minutes"])
        when = m["start"] + timedelta(minutes=minute)
        fig = no_update
        if lanes:
            fig = Patch()
            fig["layout"]["shapes"][0]["x0"] = when
            fig["layout"]["shapes"][0]["x1"] = when
        return (fig, "What was known at %s" % when.strftime("%a %d %b %Y, %H:%M"),
                _cards(model.at_moment(m, minute)), _changes(m, minute))

    @app.callback(
        Output("tl-slider", "value", allow_duplicate=True),
        Input("tl-graph", "clickData"),
        Input({"type": "tl-seek", "index": ALL, "t": ALL}, "n_clicks"),
        prevent_initial_call=True)
    def seek(click, clicks):
        trigger = ctx.triggered_id
        if trigger == "tl-graph":
            t = ((click or {}).get("points") or [{}])[0].get("customdata")
            return no_update if t is None else t
        if isinstance(trigger, dict) and any(clicks or []):
            return trigger["t"]
        return no_update
