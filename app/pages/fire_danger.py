# Passive Monitor — Copyright (c) 2026 SirTophamMatt. All rights reserved.
"""Fire danger season (public, read-only): CFA's Fire Danger Rating for every
district on every day, with Total Fire Bans. Model: `app.fire_season`.

Corrections, review flags and the workbook stay in the Intel Tool; a corrected
day is only marked as corrected here, never why.
"""
from datetime import datetime, time, timedelta

import plotly.graph_objects as go
from dash import Input, Output, dcc, html

from app import fire_season as model
from app import ui
from app.modules.fdr import model as fdr

PATH = "/fire-danger"
CFA_URL = "https://www.cfa.vic.gov.au/warnings-restrictions/total-fire-bans-and-ratings"
REFRESH_MS = 300_000

VIEWS = [("days", "Every day"), ("months", "By month")]
TOTALS = [("high", "High"), ("extreme", "Extreme"), ("catastrophic", "Cat."),
          ("bans", "Fire bans")]
MARGIN_L, MARGIN_R, MARGIN_T, MARGIN_B = 190, 236, 34, 8
ROW_PX = 32
# A day is never narrower than this, so a whole year still fits a desktop screen;
# a phone scrolls sideways.
MIN_DAY_PX = 2.2
# (No Rating, not recorded, label text on No Rating) by theme.
GREYS = {True: ("#46505e", "#1f2937", "#ffffff"), False: ("#c3cad3", "#eef1f5", "#0b0b0b")}
LOWER = "#2672c4"


def layout():
    choices = model.options()
    return html.Div([
        html.Div([
            html.Div([
                html.H2("Fire danger season", style={"margin": "0 0 4px"}),
                html.Div(id="fs-meta", className="muted"),
            ], className="tl-title"),
            html.Div([
                dcc.Dropdown(id="fs-season", className="dropdown fs-season", clearable=False,
                             options=[{"label": n, "value": y} for n, y in choices],
                             value=choices[0][1]),
                dcc.RadioItems(id="fs-view", value="days", className="tl-chips",
                               options=[{"label": n, "value": k} for k, n in VIEWS]),
                dcc.Checklist(id="fs-bans", value=[], className="tl-chips",
                              options=[{"label": "Total Fire Bans only", "value": "on"}]),
            ], className="tl-controls link-filters"),
        ], className="tl-top"),
        html.Div([
            html.H4(id="fs-title", style={"margin": "0 0 4px"}),
            html.Div(id="fs-sub", className="muted fs-sub"),
            html.Div(id="fs-key", className="fs-key"),
            html.Div(html.Div(dcc.Graph(id="fs-graph", figure=_empty(True),
                                        config={"displayModeBar": False}),
                              id="fs-chart"), className="fs-scroll"),
        ], className="panel"),
        html.Div([
            html.Div(id="fs-check", className="panel"),
            html.Div(id="fs-worst", className="panel"),
        ], className="fs-pair"),
        html.Div([
            "Ratings and Total Fire Bans are CFA's, collected from its public feed. "
            "For today's rating and what you can and can't do, go to ",
            html.A("cfa.vic.gov.au", href=CFA_URL, target="_blank", rel="noopener",
                   className="map-key-link"), ".",
        ], className="muted fs-sub"),
        dcc.Interval(id="fs-tick", interval=REFRESH_MS),
    ])


def _empty(dark):
    fig = ui.apply_theme(go.Figure(), dark)
    fig.update_layout(height=200)
    fig.update_xaxes(visible=False)
    fig.update_yaxes(visible=False)
    return fig


def _date(d, year=False):
    return "%d %s" % (d.day, d.strftime("%B %Y" if year else "%B"))


def _join(names):
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def meta(m):
    days = m["days"]
    text = "CFA ratings, %s to %s. " % (_date(days[0], days[0].year != days[-1].year),
                                        _date(days[-1], True))
    names, n = model.leaders(m)
    if not n:
        return text + "No district has reached Extreme."
    who = _join(names) if len(names) <= 3 else "%d districts" % len(names)
    return text + "%s %s had the most days at Extreme or above, with %d%s." % (
        who, "has" if len(names) == 1 else "have", n, "" if len(names) == 1 else " each")


