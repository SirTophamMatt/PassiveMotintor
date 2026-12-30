# Passive Monitor — Copyright (c) 2026 SirTophamMatt. All rights reserved.
"""Fire / Incidents page (public, read-only): VicEmergency incidents & warnings.

Shows headline counts, a state map coloured by severity, a table of active
events, and a counts-over-time trend. Fire is presented first, but every live
category from the feed is available via the filter. Collection is always-on and
managed from the Admin page.
"""
import json
from datetime import datetime, timedelta

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
from dash import Input, Output, dash_table, dcc, html

from app import map_icons, ui
from app.collector import manager
from app.modules.fire import data as fire_data
from app.shared_cache import shared

MELB_CENTER = {"lat": -37.0, "lon": 145.0}

# The three Australian Warning System (AWS) levels + the two incident kinds.
# Colours follow the AWS palette (red / orange / yellow).
WARNING_KINDS = ["Emergency Warning", "Watch and Act", "Advice"]
# "Met (weather)" = VicEmergency meteorological items — weather-related, tied to
# BoM warnings rather than fire incidents, so kept as their own toggleable kind.
INCIDENT_KINDS = ["Fire", "Other incident", "Met (weather)"]
MET_KIND = "Met (weather)"
KIND_COLOURS = {
    "Emergency Warning": "#d62728",
    "Watch and Act": "#ff7f0e",
    "Advice": "#e6c700",
    "Fire": "#ff5722",
    "Other incident": "#5b8def",
    MET_KIND: "#0ca678",
}
BURN_COLOUR = "#8d6e63"  # historical burn-area footprints

# Non-standard warning levels are folded onto the nearest AWS level so every
# warning maps to one of the three standard kinds.
_WARNING_ALIASES = {
    "emergency warning": "Emergency Warning",
    "evacuation": "Emergency Warning",
    "watch and act": "Watch and Act",
    "advice": "Advice",
    "community information": "Advice",
}

# Map layer toggles (per kind), plus the historical burn-scars layer.
LAYER_OPTIONS = (
    [{"label": f" {k}", "value": k} for k in WARNING_KINDS]
    + [{"label": " Fire", "value": "Fire"},
       {"label": " Other incidents", "value": "Other incident"},
       {"label": " Met / weather", "value": MET_KIND},
       {"label": " Burn areas (historical)", "value": "burn"}])
DEFAULT_LAYERS = WARNING_KINDS + INCIDENT_KINDS  # everything but burn areas

# The incidents table (warnings are shown separately as an iconed list).
INCIDENT_COLUMNS = [
    ("category1", "Category"), ("location", "Location"), ("status", "Status"),
    ("size", "Size"), ("updated", "Updated"),
]


def _kind(row):
    """Classify a row into one AWS warning level or an incident kind. Warnings
    (feed_type == 'warning') always resolve to a warning level; everything else
    is Fire or Other incident."""
    if row.get("feed_type") == "warning":
        lvl = str(row.get("warning_level") or "").strip().lower()
        return _WARNING_ALIASES.get(lvl, "Advice")
    cat1 = str(row.get("category1") or "").strip().lower()
    cat2 = str(row.get("category2") or "").strip().lower()
    if fire_data.is_fire(row):
        return "Fire"
    if cat1 == "met" or cat2 == "met":
        return MET_KIND  # meteorological — weather, not a fire incident
    return "Other incident"


# Icon size (CSS px) per map Kind: warnings largest (they ask the public to
# act), then fires, then other incidents (the default).
ICON_PX = {"Emergency Warning": 26, "Watch and Act": 24, "Advice": 22, "Fire": 22}


def marker_icon(row, kind):
    """Map icon for a row of map Kind `kind` (app/map_icons.py): a warning
    triangle carrying its hazard, or an incident disc carrying its type."""
    if kind in WARNING_KINDS:
        return map_icons.warning_icon(kind, row)
    return map_icons.incident_icon(row, kind)


