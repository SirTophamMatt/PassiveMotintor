# Passive Monitor — Copyright (c) 2026 SirTophamMatt. All rights reserved.
"""Opt-in alert sounds: which alertable things are active right now.

The sounds themselves live in ``assets/alert_sounds.js``; this module decides
what is worth a sound. It is shell-level like ``app/ticker.py`` — the toggle
sits in the sidebar and one callback rides the shared ``live-tick``.

**Off by default, per browser.** The on/off choice is a ``localStorage`` store,
so nobody hears anything they did not ask for, and a wall display that was
switched on stays on across reloads.

**Newness is decided in the browser, not here.** The server returns the full
set of currently-active alertable items, each with a stable ``key``; the page
remembers which keys it has already seen and sounds only for keys it has not.
That is deliberately unlike the sidebar log's server-global seen-set: every
viewer has their own "already heard it", and a restart re-fires nothing. The
first snapshot after the page loads (or sounds are switched on) only seeds —
opening the dashboard mid-event must not play the whole backlog.

A key encodes the entity AND its level, so an escalation (Advice -> Watch and
Act, Minor -> Moderate) is a new key and sounds again. ``entity`` without the
level is what the page uses to notice something has ended: a ``resolvable``
entity that disappears from the set plays the ``resolved`` sound.

**What set the sound off.** Each item also carries a ``title`` and the ``path``
of the page it is on. When the page plays a sound it writes those into
``sound-log`` (this tab's sessionStorage), which the "What played" panel lists.
It is logged where the sound is decided, so it is what THIS browser played, not
a server-side guess at it.

The flood/warning queries only run while the viewer has sounds on — the
callback returns ``None`` otherwise, so the feature costs nothing for everyone
who leaves it off.
"""
import hashlib
import logging

import pandas as pd
from dash import ClientsideFunction, Input, Output, State, dcc, html

from app import database
from app.modules.flood import data as flood_data
from app.shared_cache import shared

log = logging.getLogger(__name__)

# Sound names are the keys of SOUNDS in assets/alert_sounds.js.
_VIC_LEVEL_SOUND = {
    "emergency warning": "emergency",
    "evacuate": "emergency",
    "evacuation": "emergency",
    "watch and act": "escalation",
}
_SEWS_TEXT = "standard emergency warning signal"
PAGER_LOOKBACK = 20


TITLE_CHARS = 160


def _event(key, entity, sound, resolvable, title, path=None):
    title = " ".join(str(title).split())
    if len(title) > TITLE_CHARS:
        title = title[:TITLE_CHARS - 1].rstrip() + "…"
    return {"key": key, "entity": entity, "sound": sound,
            "resolvable": resolvable, "title": title, "path": path}


def _first(*values):
    """The first non-blank text (rows from pandas carry None or NaN)."""
    return next((v.strip() for v in values if isinstance(v, str) and v.strip()), "")


def _vicemergency():
    df = database.read_df(
        "SELECT source_id, warning_level, event, location, headline "
        "FROM fire_incidents "
        "WHERE feed_type = 'warning' AND resolved = 0")
    out = []
    for _, r in df.iterrows():
        level = str(r.get("warning_level") or "Advice").strip()
        entity = f"vic:{r.get('source_id')}"
        sound = _VIC_LEVEL_SOUND.get(level.lower(), "advice")
        place = _first(r.get("location"), r.get("headline")) or "location not given"
        hazard = _first(r.get("event"))
        title = f"{level} — {place}" + (f" ({hazard})" if hazard else "")
        out.append(_event(f"{entity}:{level.lower()}", entity, sound, True,
                          title, "/fire"))
    return out


def _bom():
    # SEWS is matched in SQL so the (large, image-laden) bodies never leave
    # the database on a 20 s tick.
    df = database.read_df(
        "SELECT warning_id, title, "
        "       INSTR(LOWER(COALESCE(title, '') || ' ' || COALESCE(message, '')), ?) > 0 "
        "         AS sews "
        "FROM weather_warnings WHERE active = 1", [_SEWS_TEXT])
    out = []
    for _, r in df.iterrows():
        entity = f"bom:{r.get('warning_id')}"
        sews = bool(r.get("sews"))
        out.append(_event(f"{entity}:{'sews' if sews else 'on'}", entity,
                          "emergency" if sews else "advice", True,
                          "BoM: " + (_first(r.get("title")) or "weather warning")
                          + (" (carries SEWS)" if sews else ""), "/weather"))
    return out


