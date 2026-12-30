# Passive Monitor — Copyright (c) 2026 SirTophamMatt. All rights reserved.
"""Fire Danger Ratings — Intel Tool page (``/intel/fdr``).

Behind the Intel Tool's shared password, like the Operational Summary: every
callback re-checks ``intel.unlocked()`` server-side, because Dash serves every
callback whether or not its page was rendered.

Reads only what the FDR collector stored (``app.modules.fdr``) — opening the
page never fetches CFA. "Fetch now" runs one collection inline.
"""
import base64
import datetime
import logging

from dash import ALL, Input, Output, State, ctx, dash_table, dcc, html, no_update
from dash.exceptions import PreventUpdate

from app import fire_season, ui
from app.config import load_config
from app.modules.fdr import model, resolve, store, workbook, workbook_import
from app.pages import intel

log = logging.getLogger(__name__)

PATH = "/intel/fdr"
FORECAST_DAYS = 4
SHORT = {"Mallee": "Mallee", "Wimmera": "Wimmera", "Northern Country": "N Country",
         "North Central": "N Central", "North East": "N East",
         "East Gippsland": "E Gipps", "West and South Gippsland": "W&S Gipps",
         "Central": "Central", "South West": "S West"}
STATE_MARK = {"preliminary": "·", "conflict": "⚠", "unrecognised": "?"}


def _today():
    return model.today()


# --------------------------------------------------------------------------- #
# Layout
# --------------------------------------------------------------------------- #
def layout():
    return html.Div([
        html.H2("Intel Tool"),
        html.Div(intel.body_for(PATH), id="intel-body"),
    ])


