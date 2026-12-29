# Passive Monitor — Copyright (c) 2026 SirTophamMatt. All rights reserved.
"""Admin panel: link fire incidents and burn areas the fire wall should treat as one.

Model in `app.incident_links`. One callback does everything (pick, link, edit,
unlink, leave burn areas out) so an action and the lists it changes always arrive together; it
re-checks auth, because Dash callbacks can be POSTed without the page.
"""
from dash import ALL, Input, Output, State, ctx, dcc, html, no_update

from app import auth, incident_links

NEW = "new"


def panel():
    return html.Div([
        html.H4("Linked incidents (fire wall)"),
        html.Div("Link fire incidents that are really one incident. The fire wall "
                 "then shows them as one fire with one area of operation and one "
                 "burnt area. Warnings and burn areas nearby join by themselves; "
                 "link a burn area only when the wall misses it. A linked burn area "
                 "is followed when it is re-mapped. Other pages still show what VicEmergency published.",
                 className="muted", style={"fontSize": "13px"}),
        dcc.Dropdown(id="admin-link-pick", multi=True, options=[],
                     placeholder="Search active fire incidents and burn areas…",
                     style={"marginTop": "10px"}),
        dcc.Dropdown(id="admin-link-target", options=[], value=NEW, clearable=False,
                     style={"marginTop": "8px"}),
        html.Div([
            dcc.Input(id="admin-link-name", type="text",
                      maxLength=incident_links.NAME_MAX,
                      placeholder="Name (optional — otherwise its largest fire)",
                      className="text-input wide", style={"marginTop": "8px"}),
            dcc.RadioItems(id="admin-link-mode",
                           options=[{"label": " " + text, "value": mode}
                                    for mode, text in incident_links.MODES.items()],
                           value=incident_links.SAME, style={"marginTop": "8px"}),
        ], id="admin-link-new"),
        html.Button("Link", id="admin-link-save",
                    className="btn btn-primary", style={"marginTop": "8px"}),
        html.Div(id="admin-link-status", className="muted",
                 style={"marginTop": "8px"}),
        html.Div(id="admin-link-list", style={"marginTop": "10px"}),
        html.H4("Burn areas left out of the burnt area", style={"marginTop": "18px"}),
        html.Div("Use this when a burn area is counted twice, for example when a "
                 "fire's reported size already covers it. It stays on the map but "
                 "is not added to the fire wall's burnt area or its financial "
                 "year figure, and stays left out when it is re-mapped. It does "
                 "not have to be linked.",
                 className="muted", style={"fontSize": "13px"}),
        dcc.Dropdown(id="admin-burn-pick", multi=True, options=[],
                     placeholder="Search burn areas…", style={"marginTop": "10px"}),
        html.Button("Leave out", id="admin-burn-save",
                    className="btn btn-primary", style={"marginTop": "8px"}),
        html.Div(id="admin-burn-status", className="muted",
                 style={"marginTop": "8px"}),
        html.Div(id="admin-burn-list", style={"marginTop": "10px"}),
    ], className="panel link-filters", style={"clear": "both"})


def link_list(links, left_out=()):
    if not links:
        return html.Div("No linked incidents.", className="muted")
    return [_link_row(link, left_out) for link in links]


def _count_button(sid, out, where):
    """Leave a burn area out, or count it again. `where` keeps the id unique
    when the burn area is in a link and in the left-out list."""
    return html.Button("Count again" if out else "Leave out of burnt area",
                       id={"type": "burn-count", "id": sid, "where": where,
                           "to": "in" if out else "out"},
                       className="btn", style={"marginLeft": "8px"})


def left_out_list(items):
    if not items:
        return html.Div("Every burn area counts.", className="muted")
    rows = []
    for e in items:
        n = len(e["remaps"])
        rows.append(html.Div([
            html.Span(e["label"]),
            html.Span(("" if e["active"] else " (closed)")
                      + (f" · and {n} other mapping{'s' if n != 1 else ''} of it"
                         if n else ""), className="muted"),
            _count_button(e["source_id"], True, "list"),
        ], className="fb-admin-row"))
    return rows


def _link_row(link, left_out=()):
    members = [html.Div([
        html.Span(m["label"]),
        html.Span(("" if m["active"] else " (closed)")
                  + (" · not counted" if m["source_id"] in left_out else ""),
                  className="muted"),
        *([_count_button(m["source_id"], m["source_id"] in left_out, "link")]
          if m["burn"] else []),
        html.Button("Remove", id={"type": "link-remove", "id": m["source_id"]},
                    className="btn", style={"marginLeft": "8px"}),
    ]) for m in link.members]
    other = (incident_links.SUM if link.mode == incident_links.SAME
             else incident_links.SAME)
    n = len(link.remaps)
    if n:
        members.append(html.Div(
            f"Also covers {n} other mapping{'s' if n != 1 else ''} of the same burn "
            "area", className="muted", style={"fontSize": "13px"}))
    return html.Div([
        html.Div(title(link), style={"fontWeight": "600"}),
        html.Div(incident_links.MODES[link.mode], className="muted",
                 style={"fontSize": "12px"}),
        *members,
        html.Div([
            html.Button("Add sizes together instead"
                        if other == incident_links.SUM
                        else "Count the largest size only instead",
                        id={"type": "link-mode", "id": link.id, "to": other},
                        className="btn"),
            html.Button("Unlink all", id={"type": "link-unlink", "id": link.id},
                        className="btn"),
        ], style={"marginTop": "4px"}),
    ], className="fb-admin-row")