def _warnings_list(wdf):
    """Render active community warnings as iconed rows (AWS triangle in the
    level colour), grouped apart from the incidents table."""
    if wdf is None or wdf.empty:
        return html.Div("No active community warnings.", className="muted")
    rows = []
    for _, r in wdf.iterrows():
        kind = _kind(r)
        colour = KIND_COLOURS.get(kind, "#e6c700")
        updated = (r["updated"].strftime("%d %b %H%Mhrs")
                   if pd.notna(r["updated"]) else "")
        extra = f"  ·  {r['event']}" if r.get("event") else ""
        rows.append(html.Div([
            html.Span("▲", style={"color": colour, "fontSize": "18px",
                                  "marginRight": "10px"}),
            html.Span(kind, style={"fontWeight": "bold", "color": colour,
                                   "marginRight": "8px"}),
            html.Span(str(r["location"] or "—")),
            html.Span(extra, className="muted"),
            html.Span(updated, className="muted",
                      style={"float": "right", "fontSize": "12px"}),
        ], className="graph-card",
            style={"borderLeft": f"4px solid {colour}", "padding": "8px 12px",
                   "marginBottom": "6px"}))
    return rows


def _aws_legend():
    """AWS-styled map key: warning triangles (red/orange/yellow) grouped apart
    from incident markers. (Full VicEmergency sprite icons need a Mapbox token;
    these use the AWS colours + the warning-triangle motif, licence-clean.)"""
    def item(icon, label):
        return html.Span([map_icons.icon_img(icon, 18), html.Span(label)],
                         style={"marginRight": "14px", "whiteSpace": "nowrap",
                                "display": "inline-flex", "alignItems": "center",
                                "gap": "4px"})

    return html.Div([
        html.Strong("Warnings (AWS): ", style={"marginRight": "6px"}),
        item("wd-warn-emergency-other", "Emergency Warning"),
        item("wd-warn-watchact-other", "Watch and Act"),
        item("wd-warn-advice-other", "Advice"),
        html.Strong("Incidents: ", style={"margin": "0 6px 0 12px"}),
        item("wd-inc-fire", "Fire"),
        item("wd-inc-structure-fire", "Structure fire"),
        item("wd-inc-burn-off", "Planned burn"),
        item("wd-inc-other", "Other"),
        item("wd-inc-met", "Met / weather"),
        html.Span([html.Span("■", style={"color": BURN_COLOUR, "fontSize": "15px",
                                         "marginRight": "4px"}),
                   html.Span("Burn area (historical)")],
                  style={"marginRight": "14px", "whiteSpace": "nowrap"}),
        html.A("Full map key", href="/map/key", style={"marginLeft": "4px"}),
    ], className="muted", style={"margin": "8px 0", "fontSize": "12px",
                                 "display": "flex", "flexWrap": "wrap",
                                 "alignItems": "center"})


def layout():
    return html.Div([
        html.Div([
            html.H2("Fire / Incidents", style={"display": "inline-block"}),
            html.Button("⤓ Situation Report PDF", id="fire-pdf-btn",
                        className="btn btn-primary",
                        style={"float": "right", "marginTop": "6px"}),
            html.Div(id="fire-pdf-status", className="muted",
                     style={"clear": "both"}),
            dcc.Download(id="fire-pdf-download"),
        ]),
        html.Div([
            html.Div([
                html.H4("Collector"),
                html.Div(id="fire-collector-status"),
                html.Div("Collection is managed on the Admin page.",
                         className="muted",
                         style={"marginTop": "8px", "fontSize": "12px"}),
            ], className="panel"),
            html.Div([
                html.H4("Filters"),
                html.Label("Category (table)"),
                dcc.Dropdown(id="fire-category-filter", placeholder="All categories",
                             clearable=True, className="dropdown"),
                html.Label("Map layers", style={"marginTop": "8px"}),
                dcc.Checklist(id="fire-layer-toggle", options=LAYER_OPTIONS,
                              value=DEFAULT_LAYERS,
                              labelStyle={"display": "block"}),
            ], className="panel"),
        ], className="panel-row"),
        dcc.Interval(id="fire-interval", interval=60_000, n_intervals=0),
        html.Div(id="fire-summary", className="muted", style={"margin": "10px 0"}),
        html.Div(id="fire-kpis", className="kpi-row"),
        html.Div([
            dcc.Graph(id="fire-map", style={"height": "620px"},
                      config=ui.MAP_CONFIG),
            _aws_legend(),
        ], className="graph-card"),
        html.H3("Community Warnings"),
        html.Div(id="fire-warnings-list"),
        html.H3("Incidents", style={"marginTop": "16px"}),
        dash_table.DataTable(
            id="fire-table",
            page_size=15,
            filter_action="native",
            sort_action="native",
        ),
        html.Div(dcc.Graph(id="fire-trend"), className="graph-card",
                 style={"marginTop": "16px"}),
    ])