def body():
    t = _today()
    return html.Div([
        intel.tabs(PATH),
        dcc.Interval(id="fdr-tick", interval=60_000),
        html.Div([
            html.Div([
                html.H4("Fire Danger Ratings & Total Fire Bans",
                        style={"margin": "0 0 4px"}),
                html.Div(id="fdr-status", className="muted"),
            ], style={"flex": "1"}),
            html.Button("Fetch now", id="fdr-fetch", className="btn btn-primary"),
        ], className="panel", style={"display": "flex", "alignItems": "center",
                                     "gap": "12px"}),
        html.Div(id="fdr-fetch-msg", className="muted", style={"margin": "6px 0"}),

        html.Div([
            html.H4("Current forecast"),
            html.Div(id="fdr-forecast"),
            html.Div(["Source: ",
                      html.A("CFA — Total Fire Bans and Fire Danger Ratings",
                             href="https://www.cfa.vic.gov.au/warnings-restrictions/"
                                  "total-fire-bans-and-ratings",
                             target="_blank", rel="noopener"),
                      ". · = preliminary (not yet confirmed on the day) · "
                      "⚠ = sources disagree · ? = unrecognised value. Always check "
                      "CFA for the current official rating."],
                     className="muted", style={"marginTop": "6px"}),
        ], className="panel"),

        html.Div([
            html.H4("Season record"),
            html.Div([
                dcc.DatePickerRange(
                    id="fdr-range", display_format="DD/MM/YYYY",
                    start_date=(t - datetime.timedelta(days=20)).isoformat(),
                    end_date=t.isoformat()),
            ], className="stats-filters", style={"marginBottom": "8px"}),
            html.Div(id="fdr-season"),
        ], className="panel"),

        html.Div([
            html.H4("Revision history"),
            html.Div([
                dcc.DatePickerSingle(id="fdr-hist-date", date=t.isoformat(),
                                     display_format="DD/MM/YYYY"),
            ], className="stats-filters", style={"marginBottom": "8px"}),
            html.Div(id="fdr-history"),
        ], className="panel"),

        html.Div([
            html.H4("Needs review"),
            _static_table("fdr-flag-table", FLAG_COLS),
            html.Button("Mark selected resolved", id="fdr-flag-resolve", className="btn",
                        style={"marginTop": "8px"}),
            html.Span(id="fdr-flag-msg", className="muted", style={"marginLeft": "8px"}),
        ], className="panel"),

        html.Div([
            html.H4("Amend a day"),
            html.P("Choose the day, change any ratings or Total Fire Bans, give a reason "
                   "and save. Only what you change is saved. What CFA published is kept, "
                   "and your amendment stays in force until you revoke it below, even if "
                   "CFA's feed changes later.", className="muted"),
            html.Div([
                html.Div(dcc.DatePickerSingle(id="fdr-day-date", date=t.isoformat(),
                                              display_format="DD/MM/YYYY"),
                         style={"width": "190px"}),
                html.Button("Set blank bans to No", id="fdr-day-no", className="btn"),
            ], className="stats-filters", style={"alignItems": "center"}),
            dcc.Store(id="fdr-day-base"),
            html.Div(id="fdr-day-rows", className="stats-filters fdr-day"),
            html.Div([
                dcc.Input(id="fdr-day-reason", maxLength=500, className="text-input",
                          placeholder="Reason (required), e.g. TFB missed by the feed",
                          style={"flex": "1 1 280px", "maxWidth": "460px"}),
                html.Button("Save amendments", id="fdr-day-save",
                            className="btn btn-primary"),
            ], style={"display": "flex", "gap": "8px", "flexWrap": "wrap"}),
            html.Div(id="fdr-day-msg", className="muted", role="status",
                     style={"marginTop": "6px"}),
        ], className="panel"),

        html.Div([
            html.H4("Amendments in force"),
            html.Details([html.Summary("Amend one value, Multi Day or a comment"),
                          html.Div([
                dcc.DatePickerSingle(id="fdr-ovr-date", date=t.isoformat(),
                                     display_format="DD/MM/YYYY"),
                dcc.Dropdown(id="fdr-ovr-field", clearable=False, value="rating",
                             options=[{"label": "Rating", "value": "rating"},
                                      {"label": "Total Fire Ban", "value": "tfb"},
                                      {"label": "Multi Day (whole day)", "value": "multi"},
                                      {"label": "Comment (whole day)", "value": "comment"}],
                             style={"width": "200px"}),
                dcc.Dropdown(id="fdr-ovr-district", clearable=False, value=model.DISTRICTS[0],
                             options=[{"label": d, "value": d} for d in model.DISTRICTS]
                             + [{"label": "Whole day", "value": "*"}],
                             style={"width": "220px"}),
                dcc.Input(id="fdr-ovr-value", placeholder="e.g. High, High/Extreme, YES",
                          className="text-input"),
                dcc.Input(id="fdr-ovr-reason", placeholder="Reason (required)",
                          className="text-input", style={"minWidth": "260px"}),
                html.Button("Save correction", id="fdr-ovr-save", className="btn btn-primary"),
            ], className="stats-filters",
                style={"display": "flex", "gap": "8px", "flexWrap": "wrap",
                       "alignItems": "center", "marginTop": "8px"})]),
            html.Div(id="fdr-ovr-msg", className="muted", style={"margin": "6px 0"}),
            _static_table("fdr-ovr-table", OVR_COLS),
            html.Button("Revoke selected", id="fdr-ovr-revoke", className="btn",
                        style={"marginTop": "8px"}),
        ], className="panel"),

        html.Div([
            html.H4("Workbook"),
            html.P(["Upload the FDR Daily Statistics workbook to see exactly which cells "
                    "would change, then download the filled copy. Days that have started "
                    "get confirmed values; if a rating changed during the day the latest "
                    "is recorded and Comments says when it changed. A Total Fire Ban is YES, "
                    "with its districts named in Comments. Days still to come "
                    "get CFA's current forecast marked ", html.Code("(forecast)"),
                    " — it may change, is replaced when the day starts, and is not "
                    "counted by the summary table. Formulas, formatting, dropdowns and "
                    "anything typed by hand are left alone. ",
                    html.Code("[FDR]"), " marks this tool's part of a comment."],
                   className="muted"),
            dcc.Upload(html.Button("Choose workbook…", className="btn"),
                       id="fdr-upload", accept=".xlsx,.xlsm", max_size=30 * 1024 * 1024),
            html.Div(id="fdr-wb-plan", style={"marginTop": "10px"}),
            html.Button("Download filled workbook", id="fdr-wb-fill",
                        className="btn btn-primary", style={"marginTop": "8px"}),
            dcc.Download(id="fdr-wb-download"),
            html.Div(id="fdr-wb-msg", className="muted", style={"marginTop": "6px"}),
            html.Hr(),
            html.B("Fill gaps from the workbook"),
            html.P("Uses the ratings and Total Fire Bans in the workbook you chose above for "
                   "days CFA's feed was not collected. It never replaces a value from the "
                   "feed or a correction, and today is the last day read.",
                   className="muted"),
            html.Div(id="fdr-wbi-plan"),
            html.Div([
                html.Button("Fill gaps from this workbook", id="fdr-wbi-run",
                            className="btn btn-primary"),
                html.Button("Remove workbook values", id="fdr-wbi-clear", className="btn"),
            ], style={"display": "flex", "gap": "8px", "flexWrap": "wrap",
                      "marginTop": "8px"}),
            html.Div(id="fdr-wbi-msg", className="muted", style={"marginTop": "6px"}),
            html.Hr(),
            html.Div(id="fdr-wb-server"),
            html.Button("Update server workbook now", id="fdr-wb-server-run",
                        className="btn", style={"marginTop": "6px"}),
            html.Div(id="fdr-wb-server-msg", className="muted", style={"marginTop": "6px"}),
        ], className="panel"),
    ])


