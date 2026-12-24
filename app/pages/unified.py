# Passive Monitor — Copyright (c) 2026 SirTophamMatt. All rights reserved.
"""Unified Map (public, read-only): every located layer on ONE map.

Pulls straight from each module's data layer and reuses the fire/roads rendering
helpers so styling matches the per-hazard pages. Layers are toggled with a
checklist (and Plotly's own legend). Flood gauges are intentionally absent —
they have no lat/lons yet (BoM KiWIS getStationList backlog item); everything
else with coordinates is here.

The map's `uirevision` is pinned so the 60-second auto-refresh never resets the
user's pan/zoom — you can sit zoomed on a fireground while data updates under you.
"""
import json
import logging
from html import escape as html_escape

import pandas as pd
import plotly.graph_objects as go
from dash import Input, Output, dcc, html
from shapely.geometry import shape

from app import map_icons, ui
from app.modules.fire import data as fire_data
from app.modules.flood import data as flood_data
from app.modules.power import data as power_data
from app.modules.roads import data as roads_data
from app.modules.storm import data as storm_data
from app.modules.weather import data as weather_data
from app.pages import fire as fire_page
from app.pages import roads as roads_page

log = logging.getLogger(__name__)

VIC_CENTER = {"lat": -37.0, "lon": 145.0}


def _layer_label(icon, text):
    return html.Span([" ", map_icons.icon_img(icon, 16, margin="0 5px 0 2px"), text])


LAYER_OPTIONS = [
    {"label": _layer_label("wd-warn-watchact-other", "Fire & warnings"),
     "value": "fire"},
    {"label": _layer_label("wd-warn-advice-storm", "BoM warning areas"),
     "value": "bomwarn"},
    {"label": _layer_label("wd-gauge-moderate", "Flood gauges"), "value": "flood"},
    {"label": _layer_label("wd-road-closure", "Road disruptions"), "value": "roads"},
    {"label": _layer_label("wd-storm-strong", "Storm cells"), "value": "storm"},
    {"label": _layer_label("wd-power-outage", "Power outages"), "value": "power"},
    {"label": _layer_label("wd-rain-2", "Rainfall (AWS)"), "value": "rain"},
    {"label": _layer_label("wd-gust-2", "Weather observations (gusts)"),
     "value": "wind"},
]
# Rainfall and weather observations are off by default — drawing all ~104 AWS
# stations at once buries the hazard layers this map exists to show. Both are
# one click away when wind or rain is the thing being briefed.
DEFAULT_LAYERS = ["fire", "bomwarn", "flood", "roads", "storm", "power"]
# Only stations gusting at least this hard are drawn, so switching the layer on
# during a wind event highlights where it's actually blowing rather than
# stippling the whole state with calm sites.
WIND_LAYER_MIN_GUST_KMH = 40


def _val(row, col):
    """Scalar string for a cell, or None for missing/NaN — keeps hover clean."""
    v = row.get(col)
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return None
    s = str(v).strip()
    return s if s and s.lower() not in ("nan", "none") else None


# --- per-layer RENDERERS ------------------------------------------------------
# Each takes a DataFrame and returns (list[Scattermap], list[fill layer]).
#
# They deliberately do NOT fetch. That is what lets Event Replay draw the same
# map from `history.state_at(t)` instead of from the current tables, without a
# second copy of the rendering code — the live map and the replay map are the
# same renderer fed different frames. Keep them pure: a fetch in here would
# silently make replay show live data.

