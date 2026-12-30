# Passive Monitor — Copyright (c) 2026 SirTophamMatt. All rights reserved.
"""Flood data queries and flood-level classification.

Collection is always-on and writes every reading under the fixed LIVE_EVENT
bucket; the old per-event namespacing is gone. Views and exports now select
data by timestamp range (usually resolved from an event tag), not by the event
column.
"""
import pandas as pd

from app import database

# The single always-on collection bucket. Kept in the event column so the
# existing dedup index (event, station, timestamp, height) still works.
LIVE_EVENT = "live"


def get_events():
    """Distinct event values still present (legacy/back-compat only)."""
    df = database.read_df(
        "SELECT DISTINCT event FROM flood_observations ORDER BY event")
    return df["event"].dropna().tolist()


def get_catchments(start=None, end=None):
    query = "SELECT DISTINCT catchment FROM flood_observations"
    params = []
    if start and end:
        query += " WHERE timestamp BETWEEN ? AND ?"
        params = [start, end]
    df = database.read_df(query + " ORDER BY catchment", params)
    return df["catchment"].dropna().tolist()


def heartbeat_summary(start=None, end=None):
    """Returns (cycle_count, last_timestamp) for collection heartbeats, optionally
    within a timestamp range."""
    query = "SELECT COUNT(*) AS n, MAX(timestamp) AS last FROM flood_heartbeat"
    params = []
    if start and end:
        query += " WHERE timestamp BETWEEN ? AND ?"
        params = [start, end]
    df = database.read_df(query, params)
    if df.empty or not df.iloc[0]["n"]:
        return 0, None
    return int(df.iloc[0]["n"]), df.iloc[0]["last"]


def load_observations(start=None, end=None, catchment=None):
    """Observations within a timestamp range (both ends inclusive). With no
    range, returns everything."""
    query = "SELECT * FROM flood_observations"
    clauses, params = [], []
    if start and end:
        clauses.append("timestamp BETWEEN ? AND ?")
        params += [start, end]
    if catchment:
        clauses.append("catchment = ?")
        params.append(catchment)
    if clauses:
        query += " WHERE " + " AND ".join(clauses)
    df = database.read_df(query + " ORDER BY timestamp", params)
    if not df.empty:
        df["timestamp"] = pd.to_datetime(df["timestamp"], format="ISO8601", errors="coerce")
        df["height_m"] = pd.to_numeric(df["height_m"], errors="coerce")
    return df


def load_flood_levels():
    """Returns a dict: lowercase station name -> {minor, moderate, major}."""
    df = database.read_df("SELECT * FROM flood_levels")
    return {
        row["station_key"]: {
            "minor": row["minor"], "moderate": row["moderate"], "major": row["major"],
        }
        for _, row in df.iterrows()
    }


def load_gauge_impacts(station_key):
    """Local Flood Guide impact rows for one station, highest height first.
    Returns a DataFrame with gauge_name, town, source_pdf, height_m, impact."""
    df = database.read_df(
        "SELECT gauge_name, town, source_pdf, height_m, impact "
        "FROM gauge_impacts WHERE station_key = ? "
        "ORDER BY height_m DESC, town", [str(station_key).strip().lower()])
    if not df.empty:
        df["height_m"] = pd.to_numeric(df["height_m"], errors="coerce")
    return df


def stations_with_guides():
    """Set of station_keys that have Local Flood Guide impact data."""
    df = database.read_df("SELECT DISTINCT station_key FROM gauge_impacts")
    return set(df["station_key"].tolist())


# The newest row of every gauge, by SEEKING rather than scanning: the recursive
# part steps through the distinct keys of idx_flood_obs_station_ts, then each
# gauge's newest reading is the last entry under its key (id breaks a tie, so a
# re-issued height at the same time wins).
_LATEST_SQL = """
WITH RECURSIVE gauges(k) AS (
    SELECT MIN(LOWER(TRIM(station_name))) FROM flood_observations
    UNION ALL
    SELECT (SELECT MIN(LOWER(TRIM(station_name))) FROM flood_observations
            WHERE LOWER(TRIM(station_name)) > gauges.k)
    FROM gauges WHERE gauges.k IS NOT NULL)
SELECT station_name, height_m, timestamp AS ts, catchment, tendency,
       classification, time_day
FROM flood_observations WHERE id IN (
    SELECT (SELECT id FROM flood_observations
            WHERE LOWER(TRIM(station_name)) = gauges.k
            ORDER BY timestamp DESC, id DESC LIMIT 1)
    FROM gauges WHERE gauges.k IS NOT NULL)
ORDER BY station_name"""


def latest_readings():
    """The most recent reading of every gauge (station_name, height_m, ts,
    catchment, tendency, classification, time_day).

    Use this, never ``MAX(timestamp) ... GROUP BY station_name``: that reads
    every observation ever stored (~1.5 s of CPU at 3M rows) and ran on every
    open tab's 20 s tick, which helped get the VPS CPU-limited (2026-12-29).
    """
    return database.read_df(_LATEST_SQL)


def station_latest(station_key):
    """Most recent observation row for a station (matched case-insensitively),
    or None."""
    df = database.read_df(
        "SELECT * FROM flood_observations "
        "WHERE LOWER(TRIM(station_name)) = ? "
        "ORDER BY timestamp DESC LIMIT 1", [str(station_key).strip().lower()])
    if df.empty:
        return None
    row = df.iloc[0].to_dict()
    row["height_m"] = pd.to_numeric(row.get("height_m"), errors="coerce")
    return row


