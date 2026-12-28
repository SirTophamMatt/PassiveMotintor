# Passive Monitor — Copyright (c) 2026 SirTophamMatt. All rights reserved.
"""Incidents (public): every VicEmergency incident on record — route ``/incidents``.

An admin marks one as a significant event; it then has a replay running from
when the incident started to when it finished (`app.incident_events`). Anyone
can read the list and open a replay; marking and removing re-check auth,
because Dash callbacks can be POSTed without the page.
"""
from dash import ALL, Input, Output, State, ctx, dcc, html, no_update

from app import auth, incident_events, replay
from app.incident_events import ACTIVE, ALL as ANY, CLOSED, PAGE_SIZE, SIGNIFICANT
from app.modules.fire import data as fire_data
from app.modules.fire.scraper import RESOLVED_STATUSES

PATH = "/incidents"

STATES = [
    {"label": " All", "value": ANY},
    {"label": " Active", "value": ACTIVE},
    {"label": " Closed", "value": CLOSED},
    {"label": " Significant events", "value": SIGNIFICANT},
]


def layout():
    return html.Div([
        html.H2("Incidents"),
        html.P("Every incident VicEmergency has published since this site began "
               "recording. A significant event can be replayed from when the "
               "incident started to when it finished.", className="muted"),
        html.Div([
            html.Div([
                html.H4("Find"),
                dcc.Input(id="inc-search", type="text", debounce=0.4,
                          placeholder="Place, type or agency…",
                          className="text-input wide"),
                dcc.Dropdown(id="inc-category", placeholder="All types",
                             options=incident_events.categories(),
                             style={"marginTop": "8px"}),
            ], className="panel link-filters"),
            html.Div([
                html.H4("Show"),
                dcc.RadioItems(id="inc-state", options=STATES, value=ANY,
                               className="radio-row"),
                html.Div(
                    "Mark an incident as significant to make its replay. While it is "
                    "still going the replay runs to now; it ends by itself when the "
                    "incident closes. Rename it or change its times in Admin → Event "
                    "tags." if auth.is_admin() else
                    "Marking a significant event needs an Admin login.",
                    className="muted", style={"marginTop": "8px", "fontSize": "12px"}),
            ], className="panel"),
        ], className="panel-row"),
        dcc.Interval(id="inc-interval", interval=60_000, n_intervals=0),
        dcc.Store(id="inc-page", data=0),
        html.Div(id="inc-message", className="inc-message", role="status"),
        html.Div([
            html.Span(id="inc-count", className="muted"),
            html.Button("◀ Newer", id="inc-prev", n_clicks=0, className="btn"),
            html.Button("Older ▶", id="inc-next", n_clicks=0, className="btn"),
        ], className="inc-pager"),
        html.Div(id="inc-list", className="inc-scroll"),
    ])


def _when(value):
    """'29 Dec 2026 14:05' from a stored timestamp."""
    ts = replay._to_dt(value)
    return ts.strftime("%d %b %Y %H:%M") if ts else "—"


def _actions(row, admin):
    tag_id = row["tag_id"]
    if tag_id is None:
        return [html.Button("☆ Mark significant",
                            id={"type": "inc-tag", "id": str(row["source_id"])},
                            className="btn")] if admin else []
    out = [html.Span("★ Significant", className="inc-star"),
           dcc.Link("▶ Replay", href=f"/replay?event={tag_id}",
                    className="btn btn-primary")]
    if admin:
        out.append(dcc.ConfirmDialogProvider(
            html.Button("Remove", className="btn"),
            id={"type": "inc-untag", "id": tag_id},
            message="Remove this significant event? The incident and its history "
                    "stay; any name or times set in Admin are lost."))
    return out


def _row(row, admin):
    agency = fire_data.agency_of(row["source_org"])
    kind = " – ".join(dict.fromkeys(
        str(v) for v in (row["category1"], row["category2"]) if v))
    status = str(row["status"] or "")
    if row["resolved"]:
        # One that just left the feed still has its last live status ("Going").
        final = status.strip().lower() in RESOLVED_STATUSES
        status = f"Closed ({status})" if final else "Closed"
    length = incident_events.duration(row["started"], row["finished"])
    return html.Tr([
        html.Td(row["location"] or row["headline"] or "Unknown location",
                className="inc-place"),
        html.Td(kind or "—"),
        html.Td(row["source_org"].split("/")[-1] if agency == fire_data.AGENCY_OTHER
                and row["source_org"] else fire_data.AGENCY_LABELS[agency]
                if row["source_org"] else "—"),
        html.Td(status or "—"),
        html.Td(row["size"] or "—"),
        html.Td(_when(row["started"]), className="inc-time"),
        html.Td(_when(row["finished"]) if row["resolved"] else "Still going",
                className="inc-time"),
        html.Td(replay.format_duration(length) if length is not None else "—",
                className="inc-time"),
        html.Td(html.Div(_actions(row, admin), className="inc-actions")),
    ], className="inc-significant" if row["tag_id"] is not None else "")


def table(rows, admin):
    if not rows:
        return html.Div("No incidents match.", className="panel")
    heads = ["Incident", "Type", "Agency", "Status", "Size", "Started",
             "Finished", "Duration", "Replay"]
    return html.Table([
        html.Thead(html.Tr([html.Th(h) for h in heads])),
        html.Tbody([_row(r, admin) for r in rows]),
    ], className="trend-table inc-table")


def _act(trigger):
    """Carry out one press. Returns the message for the admin."""
    if trigger["type"] == "inc-tag":
        name = incident_events.tag(trigger["id"])
        return f"★ {name} is now a significant event. Press Replay to open it."
    incident_events.untag(trigger["id"])
    return "Significant event removed."


def register_callbacks(app):
    @app.callback(
        Output("inc-list", "children"),
        Output("inc-count", "children"),
        Output("inc-page", "data"),
        Output("inc-prev", "disabled"),
        Output("inc-next", "disabled"),
        Output("inc-message", "children"),
        Input("inc-interval", "n_intervals"),
        Input("inc-search", "value"),
        Input("inc-category", "value"),
        Input("inc-state", "value"),
        Input("inc-prev", "n_clicks"),
        Input("inc-next", "n_clicks"),
        Input({"type": "inc-tag", "id": ALL}, "n_clicks"),
        Input({"type": "inc-untag", "id": ALL}, "submit_n_clicks"),
        State("inc-page", "data"))
    def refresh(_tick, text, category, state, _prev, _next, _tag, _untag, page):
        trigger, message = ctx.triggered_id, no_update
        if isinstance(trigger, dict):
            # Redrawing the list re-creates its buttons, which fires this again
            # with no clicks: only a truthy value is a real press.
            if not ctx.triggered[0].get("value"):
                return (no_update,) * 6
            if not auth.is_admin():
                message = "⚠ Log in on the Admin page to do that."
            else:
                try:
                    message = _act(trigger)
                except incident_events.EventError as e:
                    message = f"⚠ {e}"
        elif trigger == "inc-prev":
            page = (page or 0) - 1
        elif trigger == "inc-next":
            page = (page or 0) + 1
        elif trigger in ("inc-search", "inc-category", "inc-state"):
            page, message = 0, ""
        rows, total = incident_events.search(text, category, state, page)
        page = incident_events.clamp_page(page, total)
        first = page * PAGE_SIZE
        count = (f"{first + 1:,}–{first + len(rows):,} of {total:,} incidents"
                 if rows else "0 incidents")
        return (table(rows, auth.is_admin()), count, page, page == 0,
                first + PAGE_SIZE >= total, message)