def render_fire(df):
    if df is None or df.empty:
        return [], []
    df = df.copy()
    df["Kind"] = df.apply(fire_page._kind, axis=1)
    traces, fills = [], []
    located = df.dropna(subset=["latitude", "longitude"])
    hidden = (located.apply(fire_page.hidden_point, axis=1) if not located.empty
              else pd.Series(dtype=bool))
    for kind, colour in fire_page.KIND_COLOURS.items():
        sub = located[located["Kind"] == kind]
        if sub.empty:
            continue
        dots, areas = sub[~hidden[sub.index]], sub[hidden[sub.index]]
        # A warning drawn as an area has no visible dot (it read as another
        # incident); an invisible marker keeps it hoverable. The legend entry
        # stays either way, on whichever trace comes first.
        if not dots.empty:
            traces.append(go.Scattermap(
                mode="markers", lat=dots["latitude"], lon=dots["longitude"],
                name=kind, legendgroup="fire",
                marker=map_icons.marker(
                    [fire_page.marker_icon(r, kind) for _, r in dots.iterrows()],
                    px=fire_page.ICON_PX.get(kind, 20), colour=colour),
                hoverinfo="text", text=[_fire_hover(r) for _, r in dots.iterrows()]))
        if not areas.empty:
            traces.append(go.Scattermap(
                mode="markers", lat=areas["latitude"], lon=areas["longitude"],
                name=kind, legendgroup="fire", showlegend=False,
                marker=dict(size=16, color=colour, opacity=0),
                hoverinfo="text", text=[_fire_hover(r) for _, r in areas.iterrows()]))
            if dots.empty:
                # Legend-only entry: the hover trace's invisible marker would
                # otherwise show as a faded swatch.
                traces.append(go.Scattermap(
                    mode="markers", lat=[None], lon=[None], name=kind,
                    legendgroup="fire", marker=dict(size=11, color=colour),
                    hoverinfo="skip"))
    if "geometry" in df.columns:
        for kind, colour in fire_page.KIND_COLOURS.items():
            # Met items are VicEmergency's copies of BoM warnings: their
            # polygons are whole forecast districts. The BoM warning-area
            # layer draws the drawn area instead (districts only as a labelled
            # fallback), so they are not filled here as well.
            if kind in fire_page.WARNING_KINDS or kind == fire_page.MET_KIND:
                continue
            geoms = df.loc[df["Kind"] == kind, "geometry"].dropna().tolist()
            layer = fire_page._fill_layer(geoms, colour, 0.2)
            if layer:
                fills.append(layer)
        fills += fire_page.warning_area_layers(df)
    return traces, fills


def render_burn(df):
    """Burn areas (VicEmergency `burn-area` footprints), with a hidden marker in
    each carrying the hover. Drawn by Replay; the live map does not offer it."""
    if df is None or df.empty:
        return [], []
    colour = fire_page.BURN_COLOUR
    feats, lats, lons, texts = [], [], [], []
    for _, r in df.iterrows():
        try:
            geom = json.loads(r["geometry"])
            pt = shape(geom).representative_point()
        except (ValueError, TypeError, AttributeError):
            continue
        feats.append({"type": "Feature", "geometry": geom, "properties": {}})
        lats.append(pt.y); lons.append(pt.x)
        texts.append(burn_hover(r))
    if not feats:
        return [], []
    base = {"sourcetype": "geojson", "below": "traces", "color": colour,
            "source": {"type": "FeatureCollection", "features": feats}}
    fills = [{**base, "type": "fill", "opacity": 0.3},
             {**base, "type": "line", "line": {"width": 1.5}}]
    return [
        go.Scattermap(mode="markers", lat=lats, lon=lons, name="Burn area",
                      legendgroup="burn", showlegend=False, hoverinfo="text",
                      marker=dict(size=16, color=colour, opacity=0), text=texts),
        go.Scattermap(mode="markers", lat=[None], lon=[None], name="Burn area",
                      legendgroup="burn", hoverinfo="skip",
                      marker=dict(size=11, color=colour))], fills


def burn_hover(r):
    name = _val(r, "headline") or _val(r, "location") or "Unnamed"
    bits = ["Burn area"]
    if pd.notna(r.get("area_ha")):
        bits.append("{:,.0f} ha".format(r["area_ha"]))
    if _val(r, "created"):
        bits.append("dated " + _val(r, "created")[:10])
    return "<b>%s</b><br>%s" % (html_escape(name), " · ".join(bits))


def _fire_hover(r):
    txt = "<b>%s</b>" % (_val(r, "location") or _val(r, "headline") or "Incident")
    bits = [b for b in (_val(r, "category1"), _val(r, "status"), _val(r, "size")) if b]
    if bits:
        txt += "<br>" + " · ".join(bits)
    return txt


