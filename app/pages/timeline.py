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
# The event as one self-contained file (`app.timeline_export`), public like the page.
EXPORT_ROUTE = "/timeline/export"
REFRESH_MS = 120_000
LIST_LIMIT = 12

# (switch, label, lanes it shows). Community warnings and What changed always show.
GROUPS = [("weather", "Weather", ("bom", "rain")), ("rivers", "Rivers", ("gauges",)),
          ("response", "Response", ("ses", "roads")), ("fires", "Fires", ("fires",))]
DEFAULT_GROUPS = ["weather", "rivers", "response"]
LANES = ["bom", "warnings", "rain", "gauges", "fires", "ses", "roads", "changes"]
ALWAYS = ("warnings", "changes")

BOM = "#7d8ba0"
CLASS_NAMES = {1: "Minor", 2: "Moderate", 3: "Major"}
CLASS_COLOURS = {1: "#e6c700", 2: "#ff7f0e", 3: "#d62728"}
INK = "#0b0b0b"           # text on a warning colour
FONT = "Segoe UI, system-ui, sans-serif"
ROW_PX, COLUMN_PX, CHANGES_PX, EMPTY_PX, GAP_PX = 25, 78, 120, 34, 24
MARGIN_L, MARGIN_R, MARGIN_T, MARGIN_B = 200, 24, 34, 40
# The plot is at least this wide (.tl-chart min-width less the margins), so a
# label that fits here fits on every screen.
PLOT_PX = 920
LETTER_PX = 6.8
MIN = 60_000              # ms in a minute


