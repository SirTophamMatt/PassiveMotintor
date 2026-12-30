# Passive Monitor — Copyright (c) 2026 SirTophamMatt. All rights reserved.
"""Road Disruptions page (public, read-only): VicRoads / Transport Victoria.

Shows headline counts, a state map (closure/other markers + line/area overlays),
a table of active disruptions, and a counts-over-time trend. Collection is
always-on and managed from the Admin page; it stays idle (log-and-skip) until an
API key + feed URL are set in config/Settings.
"""
import json

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
from dash import Input, Output, dash_table, dcc, html

from app import map_icons, ui
from app.collector import manager
from app.modules.roads import data as roads_data
from app.shared_cache import shared

VIC_CENTER = {"lat": -37.0, "lon": 145.0}

KIND_COLOURS = {"Closure": "#d62728", "Other disruption": "#ff7f0e"}
# Road-sign icons per kind (app/map_icons.py) — the same on /roads and /map.
ROAD_ICONS = {"Closure": "wd-road-closure", "Other disruption": "wd-road-other"}

TABLE_COLUMNS = [
    ("road_name", "Road"), ("location", "Location"),
    ("disruption_type", "Type"), ("direction", "Direction"),
    ("lanes_affected", "Lanes"), ("ses_region", "SES Region"),
    ("status", "Status"), ("updated", "Updated"),
]


def _kind(is_closure):
    return "Closure" if is_closure else "Other disruption"


def layout():
    return html.Div([
        html.H2("Road Disruptions"),
        html.Div([
            html.Div([
                html.H4("Collector"),
                html.Div(id="roads-collector-status"),
                html.Div("Needs a VicRoads Data Exchange API key + feed URL "
                         "(Settings). Idle until both are set.",
                         className="muted",
                         style={"marginTop": "8px", "fontSize": "12px"}),
            ], className="panel"),
            html.Div([
                html.H4("Filters"),
                dcc.Checklist(
                    id="roads-closures-only",
                    options=[{"label": " Full closures only", "value": "yes"}],
                    value=[]),
                html.Label("Disruption type", style={"marginTop": "8px"}),
                dcc.Dropdown(id="roads-type-filter", multi=True,
                             placeholder="All types", className="dropdown"),
                html.Div(id="roads-type-note", className="muted",
                         style={"fontSize": "12px", "marginTop": "6px"}),
            ], className="panel"),
        ], className="panel-row"),
        dcc.Interval(id="roads-interval", interval=60_000, n_intervals=0),
        html.Div(id="roads-summary", className="muted", style={"margin": "10px 0"}),
        html.Div(id="roads-kpis", className="kpi-row"),
        html.Div(dcc.Graph(id="roads-map", style={"height": "600px"},
                           config=ui.MAP_CONFIG),
                 className="graph-card"),
        html.Div(dcc.Graph(id="roads-type-chart"), className="graph-card",
                 style={"marginTop": "16px"}),
        html.H3("Active Disruptions", style={"marginTop": "16px"}),
        dash_table.DataTable(
            id="roads-table",
            page_size=15,
            filter_action="native",
            sort_action="native",
        ),
        html.Div(dcc.Graph(id="roads-trend"), className="graph-card",
                 style={"marginTop": "16px"}),
    ])


def _line_segments(geom):
    """Yield each LineString part's [[lon, lat], ...] from a v3 geometry
    (LineString, or defensively MultiLineString)."""
    t = (geom or {}).get("type")
    if t == "LineString":
        yield geom.get("coordinates") or []
    elif t == "MultiLineString":
        for part in geom.get("coordinates") or []:
            yield part


