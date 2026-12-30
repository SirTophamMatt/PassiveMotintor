"""Guards for the 2026-12-29 CPU limit: work on a timer must not grow with the
amount of history stored, nor with the number of open tabs."""
import json
import os
import re
import sqlite3
from datetime import datetime, timedelta

import pandas as pd
import pytest

from app import database, intel_feed, shared_cache, ticker, ui
from app.config import load_config
from app.modules.flood import data as flood_data

NOW = datetime.now().replace(microsecond=0)


def _ts(minutes_ago):
    return (NOW - timedelta(minutes=minutes_ago)).isoformat(sep=" ")


def _read(station, height, minutes_ago, event="live"):
    database.insert_rows("flood_observations", [{
        "event": event, "station_name": station, "height_m": height,
        "timestamp": _ts(minutes_ago)}])


def _levels(station, minor=2.0):
    database.insert_rows("flood_levels", [{
        "station_key": station.lower(), "station_name": station,
        "minor": minor, "moderate": minor + 1, "major": minor + 2}])


def _plan(sql, params=()):
    conn = sqlite3.connect(database.DB_FILE)
    try:
        return [r[3] for r in conn.execute("EXPLAIN QUERY PLAN " + sql, params)]
    finally:
        conn.close()


# --- latest reading per gauge -------------------------------------------------
def test_latest_readings_is_the_newest_row_of_each_gauge(db):
    _read("B Creek", 1.0, 60)
    _read("A River", 5.0, 5)       # newest, but stored before an older reading
    _read("A River", 4.0, 90)
    _read("B Creek", 1.5, 10)
    _read("B Creek", 1.7, 10)      # same time re-issued: the later row wins
    df = flood_data.latest_readings()
    assert list(zip(df["station_name"], df["height_m"])) == [
        ("A River", 5.0), ("B Creek", 1.7)]


def test_latest_readings_on_an_empty_table(db):
    assert flood_data.latest_readings().empty
    assert flood_data.map_gauges().empty
    assert flood_data.flooding_station_count() == 0


def test_latest_readings_never_scans_the_observations(db):
    plan = _plan(flood_data._LATEST_SQL)
    assert not [p for p in plan if p.startswith("SCAN flood_observations")], plan


def test_recent_window_uses_the_time_index(db):
    plan = _plan("SELECT station_name, height_m, timestamp FROM flood_observations "
                 "WHERE timestamp >= ? ORDER BY station_name, timestamp", ["2026"])
    assert any("idx_flood_obs_ts" in p for p in plan), plan


def test_nobody_groups_the_whole_table_for_the_latest_reading():
    root = os.path.join(os.path.dirname(__file__), "..", "app")
    pattern = re.compile(r'FROM flood_observations GROUP BY station_name')
    found = []
    for folder, _, files in os.walk(root):
        for name in files:
            if name.endswith(".py"):
                with open(os.path.join(folder, name), encoding="utf-8") as fh:
                    if pattern.search(fh.read()):
                        found.append(name)
    assert found == []


# --- ticker -------------------------------------------------------------------
def test_ticker_shows_a_gauge_that_crossed_inside_the_window(db):
    _levels("A River")
    _read("A River", 1.0, 20)
    _read("A River", 2.5, 2)
    items, _ = ticker.ticker_state()
    assert [i["text"] for i in items] == ["🌊 A River — Minor flooding"]


@pytest.mark.parametrize("readings", [
    [(1.0, 60), (2.5, 30), (2.6, 2)],     # crossed before the window
    [(2.5, 30), (2.6, 2)],                # never been below Minor
    [(1.0, 60), (2.5, 30)],               # nothing read inside the window
])
def test_ticker_ignores_gauges_that_did_not_just_cross(db, readings):
    _levels("A River")
    for height, ago in readings:
        _read("A River", height, ago)
    assert ticker.ticker_state()[0] == []