def layout():
    return html.Div([
        html.Div([
            html.Div([
                html.H2("Event timeline", style={"margin": "0 0 4px"}),
                html.Div("Select an event to begin.", id="tl-meta", className="muted"),
            ], className="tl-title"),
            html.Div([
                dcc.Dropdown(id="tl-event", className="dropdown tl-event",
                             placeholder="Select a tagged event…",
                             options=[{"label": label, "value": value} for label, value
                                      in replay_data.event_options()]),
                dcc.Checklist(id="tl-groups",
                              options=[{"label": n, "value": k} for k, n, _ in GROUPS],
                              value=DEFAULT_GROUPS, persistence=True,
                              persistence_type="local", className="tl-chips"),
            ], className="tl-controls link-filters"),
        ], className="tl-top"),
        # Chart and slider scroll sideways together on a phone; the slider is
        # inset by the chart's own margins, so its handle sits under the marker.
        html.Div(html.Div([
            dcc.Graph(id="tl-graph", figure=_empty(True, "Select an event to begin."),
                      config={"displayModeBar": False}),
            html.Div(dcc.Slider(id="tl-slider", min=0, max=1,
                                step=replay_page.STEP_MINUTES, value=0, marks=None,
                                updatemode="mouseup"),
                     className="tl-slider",
                     style={"padding": "0 %dpx 0 %dpx" % (MARGIN_R, MARGIN_L)}),
        ], className="tl-chart"), className="graph-card tl-scroll"),
        html.Div([
            html.Div([
                html.H4(id="tl-when", style={"margin": "0"}),
                html.Div(id="tl-links", className="tl-links"),
            ], className="tl-head"),
            html.Div(id="tl-knew", className="tl-knew"),
            html.Div(id="tl-counts", className="muted tl-counts"),
            html.Details([html.Summary("Changes up to this moment"),
                          html.Div(id="tl-changes")], className="tl-more"),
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
    """(lane name, what it is) for the left-hand column."""
    per = _per(m["bucket"])
    name, sub = {
        "bom": ("BoM warnings", "each reissue is a tick"),
        "warnings": ("Community warnings", "by level, over time"),
        "rain": ("Rain, mm per %s" % per, "wettest AWS station"),
        "gauges": ("River gauges", "coloured from Minor up"),
        "fires": ("Active fires", "statewide"),
        "ses": ("SES requests per %s" % per, "VicEmergency incidents"),
        "roads": ("Road closures open", "flooding, weather, trees"),
        "changes": ("What changed", "Intelligence Feed, major"),
    }[key]
    if key in ("bom", "warnings", "gauges"):
        more = _shown(m, key)[1]
        if more:
            sub += "<br>%d more not shown" % more
    return name, sub


def lanes_for(groups):
    on = set(ALWAYS).union(*[lanes for k, _, lanes in GROUPS if k in (groups or [])])
    return [k for k in LANES if k in on]


def _px(m, minutes):
    return minutes / m["minutes"] * PLOT_PX


def _width(text):
    return len(text) * LETTER_PX + 14


def _place(title):
    """'Wangaratta and surrounds, …' -> 'Wangaratta and surrounds'."""
    return _short(str(title).split(",")[0], 28)


def _gauge_names(gauges):
    """The town each gauge is at; the whole name where two share a town."""
    towns = [re.split(r"\s+at\s+", g["name"], maxsplit=1, flags=re.I)[-1] for g in gauges]
    return [_short(t if towns.count(t) == 1 else g["name"], 34)
            for t, g in zip(towns, gauges)]


def _ticks(m):
    """[(minute, label, is_day)] on the clock: 3 h, 12 h, or whole days apart."""
    days = m["minutes"] / 1440
    step = 180 if days <= 1.5 else 720 if days <= 5 else 1440 * max(1, round(days / 10 + 0.4))
    midnight = m["start"].replace(hour=0, minute=0, second=0, microsecond=0)
    t = -int((m["start"] - midnight).total_seconds() // 60)
    out = []
    while t < m["minutes"]:
        if t >= 0:
            when = m["start"] + timedelta(minutes=t)
            day = when.hour == 0
            out.append((t, when.strftime("%a %d %b" if day else "%H:%M"), day))
        t += step
    return out


def _captions(m, entries, rows=4):
    """{index: row} of the change labels that fit without touching: critical
    first, then in time order. The rest keep their dot and hover."""
    taken, out = [[] for _ in range(rows)], {}
    for i in sorted(range(len(entries)), key=lambda i: (-entries[i]["sev"], entries[i]["t"])):
        x0 = _px(m, max(entries[i]["t"], 0))
        x1 = x0 + _width(_short(entries[i]["h"], 44))
        if x1 > PLOT_PX + MARGIN_R:
            continue
        for row in range(rows):
            if all(x1 < a or x0 > b for a, b in taken[row]):
                taken[row].append((x0, x1))
                out[i] = row
                break
    return out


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


def lane_height(m, key):
    if not _has_data(m, key):
        return EMPTY_PX
    if key in ("bom", "warnings", "gauges"):
        return max(ROW_PX * len(_shown(m, key)[0]), EMPTY_PX)
    return CHANGES_PX if key == "changes" else COLUMN_PX


def figure(m, lanes, dark, minute):
    keys = [k for k in LANES if k in lanes]
    text, muted, accent = (("#e8eaed", "#a3abb5", "#4ea1ff") if dark
                           else ("#1b1f24", "#5f6368", "#1a73e8"))
    line, base = (("#2a3340", "#3b4655") if dark else ("#e1e5ea", "#b9c0c9"))
    track = "#1f2937" if dark else "#e9edf2"

    heights = [lane_height(m, k) for k in keys]
    plot = sum(heights) + GAP_PX * (len(keys) - 1)
    fig = make_subplots(rows=len(keys), cols=1, shared_xaxes=True, row_heights=heights,
                        vertical_spacing=GAP_PX / plot if len(keys) > 1 else 0)
    ui.apply_theme(fig, dark)
    shapes, notes = [_marker(m, minute, dark)], [_flag(m, minute, dark)]

    def at(t):
        return m["start"] + timedelta(minutes=t)

    def when(t):
        return at(t).strftime("%a %d %b %H:%M")

    def write(row, points, position, colour=text, size=12):
        """points: [(minute, y, text)]"""
        fig.add_trace(go.Scatter(
            x=[at(p[0]) for p in points], y=[p[1] for p in points], mode="text",
            text=[p[2] for p in points], textposition=position, cliponaxis=False,
            textfont=dict(size=size, color=colour), showlegend=False,
            hoverinfo="skip"), row=row, col=1)

    def rows_axis(row, n):
        # A lone row keeps its thickness in a lane that is taller than one row.
        spare = max(heights[row - 1] / ROW_PX - n, 0)
        fig.update_yaxes(visible=False, range=[n - 0.5 + spare, -0.5], row=row, col=1)

    def bars(row, spans, colour):
        """spans: [(y, t0, t1, hover, label)]; a click seeks to the bar's start.
        A bar stops a pixel short each side, so neighbours stay apart."""
        nudge = m["minutes"] / PLOT_PX
        fig.add_trace(go.Bar(
            orientation="h", y=[s[0] for s in spans],
            base=[at(s[1] + nudge) for s in spans],
            x=[max(s[2] - s[1] - 2 * nudge, nudge) * MIN for s in spans], width=0.8,
            marker=dict(color=colour, line_width=0, cornerradius=4), showlegend=False,
            customdata=[s[1] for s in spans],
            hovertext=["%s<br>%s to %s" % (s[3], when(s[1]), when(s[2])) for s in spans],
            hoverinfo="text", textposition="inside", insidetextanchor="start",
            textangle=0, constraintext="none",
            text=["<b>%s</b>" % s[4] if s[4] else "" for s in spans],
            textfont=dict(size=12, color="#ffffff" if colour == CLASS_COLOURS[3] else INK)),
            row=row, col=1)

    def rows_of(row, things, names, colours, words, hover, left_track=False):
        """One row per thing. Its name goes before its first bar, else after its
        last, else inside its longest one, so it never sits on another label."""
        labels = {}
        before, after, start = [], [], []
        for i, (thing, name) in enumerate(zip(things, names)):
            spans = thing["spans"]
            for j, (a, b, v) in enumerate(spans):
                word = words.get(v, "")
                labels[i, j] = word if _px(m, b - a) > _width(word) else ""
            if _px(m, spans[0][0]) > _width(name):
                if left_track:
                    start.append((0, i, " " + name))
                else:
                    before.append((spans[0][0], i, name + " "))
            elif _px(m, m["minutes"] - spans[-1][1]) > _width(name):
                after.append((spans[-1][1], i, " " + name))
            else:
                j = max(range(len(spans)), key=lambda j: spans[j][1] - spans[j][0])
                word = words.get(spans[j][2], "")
                both = "%s: %s" % (name, word) if word else name
                room = _px(m, spans[j][1] - spans[j][0])
                labels[i, j] = both if room > _width(both) else name if room > _width(name) \
                    else labels[i, j]
        for value, colour in colours.items():
            spans = [(i, a, b, hover(thing, value), labels[i, j])
                     for i, thing in enumerate(things)
                     for j, (a, b, v) in enumerate(thing["spans"]) if v == value]
            if spans:
                bars(row, spans, colour)
        for points, position in ((before, "middle left"), (after, "middle right"),
                                 (start, "middle right")):
            if points:
                write(row, points, position, text if left_track else muted)
        rows_axis(row, len(things))

    def scale(row, points):
        """Hide the axis; name the peak and draw the baseline instead."""
        top = max(v for _, v in points)
        t = next(t for t, v in points if v == top)
        fig.update_yaxes(visible=False, range=[0, max(top, 1) * 1.3], row=row, col=1)
        shapes.append(dict(type="line", xref="paper", x0=0, x1=1, yref=_axis(row),
                           y0=0, y1=0, line=dict(color=base, width=1)))
        edge = ("top right" if _px(m, t) < 40 else
                "top left" if _px(m, t) > PLOT_PX - 40 else "top center")
        write(row, [(t, top, "<b>peak %s</b>" % (("%.1f" % top).rstrip("0").rstrip(".")
                                                 if isinstance(top, float) else top))], edge)

    def columns(row, buckets, unit):
        """buckets: [(t, value, extra)]"""
        half = m["bucket"] / 2
        fig.add_trace(go.Bar(
            x=[at(b[0] + half) for b in buckets], y=[b[1] for b in buckets],
            width=m["bucket"] * MIN * 0.82,
            marker=dict(color=accent, line_width=0, cornerradius=2),
            showlegend=False, customdata=[b[0] for b in buckets],
            hovertext=["%s: %s %s%s" % (when(b[0]), b[1], unit, b[2]) for b in buckets],
            hoverinfo="text"), row=row, col=1)
        scale(row, [(b[0] + half, b[1]) for b in buckets])

    def area(row, points, unit, step=False):
        fig.add_trace(go.Scatter(
            x=[at(p[0]) for p in points], y=[p[1] for p in points], mode="lines",
            line=dict(color=accent, width=2, shape="hv" if step else "linear"),
            fill="tozeroy", fillcolor="rgba(78,161,255,0.16)", showlegend=False,
            customdata=[p[0] for p in points],
            hovertext=["%s: %s %s" % (when(p[0]), p[1], unit) for p in points],
            hoverinfo="text"), row=row, col=1)
        scale(row, [p for p in points if p[1] is not None])

    for t, label, day in _ticks(m):
        shapes.append(dict(type="line", xref="x", x0=at(t), x1=at(t), yref="paper",
                           y0=0, y1=1, line=dict(color=line, width=1), layer="below"))
        if _px(m, m["minutes"] - t) > _width(label) - MARGIN_R:
            notes.append(dict(x=at(t), xref="x", y=1, yref="paper", yanchor="bottom",
                              xanchor="left", yshift=6, showarrow=False,
                              text="<b>%s</b>" % label if day else label,
                              font=dict(size=13 if day else 12, color=text if day else muted)))

    for row, key in enumerate(keys, 1):
        name, sub = _title(m, key)
        top = fig.layout["yaxis" + ("" if row == 1 else str(row))].domain[1]
        notes.append(dict(
            name=key, x=0, xref="paper", xanchor="left", xshift=-MARGIN_L + 4, y=top, yref="paper",
            yanchor="top", yshift=3, align="left", showarrow=False,
            text="<b>%s</b><br><span style='font-size:12px;color:%s'>%s</span>"
                 % (name, muted, sub), font=dict(size=14, color=text)))
        if not _has_data(m, key):
            fig.update_yaxes(visible=False, range=[0, 1], row=row, col=1)
            write(row, [(0, 0.6, " None recorded")], "middle right", muted)
        elif key == "bom":
            shown = sorted(_shown(m, key)[0], key=lambda w: w["spans"][0][0])
            rows_of(row, shown, [_short(w["title"], 60) for w in shown], {"active": BOM},
                    {}, lambda w, _v: _short(w["title"], 90))
            ticks = [(i, t) for i, w in enumerate(shown) for t in w["reissues"]]
            fig.add_trace(go.Scatter(
                x=[at(t) for _, t in ticks], y=[i + 0.27 for i, _ in ticks], mode="markers",
                marker=dict(symbol="line-ns", size=6, line=dict(width=2, color="#161c26")),
                customdata=[t for _, t in ticks], showlegend=False,
                hovertext=["Reissued %s" % when(t) for _, t in ticks],
                hoverinfo="text"), row=row, col=1)
        elif key == "warnings":
            shown, _ = _shown(m, key)
            rows_of(row, shown, [_place(w["title"]) for w in shown],
                    {k: fire_page.KIND_COLOURS[k] for k in fire_page.WARNING_KINDS},
                    {k: k for k in fire_page.WARNING_KINDS},
                    lambda w, v: "%s: %s" % (v, _short(w["title"], 90)))
        elif key == "gauges":
            shown, _ = _shown(m, key)
            for i in range(len(shown)):
                shapes.append(dict(type="rect", xref="paper", x0=0, x1=1, yref=_axis(row),
                                   y0=i - 0.25, y1=i + 0.25, fillcolor=track, line_width=0,
                                   layer="below"))
            rows_of(row, shown, _gauge_names(shown), CLASS_COLOURS, CLASS_NAMES,
                    lambda g, v: "%s: %s (peak %.2f m, %s)" % (
                        _short(g["name"], 90), CLASS_NAMES[v], g["peak"], when(g["peak_t"])),
                    left_track=True)
        elif key == "rain":
            columns(row, [(t, mm, " at %s" % _short(name)) for t, mm, name in m["rain"]
                          if mm is not None], "mm")
        elif key == "ses":
            counts = [0] * ((m["minutes"] - 1) // m["bucket"] + 1)
            for t in m["ses"]:
                counts[min(max(t, 0) // m["bucket"], len(counts) - 1)] += 1
            columns(row, [(i * m["bucket"], n, "") for i, n in enumerate(counts)], "requests")
        elif key == "roads":
            area(row, m["roads"] + [[m["minutes"], m["roads"][-1][1]]], "closures open",
                 step=True)
        elif key == "fires":
            area(row, _with_gaps(m["recorded"]), "active fires")
        elif key == "changes":
            entries = [c for c in m["changes"] if c["sev"] >= intel_feed.MAJOR]
            fig.update_yaxes(visible=False, range=[CHANGES_PX, 0], row=row, col=1)
            captions = _captions(m, entries)
            for i, r in captions.items():
                shapes.append(dict(type="line", xref="x", yref=_axis(row), x0=at(entries[i]["t"]),
                                   x1=at(entries[i]["t"]), y0=12, y1=30 + r * 24,
                                   line=dict(color=muted, width=1), layer="below"))
            write(row, [(entries[i]["t"], 32 + r * 24, " " + _short(entries[i]["h"], 44))
                        for i, r in captions.items()], "middle right", size=12)
            fig.add_trace(go.Scatter(
                x=[at(c["t"]) for c in entries], y=[12] * len(entries), mode="markers",
                marker=dict(size=10, color=accent, line_width=0), cliponaxis=False,
                customdata=[c["t"] for c in entries], showlegend=False,
                hovertext=["%s<br>%s" % (when(c["t"]), _short(c["h"], 120))
                           for c in entries], hoverinfo="text"), row=row, col=1)

    fig.update_yaxes(fixedrange=True, showgrid=False, zeroline=False)
    fig.update_xaxes(range=[m["start"], m["end"]], type="date", visible=False, fixedrange=True)
    fig.update_layout(
        barmode="overlay", height=plot + MARGIN_T + MARGIN_B, dragmode=False,
        margin=dict(l=MARGIN_L, r=MARGIN_R, t=MARGIN_T, b=MARGIN_B),
        font=dict(family=FONT, size=12), shapes=shapes, annotations=notes)
    return fig


def _axis(row):
    return "y" if row == 1 else "y%d" % row


def _marker(m, minute, dark):
    """The line; always shapes[0], so moving it is a two-value patch."""
    when = m["start"] + timedelta(minutes=minute)
    return dict(type="line", xref="x", yref="paper", x0=when, x1=when, y0=0, y1=1,
                line=dict(width=1.5, color="#e8eaed" if dark else "#1b1f24"))


def _flag(m, minute, dark):
    """The time tag under the line; always annotations[0]."""
    when = m["start"] + timedelta(minutes=minute)
    return dict(x=when, xref="x", y=0, yref="paper", yanchor="top", showarrow=False,
                xanchor=_flag_anchor(m, minute), text=_flag_text(when), borderpad=5,
                bgcolor="#e8eaed" if dark else "#1b1f24",
                font=dict(size=13, color="#0f141b" if dark else "#ffffff"))


def _flag_text(when):
    return "<b>%s</b>" % when.strftime("%a %d %b %H:%M")


def _flag_anchor(m, minute):
    return "right" if _px(m, m["minutes"] - minute) < 60 else "center"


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
def _list(names, limit=2):
    names = [_place(n) for n in names]
    more = len(names) - limit
    return ", ".join(names[:limit]) + (" and %d more" % more if more > 0 else "")


def knew(m, minute):
    """[(headline, detail)]: the moment in words. "—" = not being recorded."""
    k = model.at_moment(m, minute)
    out = []
    levels = model.warnings_at(m, minute)
    if levels is None:
        out.append(("—", "Community warnings were not being recorded"))
    elif not levels:
        out.append(("No warnings", "VicEmergency community warnings"))
    else:
        detail = _list(levels[0][1])
        if len(levels) > 1:
            detail += ". %s at %s" % (_list(levels[1][1]), levels[1][0])
        out.append((levels[0][0], detail))
    gauges = model.gauges_at(m, minute)
    for g in gauges:
        out.append(("%.2f m, %s" % (g["height"], CLASS_NAMES.get(g["cls"], "below Minor")),
                    g["name"] + (", " + g["trend"] if g["trend"] else "")))
    if not gauges:
        if k["major"] is None:
            out.append(("—", "River gauges could not be read"))
        elif m["gauges"]:
            out.append(("—", "No river reading at this time"))
        else:
            out.append(("No flooding", "No gauge reached Minor in this event"))
    out.append(("—" if k["ses"] is None else "{:,} request{}".format(
        k["ses"], "" if k["ses"] == 1 else "s"), "SES, since the event began"))
    out.append(("—" if k["roads"] is None else "{:,} road{} closed".format(
        k["roads"], "" if k["roads"] == 1 else "s"), "flooding, weather and trees"))
    return out


def _counts(k):
    """The recorded statewide counts; levels and classes are never summed."""
    def v(key):
        return "—" if k[key] is None else "{:,}".format(k[key])
    return ("Statewide: Emergency Warning %s · Watch and Act %s · Advice %s · BoM warnings %s "
            "· Gauges at Major %s, Moderate %s, Minor %s · Active fires %s" % tuple(
                v(x) for x in ("emergency", "watch_act", "advice", "bom", "major",
                               "moderate", "minor", "fires")))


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


def meta_lines(m):
    """What is on screen, then anything the reader must know about it."""
    first, last = m["start"], m["end"]
    if first.date() == last.date():
        dates = "%d %s" % (first.day, first.strftime("%B %Y"))
    else:
        same = (first.year, first.month) == (last.year, last.month)
        dates = "%d%s to %d %s" % (
            first.day, "" if same else first.strftime(" %B" if first.year == last.year else " %B %Y"),
            last.day, last.strftime("%B %Y"))
    return ["%s, %s%s. Every source on one clock, so cause and effect line up."
            % (m["name"], dates, " (ongoing)" if m["ongoing"] else "")] + m["notes"]


def _meta(m):
    first, *notes = meta_lines(m)
    return [html.Div(first)] + [html.Div(n, style={"fontSize": "12px"}) for n in notes]


def _links(m):
    file = "%s/%d" % (EXPORT_ROUTE, m["id"])
    return [html.A("See this event on the map", href="/replay?event=%d" % m["id"],
                   className="map-key-link"),
            html.A("Open as a web page", href=file, target="_blank",
                   className="map-key-link"),
            html.A("Download (.html)", href=file + "?download=1", className="map-key-link")]


def next_minute(m, new_event, value, maximum):
    """The marker after a redraw: the opening minute for a new event; else where
    it was, following "now" if it was at the end of an ongoing event."""
    if new_event or value is None:
        return model.opening_minute(m)
    if m["ongoing"] and value >= (maximum or 0):
        return m["minutes"]
    return min(max(value, 0), m["minutes"])


def register_callbacks(app):
    @app.server.route("%s/<int:tag_id>" % EXPORT_ROUTE)
    def timeline_export_file(tag_id):
        from app import timeline_export       # it renders with this module
        return replay_page.file_response(timeline_export.export, tag_id, "Timeline")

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
        Output("tl-links", "children"),
        Input("tl-event", "value"),
        Input("tl-groups", "value"),
        Input("theme-store", "data"),
        Input("tl-tick", "n_intervals"),
        State("tl-slider", "value"),
        State("tl-slider", "max"))
    def draw(tag_id, groups, dark, _tick, value, maximum):
        dark = bool(dark)
        m = model.current(tag_id) if tag_id else None
        if m is None:
            text = "Event not found." if tag_id else "Select an event to begin."
            return (_empty(dark, text), {"height": "260px"}, 1, 0, text, [])
        if ctx.triggered_id == "tl-tick" and not m["ongoing"]:
            return (no_update,) * 6
        # maximum is 1 until an event has been drawn.
        minute = next_minute(m, ctx.triggered_id == "tl-event" or maximum == 1,
                             value, maximum)
        fig = figure(m, lanes_for(groups), dark, minute)
        return (fig, {"height": "%dpx" % fig.layout.height}, m["minutes"],
                minute, _meta(m), _links(m))

    @app.callback(
        Output("tl-graph", "figure", allow_duplicate=True),
        Output("tl-when", "children"),
        Output("tl-knew", "children"),
        Output("tl-counts", "children"),
        Output("tl-changes", "children"),
        Input("tl-slider", "value"),
        Input("tl-graph", "style"),
        State("tl-event", "value"),
        prevent_initial_call="initial_duplicate")
    def moment(value, _style, tag_id):
        m = model.current(tag_id) if tag_id else None
        if m is None:
            return no_update, "", [], "", html.Div("No event selected.", className="muted")
        minute = min(max(int(value or 0), 0), m["minutes"])
        when = m["start"] + timedelta(minutes=minute)
        fig = Patch()
        fig["layout"]["shapes"][0]["x0"] = when
        fig["layout"]["shapes"][0]["x1"] = when
        fig["layout"]["annotations"][0]["x"] = when
        fig["layout"]["annotations"][0]["text"] = _flag_text(when)
        fig["layout"]["annotations"][0]["xanchor"] = _flag_anchor(m, minute)
        return (fig, "At %s we knew" % when.strftime("%a %d %b %H:%M"),
                [html.Div([html.Div(a, className="tl-fact"), html.Div(b, className="muted")])
                 for a, b in knew(m, minute)],
                _counts(model.at_moment(m, minute)), _changes(m, minute))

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