def line_midpoint(segments):
    """(lon, lat) halfway along a road by vertex count — where its sign goes.
    Taken from the longest part so a stray stub never carries the sign."""
    parts = [p for p in segments if p]
    if not parts:
        return None
    longest = max(parts, key=len)
    pt = longest[len(longest) // 2]
    try:
        return float(pt[0]), float(pt[1])
    except (TypeError, ValueError, IndexError):
        return None


def _hover(row):
    """Hover label so a highlighted road is still identifiable without a marker."""
    txt = "<b>%s</b>" % (row.get("road_name") or "Road")
    if row.get("location"):
        txt += "<br>%s" % row["location"]
    bits = [str(row[c]) for c in ("disruption_type", "status", "direction")
            if row.get(c)]
    if bits:
        txt += "<br>%s" % " · ".join(bits)
    if row.get("ses_region"):
        txt += "<br>SES: %s" % row["ses_region"]
    return txt


def _map_figure(df, dark):
    """Highlight each impacted road as a coloured LINE (closures thicker/red,
    other disruptions amber). Only Point-only disruptions — which have no road
    segment in the feed — fall back to a marker dot."""
    fig = go.Figure()
    if df is not None and not df.empty:
        df = df.copy()
        df["Kind"] = df["is_closure"].apply(_kind)
        for kind, colour in KIND_COLOURS.items():
            sub = df[df["Kind"] == kind]
            if sub.empty:
                continue

            # --- impacted road segments (LineString geometry) -> highlight ----
            lats, lons, texts = [], [], []
            signs = ([], [], [])
            for _, r in sub.iterrows():
                raw = r.get("geometry")
                if not raw:
                    continue
                try:
                    geom = json.loads(raw)
                except (ValueError, TypeError):
                    continue
                label = _hover(r)
                segments = list(_line_segments(geom))
                for seg in segments:
                    for lon, lat in seg:
                        lons.append(lon); lats.append(lat); texts.append(label)
                    lons.append(None); lats.append(None); texts.append(None)
                mid = line_midpoint(segments)
                if mid:
                    signs[0].append(mid[1]); signs[1].append(mid[0])
                    signs[2].append(label)
            has_lines = bool(lats)
            if has_lines:
                fig.add_trace(go.Scattermap(
                    mode="lines", lat=lats, lon=lons, name=kind,
                    legendgroup=kind, line=dict(color=colour,
                    width=5 if kind == "Closure" else 3),
                    hoverinfo="text", text=texts))
            if signs[0]:
                fig.add_trace(go.Scattermap(
                    mode="markers", lat=signs[0], lon=signs[1], name=kind,
                    legendgroup=kind, showlegend=False,
                    marker=map_icons.marker(ROAD_ICONS[kind], px=20),
                    hoverinfo="text", text=signs[2]))

            # --- point-only disruptions (no road segment) -> road sign --------
            pts = sub[sub["geometry"].isna() | (sub["geometry"] == "")]
            pts = pts.dropna(subset=["latitude", "longitude"])
            if not pts.empty:
                fig.add_trace(go.Scattermap(
                    mode="markers", lat=pts["latitude"], lon=pts["longitude"],
                    name=kind, legendgroup=kind, showlegend=not has_lines,
                    marker=map_icons.marker(ROAD_ICONS[kind], px=20),
                    hoverinfo="text",
                    text=[_hover(r) for _, r in pts.iterrows()]))

    fig.update_layout(
        title="Active Road Disruptions",
        map=dict(style="open-street-map", center=VIC_CENTER, zoom=5.2),
        legend=dict(orientation="h", y=1.02))
    return ui.apply_theme(fig, dark)


def _type_figure(bd, dark):
    """Stacked bar: one bar per disruption type, split into full closures and
    other disruptions, so 'how much of this is flooding, and how much of THAT
    actually closes a road' is one read."""
    if bd.empty:
        return ui.apply_theme(
            px.bar(title="Disruptions by type (nothing active)"), dark)
    fig = go.Figure()
    detail = bd[["total", "subtypes"]].values
    for kind, col in (("Closure", "closures"), ("Other disruption", "other")):
        fig.add_trace(go.Bar(
            name=kind, x=bd["type"], y=bd[col],
            marker_color=KIND_COLOURS[kind], customdata=detail,
            hovertemplate=("<b>%{x}</b><br>%{fullData.name}: %{y}"
                           "<br>Total active: %{customdata[0]}"
                           "<br>Sub-types: %{customdata[1]}<extra></extra>")))
    fig.update_layout(
        barmode="stack", title="Active disruptions by type", height=340,
        xaxis_title="", yaxis_title="Active disruptions",
        legend=dict(orientation="h", y=1.12))
    return ui.apply_theme(fig, dark)


@shared(seconds=60)
def _trend_history():
    """The trend chart's rows, for every viewer."""
    df = roads_data.load_road_timeseries()
    return df if df.empty else ui.thin_history(df.drop(columns="id", errors="ignore"))


def _trend_figure(df, dark):
    if df.empty:
        return ui.apply_theme(
            px.line(title="Active disruptions over time (no history yet)"), dark)
    series = {"total_active": "All disruptions", "closures": "Full closures",
              "other_disruptions": "Other"}
    colours = {"All disruptions": "#5b8def", "Full closures": "#d62728",
               "Other": "#ff7f0e"}
    fig = px.line(df, x="timestamp", y=list(series),
                  title="Road disruptions over time",
                  labels={"timestamp": "Time", "value": "Count", "variable": ""})
    fig.for_each_trace(lambda t: t.update(name=series.get(t.name, t.name)))
    for tr in fig.data:
        if tr.name in colours:
            tr.update(line=dict(color=colours[tr.name]))
    fig.update_layout(height=320, legend=dict(orientation="h", y=1.12))
    return ui.apply_theme(fig, dark)


def register_callbacks(app):
    @app.callback(
        Output("roads-collector-status", "children"),
        Input("roads-interval", "n_intervals"))
    def collector_status(_):
        s = manager.status()["roads"]
        parts = [html.Strong("Status: "), ui.status_pill(s["running"])]
        if s.get("last_run"):
            parts.append(html.Span(
                f" — last cycle {s['last_run']} ({s.get('runs', 0)} total)"))
        if s.get("last_error"):
            parts.append(html.Div(f"⚠ {s['last_error']}", className="error-text",
                                  style={"marginTop": "4px"}))
        return html.Div(parts)

    @app.callback(
        Output("roads-summary", "children"),
        Output("roads-kpis", "children"),
        Output("roads-map", "figure"),
        Output("roads-table", "data"),
        Output("roads-table", "columns"),
        Output("roads-table", "style_table"),
        Output("roads-table", "style_cell"),
        Output("roads-table", "style_header"),
        Output("roads-table", "style_data"),
        Output("roads-trend", "figure"),
        Output("roads-type-chart", "figure"),
        Output("roads-type-filter", "options"),
        Output("roads-type-note", "children"),
        Input("roads-interval", "n_intervals"),
        Input("roads-closures-only", "value"),
        Input("roads-type-filter", "value"),
        Input("theme-store", "data"))
    def refresh(_, closures_only, types, dark):
        dark = bool(dark)
        styles = ui.table_styles(dark)
        style_out = (styles["style_table"], styles["style_cell"],
                     styles.get("style_header", {}), styles.get("style_data", {}))

        counts = roads_data.latest_counts()
        kpis = [
            ui.kpi_card("Full Closures", str(counts["closures"]),
                        "#d62728" if counts["closures"] else "#2ca02c"),
            ui.kpi_card("Other Disruptions", str(counts["other"]),
                        "#ff7f0e" if counts["other"] else None),
            ui.kpi_card("Total Active", str(counts["total"])),
        ]

        df = roads_data.active_disruptions(
            closures_only=bool(closures_only))
        # The type filter narrows the map, chart and table together; the filter's
        # own options stay the full catalogue so nothing disappears from the list
        # once you pick something.
        df = roads_data.filter_types(df, types)
        type_options = roads_data.type_options()
        map_fig = _map_figure(df, dark)
        type_fig = _type_figure(roads_data.type_breakdown(df), dark)
        trend_fig = _trend_figure(_trend_history(), dark)

        if type_options:
            note = f"{len(type_options)} type(s) seen in this dataset."
            if types:
                note += f" Showing {len(types)}."
        else:
            note = "No types yet — nothing collected."

        cycles, last_hb = roads_data.heartbeat_summary()
        shown = 0 if df is None or df.empty else len(df)
        if shown != counts["total"]:
            summary = (f"Showing {shown} of {counts['total']} active "
                       "disruption(s) state-wide. ")
        else:
            summary = f"{counts['total']} active disruption(s) state-wide. "
        if cycles:
            summary += f"Monitor ran {cycles} cycle(s), last {last_hb}."
        else:
            summary += ("No cycles yet — set the VicRoads API key + feed URL in "
                        "Settings to begin collecting.")

        columns = [{"name": name, "id": col} for col, name in TABLE_COLUMNS]
        if df.empty:
            table_data = []
        else:
            table_df = df[[c for c, _ in TABLE_COLUMNS]].copy()
            table_df["updated"] = pd.to_datetime(
                table_df["updated"], errors="coerce").dt.strftime("%d %b %H%Mhrs")
            table_data = table_df.to_dict("records")
        return (summary, kpis, map_fig, table_data, columns, *style_out,
                trend_fig, type_fig, type_options, note)