# --------------------------------------------------------------------------- #
# Renderers
# --------------------------------------------------------------------------- #
def _cell(dd, compact=False):
    """A coloured rating cell for one DistrictDay."""
    if not dd.ratings:
        txt = {"unrecognised": "?", "conflict": "⚠"}.get(dd.state, "—")
        return html.Td(txt, className="fdr-cell fdr-none",
                       title="; ".join(dd.notes) or "no rating collected")
    top = model.highest(dd.ratings)
    label = model.display(dd.ratings)
    mark = STATE_MARK.get(dd.state, "")
    tfb = " TFB" if dd.tfb == model.TFB_YES else ""
    tip = [f"{dd.district}: {label}", f"state: {dd.state}",
           f"source: {resolve.SOURCE_LABEL.get(dd.source, dd.source)}"]
    if dd.multi_detail:
        tip.append(dd.multi_detail)
    if dd.tfb:
        tip.append(f"Total Fire Ban: {dd.tfb} ({dd.tfb_state})")
    tip += dd.notes
    style = {"background": model.COLOURS[top], "color": model.TEXT_ON[top]}
    if dd.state == "preliminary":
        style["opacity"] = 0.75
        style["fontStyle"] = "italic"
    return html.Td(
        [html.Span((label if not compact else label.replace("No Rating", "NR"))
                   + mark),
         html.B(tfb, className="fdr-tfb") if tfb else None,
         html.Span(" M", className="fdr-multi") if dd.multi else None],
        className="fdr-cell", style=style, title="\n".join(tip))


def forecast_table(now=None):
    now = now or model.now()
    days = resolve.resolve_range(now.date(), now.date() + datetime.timedelta(
        days=FORECAST_DAYS - 1), now=now)
    head = html.Tr([html.Th("District")] + [
        html.Th(d.strftime("%a %d %b") + (" (today)" if d == now.date() else ""))
        for d in days])
    rows = [html.Tr([html.Th(dist, className="fdr-dist")] +
                    [_cell(rec.districts[dist]) for rec in days.values()])
            for dist in model.DISTRICTS]
    tfb = html.Tr([html.Th("Total Fire Ban")] + [
        html.Td(", ".join(rec.tfb_districts) if rec.tfb_any == "YES" else
                ("None declared" if rec.tfb_any == "NO" else "Not confirmed"),
                className="fdr-cell")
        for rec in days.values()])
    if not any(rec.districts[d].ratings for rec in days.values() for d in model.DISTRICTS):
        return html.Div("No forecast collected yet — use Fetch now, or check the "
                        "collector status above.", className="muted")
    return html.Table([html.Thead(head), html.Tbody(rows + [tfb])], className="fdr-grid")


