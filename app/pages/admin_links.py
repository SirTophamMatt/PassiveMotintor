# Passive Monitor — Copyright (c) 2026 SirTophamMatt. All rights reserved.
"""Admin panel: link fire incidents the fire wall should treat as one.

Model in `app.incident_links`. One callback does everything (pick, link, edit,
unlink) so an action and the lists it changes always arrive together; it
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
                 "burnt area. Warnings and burn areas nearby join by "
                 "themselves. Other pages still show what VicEmergency published.",
                 className="muted", style={"fontSize": "13px"}),
        dcc.Dropdown(id="admin-link-pick", multi=True, options=[],
                     placeholder="Search active fire incidents…",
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
        html.Button("Link incidents", id="admin-link-save",
                    className="btn btn-primary", style={"marginTop": "8px"}),
        html.Div(id="admin-link-status", className="muted",
                 style={"marginTop": "8px"}),
        html.Div(id="admin-link-list", style={"marginTop": "10px"}),
    ], className="panel link-filters", style={"clear": "both"})


def link_list(links):
    if not links:
        return html.Div("No linked incidents.", className="muted")
    return [_link_row(link) for link in links]


def _link_row(link):
    members = [html.Div([
        html.Span(m["label"]),
        html.Span("" if m["active"] else " (closed)", className="muted"),
        html.Button("Remove", id={"type": "link-remove", "id": m["source_id"]},
                    className="btn", style={"marginLeft": "8px"}),
    ]) for m in link.members]
    other = (incident_links.SUM if link.mode == incident_links.SAME
             else incident_links.SAME)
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
    return link.name or link.members[0]["label"].split(" · ")[0]


def _act(trigger, picked, target, name, mode):
    """Carry out one press. Returns the message for the admin."""
    if trigger == "admin-link-save":
        if target in (None, NEW):
            incident_links.save(picked, name, mode)
            return f"✅ Linked {len(picked)} incidents."
        incident_links.save(picked, link_id=int(target))
        return f"✅ Added {len(picked)} to the link."
    if trigger["type"] == "link-remove":
        incident_links.remove(trigger["id"])
        return "Incident removed from its link."
    if trigger["type"] == "link-mode":
        incident_links.set_mode(int(trigger["id"]), trigger["to"])
        return "Changed how the sizes are combined."
    incident_links.unlink(int(trigger["id"]))
    return "Incidents unlinked."


def register_callbacks(app):
    @app.callback(
        Output("admin-link-list", "children"),
        Output("admin-link-pick", "options"),
        Output("admin-link-pick", "value"),
        Output("admin-link-target", "options"),
        Output("admin-link-target", "value"),
        Output("admin-link-name", "value"),
        Output("admin-link-status", "children"),
        Input("admin-link-save", "n_clicks"),
        Input({"type": "link-remove", "id": ALL}, "n_clicks"),
        Input({"type": "link-mode", "id": ALL, "to": ALL}, "n_clicks"),
        Input({"type": "link-unlink", "id": ALL}, "n_clicks"),
        State("admin-link-pick", "value"),
        State("admin-link-target", "value"),
        State("admin-link-name", "value"),
        State("admin-link-mode", "value"))
    def manage(_save, _remove, _mode, _unlink, picked, target, name, mode):
        if not auth.is_admin():
            return [], [], [], [], NEW, "", ""
        # Re-rendering the list re-creates its buttons, which fires this again
        # with no clicks: only a truthy value is a real press.
        pressed = bool(ctx.triggered and ctx.triggered[0].get("value"))
        if ctx.triggered_id and not pressed and ctx.triggered_id != "admin-link-save":
            return (no_update,) * 7
        message, done = "", False
        if pressed:
            try:
                message = _act(ctx.triggered_id, picked or [], target, name, mode)
                done = ctx.triggered_id == "admin-link-save"
            except incident_links.LinkError as e:
                message = f"⚠ {e}"
        links = incident_links.links()
        targets = [{"label": "Make a new link", "value": NEW}] + [
            {"label": f"Add to: {title(link)}", "value": str(link.id)} for link in links]
        if done or target not in {t["value"] for t in targets}:
            target = NEW
        return (link_list(links),
                [{"label": label, "value": sid}
                 for sid, label in incident_links.linkable()],
                [] if done else no_update, targets, target,
                "" if done else no_update, message)

    # The name and size rule belong to a new link only.
    app.clientside_callback(
        f"function(target) {{ return {{display: target === '{NEW}' ? '' : 'none'}}; }}",
        Output("admin-link-new", "style"), Input("admin-link-target", "value"))
