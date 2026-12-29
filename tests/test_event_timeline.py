"""Event Timeline: every source of one event on one clock.

What matters: spans start and stop when the source said so, rain survives the
9am reset, nothing unrecorded reads as 0, warning levels are never summed, and
the flood query never scans flood_observations.
"""
from datetime import datetime, timedelta

import pytest

from app import database, event_timeline as et, history, tags
from app.pages import timeline as page

T0 = datetime(2026, 9, 18)


def at(minutes):
    return T0 + timedelta(minutes=minutes)


def stamp(dt):
    return dt.strftime("%Y-%m-%d %H:%M:%S")


@pytest.fixture
def event(db):
    et.clear_cache()
    tags.create_tag("Test Flood", stamp(T0), stamp(at(1440)))
    yield tags.list_tags()[0]["id"]
    et.clear_cache()


def _gauge(name, readings, levels=(1.0, 2.0, 3.0)):
    database.insert_rows("flood_levels", [{
        "station_key": name.lower(), "station_name": name, "minor": levels[0],
        "moderate": levels[1], "major": levels[2]}])
    database.insert_rows("flood_observations", [
        {"event": "live", "station_name": name, "catchment": "C", "height_m": h,
         "timestamp": stamp(at(m))} for m, h in readings])


def _warning(key, minutes, level, active=True):
    history.record_state(history.FIRE, key, {
        "feed_type": "warning", "category1": level, "warning_level": level,
        "location": "Wangaratta"}, effective_ts=at(minutes), active=active)


def _aws(wmo, readings):
    database.insert_rows("rainfall_aws", [
        {"wmo": wmo, "name": "Station " + wmo, "rain_since_9am_mm": mm,
         "obs_time": stamp(at(m)), "timestamp": stamp(at(m))} for m, mm in readings])


def test_spans_clamp_merge_and_leave_gaps():
    assert et._spans([[-50, 1], [10, 1], [20, None], [30, 2]], 40) == [
        [0, 20, 1], [30, 40, 2]]


def test_community_warning_changes_level_and_ends(event):
    _warning("w1", 60, "Advice")
    _warning("w1", 120, "Emergency Warning")
    _warning("w1", 300, "Emergency Warning", active=False)
    w = et.current(event)["warnings"]
    assert w == [{"title": "Wangaratta", "spans": [
        [60, 120, "Advice"], [120, 300, "Emergency Warning"]]}]


def test_incidents_are_not_in_the_warnings_lane(event):
    history.record_state(history.FIRE, "i1", {
        "feed_type": "incident", "category1": "Fire", "location": "X"},
        effective_ts=at(10))
    assert et.current(event)["warnings"] == []


def test_bom_reissue_is_a_tick_not_a_new_warning(event):
    for m in (30, 90):
        history.record_state(history.WEATHER_WARNING, "IDV1", {
            "title": "Flood Warning", "issue_time": stamp(at(m))}, effective_ts=at(m))
    history.record_state(history.WEATHER_WARNING, "IDV1", {
        "title": "Flood Warning", "issue_time": stamp(at(90))},
        effective_ts=at(200), active=False)
    bom = et.current(event)["bom"]
    assert len(bom) == 1
    assert bom[0]["reissues"] == [90]
    assert bom[0]["spans"] == [[30, 200, "active"]]


def test_gauge_classes_and_silence(event):
    _gauge("River at Town", [(0, 0.5), (60, 1.2), (120, 3.1), (180, 0.4)])
    _gauge("Quiet Creek", [(0, 0.5), (60, 0.6)])
    g = et.current(event)["gauges"]
    assert [x["name"] for x in g] == ["River at Town"]
    assert g[0]["spans"] == [[60, 120, 1], [120, 180, 3]]
    assert (g[0]["peak"], g[0]["peak_t"], g[0]["top"]) == (3.1, 120, 3)


def test_silent_gauge_stops_being_in_flood(db):
    et.clear_cache()
    tags.create_tag("Long", stamp(T0), stamp(at(4 * 1440)))
    _gauge("River at Town", [(0, 1.5)])
    g = et.build(tags.list_tags()[0]["id"])["gauges"]
    assert g[0]["spans"] == [[0, et.STALE_MINUTES, 1]]


def test_gauge_with_only_a_major_level(event):
    _gauge("Odd River", [(0, 1.0), (60, 5.0)], levels=(None, None, 4.0))
    assert et.current(event)["gauges"][0]["top"] == 3


def test_rain_survives_the_9am_reset_and_picks_the_wettest(event):
    _aws("1", [(480, 10.0), (510, 12.0), (540, 14.0), (570, 1.0), (600, 3.0)])
    _aws("2", [(540, 0.0), (570, 0.0), (600, 0.5)])
    r = {row[0]: row[1:] for row in et.current(event)["rain"]}
    assert r[480] == [4.0, "Station 1"]       # 08:00-09:00
    assert r[540] == [3.0, "Station 1"]       # 1.0 after the reset, then +2.0
    assert r[0] == [None, None]               # nobody reported: not 0


def test_rain_after_a_long_silence_is_not_put_in_one_hour(event):
    _aws("1", [(60, 0.0), (600, 40.0), (630, 41.0)])
    r = {row[0]: row[1] for row in et.current(event)["rain"]}
    assert r[540] is None and r[600] == 1.0