def test_ticker_is_built_once_for_all_open_tabs(db, monkeypatch):
    calls = []
    monkeypatch.setattr(ticker, "ticker_state", lambda: (calls.append(1) or [], False))
    for _ in range(10):
        ticker.shell_state()
    assert len(calls) == 1


# --- road detector --------------------------------------------------------------
def _road(key, closed, resolved, ago=1):
    database.insert_rows("road_disruptions", [{
        "source_id": key, "road_name": f"Road {key}", "is_closure": closed,
        "resolved": resolved, "first_seen": _ts(ago), "last_seen": _ts(ago)}])


def _detect_roads():
    intel_feed._detect_roads(load_config(), NOW - timedelta(minutes=180))
    df = database.read_df("SELECT entity_key, kind FROM intel_events ORDER BY id")
    return list(zip(df["entity_key"], df["kind"]))


def test_road_closing_and_reopening_is_still_reported(db):
    _road("r1", 1, 0)
    assert _detect_roads() == [("r1", "new")]
    assert _detect_roads() == [("r1", "new")]
    database.execute("UPDATE road_disruptions SET resolved = 1")
    assert _detect_roads() == [("r1", "new"), ("r1", "cleared")]


def test_finished_roads_cost_no_queries(db, monkeypatch):
    for i in range(40):
        _road(f"old{i}", 1, 1, ago=5000)
    _detect_roads()                       # first pass records them as open
    calls = []
    real = database.read_df
    monkeypatch.setattr(database, "read_df",
                        lambda *a, **k: calls.append(a) or real(*a, **k))
    intel_feed._detect_roads(load_config(), NOW - timedelta(minutes=180))
    assert len(calls) == 2                # the roads, and what is known of them


# --- shared results + trend charts ----------------------------------------------
def test_shared_caches_per_argument_and_resets():
    calls = []

    @shared_cache.shared(seconds=60)
    def f(x):
        calls.append(x)
        return x * 2

    assert [f(1), f(1), f(2)] == [2, 2, 4]
    assert calls == [1, 2]
    f.reset()
    f(1)
    assert calls == [1, 2, 1]


def test_shared_does_not_keep_a_failure():
    state = {"fail": True}

    @shared_cache.shared(seconds=60)
    def f():
        if state["fail"]:
            raise ValueError
        return "ok"

    with pytest.raises(ValueError):
        f()
    state["fail"] = False
    assert f() == "ok"


def test_thin_history_keeps_peaks_and_the_last_day():
    n = 30 * 480
    df = pd.DataFrame({
        "timestamp": pd.date_range(end=NOW, periods=n, freq="3min"), "v": 1})
    df.loc[1000, "v"] = 99
    out = ui.thin_history(df)
    assert len(out) < 1200 + 1 + 481
    assert out["v"].max() == 99
    day = df[df["timestamp"] > df["timestamp"].iloc[-1] - pd.Timedelta(days=1)]
    assert out.tail(len(day))["timestamp"].tolist() == day["timestamp"].tolist()
    assert out["timestamp"].is_monotonic_increasing


def test_thin_history_leaves_a_short_history_alone():
    df = pd.DataFrame({"timestamp": pd.date_range(end=NOW, periods=50), "v": 1})
    assert ui.thin_history(df) is df


def test_power_history_can_be_limited_to_its_last_stretch(db):
    from app.modules.power import data as power_data
    assert power_data.load_timeseries(last=pd.Timedelta(days=7)).empty
    for ago in (60 * 24 * 40, 60 * 24 * 31, 60 * 24 * 30):   # ended a month ago
        database.insert_rows("power_timeseries", [
            {"timestamp": _ts(ago), "customers_off": ago}])
    df = power_data.load_timeseries(last=pd.Timedelta(days=7))
    assert df["customers_off"].tolist() == [60 * 24 * 31, 60 * 24 * 30]