BOM_AREA_STYLE = {
    # area_source: (legend name, fill colour, fill opacity, line colour, dash)
    weather_data.AREA_TRACED: ("BoM warning area", "#fadd29", 0.35,
                               "#b8860b", None),
    weather_data.AREA_DISTRICTS: ("BoM warning (whole districts)", "#fadd29",
                                  0.08, "#9a7d0a", [2, 2]),
}


def render_bomwarn(df):
    """BoM warning areas: the drawn area traced from BoM's map, or — only when
    that could not be traced — the whole districts, faint and dashed so the two
    are never confused. A hidden marker in each area carries the hover."""
    if df is None or df.empty or "geojson" not in df.columns:
        return [], []
    traces, fills = [], []
    for source, (name, colour, opacity, line, dash) in BOM_AREA_STYLE.items():
        sub = df[(df["area_source"] == source) & df["geojson"].notna()]
        geoms, lats, lons, texts = [], [], [], []
        for _, r in sub.iterrows():
            try:
                geom = json.loads(r["geojson"])
                pt = shape(geom).representative_point()
            except (ValueError, TypeError, AttributeError):
                continue
            geoms.append({"type": "Feature", "geometry": geom, "properties": {}})
            lats.append(pt.y); lons.append(pt.x)
            texts.append(_bomwarn_hover(r))
        if not geoms:
            continue
        fc = {"type": "FeatureCollection", "features": geoms}
        fills.append({"sourcetype": "geojson", "type": "fill", "below": "traces",
                      "color": colour, "opacity": opacity, "source": fc})
        outline = {"sourcetype": "geojson", "type": "line", "below": "traces",
                   "color": line, "line": {"width": 2}, "source": fc}
        if dash:
            outline["line"]["dash"] = dash
        fills.append(outline)
        traces.append(go.Scattermap(
            mode="markers", lat=lats, lon=lons, name=name, legendgroup="bomwarn",
            marker=dict(size=18, color=colour, opacity=0), showlegend=False,
            hoverinfo="text", text=texts))
        traces.append(go.Scattermap(  # legend-only swatch (see render_fire)
            mode="markers", lat=[None], lon=[None], name=name,
            legendgroup="bomwarn", marker=dict(size=11, color=colour),
            hoverinfo="skip"))
    return traces, fills


def _bomwarn_hover(r):
    txt = "<b>%s</b>" % (_val(r, "title") or _val(r, "warning_id") or "BoM warning")
    issued = _val(r, "issue_time")
    if issued:
        txt += "<br>Issued %s" % issued[:16]
    txt += "<br>%s" % weather_data.AREA_SOURCE_LABELS.get(r.get("area_source"), "")
    if r.get("area_source") == weather_data.AREA_TRACED and pd.notna(r.get("area_km2")):
        txt += "<br>~{:,.0f} km²".format(r["area_km2"])
    return txt


def render_flood(df):
    if df is None or df.empty:
        return [], []
    traces = []
    # Most severe first; below-flood gauges shown small for network context.
    tiers = [("Major flooding", 24, "Gauge: Major"),
             ("Moderate flooding", 22, "Gauge: Moderate"),
             ("Minor flooding", 21, "Gauge: Minor"),
             ("Below flood level", 11, "Gauge: below level")]
    for label, px, legend in tiers:
        sub = df[df["label"] == label]
        if sub.empty:
            continue
        traces.append(go.Scattermap(
            mode="markers", lat=sub["latitude"], lon=sub["longitude"],
            name=legend, legendgroup="flood",
            marker=map_icons.marker(map_icons.gauge_icon(label), px=px),
            hoverinfo="text", text=[_flood_hover(r) for _, r in sub.iterrows()]))
    return traces, []


def _flood_hover(r):
    txt = "<b>%s</b>" % (_val(r, "station_name") or "Gauge")
    if pd.notna(r.get("height_m")):
        txt += "<br>%.2f m" % r["height_m"]
    if _val(r, "label"):
        txt += " · %s" % r["label"]
    return txt