def _flood():
    """Gauges at or above Minor. Not resolvable: gauges hover around a level
    for hours, and a chime every time one dips back under Minor would train
    people to ignore the sound."""
    levels = flood_data.load_flood_levels()
    if not levels:
        return []
    latest = flood_data.latest_readings()
    out = []
    heights = pd.to_numeric(latest["height_m"], errors="coerce") \
        if not latest.empty else []
    for name, height in zip(latest.get("station_name", []), heights):
        key = str(name).strip().lower()
        priority, label, _ = flood_data.classify_station(height, levels.get(key))
        if priority <= 3:
            entity = f"flood:{key}"
            out.append(_event(f"{entity}:{label.lower()}", entity,
                              "escalation", False,
                              f"{str(name).strip()} — {label}, {height:.2f} m",
                              "/flood"))
    return out


def _pager():
    df = database.read_df(
        "SELECT id, message FROM pager_messages WHERE is_escalation = 1 "
        "ORDER BY id DESC LIMIT ?", [PAGER_LOOKBACK])
    return [_event(f"pager:{int(r['id'])}", f"pager:{int(r['id'])}", "pager", False,
                   "CFA pager: " + (_first(r.get("message")) or "escalation"),
                   "/pager")
            for r in df.to_dict("records")]


def _system():
    """A collector reporting an error. Keyed on the error text, so a collector
    failing the same way every cycle sounds once, not every cycle. The error
    text itself is never sent: these pages are public."""
    from app.collector import manager
    out = []
    for name, st in manager.status().items():
        err = st.get("last_error") if isinstance(st, dict) else None
        if err:
            digest = hashlib.sha1(str(err).encode("utf-8")).hexdigest()[:10]
            out.append(_event(f"sys:{name}:{digest}", f"sys:{name}",
                              "system", False,
                              f"Data problem: the {name} collector reported an error"))
    return out


SOURCES = (_vicemergency, _bom, _flood, _pager, _system)


@shared(seconds=15)
def shared_events():
    """`current_events` once per tick for every browser with sounds on (what is
    NEW is decided in each browser, so they can all be given the same list)."""
    return current_events()


def current_events():
    """Every alertable item active now. A failing source is skipped alone."""
    events = []
    for source in SOURCES:
        try:
            events.extend(source())
        except Exception:
            log.exception("Alert-sound source %s failed", source.__name__)
    return events


# --------------------------------------------------------------------------
# Shell components + callbacks
# --------------------------------------------------------------------------

# Per-category switches, in urgency order. Values are sound names — a category
# IS its sound, so the browser can filter on ``event["sound"]`` directly.
CATEGORIES = [
    ("emergency", "Emergency Warnings & SEWS"),
    ("escalation", "Watch and Act & flood gauges"),
    ("pager", "CFA pager escalations"),
    ("advice", "Advice & new BoM warnings"),
    ("system", "Data / collector problems"),
    ("resolved", "Warnings clearing"),
]
DEFAULT_VOLUME = 80


def components():
    """Stores mounted at the shell root by ``factory._shell_layout``."""
    return [
        dcc.Store(id="sound-enabled", data=False, storage_type="local"),
        dcc.Store(id="sound-events"),
        dcc.Store(id="sound-played"),
        # Per tab, and kept over a reload: each tab plays its own sounds.
        dcc.Store(id="sound-log", storage_type="session"),
    ]


def _category_label(sound, label):
    """A category row: its name and a ▶ that plays the sound once, at the
    current volume, so it can be learned (and the level checked) before a
    real alert arrives. The button is inside the checkbox label on purpose —
    a click on a button within a <label> does not toggle the checkbox — and
    it is handled by a delegated listener in alert_sounds_ui.js, not a Dash
    callback, because the click must reach WDSounds as the user gesture."""
    return html.Span([
        html.Span(label),
        html.Button("▶", className="sound-play", type="button",
                    title="Play this sound", **{"data-sound": sound}),
    ], className="sound-cat-row")