def test_flood_queries_use_the_index(db):
    for sql, params in ((et.FLOODED_SQL, ["a", "b"]),
                        (et.GAUGE_SQL % "?", ["k", "a", "b"])):
        plan = " ".join(database.read_df("EXPLAIN QUERY PLAN " + sql, params)["detail"])
        assert "idx_flood_obs_station_ts" in plan
        assert "SCAN o" not in plan


def test_unrecorded_is_none_never_zero(event):
    k = et.at_moment(et.current(event), 600)
    for key in ("emergency", "watch_act", "advice", "fires", "bom", "ses", "roads"):
        assert k[key] is None
    assert "Advice —" in page._counts(k)
    assert page.knew(et.current(event), 600)[0][0] == "—"


def test_at_moment(event):
    database.insert_rows("fire_timeseries", [{
        "timestamp": stamp(at(100)), "total_active": 9, "active_fires": 2,
        "emergency_warnings": 1, "watch_act": 3, "advice": 4}])
    _gauge("River at Town", [(60, 1.2), (120, 3.1), (1440, 3.0)])
    m = et.current(event)
    k = et.at_moment(m, 130)
    assert (k["emergency"], k["watch_act"], k["advice"], k["fires"]) == (1, 3, 4, 2)
    assert (k["major"], k["moderate"], k["minor"]) == (1, 0, 0)
    assert et.at_moment(m, 100 + et.RECORDED_STALE + 1)["fires"] is None
    assert et.at_moment(m, 1440)["major"] == 1      # the final minute still counts


def test_long_event_is_cut_and_says_so(db):
    tags.create_tag("Season", "2026-01-01", "2026-04-30")
    m = et.build(tags.list_tags()[0]["id"])
    assert m["minutes"] == et.MAX_DAYS * 1440
    assert m["bucket"] == 1440
    assert "last %d days" % et.MAX_DAYS in m["notes"][0]


def test_one_broken_source_costs_only_its_lane(event, monkeypatch):
    def boom(*_a):
        raise RuntimeError("x")
    monkeypatch.setattr(et, "gauges", boom)
    _warning("w1", 60, "Advice")
    m = et.current(event)
    assert m["warnings"] and m["failed"] == ["river gauges"]
    assert et.at_moment(m, 100)["major"] is None


def test_unknown_event(db):
    et.clear_cache()
    assert et.current(999) is None


def test_figure_draws_every_lane_and_says_what_is_left_out(event):
    for i in range(et.MAX_WARNINGS + 3):
        _warning("w%d" % i, 60 + i, "Advice")
    fig = page.figure(et.current(event), page.LANES, True, 100)
    notes = [a.text for a in fig.layout.annotations]
    for key in page.LANES:
        assert any(page._title(et.current(event), key)[0] in n for n in notes)
    assert any("3 more not shown" in n for n in notes)
    # The marker callback patches these two by position.
    assert fig.layout.shapes[0].x0 == at(100)
    assert fig.layout.annotations[0].x == at(100)


def test_switches_choose_lanes_but_never_hide_warnings_or_changes(event):
    assert page.lanes_for([]) == ["warnings", "changes"]
    assert page.lanes_for(["rivers"]) == ["warnings", "gauges", "changes"]
    assert page.figure(et.current(event), page.lanes_for([]), False, 0)


def test_the_moment_in_words(event):
    _warning("w1", 60, "Emergency Warning")
    _gauge("Ovens River at Wangaratta", [(0, 0.5), (300, 1.2), (600, 2.5), (900, 1.1)])
    m = et.current(event)
    m["from"]["warnings"] = 0          # as if the journal predates the event
    assert page.knew(m, 620)[:2] == [("Emergency Warning", "Wangaratta"),
                                     ("2.50 m, Moderate", "Ovens River at Wangaratta, rising")]
    assert page.knew(m, 901)[1] == ("1.10 m, Minor", "Ovens River at Wangaratta, falling")
    assert page.knew(m, 10)[1][0] == "0.50 m, below Minor"


def test_captions_never_overlap_and_critical_goes_first():
    m = {"minutes": 1440}
    entries = [{"t": 100, "sev": 2, "h": "x" * 40} for _ in range(6)]
    entries[5]["sev"] = 3
    rows = page._captions(m, entries)
    assert len(rows) == 4 and rows[5] == 0


def test_two_gauges_in_one_town_keep_their_full_names():
    names = page._gauge_names([{"name": "Ovens River at Bright"}, {"name": "Yea River at Yea"},
                               {"name": "Morses Creek at Bright"}])
    assert names == ["Ovens River at Bright", "Yea", "Morses Creek at Bright"]


def test_feed_text_cannot_add_markup():
    assert "<" not in page._short("<a href='x'>click</a>")


def test_marker_follows_an_ongoing_event_only_from_the_end():
    m = {"ongoing": True, "minutes": 500, "changes": []}
    assert page.next_minute(m, False, 480, 480) == 500
    assert page.next_minute(m, False, 200, 480) == 200


def test_page_is_routed_and_in_the_menu():
    from app import shell
    from app.factory import PUBLIC_PAGES
    assert page.PATH in [p for p, _, _ in PUBLIC_PAGES]
    assert page.PATH in dict(shell.NAV_GROUPS)["Map"]