def render_roads(df):
    if df is None or df.empty:
        return [], []
    df = df.copy()
    df["Kind"] = df["is_closure"].apply(roads_page._kind)
    traces = []
    for kind, colour in roads_page.KIND_COLOURS.items():
        sub = df[df["Kind"] == kind]
        if sub.empty:
            continue
        lats, lons, texts = [], [], []
        signs = ([], [], [])   # a sign on each highlighted road (lat, lon, text)
        for _, r in sub.iterrows():
            raw = r.get("geometry")
            if not raw:
                continue
            try:
                geom = json.loads(raw)
            except (ValueError, TypeError):
                continue
            label = roads_page._hover(r)
            segments = list(roads_page._line_segments(geom))
            for seg in segments:
                for lon, lat in seg:
                    lons.append(lon); lats.append(lat); texts.append(label)
                lons.append(None); lats.append(None); texts.append(None)
            mid = roads_page.line_midpoint(segments)
            if mid:
                signs[0].append(mid[1]); signs[1].append(mid[0])
                signs[2].append(label)
        has_lines = bool(lats)
        icon = roads_page.ROAD_ICONS[kind]
        if has_lines:
            traces.append(go.Scattermap(
                mode="lines", lat=lats, lon=lons, name="Road: %s" % kind,
                legendgroup="roads", line=dict(color=colour,
                width=5 if kind == "Closure" else 3),
                hoverinfo="text", text=texts))
        if signs[0]:
            # The sign makes a short closure findable at state zoom, where
            # its line is a few pixels long.
            traces.append(go.Scattermap(
                mode="markers", lat=signs[0], lon=signs[1],
                name="Road: %s" % kind, legendgroup="roads", showlegend=False,
                marker=map_icons.marker(icon, px=ROAD_ICON_PX[kind]),
                hoverinfo="text", text=signs[2]))
        pts = sub[sub["geometry"].isna() | (sub["geometry"] == "")]
        pts = pts.dropna(subset=["latitude", "longitude"])
        if not pts.empty:
            traces.append(go.Scattermap(
                mode="markers", lat=pts["latitude"], lon=pts["longitude"],
                name="Road: %s" % kind, legendgroup="roads",
                showlegend=not has_lines,
                marker=map_icons.marker(icon, px=ROAD_ICON_PX[kind]),
                hoverinfo="text",
                text=[roads_page._hover(r) for _, r in pts.iterrows()]))
    return traces, []


ROAD_ICON_PX = {"Closure": 20, "Other disruption": 18}


def render_storm(df):
    if df is None or df.empty:
        return [], []
    source_df = df
    df = df.dropna(subset=["latitude", "longitude"])
    traces, fills = [], []
    for cls, (_, colour) in storm_data.CLASS_STYLE.items():
        sub = df[df["classification"] == cls]
        if sub.empty:
            continue
        # One icon size per class (a symbol trace takes one size); the
        # cell's extent is its impact polygon and the area is in the hover.
        traces.append(go.Scattermap(
            mode="markers", lat=sub["latitude"], lon=sub["longitude"],
            name="Storm: %s" % cls, legendgroup="storm",
            marker=map_icons.marker("wd-storm-" + cls, px=STORM_ICON_PX.get(cls, 18),
                                    colour=colour),
            hoverinfo="text", text=[_storm_hover(r) for _, r in sub.iterrows()]))
    # Impact polygons come from the frame's own column rather than a fresh
    # impact_featurecollection() call, so a replayed frame draws the polygons
    # that existed at that moment instead of today's.
    features = []
    if "impact_geojson" in source_df.columns:
        for raw in source_df["impact_geojson"].dropna():
            try:
                features.append(json.loads(raw))
            except (ValueError, TypeError):
                continue
    if features:
        fills.append({"sourcetype": "geojson", "type": "fill", "below": "traces",
                      "color": "#d62728", "opacity": 0.15,
                      "source": {"type": "FeatureCollection",
                                 "features": features}})
    return traces, fills


STORM_ICON_PX = {"strong": 26, "moderate": 22, "weak": 17}