def toggle_button():
    """The sidebar control: on/off toggle, a settings button, a "what played"
    button, and their two (collapsed) panels. Volume and categories use Dash's own
    ``persistence`` into localStorage, so like the on/off choice they belong
    to this browser and survive a reload."""
    return html.Div([
        html.Div([
            html.Button("🔇 Sounds off", id="sound-toggle", n_clicks=0,
                        className="btn sound-btn",
                        title="Play a sound when a new warning, flood crossing "
                              "or pager escalation arrives (this browser only)"),
            html.Button("⚙", id="sound-settings-btn", n_clicks=0,
                        className="btn sound-gear", title="Sound settings"),
            html.Button("🕘", id="sound-log-btn", n_clicks=0,
                        className="btn sound-gear",
                        title="What played: what set off each sound"),
        ], className="sound-row"),
        html.Div([
            html.Div(f"Volume {DEFAULT_VOLUME}%", id="sound-volume-label",
                     className="sound-panel-label"),
            # No floating tooltip: in a 210 px sidebar it covers the checklist.
            # The label above carries the value instead.
            dcc.Slider(id="sound-volume", min=0, max=100, step=5,
                       value=DEFAULT_VOLUME, marks=None,
                       persistence=True, persistence_type="local"),
            html.Div("Play sounds for  (▶ to hear one)",
                     className="sound-panel-label"),
            dcc.Checklist(id="sound-categories",
                          options=[{"label": _category_label(value, label),
                                    "value": value}
                                   for value, label in CATEGORIES],
                          value=[value for value, _ in CATEGORIES],
                          className="sound-cats",
                          persistence=True, persistence_type="local"),
        ], id="sound-panel", className="sound-panel sound-panel-hidden"),
        html.Div([
            html.Div("What set off each sound, newest first",
                     className="sound-panel-label"),
            html.Div(id="sound-log-list", className="sound-log-list"),
        ], id="sound-log-panel",
            className="sound-panel sound-log-panel sound-panel-hidden"),
    ], className="sound-ctl")


def register_callbacks(app):
    # Toggle + label are clientside: the click is the user gesture the browser
    # needs before it will play audio, and it has to reach WDSounds directly.
    app.clientside_callback(
        ClientsideFunction("wdsound", "toggle"),
        Output("sound-enabled", "data"),
        Input("sound-toggle", "n_clicks"),
        State("sound-enabled", "data"),
        prevent_initial_call=True)
    app.clientside_callback(
        ClientsideFunction("wdsound", "label"),
        Output("sound-toggle", "children"),
        Output("sound-toggle", "className"),
        Input("sound-enabled", "data"))
    app.clientside_callback(
        ClientsideFunction("wdsound", "panel"),
        Output("sound-panel", "className"),
        Output("sound-log-panel", "className"),
        Input("sound-settings-btn", "n_clicks"),
        Input("sound-log-btn", "n_clicks"),
        State("sound-panel", "className"),
        State("sound-log-panel", "className"),
        prevent_initial_call=True)
    app.clientside_callback(
        ClientsideFunction("wdsound", "renderLog"),
        Output("sound-log-list", "children"),
        Input("sound-log", "data"))
    app.clientside_callback(
        ClientsideFunction("wdsound", "volume"),
        Output("sound-volume-label", "children"),
        Input("sound-volume", "value"))

    @app.callback(
        Output("sound-events", "data"),
        Input("live-tick", "n_intervals"),
        Input("sound-enabled", "data"))
    def refresh(_, enabled):
        # None (not no_update) when off, so the page forgets what it has seen
        # and switching back on seeds silently instead of replaying.
        return shared_events() if enabled else None

    # Categories and volume are States, not Inputs: changing them affects the
    # next sound, it is not itself a reason to play one.
    app.clientside_callback(
        ClientsideFunction("wdsound", "onEvents"),
        Output("sound-played", "data"),
        Output("sound-log", "data"),
        Input("sound-events", "data"),
        State("sound-categories", "value"),
        State("sound-log", "data"),
        State("sound-volume", "value"))