def _polygons(geom):
    """Flatten a GeoJSON geometry to its Polygon/MultiPolygon parts. Mapbox GL
    cannot fill a GeometryCollection (which is how VicEmergency wraps a warning's
    area alongside its point), so we pull the fillable polygons out."""
    t = (geom or {}).get("type")
    if t in ("Polygon", "MultiPolygon"):
        return [geom]
    if t == "GeometryCollection":
        out = []
        for g in geom.get("geometries", []):
            out += _polygons(g)
        return out
    return []  # Point / LineString: nothing to fill


def _fill_layer(geometries, colour, opacity):
    """A Plotly map fill layer from a list of GeoJSON geometry strings, or
    None if none contain a fillable polygon. Sits below the marker traces."""
    features = []
    for geom in geometries:
        if not geom:
            continue
        try:
            parsed = json.loads(geom)
        except (ValueError, TypeError):
            continue
        for poly in _polygons(parsed):
            features.append({"type": "Feature", "properties": {}, "geometry": poly})
    if not features:
        return None
    return {"sourcetype": "geojson", "type": "fill", "below": "traces",
            "color": colour, "opacity": opacity,
            "source": {"type": "FeatureCollection", "features": features}}


# Warning AREAS, shared by every map on the site (this page, the unified map,
# replay, the walls): a denser fill and a solid outline, so an area reads as a
# warning rather than as a faint tint, and NO visible centre dot — the dot
# looked like just another incident. The dot stays as an invisible hover target
# so the warning is still identifiable; a warning with no area keeps its dot.
WARNING_FILL_OPACITY = 0.35
WARNING_LINE_WIDTH = 2   # halfway between the old 1 px fill edge and 3 px
# A warning first seen within this many seconds "breathes" (assets/map_pulse.js
# animates any layer whose name starts with PULSE_PREFIX until the epoch-ms
# deadline encoded after it). The server stops emitting the pulse layer once
# the window has passed, so a page left open settles on the next refresh.
PULSE_SECONDS = 180
PULSE_PREFIX = "wd-pulse:"


def has_area(geometry):
    """True when a stored geometry string contains a fillable polygon."""
    if not geometry or not isinstance(geometry, str):
        return False
    try:
        return bool(_polygons(json.loads(geometry)))
    except (ValueError, TypeError, AttributeError):
        return False


def hidden_point(row):
    """A warning drawn as an area shows no centre dot."""
    return row.get("Kind") in WARNING_KINDS and has_area(row.get("geometry"))


def _outline_layer(fill, colour, width):
    return {"sourcetype": "geojson", "type": "line", "below": "traces",
            "color": colour, "opacity": 0.95, "line": {"width": width},
            "source": fill["source"]}