def notes(m):
    out = []
    if m["partial"]:
        out.append("Collection began on %s, so earlier days are not here."
                   % _date(m["days"][0], True))
    if m["workbook"]:
        out.append("%s district-days come from the FDR Daily Statistics workbook, where CFA's "
                   "feed has no confirmed rating." % "{:,}".format(m["workbook"]))
    if m["missing"]:
        out.append("%s of %s district-days were not recorded and are not counted." % (
            "{:,}".format(m["missing"]),
            "{:,}".format(len(m["days"]) * len(fdr.DISTRICTS))))
    if m["ongoing"]:
        out.append("Today's can still change.")
    return " ".join(out)


def key(dark, bans_only):
    grey, missing, _ = GREYS[dark]
    items = [] if bans_only else [(grey if r == "No Rating" else fdr.COLOURS[r], r)
                                  for r in fdr.RATINGS]
    if bans_only:
        items = [("var(--accent)", "Total Fire Ban"), (grey, "No ban")]
    return [html.Span([html.I(style={"background": c}), n])
            for c, n in items + [(missing, "Not recorded")]]


def _hover(name, d, c):
    lines = ["<b>%s</b>, %s" % (name, d.strftime("%a %d %b %Y")),
             c["label"] or "Not recorded: " + c["why"]]
    if c["change"]:
        lines.append(c["change"])
    lines.append({True: "Total Fire Ban", False: "No Total Fire Ban",
                  None: "Total Fire Ban not confirmed"}[c["ban"]])
    if c["workbook"]:
        lines.append("From the FDR Daily Statistics workbook")
    if c["corrected"]:
        lines.append("Corrected by hand")
    return "<br>".join(lines)


def _scale(colours):
    n = len(colours)
    return [[x, c] for i, c in enumerate(colours) for x in (i / n, (i + 1) / n)]


def _frame(fig, dark, text, muted, m):
    """Height, margins, district names, and the season totals on the right."""
    names = fdr.DISTRICTS
    fig.update_layout(
        height=MARGIN_T + MARGIN_B + ROW_PX * len(names), dragmode=False,
        margin=dict(l=MARGIN_L, r=MARGIN_R, t=MARGIN_T, b=MARGIN_B),
        font=dict(family="Segoe UI, system-ui, sans-serif", color=text),
        hoverlabel=dict(align="left"), showlegend=False)
    fig.update_yaxes(range=[len(names) - 0.5, -0.5], fixedrange=True, showgrid=False,
                     zeroline=False, ticks="", showticklabels=False)
    fig.update_xaxes(side="top", fixedrange=True, showgrid=False, zeroline=False, ticks="",
                     tickfont=dict(size=12, color=muted))
    for i, name in enumerate(names):
        fig.add_annotation(x=0, xref="paper", xanchor="left", xshift=-MARGIN_L + 2, y=i,
                           yref="y", text=name, showarrow=False, font=dict(size=13.5))
    for j, (k, label) in enumerate(TOTALS):
        shift = 34 + j * 55
        fig.add_annotation(x=1, xref="paper", xshift=shift, xanchor="center", y=1,
                           yref="paper", yanchor="bottom", yshift=5, text=label,
                           showarrow=False, font=dict(size=12, color=muted))
        for i, name in enumerate(names):
            v = m["totals"][name][k]
            fig.add_annotation(x=1, xref="paper", xshift=shift, xanchor="center", y=i,
                               yref="y", text="<b>%d</b>" % v if v else "0",
                               showarrow=False,
                               font=dict(size=13.5, color=text if v else muted))
    return fig