def title(link):
    lead = next((m for m in link.members if not m["burn"]), link.members[0])
    return link.name or lead["label"].split(" · ")[0]


def _act(trigger, picked, target, name, mode, burns):
    """Carry out one press. Returns the message for the admin."""
    if trigger == "admin-burn-save":
        incident_links.exclude(burns)
        n = len(burns)
        return f"✅ Left out {n} burn area{'s' if n != 1 else ''}."
    if trigger == "admin-link-save":
        if target in (None, NEW):
            incident_links.save(picked, name, mode)
            return f"✅ Linked {len(picked)} records."
        incident_links.save(picked, link_id=int(target))
        return f"✅ Added {len(picked)} to the link."
    if trigger["type"] == "burn-count":
        if trigger["to"] == "out":
            incident_links.exclude([trigger["id"]])
            return "Left out of the burnt area."
        incident_links.include(trigger["id"])
        return "Counted in the burnt area again."
    if trigger["type"] == "link-remove":
        incident_links.remove(trigger["id"])
        return "Removed from the link."
    if trigger["type"] == "link-mode":
        incident_links.set_mode(int(trigger["id"]), trigger["to"])
        return "Changed how the sizes are combined."
    incident_links.unlink(int(trigger["id"]))
    return "Unlinked."


def register_callbacks(app):
    @app.callback(
        Output("admin-link-list", "children"),
        Output("admin-link-pick", "options"),
        Output("admin-link-pick", "value"),
        Output("admin-link-target", "options"),
        Output("admin-link-target", "value"),
        Output("admin-link-name", "value"),
        Output("admin-link-status", "children"),
        Output("admin-burn-list", "children"),
        Output("admin-burn-pick", "options"),
        Output("admin-burn-pick", "value"),
        Output("admin-burn-status", "children"),
        Input("admin-link-save", "n_clicks"),
        Input({"type": "link-remove", "id": ALL}, "n_clicks"),
        Input({"type": "link-mode", "id": ALL, "to": ALL}, "n_clicks"),
        Input({"type": "link-unlink", "id": ALL}, "n_clicks"),
        Input("admin-burn-save", "n_clicks"),
        Input({"type": "burn-count", "id": ALL, "where": ALL, "to": ALL}, "n_clicks"),
        State("admin-link-pick", "value"),
        State("admin-link-target", "value"),
        State("admin-link-name", "value"),
        State("admin-link-mode", "value"),
        State("admin-burn-pick", "value"))
    def manage(_save, _remove, _mode, _unlink, _leave_out, _count, picked, target,
               name, mode, burns):
        if not auth.is_admin():
            return [], [], [], [], NEW, "", "", [], [], [], ""
        # Re-rendering the list re-creates its buttons, which fires this again
        # with no clicks: only a truthy value is a real press.
        pressed = bool(ctx.triggered and ctx.triggered[0].get("value"))
        if ctx.triggered_id and not pressed and ctx.triggered_id not in (
                "admin-link-save", "admin-burn-save"):
            return (no_update,) * 11
        message, done, burns_done = "", False, False
        about_burns = ctx.triggered_id == "admin-burn-save" or (
            isinstance(ctx.triggered_id, dict)
            and ctx.triggered_id["type"] == "burn-count"
            and ctx.triggered_id["where"] == "list")
        if pressed:
            try:
                message = _act(ctx.triggered_id, picked or [], target, name, mode,
                               burns or [])
                done = ctx.triggered_id == "admin-link-save"
                burns_done = ctx.triggered_id == "admin-burn-save"
            except incident_links.LinkError as e:
                message = f"⚠ {e}"
        links = incident_links.links()
        left_out = incident_links.exclusions()
        out_ids = incident_links.excluded_ids(left_out)
        targets = [{"label": "Make a new link", "value": NEW}] + [
            {"label": f"Add to: {title(link)}", "value": str(link.id)} for link in links]
        if done or target not in {t["value"] for t in targets}:
            target = NEW
        return (link_list(links, out_ids),
                [{"label": label, "value": sid}
                 for sid, label in incident_links.linkable()],
                [] if done else no_update, targets, target,
                "" if done else no_update, "" if about_burns else message,
                left_out_list(left_out),
                [{"label": label, "value": sid}
                 for sid, label in incident_links.countable(out_ids)],
                [] if burns_done else no_update, message if about_burns else "")

    # The name and size rule belong to a new link only.
    app.clientside_callback(
        f"function(target) {{ return {{display: target === '{NEW}' ? '' : 'none'}}; }}",
        Output("admin-link-new", "style"), Input("admin-link-target", "value"))