def warning_area_layers(df, now=None, pulse=True):
    """Fill + outline map layers for every warning area, one pair per level.
    Warnings first seen in the last PULSE_SECONDS get a pair of their own,
    named for the pulse script. `df` needs Kind and geometry (first_seen for
    the pulse)."""
    if df is None or df.empty or "geometry" not in df.columns:
        return []
    now = now or datetime.now()
    first = (pd.to_datetime(df["first_seen"], errors="coerce")
             if pulse and "first_seen" in df.columns
             else pd.Series(pd.NaT, index=df.index))
    fresh = (first >= now - timedelta(seconds=PULSE_SECONDS)) & (first <= now)
    layers = []
    for kind in WARNING_KINDS:
        colour = KIND_COLOURS[kind]
        rows = df[df["Kind"] == kind]
        settled = rows.loc[~fresh.reindex(rows.index, fill_value=False), "geometry"]
        fill = _fill_layer(settled.dropna().tolist(), colour, WARNING_FILL_OPACITY)
        if fill:
            layers += [fill, _outline_layer(fill, colour, WARNING_LINE_WIDTH)]
        for idx in rows.index[fresh.reindex(rows.index, fill_value=False)]:
            fill = _fill_layer([rows.at[idx, "geometry"]], colour,
                               WARNING_FILL_OPACITY)
            if not fill:
                continue
            ends = int((first[idx] + timedelta(seconds=PULSE_SECONDS))
                       .timestamp() * 1000)
            name = f"{PULSE_PREFIX}{ends}"
            fill["name"] = name
            line = _outline_layer(fill, colour, WARNING_LINE_WIDTH)
            line["name"] = name
            layers += [fill, line]
    return layers


def _map_figure(df, dark, burn_df=None):
    """Incident/warning markers (centroids) with filled polygon overlays for
    events that have an area, plus an optional historical burn-area layer."""
    located = df.dropna(subset=["latitude", "longitude"]) if not df.empty else df
    hidden = None
    if located is not None and not located.empty:
        located = located.copy()
        located["Kind"] = located.apply(_kind, axis=1)
        mask = located.apply(hidden_point, axis=1)
        hidden, located = located[mask], located[~mask]
    if located is None or located.empty:
        fig = px.scatter_map(
            pd.DataFrame({"latitude": [], "longitude": []}),
            lat="latitude", lon="longitude", zoom=5.2, center=MELB_CENTER,
            map_style="open-street-map", title="Active Incidents & Warnings")
    else:
        fig = go.Figure()
        # One trace per kind (warnings first, so incidents draw on top), each
        # point its own icon: hazard glyph on a warning, type on an incident.
        for kind in WARNING_KINDS + INCIDENT_KINDS:
            sub = located[located["Kind"] == kind]
            if sub.empty:
                continue
            fig.add_trace(go.Scattermap(
                mode="markers", lat=sub["latitude"], lon=sub["longitude"],
                name=kind, marker=map_icons.marker(
                    [marker_icon(r, kind) for _, r in sub.iterrows()],
                    px=ICON_PX.get(kind, 20), colour=KIND_COLOURS[kind]),
                hoverinfo="text", text=[_marker_hover(r) for _, r in sub.iterrows()]))
        fig.update_layout(title="Active Incidents & Warnings",
                          map=dict(style="open-street-map", center=MELB_CENTER,
                                   zoom=5.2))
    if hidden is not None and not hidden.empty:
        # Area warnings: no dot, but still hoverable at their centre.
        fig.add_trace(go.Scattermap(
            lat=hidden["latitude"], lon=hidden["longitude"], mode="markers",
            marker=dict(size=16, opacity=0), showlegend=False,
            hoverinfo="text", text=[
                "<b>%s</b><br>%s" % (r.get("location") or "Warning",
                                     " · ".join(str(v) for v in (
                                         r["Kind"], r.get("status"))
                                         if v and v == v))
                for _, r in hidden.iterrows()]))
    # The AWS HTML legend below the map is the key, so hide Plotly's.
    fig.update_layout(showlegend=False)

    layers = []
    # Historical burn areas underneath everything, only when requested.
    if burn_df is not None and not burn_df.empty and "geometry" in burn_df.columns:
        layer = _fill_layer(burn_df["geometry"].dropna().tolist(), BURN_COLOUR, 0.35)
        if layer:
            layers.append(layer)
    # Warning/incident areas, coloured by kind, on top of the burn layer.
    if not df.empty and "geometry" in df.columns:
        kinds = df.copy()
        kinds["Kind"] = kinds.apply(_kind, axis=1)
        for kind, colour in KIND_COLOURS.items():
            if kind in WARNING_KINDS:
                continue
            geoms = kinds.loc[kinds["Kind"] == kind, "geometry"].dropna().tolist()
            layer = _fill_layer(geoms, colour, 0.25)
            if layer:
                layers.append(layer)
        layers += warning_area_layers(kinds)
    if layers:
        fig.update_layout(map_layers=layers)  # magic-underscore: keeps style/zoom
    return ui.apply_theme(fig, dark)