def _storm_hover(r):
    txt = "<b>Storm cell %s</b>" % (_val(r, "cell_id") or "")
    bits = []
    if _val(r, "classification"):
        bits.append(str(r["classification"]).upper())
    if pd.notna(r.get("intensity_score")):
        bits.append("score %.0f" % r["intensity_score"])
    if pd.notna(r.get("area_km2")):
        bits.append("~%.0f km²" % r["area_km2"])
    if bits:
        txt += "<br>" + " · ".join(bits)
    return txt


POWER_COLOUR = "#7048e8"
# Unplanned outages are the ones being responded to; planned works are drawn
# fainter with a dashed edge so the two never read as the same thing.
POWER_FILL_OPACITY = {"unplanned": 0.24, "planned": 0.10}
POWER_HOVER_LOCALITIES = 8


def render_power(df):
    """Power outages: the SUBURBS each outage affects, filled (when locality
    boundaries are loaded — power/data.map_outages), and ONE marker per
    outage, not per suburb, sized by its customers off.

    Hovering a highlighted suburb names its outage(s) and the suburbs listed
    with it; a listed locality with no boundary (unmatched, ambiguous, or none
    loaded) keeps a small marker at its geocoded point so it is never lost.
    Rows without an outage ID (replay of data recorded before IDs) are grouped
    the old way and drawn the same."""
    if df is None or df.empty:
        return [], []
    from app.modules.power import outages
    items = outages.summaries(df)
    fills, by_kind = [], {"unplanned": {}, "planned": {}}
    points = {}     # locality -> [lat, lon, has_shape, [outage lines]]
    marks = []      # one per outage
    for o in items:
        kind = "planned" if outages.is_planned(o["type"]) else "unplanned"
        head = _power_outage_line(o)
        for m in o["members"]:
            if m["geometry"]:
                by_kind[kind].setdefault(m["locality_id"], m["geometry"])
            if m["latitude"] is None or len(o["members"]) == 1:
                continue
            slot = points.setdefault(m["display"], [m["latitude"], m["longitude"],
                                                   bool(m["geometry"]), []])
            slot[2] = slot[2] or bool(m["geometry"])
            slot[3].append(head)
        if o["latitude"] is not None:
            marks.append((o, _power_hover(o)))
    for kind, shapes in by_kind.items():
        if not shapes:
            continue
        fc = {"type": "FeatureCollection",
              "features": [{"type": "Feature", "geometry": g, "properties": {}}
                           for g in shapes.values()]}
        fills.append({"sourcetype": "geojson", "type": "fill", "below": "traces",
                      "color": POWER_COLOUR, "opacity": POWER_FILL_OPACITY[kind],
                      "source": fc})
        line = {"sourcetype": "geojson", "type": "line", "below": "traces",
                "color": POWER_COLOUR, "line": {"width": 1.5}, "source": fc}
        if kind == "planned":
            line["line"]["dash"] = [2, 2]
        fills.append(line)

    traces = []
    shaped = {k: v for k, v in points.items() if v[2]}
    loose = {k: v for k, v in points.items() if not v[2]}
    if shaped:
        # Invisible: the fill is what is seen; this carries the hover.
        traces.append(go.Scattermap(
            mode="markers", lat=[v[0] for v in shaped.values()],
            lon=[v[1] for v in shaped.values()], name="Suburb on an outage",
            legendgroup="power", showlegend=False,
            marker=dict(size=16, color=POWER_COLOUR, opacity=0), hoverinfo="text",
            text=[_power_locality_hover(k, v[3]) for k, v in shaped.items()]))
    if loose:
        traces.append(go.Scattermap(
            mode="markers", lat=[v[0] for v in loose.values()],
            lon=[v[1] for v in loose.values()], name="Suburb on an outage",
            legendgroup="power", showlegend=False,
            marker=dict(size=7, color=POWER_COLOUR, opacity=0.8), hoverinfo="text",
            text=[_power_locality_hover(k, v[3]) for k, v in loose.items()]))
    # Bigger icon for a bigger outage, bucketed (one size per symbol trace).
    by_px = {}
    for o, text in marks:
        by_px.setdefault(power_icon_px(o["customers_off"]), []).append((o, text))
    for px in sorted(by_px, reverse=True):
        sub = by_px[px]
        traces.append(go.Scattermap(
            mode="markers", lat=[o["latitude"] for o, _ in sub],
            lon=[o["longitude"] for o, _ in sub],
            name="Power outage", legendgroup="power",
            showlegend=not any(t.name == "Power outage" for t in traces),
            marker=map_icons.marker("wd-power-outage", px=int(px)),
            hoverinfo="text", text=[t for _, t in sub],
            customdata=[o["ref"] or "" for o, _ in sub]))
    return traces, fills