def season_table(start, end, now=None):
    start, end = model.as_date(start), model.as_date(end)
    if (end - start).days > 400:
        return html.Div("Pick a range of at most 400 days.", className="error-text")
    days = resolve.resolve_range(start, end, now=now)
    head = html.Tr([html.Th("Date"), html.Th("TFB"), html.Th("Multi")] +
                   [html.Th(SHORT[d], title=d) for d in model.DISTRICTS] +
                   [html.Th("Review")])
    rows = []
    for d in sorted(days, reverse=True):
        rec = days[d]
        tfb = (", ".join(rec.tfb_districts) if rec.tfb_any == "YES" else
               "No" if rec.tfb_any == "NO" else "?")
        rows.append(html.Tr(
            [html.Td(d.strftime("%a %d/%m/%Y"), className="fdr-date"),
             html.Td(tfb, className="fdr-cell", title=tfb),
             html.Td({"YES": "Yes", "NO": "No"}.get(rec.multi, "?"),
                     className="fdr-cell",
                     title=rec.comment() or "")] +
            [_cell(rec.districts[x], compact=True) for x in model.DISTRICTS] +
            [html.Td("⚠ " + str(len(rec.review)) if rec.review else "",
                     title="\n".join(rec.review), className="fdr-cell")]))
    return html.Div(html.Table([html.Thead(head), html.Tbody(rows)],
                               className="fdr-grid fdr-season"),
                    style={"overflowX": "auto"})


FLAG_COLS = [("valid_date", "Date"), ("district", "District"), ("kind", "Kind"),
             ("detail", "Detail"), ("created_at", "Raised")]
OVR_COLS = [("valid_date", "Date"), ("district", "District"), ("field", "Field"),
            ("value", "Value"), ("reason", "Reason"), ("entered_at", "Entered")]


def _static_table(id_, columns):
    """A selectable table that exists from the first render (a callback whose
    State component is missing never fires); callbacks only replace its data."""
    styles = ui.table_styles(True)
    return dash_table.DataTable(
        id=id_, data=[], columns=[{"name": n, "id": c} for c, n in columns],
        row_selectable="multi", selected_rows=[], page_size=15,
        style_cell={**styles["style_cell"], "whiteSpace": "normal", "height": "auto"},
        **{k: v for k, v in styles.items() if k != "style_cell"})


def _table(df, id_, dark, columns, selectable=False):
    styles = ui.table_styles(dark)
    return dash_table.DataTable(
        id=id_, data=df.to_dict("records"),
        columns=[{"name": n, "id": c} for c, n in columns],
        row_selectable="multi" if selectable else None, page_size=15,
        style_cell={**styles["style_cell"], "whiteSpace": "normal", "height": "auto"},
        **{k: v for k, v in styles.items() if k != "style_cell"})


def history_tables(d, dark):
    fc, tf = resolve.history(d)
    if fc.empty and tf.empty:
        return html.Div("Nothing stored for this date.", className="muted")
    fc = fc.assign(current=fc["is_current"].map({1: "✓", 0: ""}))
    tf = tf.assign(current=tf["is_current"].map({1: "✓", 0: ""}))
    return html.Div([
        _table(fc, "fdr-hist-fc", dark, [
            ("district", "District"), ("source", "Source"), ("revision", "Rev"),
            ("rating", "Rating"), ("status", "Status"), ("raw_text", "As published"),
            ("retrieved_at", "First seen"), ("last_seen_at", "Last seen"),
            ("seen_count", "Reads"), ("current", "Current")]),
        html.Div(style={"height": "10px"}),
        _table(tf, "fdr-hist-tfb", dark, [
            ("district", "District"), ("source", "Source"), ("revision", "Rev"),
            ("declaration_status", "TFB"), ("basis", "Basis"), ("raw_text", "As published"),
            ("retrieved_at", "First seen"), ("last_seen_at", "Last seen"),
            ("current", "Current")]),
    ])


def status_line():
    from app.collector import manager
    st = manager.status().get("fdr", {})
    last = store.last_run()
    bits = ["Collector " + ("running" if st.get("running") else "stopped")]
    cfg = load_config()["fdr"]
    bits.append(f"every {cfg['interval_minutes']} min")
    if last:
        bits.append(f"last run #{last['run_id']} {last['status']} at "
                    f"{(last.get('completed_at') or last['started_at'])[:16].replace('T', ' ')}")
    ok = store.last_success()
    if ok:
        bits.append(f"last successful read {ok[:16].replace('T', ' ')}")
    if st.get("last_error"):
        bits.append("error: " + st["last_error"][:300])
    return " · ".join(bits)


