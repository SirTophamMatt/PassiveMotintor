"""Significant events: an incident tagged so its replay runs from when it
started to when it finished, on the /incidents page and in Event Replay."""
from datetime import datetime, timedelta

import pytest

from app import (auth, database, history, incident_events, incident_links, replay,
                 replay_export, tags)
from app.pages import incidents
from app.pages import replay as replay_page

T0 = datetime(2026, 12, 20, 10, 0, 0)


def at(minutes):
    return (T0 + timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S")


def put(sid, start=0, seen=None, resolved=0, last_seen=None, **over):
    row = dict(source_id=sid, feed_type="incident", category1="Fire",
               category2="Bushfire", status="Going", size="5 Ha.",
               location=f"Town {sid}", source_org="VIC/CFA", latitude=-36.5,
               longitude=146.5, created=at(start), updated=at(start),
               first_seen=at(start + 5 if seen is None else seen),
               last_seen=at(5000 if last_seen is None else last_seen),
               resolved=resolved)
    row.update(over)
    database.insert_rows("fire_incidents", [row])


def journal(sid, minutes, active, status="Going"):
    history.record_state(history.FIRE, sid, {"status": status},
                         effective_ts=at(minutes), active=active)


def close(sid):
    database.execute("UPDATE fire_incidents SET resolved = 1 WHERE source_id = ?", [sid])


def only_tag():
    return tags.list_tags()[0]


# --- bounds ---------------------------------------------------------------- #
def test_a_going_incident_replays_from_its_start_to_now(db):
    put("a")
    incident_events.tag("a")
    window = replay.event_window(only_tag()["id"])
    assert window["name"] == "Town a (Bushfire)"
    assert window["start"] == T0 and window["ongoing"]
    assert window["focus"] == (-36.5, 146.5)


def test_the_event_ends_by_itself_when_the_incident_closes(db):
    put("a")
    incident_events.tag("a")
    journal("a", 5, True)
    journal("a", 300, False, "Safe")
    # Still in the feed as Safe and edited: that is not when it finished.
    journal("a", 900, False, "Complete")
    close("a")
    window = replay.event_window(only_tag()["id"])
    assert not window["ongoing"]
    assert window["end"] == T0 + timedelta(minutes=300)
    assert only_tag()["end_ts"] == at(300)          # the list agrees


def test_an_incident_that_reopens_finishes_at_its_last_closing(db):
    put("a", resolved=1)
    for minutes, active in ((5, True), (100, False), (200, True), (400, False)):
        journal("a", minutes, active)
    assert incident_events.finishes(["a"]) == {"a": at(400)}


def test_a_reopened_incident_is_ongoing_again(db):
    put("a", resolved=1)
    journal("a", 5, True)
    journal("a", 100, False)
    incident_events.tag("a")
    assert only_tag()["end_ts"]
    database.execute("UPDATE fire_incidents SET resolved = 0")
    assert only_tag()["end_ts"] is None


def test_without_a_journal_the_finish_is_when_it_left_the_feed(db):
    put("a", resolved=1, last_seen=600)
    assert incident_events.bounds(["a"]) == {"a": (at(0), at(600))}


def test_the_start_is_the_earlier_of_created_and_first_seen(db):
    put("a", start=60, seen=10)
    put("b", created=None, seen=20)
    assert incident_events.bounds(["a", "b"]) == {"a": (at(10), None),
                                                  "b": (at(20), None)}


def test_times_set_in_admin_win(db):
    put("a", resolved=1, last_seen=600)
    incident_events.tag("a")
    tag = only_tag()
    tags.update_tag(tag["id"], "Renamed", at(30), at(60))
    window = replay.event_window(tag["id"])
    assert (window["name"], window["start"], window["end"]) == (
        "Renamed", T0 + timedelta(minutes=30), T0 + timedelta(minutes=60))


def test_an_ordinary_ongoing_tag_is_untouched(db):
    tags.create_tag("Floods", at(0))
    window = replay.event_window(only_tag()["id"])
    assert window["ongoing"] and window["focus"] is None


# --- linked fires ---------------------------------------------------------- #
def test_linked_fires_are_one_event(db):
    put("a", start=100, resolved=1, last_seen=600)
    put("b", start=0, resolved=0)
    incident_links.save(["a", "b"])
    incident_events.tag("a")
    window = replay.event_window(only_tag()["id"])
    assert window["start"] == T0 and window["ongoing"]     # b is still going
    assert set(incident_events.tagged()) == {"a", "b"}
    with pytest.raises(incident_events.EventError):
        incident_events.tag("b")
    database.execute("UPDATE fire_incidents SET resolved = 1, last_seen = ? "
                     "WHERE source_id = 'b'", [at(900)])
    assert only_tag()["end_ts"] == at(900)


# --- tagging --------------------------------------------------------------- #
def test_an_incident_is_tagged_once(db):
    put("a")
    incident_events.tag("a")
    with pytest.raises(incident_events.EventError):
        incident_events.tag("a")
    assert len(tags.list_tags()) == 1


@pytest.mark.parametrize("over", [
    {"feed_type": "warning"}, {"feed_type": "burn-area"},
    {"category2": "Total Fire Ban"}])
def test_only_incidents_are_listed_and_tagged(db, over):
    put("a", **over)
    assert incident_events.search()[1] == 0
    with pytest.raises(incident_events.EventError):
        incident_events.tag("a")


def test_untag_never_removes_a_hand_made_event(db):
    tags.create_tag("Floods", at(0))
    incident_events.untag(only_tag()["id"])
    assert len(tags.list_tags()) == 1


def test_an_older_database_gains_the_column(db):
    database.execute("DROP INDEX idx_event_tags_incident")
    database.execute("ALTER TABLE event_tags DROP COLUMN incident_id")
    database.execute("INSERT INTO event_tags (name, start_ts, created_at) "
                     "VALUES ('Old', ?, ?)", [at(0), at(0)])
    database.init_db(backup=False)
    assert only_tag()["name"] == "Old"
    put("a")
    incident_events.tag("a")
    assert len(tags.list_tags()) == 2


# --- the list -------------------------------------------------------------- #
def test_search_filters_and_order(db):
    put("a", start=0)
    put("b", start=50, category1="Tree Down", category2="Tree Down",
        source_org="VIC/SES", resolved=1)
    put("c", start=20, location="100% Creek")
    ids = lambda *a: [r["source_id"] for r in incident_events.search(*a)[0]]
    assert ids() == ["b", "c", "a"]                       # newest first
    assert ids("tree ses") == ["b"]
    assert ids("0%") == ["c"]                             # % is not a wildcard
    assert ids("", "Fire") == ["c", "a"]
    assert ids("", None, incident_events.ACTIVE) == ["c", "a"]
    assert ids("", None, incident_events.CLOSED) == ["b"]
    assert ids("", None, incident_events.SIGNIFICANT) == []
    incident_events.tag("a")
    assert ids("", None, incident_events.SIGNIFICANT) == ["a"]
    assert incident_events.categories() == ["Fire", "Tree Down"]


def test_pages_cover_every_incident_once(db):
    for i in range(incident_events.PAGE_SIZE + 3):
        put(f"i{i}", start=i)
    first, total = incident_events.search(page=0)
    second, _ = incident_events.search(page=99)           # clamped to the last
    assert total == len(first) + len(second) == incident_events.PAGE_SIZE + 3
    assert len({r["source_id"] for r in first + second}) == total


def test_only_an_admin_sees_the_buttons(db):
    put("a")
    put("b")
    incident_events.tag("a")
    rows, _ = incident_events.search()
    public, admin = str(incidents.table(rows, False)), str(incidents.table(rows, True))
    link = f"/replay?event={only_tag()['id']}"
    assert link in public and link in admin
    assert "Mark significant" in admin and "inc-untag" in admin
    assert "Mark significant" not in public and "inc-untag" not in public


# --- the callbacks, as a browser (or anyone) posts them --------------------- #
@pytest.fixture(scope="module")
def client():
    from app.factory import create_app
    return create_app(autostart=False).server.test_client()


OUTPUTS = [("inc-list", "children"), ("inc-count", "children"), ("inc-page", "data"),
           ("inc-prev", "disabled"), ("inc-next", "disabled"),
           ("inc-message", "children")]


def press(client, kind, ident, prop, value=1):
    outputs = [{"id": i, "property": p} for i, p in OUTPUTS]
    button = {"id": {"id": ident, "type": kind}, "property": prop, "value": value}
    simple = [("inc-interval", "n_intervals", 0), ("inc-search", "value", None),
              ("inc-category", "value", None), ("inc-state", "value", "all"),
              ("inc-prev", "n_clicks", 0), ("inc-next", "n_clicks", 0)]
    ident_json = '{"id":%s,"type":"%s"}' % (
        f'"{ident}"' if isinstance(ident, str) else ident, kind)
    return client.post("/_dash-update-component", json={
        "output": "..%s.." % "...".join(f"{i}.{p}" for i, p in OUTPUTS),
        "outputs": outputs,
        "inputs": [{"id": i, "property": p, "value": v} for i, p, v in simple]
        + [[button] if kind == "inc-tag" else [],
           [button] if kind == "inc-untag" else []],
        "changedPropIds": [f"{ident_json}.{prop}"],
        "state": [{"id": "inc-page", "property": "data", "value": 0}]})


def test_anonymous_cannot_tag_or_untag(client, db):
    put("a")
    r = press(client, "inc-tag", "a", "n_clicks")
    assert r.status_code == 200 and "Log in" in r.get_data(as_text=True)
    assert tags.list_tags() == []
    incident_events.tag("a")
    press(client, "inc-untag", only_tag()["id"], "submit_n_clicks")
    assert len(tags.list_tags()) == 1


def test_an_admin_tags_and_untags(client, db, monkeypatch):
    monkeypatch.setattr(auth, "is_admin", lambda: True)
    put("a")
    press(client, "inc-tag", "a", "n_clicks", value=0)    # a redraw, not a press
    assert tags.list_tags() == []
    r = press(client, "inc-tag", "a", "n_clicks")
    assert "Replay" in str(r.get_json()) and "inc-untag" in str(r.get_json())
    press(client, "inc-untag", only_tag()["id"], "submit_n_clicks")
    assert tags.list_tags() == []


# --- opening the replay ----------------------------------------------------- #
@pytest.mark.parametrize("search,event", [
    ("?event=12", 12), ("?event=x", None), ("?event=-1", None), ("", None),
    (None, None), ("?event=²", None)])
def test_the_replay_link(search, event):
    assert replay_page._event_from_search(search) == event


def test_the_map_opens_on_the_incident_only_for_an_incident(db):
    put("a")
    incident_events.tag("a")
    window = replay.event_window(only_tag()["id"])
    view = replay_page._view(window)
    assert view["center"] == {"lat": -36.5, "lon": 146.5}
    assert view["uirevision"] == "replay-map-%s" % window["id"]
    assert replay_page._focus_key(window) == "incident-%s" % window["id"]
    statewide = {**window, "focus": None}
    assert replay_page._view(statewide) == {"uirevision": "replay-map"}
    assert replay_page._focus_key(statewide) == "state"


def test_the_player_opens_on_the_incident(db):
    put("a", resolved=1, last_seen=600)
    incident_events.tag("a")
    meta = replay_export.build_package(only_tag()["id"])["meta"]
    assert meta["focus"] == (-36.5, 146.5) and meta["minutes"] == 600
