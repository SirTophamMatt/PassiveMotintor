# Passive Monitor — Copyright (c) 2026 SirTophamMatt. All rights reserved.
"""Event timeline model: every source of one event on one clock (UI-free).

/replay answers "what did it look like at 14:30". This answers "what led to
what": BoM warnings, community warnings, rain, rivers, fires, SES requests and
road closures as lanes over the same hours.

Times are whole minutes from the start of the window, like `replay_export`.
Nothing is fetched. Three things keep it honest:

* a figure whose source was not being recorded at a moment is None (the page
  shows "—"), never 0;
* a lane that cannot show everything says how much it left out;
* an event longer than MAX_DAYS shows its last MAX_DAYS and says so.

Cost: the flood query starts from `flood_levels` and uses the station/timestamp
expression index, so it reads the event's readings for gauges that HAVE levels
and never scans `flood_observations` (see the 2026-08-09 postmortem).
"""
import logging
import threading
import time
from bisect import bisect_right
from datetime import timedelta

import pandas as pd

from app import database, history, replay, replay_export, stats
from app.modules.fire import data as fire_data
from app.modules.flood import data as flood_data
from app.pages import fire as fire_page

log = logging.getLogger(__name__)

MAX_DAYS = 45
MAX_BOM, MAX_WARNINGS, MAX_GAUGES = 8, 10, 10
STALE_MINUTES = replay_export.STALE_MINUTES            # a gauge silent this long is "no data"
RECORDED_STALE = replay_export.POWER_STALE_MINUTES     # same, for per-cycle counts
# A rain counter silent longer than this can't say WHICH hour the rain fell in.
RAIN_GAP_MINUTES = 120
# (longest event in days, bucket minutes) for the rain and SES columns.
BUCKETS = [(7, 60), (21, 180), (MAX_DAYS, 1440)]

CACHE_SECONDS = 600
CACHE_SECONDS_ONGOING = 120
CACHE_SIZE = 8
_cache = {}
_lock = threading.Lock()

_FMT = "%Y-%m-%d %H:%M:%S"
_LEVEL_RANK = {k: i for i, k in enumerate(reversed(fire_page.WARNING_KINDS), 1)}


def _spans(states, end):
    """[[t, value]] changes -> [[t0, t1, value]], leaving out value None and
    clamping to [0, end]. Repeats of the same value run together."""
    out = []
    for i, (t, value) in enumerate(states):
        t1 = states[i + 1][0] if i + 1 < len(states) else end
        t0, t1 = max(t, 0), min(t1, end)
        if value is None or t1 <= t0:
            continue
        if out and out[-1][2] == value and out[-1][1] == t0:
            out[-1][1] = t1
        else:
            out.append([t0, t1, value])
    return out


def bucket_minutes(minutes):
    return next((b for days, b in BUCKETS if minutes <= days * 1440), BUCKETS[-1][1])


# --------------------------------------------------------------------------- #
# Lanes
# --------------------------------------------------------------------------- #
def bom_warnings(start, end):
    """[{title, spans, reissues}], longest first. A reissue is a new issue time."""
    df = replay_export._journal(history.WEATHER_WARNING, start, end)
    total = replay_export._minutes(end, start)
    out = []
    for _, grp in df.groupby("entity_key", sort=False) if not df.empty else []:
        states, reissues, title, issued = [], [], None, None
        for r in grp.to_dict("records"):
            t = replay_export._minutes(r["_ts"].to_pydatetime(), start)
            active = r.get("active") == 1
            title = (replay_export._text(r.get("title"))
                     or replay_export._text(r.get("short_title")) or title)
            issue = replay_export._text(r.get("issue_time"))
            if active and issued and issue and issue != issued and 0 <= t <= total:
                reissues.append(t)
            issued = issue or issued
            states.append([t, "active" if active else None])
        spans = _spans(states, total)
        if spans:
            out.append({"title": title or "BoM warning", "spans": spans,
                        "reissues": reissues})
    out.sort(key=lambda w: -sum(b - a for a, b, _ in w["spans"]))
    return out