def figure(m, dark, view="days", bans_only=False):
    text, muted = ("#e8eaed", "#a3abb5") if dark else ("#1b1f24", "#5f6368")
    accent = "#4ea1ff" if dark else "#1a73e8"
    grey, missing, on_grey = GREYS[dark]
    fig = ui.apply_theme(go.Figure(), dark)
    if view == "months":
        return _frame(_months(fig, m, bans_only, dark), dark, text, muted, m)
    days, names = m["days"], fdr.DISTRICTS
    if bans_only:
        z = [[-1 if c["ban"] is None else int(c["ban"]) for c in m["cells"][k]] for k in names]
        colours = [missing, grey, accent]
    else:
        z = [[-1 if c["rank"] is None else c["rank"] for c in m["cells"][k]] for k in names]
        colours = [missing, grey] + [fdr.COLOURS[r] for r in fdr.RATINGS[1:]]
    fig.add_trace(go.Heatmap(
        x=days, y=list(range(len(names))), z=z, zmin=-1.5, zmax=len(colours) - 1.5,
        colorscale=_scale(colours), showscale=False, xgap=1.5 if len(days) <= 120 else 0.5 if len(days) <= 200 else 0,
        ygap=6, text=[[_hover(k, d, c) for d, c in zip(days, m["cells"][k])] for k in names],
        hovertemplate="%{text}<extra></extra>"))
    if not bans_only:
        dots = [(d, i, on_grey if c["rank"] == 0 else text if c["rank"] is None
                 else fdr.TEXT_ON[fdr.RATINGS[c["rank"]]])
                for i, k in enumerate(names) for d, c in zip(days, m["cells"][k]) if c["ban"]]
        if dots:
            fig.add_trace(go.Scatter(
                x=[d for d, _, _ in dots], y=[i for _, i, _ in dots], mode="markers",
                hoverinfo="skip", marker=dict(size=5 if len(days) <= 150 else 3, color=[c for _, _, c in dots])))
    # The first of each month, the 15th while there is room, and where it begins.
    ticks = [d for d in days if d.day == 1 or (d.day == 15 and len(days) <= 120)]
    if not ticks or (ticks[0] - days[0]).days > 6:
        ticks.insert(0, days[0])
    fig.update_xaxes(
        # Datetimes: a plain date drops the half day and cuts the end cells in two.
        range=[datetime.combine(days[0], time()) - timedelta(hours=12),
               datetime.combine(days[-1], time()) + timedelta(hours=12)],
        type="date", tickvals=ticks, tickangle=0,
        ticktext=["<b>%s</b>" % _tick(d) if d.day == 1 else _tick(d) for d in ticks])
    return _frame(fig, dark, text, muted, m)


def _tick(d):
    return "%d %s" % (d.day, d.strftime("%b"))


def _months(fig, m, bans_only, dark):
    """Days in each month at Extreme or above, or under a Total Fire Ban."""
    ramp = (["#1b2735", "#1c3a5e", "#1b5490", "#2672c4", "#4ea1ff"] if dark
            else ["#eef1f5", "#cfe0f7", "#9cc3f2", "#4a90e2", "#1a5fb4"])
    names, groups = fdr.DISTRICTS, model.months(m)

    def count(c):
        return bool(c["ban"]) if bans_only else (c["rank"] or 0) >= model.EXTREME
    z = [[sum(count(m["cells"][k][i]) for i in idx) for _, idx in groups] for k in names]
    top = max(max(row) for row in z) or 1
    what = "with a Total Fire Ban" if bans_only else "at Extreme or above"
    hover = [["<b>%s</b>, %s<br>%d of %d days %s" % (
        k, first.strftime("%B %Y"), v, len(idx), what)
        for v, (first, idx) in zip(row, groups)] for k, row in zip(names, z)]
    for i, row in enumerate(z):
        for j, v in enumerate(row):
            dark_cell = v / top > (0.8 if dark else 0.5)
            fig.add_annotation(
                x=j, y=i, text="<b>%d</b>" % v if v else "0", showarrow=False,
                font=dict(size=13, color=(("#0b0b0b" if dark_cell else "#ffffff") if dark
                                          else ("#ffffff" if dark_cell else "#0b0b0b"))))
    fig.add_trace(go.Heatmap(
        x=list(range(len(groups))), y=list(range(len(names))), z=z, zmin=0, zmax=top,
        colorscale=[[i / (len(ramp) - 1), c] for i, c in enumerate(ramp)], showscale=False,
        xgap=3, ygap=4, text=hover, hovertemplate="%{text}<extra></extra>"))
    fig.update_xaxes(range=[-0.5, len(groups) - 0.5], tickvals=list(range(len(groups))),
                     ticktext=["<b>%s</b>" % d.strftime("%b") for d, _ in groups])
    return fig