def plan_view(res):
    if res.error:
        return html.Div(res.error, className="error-text")
    lay, p = res.layout, res.plan
    changes = [{"cell": c.cell, "date": c.valid_date.strftime("%d/%m/%Y"),
                "old": "" if c.old is None else str(c.old),
                "new": "" if c.new is None else str(c.new), "why": c.reason}
               for c in p.changes]
    blocked = [{"cell": c, "date": d.strftime("%d/%m/%Y"),
                "old": "" if o is None else str(o), "new": str(n), "why": w}
               for c, d, o, n, w in p.blocked]
    styles = ui.table_styles(True)
    cols = [{"name": n, "id": i} for i, n in
            [("cell", "Cell"), ("date", "Date"), ("old", "Now"), ("new", "Would write"),
             ("why", "Why")]]

    def tbl(rows):
        return dash_table.DataTable(data=rows, columns=cols, page_size=12,
                                    style_cell={**styles["style_cell"],
                                                "whiteSpace": "normal"},
                                    **{k: v for k, v in styles.items()
                                       if k != "style_cell"})
    fc = sum(1 for c in p.changes if c.forecast)
    out = [html.Ul([html.Li(x) for x in lay.describe()], className="muted"),
           html.B(f"{len(changes)} cell(s) to write"
                  + (f" — {fc} are future-day forecasts" if fc else ""))]
    if changes:
        out.append(tbl(changes))
    if blocked:
        out += [html.B(f"{len(blocked)} cell(s) left alone", style={"display": "block",
                                                                   "marginTop": "8px"}),
                tbl(blocked)]
    if p.no_data_summary():
        out.append(html.P(p.no_data_summary(), className="muted",
                          style={"marginTop": "8px"}))
    if p.review:
        out += [html.B(f"{len(p.review)} item(s) need a person",
                       style={"display": "block", "marginTop": "8px"}),
                html.Ul([html.Li(f"{d.strftime('%d/%m/%Y')}: {n}")
                         for d, n in p.review[:60]], className="muted")]
    return html.Div(out)


def day_values(rec):
    """{district: [rating, ban]} the day's form starts from. Only what is
    confirmed: an early forecast is shown, but choosing the same value records it."""
    return {k: [model.display(dd.latest) if dd.state == "confirmed" and dd.latest else None,
                dd.tfb if dd.tfb_state == "confirmed" else None]
            for k, dd in rec.districts.items()}


def day_form(rec):
    base = day_values(rec)

    def source(dd):
        if dd.state == "confirmed":
            text = resolve.SOURCE_LABEL.get(dd.source, dd.source)
        else:
            text = {"preliminary": f"only an early forecast ({model.display(dd.latest)})",
                    "conflict": "CFA's feeds disagree",
                    "unrecognised": "CFA's value was not understood"}.get(
                        dd.state, "no rating collected")
        if dd.tfb_state == "confirmed":
            other = resolve.SOURCE_LABEL.get(dd.tfb_source, dd.tfb_source)
            return text if other == text else f"{text}; ban: {other}"
        return text + "; ban not known"
    rows = []
    for k in model.DISTRICTS:
        rating, ban = base[k]
        choices = list(model.RATINGS) + ([rating] if rating and rating not in model.RATINGS
                                         else [])
        rows.append(html.Div([
            html.B(k),
            dcc.Dropdown(id={"type": "fdr-day-rating", "k": k}, value=rating, clearable=False,
                         searchable=False, options=choices, placeholder="Not recorded"),
            dcc.RadioItems(id={"type": "fdr-day-ban", "k": k}, value=ban, inline=True,
                           options=[{"label": "Yes", "value": "YES"},
                                    {"label": "No", "value": "NO"}],
                           className="fdr-day-ban"),
            html.Span(source(rec.districts[k]), className="muted"),
        ], className="fdr-day-row"))
    head = html.Div([html.Span(x) for x in ("District", "Rating", "Total Fire Ban",
                                            "Where it came from")],
                    className="fdr-day-row fdr-day-head muted")
    return [head] + rows


