# Passive Monitor — Copyright (c) 2026 SirTophamMatt. All rights reserved.
"""Stage board (/wall/stage): the fire wall, rotating only through the
incidents the viewer has picked.

It IS the fire wall (`fire_wall.layout(stage=True)`, same component ids and
callbacks: only one wall is ever on screen), so the two cannot drift apart.
What differs: the rotation and the takeovers come from the picks (`app.stage`),
and every option is remembered separately from the fire wall's.

The Add / Remove buttons are read by `assets/stage_board.js`, not by a Dash
Input: list -> button -> picks -> list would be a callback loop.
"""
from dash import Input, Output, State

from app import shell
from app.pages import fire_wall

PATH = shell.STAGE_WALL_PATH

# In the browser, so ticking several incidents quickly cannot lose one to a
# round trip.
PICK_JS = """
function(click, picks) {
    if (!click) { return window.dash_clientside.no_update; }
    if (click.action === 'clear') { return []; }
    var kept = (Array.isArray(picks) ? picks : []).filter(function(p) {
        return p && Array.isArray(p.ids) && !p.ids.some(function(id) {
            return click.ids.indexOf(id) !== -1;
        });
    });
    if (click.action === 'add') { kept.push({ids: click.ids, name: click.name}); }
    return kept;
}
"""


def layout():
    return fire_wall.layout(stage=True)


def register_callbacks(app):
    app.clientside_callback(
        PICK_JS,
        Output("fiw-picks", "data"),
        Input("fiw-pick-click", "data"),
        State("fiw-picks", "data"),
        prevent_initial_call=True)
