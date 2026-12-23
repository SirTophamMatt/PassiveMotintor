"""Linked incidents (Admin) on the fire wall, and the Burnt area tile's
explanation and financial-year figure."""
import json
from datetime import datetime, timedelta

import pytest

from app import auth, database, fire_areas as fa, incident_links as il, stats
from app.pages import admin_links, fire_wall as fiw

NOW = datetime(2026, 12, 20, 14, 0, 0)
TS = "%Y-%m-%d %H:%M:%S"


def square(lon, lat, d):
    return {"type": "Polygon", "coordinates": [[[lon, lat], [lon + d, lat],
            [lon + d, lat + d], [lon, lat + d], [lon, lat]]]}


def put(sid, lon=145.0, lat=-37.0, size=None, geom=None, started=NOW, resolved=0,
        category="Fire", category2="Bushfire", feed_type="incident", headline=None):
    database.insert_rows("fire_incidents", [{
        "source_id": sid, "feed_type": feed_type, "category1": category,
        "category2": category2, "source_org": "VIC/CFA", "location": sid.title(),
        "headline": headline, "latitude": lat, "longitude": lon, "size": size,
        "geometry": json.dumps(geom) if geom else None, "status": "Going",
        "created": started.strftime(TS), "first_seen": started.strftime(TS),
        "last_seen": started.strftime(TS), "resolved": resolved}])


def ha(geom):
    return fa.area_ha(fa.polygons_only(geom))


@pytest.fixture(autouse=True)
def fresh(db):
    fa.reset_cache()
    stats.reset_fy_burnt_cache()
    yield
    fa.reset_cache()
    stats.reset_fy_burnt_cache()


# --- the model ------------------------------------------------------------- #
def test_link_add_remove_and_unlink():
    for s in "abc":
        put(s)
    link_id = il.save(["a", "b"], name="  Big   fire ")
    link = il.links()[0]
    assert link.name == "Big fire" and link.mode == il.SAME
    assert [sid for sid, _ in il.linkable()] == ["c"]
    il.save(["c"], link_id=link_id)
    assert set(il.by_incident()) == {"a", "b", "c"}
    il.remove("c")
    assert set(il.by_incident()) == {"a", "b"}
    il.remove("b")                          # one left links nothing
    assert il.links() == []
    il.unlink(il.save(["a", "b"]))
    assert il.links() == [] and il.by_incident() == {}


def test_bad_links_are_refused():
    put("a"), put("b"), put("c")
    put("w", feed_type="warning", category="Advice")
    for ids in ([], ["a"], ["a", "a"], ["a", "w"], ["a", "nope"]):
        with pytest.raises(il.LinkError):
            il.save(ids)
    il.save(["a", "b"])
    with pytest.raises(il.LinkError):
        il.save(["b", "c"])
    with pytest.raises(il.LinkError):
        il.save(["c"], link_id=999)
    assert set(il.by_incident()) == {"a", "b"}


# --- the fire wall --------------------------------------------------------- #
def test_linked_fires_are_one_incident_and_one_area_at_any_distance():
    put("a", 145.0, size="197.97 Ha."), put("b", 146.0, size="150 ha"), put("c", 147.0)
    snap = fa.compute(NOW)
    assert len(snap["areas"]) == 3 and fiw.fire_count(snap) == 3
    il.save(["a", "b"], name="Complex")
    snap = fa.compute(NOW)
    assert fiw.fire_count(snap) == 2
    area = next(a for a in snap["areas"] if a.link)
    assert len(snap["areas"]) == 2 and area.name == "Complex"
    assert {"a", "b"} <= area.member_ids()
    assert area.area_ha == pytest.approx(197.97)      # same fire: largest only
    assert "1 fire (2 linked incidents)" in fiw._counts_line(area)


def test_separate_fires_run_as_one_incident_add_up():
    put("a", size="100 ha"), put("b", 145.02, size="50 ha")
    il.save(["a", "b"], mode=il.SUM)
    assert fa.compute(NOW)["areas"][0].area_ha == pytest.approx(150)


def test_a_mapped_record_and_a_reported_one_are_measured_once():
    shape = square(145.0, -37.0, 0.02)
    put("a", geom=shape), put("b", 145.1, size="50 ha")
    il.save(["a", "b"])
    area = fa.compute(NOW)["areas"][0]
    assert area.area_ha == pytest.approx(ha(shape), rel=0.03) and area.uncounted == {"b"}


def test_a_perimeter_on_the_unsized_record_belongs_to_the_linked_fire():
    put("a", 145.0, size="200 ha"), put("b", 145.2, size="Small")
    put("burn", 145.2, geom=square(145.2, -37.0, 0.015), feed_type="burn-area",
        category="Burn Area")
    assert sum(a.area_ha for a in fa.compute(NOW)["areas"]) > 300
    il.save(["a", "b"])
    areas = fa.compute(NOW)["areas"]
    assert len(areas) == 1 and areas[0].area_ha == pytest.approx(200)