def save_day(d, base, ratings, bans, reason):
    """Store what differs from the values the form was loaded with -> message.
    ratings / bans: {district: value}."""
    changes = []
    for i, (field, new) in enumerate((("rating", ratings), ("tfb", bans))):
        for k in model.DISTRICTS:
            v = new.get(k)
            if v and v != (base.get(k) or [None, None])[i]:
                changes.append((k, field, v))
    if not changes:
        return "Nothing to save: no values were changed."
    if not (reason or "").strip():
        return "Not saved: give a reason first."
    for k, field, v in changes:                 # all or nothing
        err = store.validate_override(d, k, field, v)[1]
        if err:
            return "Not saved: " + err
    for k, field, v in changes:
        store.add_override(d, k, field, v, reason, entered_by="intel")
    fire_season.clear_cache()
    n = {f: sum(c[1] == f for c in changes) for f in ("rating", "tfb")}
    parts = [f"{n[f]} {word}{'' if n[f] == 1 else 's'}" for f, word in
             (("rating", "rating"), ("tfb", "Total Fire Ban value")) if n[f]]
    return "Saved for %s: %s." % (model.as_date(d).strftime("%d/%m/%Y"), " and ".join(parts))


def import_view(r):
    """What filling gaps from an uploaded workbook would do."""
    if r.error:
        return html.Div(r.error, className="error-text")

    def day(d):
        return d.strftime("%d/%m/%Y")
    out = [html.B("%s missing rating(s) and %s missing Total Fire Ban value(s) would be filled%s"
                  % ("{:,}".format(r.fills), "{:,}".format(r.ban_fills),
                     f", {day(r.fill_dates[0])} to {day(r.fill_dates[-1])}."
                     if r.fill_dates else ".")),
           html.Div("%s value(s) already match." % "{:,}".format(r.agree), className="muted")]
    for rows, head in (
            ([f"{day(d)} {district}, {what}: {ours} here, {theirs} in the workbook"
              for d, district, what, ours, theirs in r.differ],
             "value(s) differ. What is already here is kept"),
            ([f"{day(d)}: {why}" for d, why in r.skipped], "value(s) could not be used")):
        if rows:
            more = [html.Li(f"and {len(rows) - 60} more")] if len(rows) > 60 else []
            out += [html.B(f"{len(rows)} {head}", style={"display": "block",
                                                         "marginTop": "8px"}),
                    html.Ul([html.Li(x) for x in rows[:60]] + more, className="muted")]
    return html.Div(out)


def import_status():
    i = store.workbook_import_info()
    if not i:
        return "No workbook values are in use."
    return "Holding workbook values for %s to %s (%s, imported %s)." % (
        model.as_date(i["first"]).strftime("%d/%m/%Y"),
        model.as_date(i["last"]).strftime("%d/%m/%Y"), i["name"],
        i["at"][:16].replace("T", " "))


# --------------------------------------------------------------------------- #
# Callbacks
# --------------------------------------------------------------------------- #
def _guard():
    if not intel.unlocked():
        raise PreventUpdate


def _upload_bytes(contents):
    _, b64 = contents.split(",", 1)
    return base64.b64decode(b64)