def _power_since(o):
    first = pd.to_datetime(o.get("first_seen"), errors="coerce")
    return "" if pd.isna(first) else f"{first:%H:%M} {first.day} {first:%b}"


def _power_outage_line(o):
    return "%s · %s customers off" % (
        ("Outage %s" % o["ref"]) if o["ref"] else "Outage",
        "{:,}".format(o["customers_off"]))


def _power_hover(o):
    names = [m["display"] for m in o["members"]]
    shown = names[:POWER_HOVER_LOCALITIES]
    more = len(names) - len(shown)
    lines = ["<b>Power outage%s</b>" % ((" " + o["ref"]) if o["ref"] else ""),
             "%s customers off%s" % ("{:,}".format(o["customers_off"]),
                                     (" · " + o["type"]) if o["type"] else "")]
    since = _power_since(o)
    if since:
        lines.append("Since " + since)
    lines.append("%d %s: %s%s" % (len(names), "locality" if len(names) == 1
                                  else "localities", ", ".join(shown),
                                  " +%d more" % more if more else ""))
    missing = len(names) - o["mapped"]
    if o["mapped"] and missing:
        lines.append("%d not outlined (no boundary match)" % missing)
    return "<br>".join(lines)


def _power_locality_hover(name, outage_lines):
    lines = ["<b>%s</b>" % name] + list(dict.fromkeys(outage_lines))
    return "<br>".join(lines)


# (customers off at least, icon px)
POWER_ICON_STEPS = [(1000, 28), (100, 22), (0, 17)]


def power_icon_px(customers):
    try:
        n = float(customers)
    except (TypeError, ValueError):
        n = 0
    n = 0 if n != n else n
    for floor, px in POWER_ICON_STEPS:
        if n >= floor:
            return px
    return POWER_ICON_STEPS[-1][1]


def render_rain(df):
    if df is None or df.empty:
        return [], []
    df = df.dropna(subset=["latitude", "longitude"])
    df = df[df["rain_since_9am_mm"].fillna(0) > 0]
    if df.empty:
        return [], []
    df = df.assign(_band=[map_icons.rain_band(v) for v in df["rain_since_9am_mm"]])
    traces = []
    for band in sorted(df["_band"].unique()):
        sub = df[df["_band"] == band]
        name = "wd-rain-%d" % band
        traces.append(go.Scattermap(
            mode="markers", lat=sub["latitude"], lon=sub["longitude"],
            name=map_icons.ICONS[name]["label"] + " since 9am", legendgroup="rain",
            marker=map_icons.marker(name, px=16 + 2 * int(band)),
            hoverinfo="text",
            text=["<b>%s</b><br>%.1f mm since 9am" % (_val(r, "name") or "AWS",
                                                      r["rain_since_9am_mm"])
                  for _, r in sub.iterrows()]))
    return traces, []