def _marker_hover(r):
    def val(c):
        v = r.get(c)
        return None if v is None or v != v or str(v).strip() == "" else str(v)
    txt = "<b>%s</b>" % (val("location") or val("headline") or r["Kind"])
    bits = [b for b in (r["Kind"] if r["Kind"] in WARNING_KINDS else None,
                        val("category2") or val("category1"), val("status"),
                        val("size")) if b]
    if bits:
        txt += "<br>" + " · ".join(bits)
    return txt


def _split_totals(df):
    """Split the old mixed "All active" figure into Incidents and Warnings."""
    df = df.copy()
    df["warnings_total"] = df[["emergency_warnings", "watch_act",
                               "advice"]].fillna(0).sum(axis=1)
    df["incidents_total"] = (df["total_active"].fillna(0)
                             - df["warnings_total"]).clip(lower=0)
    return df


@shared(seconds=60)
def _trend_history():
    """The trend chart's rows, for every viewer (split BEFORE thinning, so an
    incident peak is never a peak total minus another moment's warnings)."""
    df = fire_data.load_fire_timeseries()
    if df.empty:
        return df
    return ui.thin_history(_split_totals(df).drop(columns="id", errors="ignore"))


def _trend_figure(df, dark):
    if df.empty:
        fig = px.line(title="Active events over time (no history yet)")
        return ui.apply_theme(fig, dark)
    if "incidents_total" not in df:
        df = _split_totals(df)
    series = {"incidents_total": "Incidents", "active_fires": "Fires",
              "warnings_total": "Warnings", "emergency_warnings": "Emergency",
              "watch_act": "Watch & Act", "advice": "Advice"}
    colours = {"Incidents": "#5b8def", "Fires": "#ff5722", "Warnings": "#7048e8",
               "Emergency": "#d62728", "Watch & Act": "#ff7f0e", "Advice": "#e6c700"}
    fig = px.line(df, x="timestamp", y=list(series),
                  title="Active events over time — incidents vs warnings",
                  labels={"timestamp": "Time", "value": "Count", "variable": ""})
    fig.for_each_trace(lambda t: t.update(name=series.get(t.name, t.name)))
    for tr in fig.data:
        if tr.name in colours:
            tr.update(line=dict(color=colours[tr.name]))
    fig.update_layout(height=320, legend=dict(orientation="h", y=1.12))
    return ui.apply_theme(fig, dark)