# --- storm cells and burn-area shapes (left over in the 2026-12-30 profile) ----
def test_active_storm_cells_reads_only_the_window(db, monkeypatch):
    from app.modules.storm import data as storm_data
    for cell, ago, score in (("A", 600, 90), ("B", 15, 40), ("B", 5, 50),
                             ("C", 10, 70)):
        database.insert_rows("storm_cells", [{
            "cell_id": cell, "frame_ts": _ts(ago), "intensity_score": score}])
    df = storm_data.active_cells()
    assert list(zip(df["cell_id"], df["intensity_score"])) == [("C", 70), ("B", 50)]

    from app import replay
    then = replay.storm_at(NOW - timedelta(minutes=12))
    assert then["cell_id"].tolist() == ["B"] and then["intensity_score"].tolist() == [40]

    seen = []
    monkeypatch.setattr(database, "read_df",
                        lambda sql, params=(): seen.append((sql, params)) or pd.DataFrame())
    storm_data.active_cells()
    replay.storm_at(NOW)
    for sql, params in seen:
        plan = _plan(sql, params)
        assert not [p for p in plan if p.startswith("SCAN") and p != "SCAN t"], plan
        assert any("idx_storm_cells_ts" in p for p in plan), plan


def test_a_stored_shape_is_parsed_once(monkeypatch):
    from app import fire_areas
    ring = [[145, -37], [145.1, -37], [145.1, -37.1], [145, -37]]
    text = json.dumps({"type": "Polygon", "coordinates": [ring]})
    far = json.dumps({"type": "Polygon", "coordinates": [
        [[x + 2, y] for x, y in ring]]})
    first = fire_areas.metric_from_text(text)
    assert first.area > 0 and fire_areas.texts_overlap(text, text)
    assert not fire_areas.texts_overlap(text, far)
    monkeypatch.setattr(fire_areas, "to_metric", lambda g: pytest.fail("parsed again"))
    assert fire_areas.metric_from_text(text) is first


# --- the intel pass (second profile, 2026-12-30) -------------------------------
def test_storm_and_rain_detectors_read_only_their_window(db, monkeypatch):
    seen, real = [], database.read_df
    monkeypatch.setattr(database, "read_df",
                        lambda sql, params=(): seen.append((sql, params)) or real(sql, params))
    cfg = load_config()
    intel_feed._detect_storm(cfg, NOW)
    intel_feed._detect_rainfall(cfg, NOW)
    assert len(seen) == 2
    for sql, params in seen:
        plan = _plan(sql, params)
        assert not [p for p in plan if p.startswith("SCAN")], plan


def test_a_warning_that_comes_back_is_recorded_once(db):
    def state(active, last_seen):
        with sqlite3.connect(database.DB_FILE) as conn:
            conn.execute("UPDATE weather_warnings SET active = ?, last_seen = ?",
                         (active, _ts(last_seen)))
        for _ in range(3):
            intel_feed.detect()
        return database.read_df("SELECT label FROM intel_metrics "
                                "WHERE metric = 'active' ORDER BY id")["label"].tolist()

    database.insert_rows("weather_warnings", [{
        "warning_id": "W1", "title": "Severe", "issue_time": _ts(100),
        "first_seen": _ts(100), "last_seen": _ts(60), "active": 1}])
    assert state(1, 60) == ["active"]
    assert state(0, 50) == ["active", "cancelled"]
    assert state(1, 20) == ["active", "cancelled", "active"]
    assert state(0, 10) == ["active", "cancelled", "active", "cancelled"]


def test_old_copies_are_removed_and_the_latest_state_kept(db):
    row = {"hazard": "weather", "entity_key": "W1", "metric": "active", "ts": _ts(60)}
    on, off = {**row, "value": 1, "label": "active"}, {**row, "value": 0, "label": "cancelled"}
    for r in (on, off, on, on, on):
        database.insert_rows("intel_metrics", [r])
    before = intel_feed._metric_prev_all("weather", "active")
    database.init_db()
    assert len(database.read_df("SELECT id FROM intel_metrics")) == 2
    assert intel_feed._metric_prev_all("weather", "active") == before
