# Passive Monitor — Copyright (c) 2026 SirTophamMatt. All rights reserved.
"""The Event Timeline as one self-contained .html file (UI-free).

Like `replay_export`: the event, the player and Plotly inline, so it opens from
disk with no server and no network. The chart is `pages.timeline.figure` itself
and the words under it are `pages.timeline.knew`, worked out here for every
moment the marker can stand at, so the file cannot disagree with the page.
"""
import html
import json
import threading
import time
from datetime import datetime
from pathlib import Path

from app import event_timeline as model
from app import replay_export
from app.pages import timeline as page

TEMPLATE = Path(__file__).resolve().parent / "timeline_player.html"
STEP_MINUTES = 5
# A long event steps more coarsely rather than growing the file.
MAX_STEPS = 2000

_cache = {}
_lock = threading.Lock()


def _moments(m, fig):
    """Every minute the marker can stop at: an even grid, the last minute, and
    everything a click can land on, so a click is exact."""
    step = STEP_MINUTES * max(1, -(-m["minutes"] // (STEP_MINUTES * MAX_STEPS)))
    stops = set(range(0, m["minutes"], step)) | {m["minutes"], model.opening_minute(m)}
    stops.update(c["t"] for c in m["changes"])
    fires_axis = "y%d" % (page.LANES.index("fires") + 1)     # one point per cycle: too many
    for trace in fig["data"]:
        if trace.get("yaxis") != fires_axis:
            stops.update(t for t in trace.get("customdata") or [] if t is not None)
    return sorted(t for t in stops if 0 <= t <= m["minutes"])


def build_package(m, now=None):
    figs = {name: json.loads(page.figure(m, page.LANES, dark, 0).to_json())
            for name, dark in (("dark", True), ("light", False))}
    moments = _moments(m, figs["dark"])
    words, seen, index = [], {}, []
    for t in moments:
        entry = [page.knew(m, t), page._counts(model.at_moment(m, t))]
        key = json.dumps(entry)
        if key not in seen:
            seen[key] = len(words)
            words.append(entry)
        index.append(seen[key])
    lines = page.meta_lines(m)
    lines.append("Exported from Passive Monitor %s. A record of the event, not live data.%s" % (
        (now or datetime.now()).strftime("%d %b %Y %H:%M"),
        " The event was still under way." if m["ongoing"] else ""))
    return {
        "name": m["name"], "start": m["start"].strftime("%Y-%m-%dT%H:%M:%S"),
        "minutes": m["minutes"], "open": model.opening_minute(m), "meta": lines,
        "figs": figs,
        "lanes": [[k, page.lane_height(m, k)] for k in page.LANES],
        "groups": [[k, label, lanes] for k, label, lanes in page.GROUPS],
        "on": page.DEFAULT_GROUPS, "always": page.ALWAYS,
        "gap": page.GAP_PX, "margin": [page.MARGIN_L, page.MARGIN_R,
                                       page.MARGIN_T, page.MARGIN_B],
        "moments": moments, "index": index, "words": words,
        "changes": [[c["t"], c["label"], page.replay_page.SEVERITY_COLOUR.get(c["sev"]),
                     c["h"]] for c in m["changes"]],
    }


def render_html(package):
    text = TEMPLATE.read_text(encoding="utf-8")
    # The data goes in LAST, so no token inside it can ever be substituted.
    text = text.replace("{{TITLE}}", html.escape("Event timeline — %s" % package["name"]))
    text = text.replace("{{PLOTLY_JS}}",
                        replay_export._plotly_js().replace("</script", "<\\/script"))
    return text.replace("{{TIMELINE_DATA}}", replay_export._safe_json(package))


def filename(package):
    safe = "".join(c if c.isascii() and (c.isalnum() or c in "-_") else "_"
                   for c in package["name"]).strip("_") or "event"
    return "timeline_%s_%s.html" % (safe[:60], package["start"][:10])


def export(tag_id):
    """(filename, html), cached as long as the page's own model; None for an
    unknown event."""
    with _lock:
        now = time.monotonic()
        for key in [k for k, v in _cache.items() if now >= v[0]]:
            del _cache[key]
        if tag_id in _cache:
            return _cache[tag_id][1]
        m = model.current(tag_id)
        if m is None:
            return None
        package = build_package(m)
        result = (filename(package), render_html(package))
        ttl = model.CACHE_SECONDS_ONGOING if m["ongoing"] else model.CACHE_SECONDS
        _cache[tag_id] = (now + ttl, result)
        return result


def clear_cache():
    with _lock:
        _cache.clear()