def register_callbacks(app):
    @app.callback(
        Output("fire-collector-status", "children"),
        Output("fire-category-filter", "options"),
        Input("fire-interval", "n_intervals"))
    def collector_status(_):
        s = manager.status()["fire"]
        parts = [html.Strong("Status: "), ui.status_pill(s["running"])]
        if s.get("last_run"):
            parts.append(html.Span(
                f" — last cycle {s['last_run']} ({s.get('runs', 0)} total)"))
        if s.get("last_error"):
            parts.append(html.Div(f"⚠ {s['last_error']}", className="error-text",
                                  style={"marginTop": "4px"}))
        options = [{"label": c, "value": c} for c in fire_data.categories()]
        return html.Div(parts), options

    @app.callback(
        Output("fire-summary", "children"),
        Output("fire-kpis", "children"),
        Output("fire-map", "figure"),
        Output("fire-warnings-list", "children"),
        Output("fire-table", "data"),
        Output("fire-table", "columns"),
        Output("fire-table", "style_table"),
        Output("fire-table", "style_cell"),
        Output("fire-table", "style_header"),
        Output("fire-table", "style_data"),
        Output("fire-trend", "figure"),
        Input("fire-interval", "n_intervals"),
        Input("fire-category-filter", "value"),
        Input("fire-layer-toggle", "value"),
        Input("theme-store", "data"))
    def refresh(_, category, layers, dark):
        dark = bool(dark)
        layers = layers if layers is not None else DEFAULT_LAYERS
        styles = ui.table_styles(dark)
        style_out = (styles["style_table"], styles["style_cell"],
                     styles.get("style_header", {}), styles.get("style_data", {}))

        counts = fire_data.latest_counts()
        kpis = [
            ui.kpi_card("Active Fires", str(counts["active_fires"]),
                        "#ff5722" if counts["active_fires"] else "#2ca02c"),
            ui.kpi_card("Emergency Warnings", str(counts["emergency"]),
                        "#d62728" if counts["emergency"] else "#2ca02c"),
            ui.kpi_card("Watch & Act", str(counts["watch_act"]),
                        "#ff7f0e" if counts["watch_act"] else None),
            ui.kpi_card("Advice", str(counts["advice"]),
                        "#e6c700" if counts["advice"] else None),
            # Incidents only: a warning is not an incident, so warnings are
            # never added into this (or any fire) figure.
            ui.kpi_card("Active Incidents", str(counts["incidents"])),
        ]

        df = fire_data.active_incidents()
        if not df.empty:
            df = df.copy()
            df["Kind"] = df.apply(_kind, axis=1)
            # Map shows only the kinds ticked in "Map layers".
            map_df = df[df["Kind"].isin(layers)]
        else:
            map_df = df
        burn_df = fire_data.burn_areas() if "burn" in layers else None
        map_fig = _map_figure(map_df, dark, burn_df)
        trend_fig = _trend_figure(_trend_history(), dark)

        cycles, last_hb = fire_data.heartbeat_summary()
        summary = f"{counts['total']} active event(s) state-wide. "
        if cycles:
            summary += f"Monitor ran {cycles} cycle(s), last {last_hb}."

        if df.empty:
            return (summary, kpis, map_fig, _warnings_list(df), [], [],
                    *style_out, trend_fig)

        # Warnings -> iconed list; Met/weather items are kept out of the
        # incidents table (map-only, toggleable); the rest are real incidents.
        warnings_df = df[df["feed_type"] == "warning"]
        incidents_df = df[(df["feed_type"] != "warning") & (df["Kind"] != MET_KIND)]
        met_count = int((df["Kind"] == MET_KIND).sum())
        if category:
            incidents_df = incidents_df[incidents_df["category1"] == category]
        if met_count:
            summary += (f" {met_count} weather/Met item(s) on the map only "
                        "(toggle under Map layers).")

        warnings_list = _warnings_list(warnings_df)
        columns = [{"name": name, "id": col} for col, name in INCIDENT_COLUMNS]
        if incidents_df.empty:
            table_data = []
        else:
            table_df = incidents_df[[c for c, _ in INCIDENT_COLUMNS]].copy()
            table_df["updated"] = table_df["updated"].dt.strftime("%d %b %H%Mhrs")
            table_data = table_df.to_dict("records")
        return (summary, kpis, map_fig, warnings_list, table_data, columns,
                *style_out, trend_fig)

    @app.callback(
        Output("fire-pdf-download", "data"),
        Output("fire-pdf-status", "children"),
        Input("fire-pdf-btn", "n_clicks"),
        prevent_initial_call=True)
    def make_pdf(_):
        from dash import no_update

        from app import reporting
        try:
            filename, pdf_bytes = reporting.build_fire_pdf()
        except reporting.ReportingUnavailable as e:
            return no_update, f"⚠ {e}"
        except Exception as e:
            return no_update, f"⚠ Could not build report: {e}"
        return dcc.send_bytes(pdf_bytes, filename), "✅ Situation report generated."