def station_history(station_key, days=None):
    """Full (or last-N-days) height history for a station, oldest first."""
    query = ("SELECT timestamp, height_m FROM flood_observations "
             "WHERE LOWER(TRIM(station_name)) = ?")
    params = [str(station_key).strip().lower()]
    if days:
        query += " AND timestamp >= datetime('now', 'localtime', ?)"
        params.append(f"-{int(days)} days")
    df = database.read_df(query + " ORDER BY timestamp", params)
    if not df.empty:
        df["timestamp"] = pd.to_datetime(df["timestamp"], format="ISO8601", errors="coerce")
        df["height_m"] = pd.to_numeric(df["height_m"], errors="coerce")
        df = df.dropna(subset=["height_m"])
    return df


def classify_station(latest_height, levels):
    """Returns (priority, label, colour) for a station's latest height.

    Priority sorts flooded stations first: 1=major, 2=moderate, 3=minor, 4=none.
    """
    if levels and pd.notna(latest_height):
        if pd.notna(levels["major"]) and latest_height >= levels["major"]:
            return 1, "Major flooding", "#d62728"
        if pd.notna(levels["moderate"]) and latest_height >= levels["moderate"]:
            return 2, "Moderate flooding", "#ff7f0e"
        if pd.notna(levels["minor"]) and latest_height >= levels["minor"]:
            return 3, "Minor flooding", "#e6c700"
    return 4, "Below flood level", "#9aa0a6"


def located(df, how="inner"):
    """Rows of `df` with their gauge's latitude / longitude (gauge_coords).
    ``how="left"`` keeps gauges with no coordinates."""
    coords = database.read_df(
        "SELECT station_key, latitude, longitude FROM gauge_coords "
        "WHERE latitude IS NOT NULL AND longitude IS NOT NULL")
    keys = df["station_name"].astype(str).str.strip().str.lower()
    return (df.assign(station_key=keys)
            .merge(coords, on="station_key", how=how)
            .drop(columns="station_key"))


def map_gauges():
    """Latest reading for every gauge that has coordinates (gauge_coords),
    classified by flood level. Returns a DataFrame with station_name, height_m,
    latitude, longitude, priority, label, colour — for the map layers."""
    df = located(latest_readings()[["station_name", "height_m"]])
    if df.empty:
        return df
    levels = load_flood_levels()
    df["height_m"] = pd.to_numeric(df["height_m"], errors="coerce")
    pri, lab, col = [], [], []
    for _, row in df.iterrows():
        lv = levels.get(str(row["station_name"]).strip().lower())
        p, l, c = classify_station(row["height_m"], lv)
        pri.append(p); lab.append(l); col.append(c)
    df["priority"], df["label"], df["colour"] = pri, lab, col
    return df


def flooding_station_count():
    """Number of stations whose most recent reading exceeds their minor level."""
    return flooding_breakdown()["minor"]


def flooding_breakdown():
    """Gauges at or above each flood classification, as CUMULATIVE counts:
    ``{'minor': n, 'moderate': n, 'major': n, 'total_gauges': n}`` where a gauge
    at Major is counted in all three.

    Kept separate from the levels rather than collapsed into one "flooding"
    number because the levels ask for different responses — a single total lets
    one Major hide behind a dozen Minors.
    """
    empty = {"minor": 0, "moderate": 0, "major": 0, "total_gauges": 0}
    levels = load_flood_levels()
    if not levels:
        return empty
    latest = latest_readings()
    if latest.empty:
        return empty
    heights = pd.to_numeric(latest["height_m"], errors="coerce")
    out = dict(empty, total_gauges=len(latest))
    for name, height in zip(latest["station_name"], heights):
        priority, _, _ = classify_station(height, levels.get(str(name).strip().lower()))
        if priority <= 3:
            out["minor"] += 1
        if priority <= 2:
            out["moderate"] += 1
        if priority == 1:
            out["major"] += 1
    return out


def current_flooding_stations(max_stations=12):
    """Stations whose most recent reading (any event) is at/above minor flood
    level, with their full height history for plotting. Returns a list of
    (station, history_df, label, colour, levels), flooding-severity first."""
    levels = load_flood_levels()
    if not levels:
        return []
    latest = latest_readings()
    if latest.empty:
        return []
    flooding = []
    for _, row in latest.iterrows():
        lv = levels.get(str(row["station_name"]).strip().lower())
        height = pd.to_numeric(row["height_m"], errors="coerce")
        priority, label, colour = classify_station(height, lv)
        if priority < 4:
            flooding.append((priority, row["station_name"], label, colour, lv))
    flooding.sort(key=lambda x: (x[0], x[1]))

    out = []
    for _, station, label, colour, lv in flooding[:max_stations]:
        hist = database.read_df(
            "SELECT timestamp, height_m FROM flood_observations "
            "WHERE LOWER(TRIM(station_name)) = ? ORDER BY timestamp",
            [str(station).strip().lower()])
        hist["timestamp"] = pd.to_datetime(hist["timestamp"], format="ISO8601", errors="coerce")
        hist["height_m"] = pd.to_numeric(hist["height_m"], errors="coerce")
        hist = hist.dropna(subset=["height_m"])
        if not hist.empty:
            out.append((station, hist, label, colour, lv))
    return out