def register_callbacks(app):
    @app.callback(
        Output("fdr-status", "children"),
        Output("fdr-forecast", "children"),
        Output("fdr-fetch-msg", "children"),
        Input("fdr-tick", "n_intervals"),
        Input("fdr-fetch", "n_clicks"))
    def refresh(_n, fetch):
        _guard()
        msg = no_update
        if ctx.triggered_id == "fdr-fetch" and fetch:
            from app.collector import manager
            _, msg = manager.fetch_fdr_now()
        return status_line(), forecast_table(), msg

    @app.callback(
        Output("fdr-season", "children"),
        Input("fdr-range", "start_date"),
        Input("fdr-range", "end_date"),
        Input("fdr-tick", "n_intervals"),
        Input("fdr-ovr-msg", "children"))
    def season(start, end, _n, _m):
        _guard()
        if not start or not end:
            raise PreventUpdate
        return season_table(start, end)

    @app.callback(
        Output("fdr-history", "children"),
        Input("fdr-hist-date", "date"),
        Input("fdr-tick", "n_intervals"),
        State("theme-store", "data"))
    def hist(d, _n, theme):
        _guard()
        if not d:
            raise PreventUpdate
        return history_tables(d, theme != "light")

    @app.callback(
        Output("fdr-flag-table", "data"),
        Output("fdr-flag-table", "selected_rows"),
        Output("fdr-flag-msg", "children"),
        Input("fdr-tick", "n_intervals"),
        Input("fdr-flag-resolve", "n_clicks"),
        State("fdr-flag-table", "selected_rows"),
        State("fdr-flag-table", "data"))
    def flags(_n, resolve_clicks, selected, data):
        _guard()
        msg = ""
        if ctx.triggered_id == "fdr-flag-resolve" and resolve_clicks and selected and data:
            for i in selected:
                store.resolve_flag(data[i]["id"])
            msg = f"{len(selected)} resolved."
        elif ctx.triggered_id == "fdr-tick":
            # Keep a selection made between refreshes.
            msg = no_update
        df = store.open_flags()
        if df.empty:
            return [], [], msg if msg is not no_update else "Nothing needs review."
        keep = selected if ctx.triggered_id == "fdr-tick" else []
        return df.to_dict("records"), keep or [], msg

    @app.callback(
        Output("fdr-day-rows", "children"),
        Output("fdr-day-base", "data"),
        Input("fdr-day-date", "date"),
        Input("fdr-ovr-msg", "children"))      # reload after a save or a revoke
    def day_load(d, _m):
        _guard()
        if not d:
            raise PreventUpdate
        rec = resolve.resolve_day(d)
        # The day travels with the values, so a save can only be for this day.
        return day_form(rec), {"date": model.as_date(d).isoformat(),
                               "values": day_values(rec)}

    @app.callback(
        Output({"type": "fdr-day-ban", "k": ALL}, "value"),
        Input("fdr-day-no", "n_clicks"),
        State({"type": "fdr-day-ban", "k": ALL}, "value"),
        prevent_initial_call=True)
    def day_no(n, values):
        _guard()
        if not n:
            raise PreventUpdate
        return [v or "NO" for v in values]

    @app.callback(
        Output("fdr-day-msg", "children"),
        Output("fdr-day-reason", "value"),
        Input("fdr-day-save", "n_clicks"),
        State("fdr-day-base", "data"),
        State({"type": "fdr-day-rating", "k": ALL}, "value"),
        State({"type": "fdr-day-rating", "k": ALL}, "id"),
        State({"type": "fdr-day-ban", "k": ALL}, "value"),
        State({"type": "fdr-day-ban", "k": ALL}, "id"),
        State("fdr-day-reason", "value"),
        prevent_initial_call=True)
    def day_save(n, base, ratings, rating_ids, bans, ban_ids, reason):
        _guard()
        if not n or not base:
            raise PreventUpdate
        msg = save_day(base["date"], base["values"],
                       {i["k"]: v for i, v in zip(rating_ids, ratings)},
                       {i["k"]: v for i, v in zip(ban_ids, bans)}, reason)
        return msg, "" if msg.startswith("Saved") else no_update

    @app.callback(
        Output("fdr-ovr-msg", "children"),
        Output("fdr-ovr-table", "data"),
        Output("fdr-ovr-table", "selected_rows"),
        Input("fdr-ovr-save", "n_clicks"),
        Input("fdr-ovr-revoke", "n_clicks"),
        Input("fdr-day-msg", "children"),
        State("fdr-ovr-date", "date"),
        State("fdr-ovr-district", "value"),
        State("fdr-ovr-field", "value"),
        State("fdr-ovr-value", "value"),
        State("fdr-ovr-reason", "value"),
        State("fdr-ovr-table", "selected_rows"),
        State("fdr-ovr-table", "data"))
    def overrides(save, revoke, day_msg, d, district, field, value, reason, selected, data):
        _guard()
        msg = ""
        if ctx.triggered_id == "fdr-day-msg" and not str(day_msg).startswith("Saved"):
            raise PreventUpdate                 # nothing changed: keep what is typed
        if ctx.triggered_id == "fdr-ovr-save" and save:
            ok, msg = store.add_override(d, district, field, value, reason,
                                         entered_by="intel")
            if not ok:
                msg = "Not saved: " + msg
        elif ctx.triggered_id == "fdr-ovr-revoke" and revoke and selected and data:
            for i in selected:
                store.revoke_override(data[i]["id"])
            msg = f"{len(selected)} amendment(s) revoked."
        fire_season.clear_cache()
        df = store.overrides()
        if df.empty and not msg:
            msg = "No amendments in force."
        return msg, df.to_dict("records"), []

    @app.callback(
        Output("fdr-wb-plan", "children"),
        Input("fdr-upload", "contents"),
        State("fdr-upload", "filename"))
    def wb_plan(contents, filename):
        _guard()
        if not contents:
            raise PreventUpdate
        res, _ = workbook.fill_bytes(_upload_bytes(contents), filename or "workbook.xlsx",
                                     dry_run=True)
        return plan_view(res)

    @app.callback(
        Output("fdr-wb-download", "data"),
        Output("fdr-wb-msg", "children"),
        Input("fdr-wb-fill", "n_clicks"),
        State("fdr-upload", "contents"),
        State("fdr-upload", "filename"),
        prevent_initial_call=True)
    def wb_fill(n, contents, filename):
        _guard()
        if not n:
            raise PreventUpdate
        if not contents:
            return no_update, "Choose a workbook first."
        name = filename or "workbook.xlsx"
        res, data = workbook.fill_bytes(_upload_bytes(contents), name)
        if not res.ok:
            return no_update, "Not filled: " + (res.error or "unknown error")
        n_changes = len(res.plan.changes)
        fc = sum(1 for c in res.plan.changes if c.forecast)
        return (dcc.send_bytes(data, name),
                f"{n_changes} cell(s) written ({fc} future-day forecasts, marked "
                f"'(forecast)'); {len(res.plan.blocked)} left alone; "
                f"{len(res.plan.review)} need review.")

    @app.callback(
        Output("fdr-wbi-plan", "children"),
        Output("fdr-wbi-msg", "children"),
        Input("fdr-upload", "contents"),
        Input("fdr-wbi-run", "n_clicks"),
        Input("fdr-wbi-clear", "n_clicks"),
        State("fdr-upload", "filename"))
    def wb_import(contents, run, clear, filename):
        _guard()
        msg = ""
        if ctx.triggered_id == "fdr-wbi-clear" and clear:
            store.clear_workbook_values()
            fire_season.clear_cache()
            msg = "Workbook values removed. "
        elif ctx.triggered_id == "fdr-wbi-run" and run:
            if not contents:
                return no_update, "Choose a workbook first."
            r = workbook_import.import_bytes(_upload_bytes(contents), filename)
            if r.error:
                return import_view(r), "Not filled: " + r.error
            fire_season.clear_cache()
            return no_update, ("Done: %s rating(s) and %s Total Fire Ban value(s) filled. "
                               % ("{:,}".format(r.fills), "{:,}".format(r.ban_fills))
                               + import_status())
        plan = (import_view(workbook_import.read(_upload_bytes(contents), filename))
                if contents else no_update)
        return plan, msg + import_status()

    @app.callback(
        Output("fdr-wb-server", "children"),
        Output("fdr-wb-server-msg", "children"),
        Input("fdr-wb-server-run", "n_clicks"),
        Input("fdr-tick", "n_intervals"))
    def wb_server(n, _t):
        _guard()
        cfg = load_config()["fdr"]
        path = cfg.get("workbook_path")
        info = (html.Div(["Server workbook: ", html.Code(path),
                          " — updated after every run" if cfg.get("auto_update_workbook")
                          else " — updated only on demand"], className="muted")
                if path else html.Div("No server workbook is configured "
                                      "(config fdr.workbook_path). Use the upload above, "
                                      "or the command-line tool on your own PC.",
                                      className="muted"))
        if ctx.triggered_id != "fdr-wb-server-run" or not n:
            return info, no_update
        if not path:
            return info, "Nothing to update."
        res = workbook.update_file(path)
        if not res.ok:
            return info, "Not updated: " + res.error
        s = res.summary()
        return info, (f"{s['changes']} cell(s) written, {s['blocked']} left alone, "
                      f"{s['review']} need review."
                      + (f" Backup: {s['backup']}" if s["backup"] else ""))