def check_panel(m):
    head = [html.H4("Did the forecast hold?", style={"margin": "0 0 4px"}),
            html.Div("What CFA was showing at 5 pm, against the rating on the day.",
                     className="muted fs-sub")]
    if not m["check"]:
        return head + [html.Div("Not enough forecasts collected yet.", className="muted")]
    parts = [("lower", "Day was lower", LOWER), ("same", "Same", "var(--border)"),
             ("higher", "Day was higher", "var(--text)")]
    head.append(html.Div([html.Span([html.I(style={"background": c}), n])
                          for _, n, c in parts], className="fs-key"))
    rows = []
    for o in m["check"]:
        name = "%d day%s ahead" % (o["lead"], "" if o["lead"] == 1 else "s")
        words = ", ".join("%s %d%%" % (n.lower(), round(100 * o[k] / o["n"]))
                          for k, n, _ in parts)
        rows.append(html.Div([
            html.Span(name),
            html.Div([html.Div("%d%%" % round(100 * o[k] / o["n"])
                               if o[k] / o["n"] >= 0.08 else "",
                               className="fs-seg fs-" + k,
                               style={"flex": "%d 1 0" % o[k], "background": c})
                      for k, _, c in parts if o[k]],
                     className="fs-bar", role="img", title="%s: %s" % (name, words),
                     **{"aria-label": "%s: %s" % (name, words)}),
        ], className="fs-check-row"))
    seen = [o for o in m["check"] if o["extreme"]]
    if seen:
        rows.append(html.Div(
            "Of the times a district reached Extreme or above, CFA was already forecasting it "
            + _join(["%d day%s ahead in %d of %d" % (
                o["lead"], "" if o["lead"] == 1 else "s", o["extreme_seen"], o["extreme"])
                for o in seen]) + ".", className="muted fs-sub",
            style={"marginTop": "10px"}))
    return head + rows


def worst_panel(m):
    head = html.H4("Worst days", style={"margin": "0 0 10px"})
    if not m["worst"]:
        return [head, html.Div("No day has reached Extreme or had a Total Fire Ban.",
                               className="muted")]

    def pill(rank):
        if rank is None:
            return html.Span("Not recorded", className="muted")
        r = fdr.RATINGS[rank]
        return html.Span(r, className="fs-pill", style={"background": fdr.COLOURS.get(r),
                                                        "color": fdr.TEXT_ON[r]})
    return [head, html.Div(html.Table([
        html.Thead(html.Tr([html.Th(x, scope="col") for x in (
            "Day", "Highest rating", "Extreme or above", "Total Fire Bans")])),
        html.Tbody([html.Tr([
            html.Th(w["date"].strftime("%a %d %b"), scope="row"), html.Td(pill(w["rank"])),
            html.Td(w["extreme"]), html.Td(w["bans"])]) for w in m["worst"]]),
    ], className="fs-table"), className="fs-scroll"),
        html.Div("Counts are districts, out of nine.", className="muted fs-sub",
                 style={"marginTop": "10px"})]


def register_callbacks(app):
    @app.callback(
        Output("fs-meta", "children"),
        Output("fs-title", "children"),
        Output("fs-sub", "children"),
        Output("fs-key", "children"),
        Output("fs-graph", "figure"),
        Output("fs-chart", "style"),
        Output("fs-check", "children"),
        Output("fs-worst", "children"),
        Input("fs-season", "value"),
        Input("fs-view", "value"),
        Input("fs-bans", "value"),
        Input("theme-store", "data"),
        Input("fs-tick", "n_intervals"))
    def render(year, view, bans, theme, _n):
        dark, bans_only = bool(theme), bool(bans)
        m = model.current(year) if isinstance(year, int) else None
        if m is None:
            text = "No fire danger ratings have been collected for this season."
            return text, "Every district, every day", "", [], _empty(dark), {}, "", ""
        by_month = view == "months"
        if by_month:
            title = "Days with a Total Fire Ban" if bans_only else "Days at Extreme or above"
            sub = "By district and month. Totals on the right are for the season."
        else:
            title = "Every district, every day"
            sub = ("Totals on the right are days." if bans_only else
                   "A dot marks a Total Fire Ban. Totals on the right are days.")
        width = MARGIN_L + MARGIN_R + max(
            480, 0 if by_month else MIN_DAY_PX * len(m["days"]))
        return (meta(m), title, " ".join([sub, notes(m)]),
                [] if by_month else key(dark, bans_only),
                figure(m, dark, view, bans_only), {"minWidth": "%dpx" % width},
                check_panel(m), worst_panel(m))