def render_wind(df):
    """AWS wind gusts — the observation that matters alongside storms, fires
    and warnings. Uses the AWS station coordinates already in the registry; no
    new geocoding."""
    if df is None or df.empty or "wind_gust_kmh" not in df.columns:
        return [], []
    df = df.dropna(subset=["latitude", "longitude", "wind_gust_kmh"])
    df = df[df["wind_gust_kmh"] >= WIND_LAYER_MIN_GUST_KMH]
    if df.empty:
        return [], []
    text = ["<b>%s</b><br>Gust %.0f km/h%s<br>Observed %s" % (
                _val(r, "name") or "AWS", r["wind_gust_kmh"],
                (" · wind %s %.0f km/h" % (r["wind_direction"], r["wind_speed_kmh"]))
                if _val(r, "wind_direction") and pd.notna(r.get("wind_speed_kmh"))
                else "",
                _val(r, "obs_time") or "—")
            for _, r in df.iterrows()]
    direction = (df["wind_direction"] if "wind_direction" in df.columns
                 else pd.Series([None] * len(df), index=df.index))
    df = df.assign(_text=text,
                   _band=[map_icons.gust_band(g) for g in df["wind_gust_kmh"]],
                   _angle=[map_icons.downwind_degrees(d) for d in direction])
    traces = []
    # An arrow pointing the way the wind blows; a station that reports no
    # direction gets a round gust marker instead of an arrow pointing north.
    for band in sorted(df["_band"].unique()):
        sub = df[df["_band"] == band]
        name = "wd-gust-%d" % band
        px = 18 + 3 * int(band)
        label = map_icons.ICONS[name]["label"]
        arrows, calm = sub[sub["_angle"].notna()], sub[sub["_angle"].isna()]
        if not arrows.empty:
            traces.append(go.Scattermap(
                mode="markers", lat=arrows["latitude"], lon=arrows["longitude"],
                name=label, legendgroup="wind",
                marker=map_icons.marker(name, px=px,
                                        angle=[float(a) for a in arrows["_angle"]]),
                hoverinfo="text", text=list(arrows["_text"])))
        if not calm.empty:
            traces.append(go.Scattermap(
                mode="markers", lat=calm["latitude"], lon=calm["longitude"],
                name=label, legendgroup="wind", showlegend=arrows.empty,
                marker=map_icons.marker(name + "-calm", px=px - 2),
                hoverinfo="text", text=list(calm["_text"])))
    return traces, []


# Draw order (back to front) and the renderer for each layer.
RENDERERS = {
    "burn": render_burn,
    "fire": render_fire,
    "bomwarn": render_bomwarn,
    "flood": render_flood,
    "roads": render_roads,
    "storm": render_storm,
    "power": render_power,
    "rain": render_rain,
    "wind": render_wind,
}
LAYER_ORDER = ("burn", "bomwarn", "fire", "flood", "roads", "storm", "power", "rain",
               "wind")

# Where the LIVE map gets each layer's data. Replay passes its own provider
# returning historical frames for the same keys.
LIVE_SOURCES = {
    "fire": fire_data.active_incidents,
    "bomwarn": weather_data.current_warning_areas,
    "flood": flood_data.map_gauges,
    "roads": roads_data.active_disruptions,
    "storm": storm_data.active_cells,
    "power": power_data.map_outages,
    "rain": weather_data.latest_aws_rainfall,
    "wind": weather_data.latest_aws_observations,
}


def live_source(key):
    """Current data for one layer key."""
    fetch = LIVE_SOURCES.get(key)
    return fetch() if fetch else None


def build_layers(on, source=live_source):
    """(traces, fills) for the enabled layers, in draw order.

    `source(key)` supplies each layer's DataFrame — current state for the live
    map, `history.state_at(t)` for replay. Only enabled layers are fetched, and
    one layer failing never costs the rest of the map.
    """
    traces, fills = [], []
    for key in LAYER_ORDER:
        if key not in on:
            continue
        try:
            df = source(key)
        except Exception:
            log.exception("Unified map: %s layer data unavailable", key)
            continue
        try:
            layer_traces, layer_fills = RENDERERS[key](df)
        except Exception:
            log.exception("Unified map: %s layer failed to render", key)
            continue
        traces += layer_traces
        fills += layer_fills
    return traces, fills