def test_a_warning_over_both_linked_fires_joins_once():
    put("a"), put("b", 145.02)
    put("w", geom=square(144.95, -37.05, 0.2), feed_type="warning",
        category="Watch and Act")
    il.save(["a", "b"])
    area = fa.compute(NOW)["areas"][0]
    assert [m.id for m in area.warnings] == ["w"]


def test_a_link_keeps_its_area_when_one_record_closes():
    put("a"), put("b")
    key = f"link:{il.save(['a', 'b'])}"
    assert fa.compute(NOW)["areas"][0].key == key
    database.execute("UPDATE fire_incidents SET resolved = 1 WHERE source_id = 'a'")
    assert fa.compute(NOW)["areas"][0].key == key


def test_an_edit_reaches_the_cached_wall_at_once():
    put("a"), put("b")
    assert len(fa.current()["areas"]) == 2
    il.save(["a", "b"])
    assert len(fa.current()["areas"]) == 1


# --- burnt area tile ------------------------------------------------------- #
def test_tile_explains_itself_and_shows_the_year_only_when_asked():
    put("a", size="100 ha")
    snap = fa.compute(NOW)
    tile = fiw.tiles(snap)[5]
    assert "How burnt area is calculated" in str(tile) and "A: 100 ha" in str(tile)
    assert "to date" not in str(tile)
    tile = fiw.tiles(snap, stats.fy_burnt(NOW))[5]
    assert "FY 2026-27 to date: 100 ha" in str(tile)
    assert "FY to date: —" in str(fiw.tiles(snap, False)[5])
    assert fiw.fy_burnt([]) is None and fiw.fy_burnt(["show"], test=True) is None


def test_financial_year_burnt_area_counts_each_fire_once():
    july = datetime(2026, 7, 20, 10)
    put("old", size="999 ha", started=datetime(2026, 6, 30, 10), resolved=1)
    put("closed", 141.0, size="40 ha", started=july, resolved=1)
    put("word", 142.0, size="Small")
    put("escape", 142.5, size="70 ha", category2="Planned Burn")
    # One fire, its footprint published separately: the larger of the two.
    foot = square(145.0, -37.0, 0.02)
    put("f1", size="100 ha")
    put("fp", geom=foot, feed_type="burn-area", category="Burn Area", headline="F1")
    # A planned burn: nothing burning on it.
    plan = square(147.0, -37.0, 0.01)
    put("pb", 147.0, geom=plan, feed_type="burn-area", category="Burn Area", headline="P")
    put("x", 143.0, size="30 ha"), put("y", 143.5, size="25 ha")
    fy = stats.fy_burnt(NOW + timedelta(hours=1))
    assert fy.label == "FY 2026-27" and fy.fires == 4
    assert fy.ha == pytest.approx(40 + ha(foot) + 30 + 25, rel=0.02)
    assert fy.planned_ha == pytest.approx(ha(plan), rel=0.03)
    assert fy.since is None
    il.save(["x", "y"])
    assert stats.fy_burnt(NOW + timedelta(hours=1)).ha == pytest.approx(
        40 + ha(foot) + 30, rel=0.02)


def test_financial_year_says_when_collection_started_late():
    put("a", size="10 ha")
    assert stats.fy_burnt(NOW).since == NOW


# --- admin panel ----------------------------------------------------------- #
OUT = [{"id": i, "property": p} for i, p in (
    ("admin-link-list", "children"), ("admin-link-pick", "options"),
    ("admin-link-pick", "value"), ("admin-link-target", "options"),
    ("admin-link-target", "value"), ("admin-link-name", "value"),
    ("admin-link-status", "children"))]


def _press(client, picked):
    output = "..%s.." % "...".join(f"{o['id']}.{o['property']}" for o in OUT)
    return client.post("/_dash-update-component", json={
        "output": output, "outputs": OUT,
        "inputs": [{"id": "admin-link-save", "property": "n_clicks", "value": 1},
                   [], [], []],
        "changedPropIds": ["admin-link-save.n_clicks"],
        "state": [{"id": "admin-link-pick", "property": "value", "value": picked},
                  {"id": "admin-link-target", "property": "value", "value": "new"},
                  {"id": "admin-link-name", "property": "value", "value": "Joined"},
                  {"id": "admin-link-mode", "property": "value", "value": "same"}]})


def test_only_an_admin_can_link(monkeypatch):
    from app.factory import create_app
    client = create_app(autostart=False).server.test_client()
    put("a"), put("b")
    r = _press(client, ["a", "b"])
    assert r.status_code == 200 and il.links() == []
    monkeypatch.setattr(auth, "is_admin", lambda: True)
    r = _press(client, ["a", "b"])
    assert r.status_code == 200 and "Linked 2 incidents" in r.get_data(as_text=True)
    assert il.links()[0].name == "Joined"
    assert "already linked" in _press(client, ["a", "b"]).get_data(as_text=True)


def test_panel_lists_links_with_their_buttons():
    put("a"), put("b")
    il.save(["a", "b"])
    text = str(admin_links.link_list(il.links()))
    assert "Unlink all" in text and text.count("'link-remove'") == 2