def community_warnings(start, end):
    """[{title, spans of level}], highest level reached first."""
    df = replay_export._journal(history.FIRE, start, end)
    if df.empty or "feed_type" not in df.columns:
        return []
    total = replay_export._minutes(end, start)
    out = []
    for _, grp in df[df["feed_type"] == "warning"].groupby("entity_key", sort=False):
        states, title = [], None
        for r in grp.to_dict("records"):
            r = replay_export._row_dict(r)
            level = fire_page._kind(r) if r.get("active") == 1 else None
            title = (replay_export._text(r.get("location"))
                     or replay_export._text(r.get("headline")) or title)
            states.append([replay_export._minutes(r["_ts"].to_pydatetime(), start), level])
        spans = _spans(states, total)
        if spans:
            out.append({"title": title or "Warning", "spans": spans})
    out.sort(key=lambda w: (-max(_LEVEL_RANK.get(s[2], 0) for s in w["spans"]),
                            -sum(b - a for a, b, _ in w["spans"])))
    return out


def rain(start, end, bucket):
    """[[t, mm, station]] — in each bucket, the station that got the most rain.

    mm is None for a bucket no station reported in. Totals are positive
    increments of the rain-since-9am counter, so the 9am reset adds nothing."""
    lead = start - timedelta(minutes=RAIN_GAP_MINUTES)
    df = database.read_df(
        "SELECT wmo, name, obs_time, rain_since_9am_mm AS mm FROM rainfall_aws "
        "WHERE timestamp >= ? AND timestamp <= ?",
        [lead.strftime(_FMT), (end + timedelta(hours=1)).strftime(_FMT)])
    if df.empty:
        return []
    df["ts"] = pd.to_datetime(df["obs_time"], errors="coerce")
    df["mm"] = pd.to_numeric(df["mm"], errors="coerce")
    df = df.dropna(subset=["ts", "mm"]).sort_values(["wmo", "ts"])
    prev = df.groupby("wmo")[["mm", "ts"]].shift()
    df["add"] = (df["mm"] - prev["mm"]).where(df["mm"] >= prev["mm"], df["mm"])
    gap = (df["ts"] - prev["ts"]).dt.total_seconds() / 60
    # The rain fell BEFORE the reading, so a 10:00 reading belongs to 09:00-10:00.
    minute = (df["ts"] - pd.Timestamp(start)).dt.total_seconds() / 60
    df["b"] = ((minute - 0.01) // bucket).astype(int)
    df = df[(gap <= RAIN_GAP_MINUTES) & (minute > 0) & (df["ts"] <= pd.Timestamp(end))]
    if df.empty:
        return []
    sums = df.groupby(["b", "wmo"]).agg(mm=("add", "sum"), name=("name", "last")).reset_index()
    best = sums.loc[sums.groupby("b")["mm"].idxmax()].set_index("b")
    last = (replay_export._minutes(end, start) - 1) // bucket
    return [[b * bucket, round(float(best.at[b, "mm"]), 1), str(best.at[b, "name"])]
            if b in best.index else [b * bucket, None, None] for b in range(last + 1)]


# CROSS JOIN fixes the join order: levels first, then the expression index. The
# unary + drops the column's TEXT affinity: with it, SQLite will not use the
# expression index and scans every reading instead.
GAUGE_SQL = (
    "SELECT l.station_key, o.station_name, o.height_m, o.timestamp "
    "FROM flood_levels l CROSS JOIN flood_observations o "
    "WHERE l.station_key IN (%s) "
    "AND LOWER(TRIM(o.station_name)) = +l.station_key "
    "AND o.timestamp >= ? AND o.timestamp <= ? ORDER BY l.station_key, o.timestamp")
FLOODED_SQL = (
    "SELECT DISTINCT l.station_key "
    "FROM flood_levels l CROSS JOIN flood_observations o "
    "WHERE LOWER(TRIM(o.station_name)) = +l.station_key "
    "AND o.timestamp >= ? AND o.timestamp <= ? "
    "AND o.height_m >= MIN(COALESCE(l.minor, 1e9), COALESCE(l.moderate, 1e9), "
    "                      COALESCE(l.major, 1e9))")


def gauges(start, end):
    """Every gauge that reached Minor in the event: [{name, spans of class
    (1 Minor, 2 Moderate, 3 Major), peak, peak_t, top, r: readings}], worst first."""
    lo = (start - timedelta(minutes=STALE_MINUTES)).strftime(_FMT)
    hi = end.strftime(_FMT)
    keys = database.read_df(FLOODED_SQL, [lo, hi])["station_key"].tolist()
    if not keys:
        return []
    levels = flood_data.load_flood_levels()
    df = database.read_df(GAUGE_SQL % ",".join("?" * len(keys)), keys + [lo, hi])
    df["height_m"] = pd.to_numeric(df["height_m"], errors="coerce")
    df["ts"] = pd.to_datetime(df["timestamp"], errors="coerce")
    df = df.dropna(subset=["height_m", "ts"])
    total = replay_export._minutes(end, start)
    out = []
    for key, grp in df.groupby("station_key", sort=False):
        states, last, peak, peak_t, readings = [], None, None, None, []
        for ts, h in zip(grp["ts"], grp["height_m"]):
            t = replay_export._minutes(ts.to_pydatetime(), start)
            if last is not None and t - last > STALE_MINUTES:
                states.append([last + STALE_MINUTES, None])
            states.append([t, replay_export._classify(h, levels.get(key)) or None])
            last = t
            readings.append([t, float(h)])
            if t >= 0 and (peak is None or h > peak):
                peak, peak_t = float(h), t
        if last is not None:
            states.append([last + STALE_MINUTES, None])
        spans = _spans(states, total)
        if spans and peak is not None:
            out.append({"name": str(grp["station_name"].iloc[-1]).strip(),
                        "spans": spans, "peak": peak, "peak_t": peak_t,
                        "top": max(s[2] for s in spans), "r": readings})
    out.sort(key=lambda g: (-g["top"], g["peak_t"]))
    for g in out[MAX_GAUGES:]:
        g["r"] = []             # not drawn, so never read out
    return out


def ses_requests(start, end):
    """Start minute of every SES request in the event (Incident Statistics'
    own definition, duplicates removed)."""
    df = stats.counted(stats.incidents_started(start, end))
    if df.empty:
        return []
    ts = pd.to_datetime(df[df["rfa"].astype(bool)]["started"], errors="coerce").dropna()
    return sorted(replay_export._minutes(t.to_pydatetime(), start) for t in ts)


def road_closures(start, end):
    """[[t, closures open]] steps: weather-related full closures that started
    during the event (the flood wall's rule)."""
    changes = []
    for e in replay_export.road_entities(start, end, replay_export._Geoms()):
        was = 0
        for state in e["s"]:
            now = 1 if state[1] and state[2] else 0
            if now != was:
                changes.append((max(state[0], 0), now - was))
                was = now
    out, n = [[0, 0]], 0
    for t, d in sorted(changes):
        n += d
        if out[-1][0] == t:
            out[-1][1] = n
        else:
            out.append([t, n])
    return out


# --------------------------------------------------------------------------- #
# The event
# --------------------------------------------------------------------------- #
def build(tag_id):
    window = replay.event_window(tag_id)
    if not window:
        return None
    start, end = window["start"], window["end"]
    notes = []
    if end - start > timedelta(days=MAX_DAYS):
        start = end - timedelta(days=MAX_DAYS)
        notes.append("This event is %d days long; its last %d days are shown."
                     % (window["duration"].days, MAX_DAYS))
    minutes = max(replay_export._minutes(end, start), 1)
    bucket = bucket_minutes(minutes)
    failed = []

    def lane(name, fn):
        try:
            return fn()
        except Exception:
            log.exception("Event timeline: %s unavailable", name)
            failed.append(name)
            return []

    m = {
        "id": window["id"], "name": window["name"], "start": start, "end": end,
        "ongoing": window["ongoing"], "minutes": minutes, "bucket": bucket,
        "bom": lane("BoM warnings", lambda: bom_warnings(start, end)),
        "warnings": lane("community warnings", lambda: community_warnings(start, end)),
        "rain": lane("rain", lambda: rain(start, end, bucket)),
        "gauges": lane("river gauges", lambda: gauges(start, end)),
        "recorded": lane("fires", lambda: replay_export.fire_recorded(start, end)),
        "ses": lane("SES requests", lambda: ses_requests(start, end)),
        "roads": lane("road closures", lambda: road_closures(start, end)),
        "changes": lane("what changed", lambda: replay_export.timeline(start, end)),
        "failed": failed,
    }
    starts = history.history_starts()

    def since(value):
        """Minute a source's record begins; None = it has none."""
        return None if value is None else replay_export._minutes(value, start)
    m["from"] = {"bom": since(starts.get(history.WEATHER_WARNING)),
                 "warnings": since(starts.get(history.FIRE)),
                 "roads": since(starts.get(history.ROADS)),
                 "ses": since(stats.coverage_start())}
    late = [label for key, label in (("bom", "BoM warnings"),
                                     ("warnings", "Community warnings"),
                                     ("ses", "SES requests"),
                                     ("roads", "Road closures"))
            if m["from"][key] is None or m["from"][key] > 0]
    if late:
        notes.append("Not recorded for the whole of this event: %s." % ", ".join(late))
    if failed:
        notes.append("Could not be read: %s." % ", ".join(failed))
    m["notes"] = notes
    return m


def current(tag_id):
    """`build`, cached for every viewer."""
    with _lock:
        hit = _cache.get(tag_id)
        if hit and time.monotonic() < hit[0]:
            return hit[1]
        model = build(tag_id)
        if model is None:
            _cache.pop(tag_id, None)
            return None
        ttl = CACHE_SECONDS_ONGOING if model["ongoing"] else CACHE_SECONDS
        if len(_cache) >= CACHE_SIZE:
            _cache.pop(min(_cache, key=lambda k: _cache[k][0]))
        _cache[tag_id] = (time.monotonic() + ttl, model)
        return model


def clear_cache():
    with _lock:
        _cache.clear()


def opening_minute(m):
    """Where the marker starts: now for an ongoing event, else the first of the
    event's most severe changes, else the middle."""
    if m["ongoing"]:
        return m["minutes"]
    if m["changes"]:
        top = max(c["sev"] for c in m["changes"])
        return min(max(next(c["t"] for c in m["changes"] if c["sev"] == top), 0),
                   m["minutes"])
    return m["minutes"] // 2


def _at(spans, t, end):
    """The value at t; the last minute of the window counts as inside."""
    for a, b, value in spans:
        if a <= t < b or (t == b == end):
            return value
    return None


def _last(rows, t):
    """The last of time-ordered [t, …] rows at or before t. The export asks this
    for every moment of an event, so it must not walk the list."""
    i = bisect_right(rows, t, key=lambda r: r[0])
    return rows[i - 1] if i else None


def at_moment(m, t):
    """What was known at minute t. None = not being recorded then."""
    end = m["minutes"]

    def known(key):
        return (m["from"][key] is not None and m["from"][key] <= t
                and _LANE_NAMES[key] not in m["failed"])
    row = _last(m["recorded"], t)
    if row is not None and t - row[0] > RECORDED_STALE:
        row = None
    classes = [_at(g["spans"], t, end) for g in m["gauges"]]
    flood_ok = "river gauges" not in m["failed"]
    closures = (_last(m["roads"], t) or [0, 0])[1]
    return {
        "emergency": row[3] if row else None,
        "watch_act": row[4] if row else None,
        "advice": row[5] if row else None,
        "fires": row[2] if row else None,
        "bom": (sum(_at(w["spans"], t, end) is not None for w in m["bom"])
                if known("bom") else None),
        "major": classes.count(3) if flood_ok else None,
        "moderate": classes.count(2) if flood_ok else None,
        "minor": classes.count(1) if flood_ok else None,
        "ses": bisect_right(m["ses"], t) if known("ses") else None,
        "roads": closures if known("roads") else None,
    }


def warnings_at(m, t):
    """[(level, [place])] in force at minute t, highest level first.
    None = community warnings were not being recorded then."""
    since = m["from"]["warnings"]
    if since is None or since > t or "community warnings" in m["failed"]:
        return None
    levels = {}
    for w in m["warnings"]:
        level = _at(w["spans"], t, m["minutes"])
        if level:
            levels.setdefault(level, []).append(w["title"])
    return sorted(levels.items(), key=lambda kv: -_LEVEL_RANK.get(kv[0], 0))


# A change smaller than this over TREND_MINUTES is "steady".
TREND_M, TREND_MINUTES = 0.02, 180


def gauges_at(m, t, limit=2):
    """The gauges that matter most at minute t: highest class then, then the
    event's own order. [{name, height, cls (None = below Minor), trend}]"""
    out = []
    for g in m["gauges"]:
        latest = _last(g["r"], t)
        if latest is None or t - latest[0] > STALE_MINUTES:
            continue
        height = latest[1]
        before = _last(g["r"], latest[0] - TREND_MINUTES)
        trend = None
        if before:
            d = height - before[1]
            trend = "rising" if d > TREND_M else "falling" if d < -TREND_M else "steady"
        out.append({"name": g["name"], "height": height, "trend": trend,
                    "cls": _at(g["spans"], t, m["minutes"])})
    out.sort(key=lambda g: -(g["cls"] or 0))
    return out[:limit]


_LANE_NAMES = {"bom": "BoM warnings", "ses": "SES requests", "roads": "road closures"}