def map_figure(on, dark, source=live_source, center=None, zoom=5.4,
               uirevision="unified-map", basemap="open-street-map"):
    """The shared map figure. Live and replay differ only in `source`.
    `basemap` is the tile style (the walls choose light/dark: app/basemap.py)."""
    fig = go.Figure()
    traces, fills = build_layers(on, source)
    for trace in traces:
        fig.add_trace(trace)
    if not traces:
        # With no map traces Plotly falls back to a cartesian plot and draws
        # bare numbered axes where the map should be. One empty Scattermap
        # keeps it a map — which is what "nothing was happening here" should
        # look like, and Replay hits this on every quiet moment.
        fig.add_trace(go.Scattermap(lat=[], lon=[], mode="markers",
                                       showlegend=False, hoverinfo="skip"))
    map_cfg = dict(style=basemap, center=center or VIC_CENTER, zoom=zoom)
    if fills:
        map_cfg["layers"] = fills
    fig.update_layout(
        map=map_cfg,
        legend=dict(orientation="h", y=1.02, font=dict(size=11)),
        # Pin the view across auto-refreshes so panning/zooming isn't reset.
        uirevision=uirevision)
    return ui.apply_theme(fig, dark)


def layout():
    return html.Div([
        html.H2("Unified Map"),
        html.Div([
            html.Div([
                html.H4("Layers"),
                dcc.Checklist(id="unified-layers", options=LAYER_OPTIONS,
                              value=DEFAULT_LAYERS,
                              labelStyle={"display": "block"}),
                html.Div("Legend entries are also clickable to isolate a layer. "
                         "Flood gauges are matched to BoM Water Data Online "
                         "coordinates (~77% of gauges; the rest are being "
                         "filled in).", className="muted",
                         style={"marginTop": "8px", "fontSize": "12px"}),
                dcc.Link("Map key — what every symbol means", href="/map/key",
                         className="map-key-link"),
            ], className="panel"),
        ], className="panel-row"),
        dcc.Interval(id="unified-interval", interval=60_000, n_intervals=0),
        html.Div(id="unified-summary", className="muted", style={"margin": "10px 0"}),
        html.Div(id="unified-kpis", className="kpi-row"),
        html.Div(dcc.Graph(id="unified-map", style={"height": "78vh"},
                           config=ui.MAP_CONFIG),
                 className="graph-card"),
    ])


def register_callbacks(app):
    @app.callback(
        Output("unified-summary", "children"),
        Output("unified-kpis", "children"),
        Output("unified-map", "figure"),
        Input("unified-interval", "n_intervals"),
        Input("unified-layers", "value"),
        Input("theme-store", "data"))
    def refresh(_, on, dark):
        on = on if on is not None else DEFAULT_LAYERS
        dark = bool(dark)

        fire_c = fire_data.latest_counts()
        roads_c = roads_data.latest_counts()
        storm_c = storm_data.latest_counts()
        power_t = power_data.latest_totals() or {}
        customers_off = power_t.get("customers_off")
        flooding = flood_data.flooding_station_count()

        kpis = [
            ui.kpi_card("Active Fires", str(fire_c["active_fires"]),
                        "#ff5722" if fire_c["active_fires"] else "#2ca02c"),
            # One card per level and none of them labelled "fire": these are
            # every VicEmergency warning (flood and storm too), and summing the
            # levels lets one stand in for another.
            ui.kpi_card("Emergency Warnings", str(fire_c["emergency"]),
                        "#d62728" if fire_c["emergency"] else None),
            ui.kpi_card("Watch & Act", str(fire_c["watch_act"]),
                        "#ff7f0e" if fire_c["watch_act"] else None),
            ui.kpi_card("Advice", str(fire_c["advice"]),
                        "#e6c700" if fire_c["advice"] else None),
            ui.kpi_card("Gauges ≥ Minor", str(flooding),
                        "#e6c700" if flooding else None),
            ui.kpi_card("Road Closures", str(roads_c["closures"]),
                        "#d62728" if roads_c["closures"] else None),
            ui.kpi_card("Storm Cells (strong)", str(storm_c["strong"]),
                        "#d62728" if storm_c["strong"] else None),
            ui.kpi_card("Customers Off Supply",
                        "{:,}".format(int(customers_off)) if customers_off is not None else "—",
                        "#7048e8" if customers_off else None),
        ]

        summary = ("One map, live layers: %d fire/incident event(s), %d gauge(s) "
                   "at/above minor, %d road disruption(s), %d storm cell(s)." % (
                       fire_c["total"], flooding, roads_c["total"], storm_c["total"]))
        return summary, kpis, map_figure(on, dark)
