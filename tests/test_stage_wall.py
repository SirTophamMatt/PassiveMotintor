"""Stage board (/wall/stage): the fire wall rotating only through what the
viewer picked."""
import json
import os
import time
from datetime import datetime, timedelta

import pytest

from app import fire_areas as fa, shell, stage
from app.pages import fire_wall as fiw, stage_wall

NOW = datetime(2026, 12, 29, 14, 0, 0)


def area(key, ha=0.0, level=None, hours_ago=1, extra=()):
    fire = fa.Member(id=key, role="fire", kind="Fire", location=key.title(),
                     fire_related=True)
    return fa.OperationArea(key=key, name=key.title(), members=[fire, *extra],
                            level=level, area_ha=ha,
                            updated_at=NOW - timedelta(hours=hours_ago))


def member(mid, role="warning"):
    return fa.Member(id=mid, role=role, kind="Advice", location=mid, level="Advice",
                     fire_related=role != "other")


AREAS = [area("a", 5, "Emergency Warning"), area("b", 900, hours_ago=48),
         area("c", 50, "Advice")]


def picks(*areas):
    return [stage.pick_for(a) for a in areas]


def _keys(areas):
    return [a.key for a in areas]


def test_wiring():
    from app.factory import PUBLIC_PAGES, create_app
    from app.pages import wall
    path = shell.STAGE_WALL_PATH
    assert path == "/wall/stage" and shell.is_wall(path)
    assert ("Stage Board", stage_wall) in [(n, m) for p, n, m in PUBLIC_PAGES if p == path]
    assert path in [p for p, _ in wall.SCENARIOS]
    assert path in dict(shell.NAV_GROUPS)["Situation"]
    callbacks = create_app().callback_map
    assert "fiw-picks.data" in callbacks
    # The buttons must not be Inputs of what re-renders them (a callback loop).
    assert [i["id"] for i in callbacks["fiw-picks.data"]["inputs"]] == ["fiw-pick-click"]


def test_only_picked_areas_rotate_however_quiet():
    on, off = fiw.staged_rotation(AREAS, picks(AREAS[1], AREAS[2]), "size")
    assert _keys(on) == ["b", "c"] and _keys(off) == ["a"]
    assert _keys(fiw.staged_rotation(AREAS, picks(AREAS[1]), "warnings")[0]) == ["b"]
    assert fiw.staged_rotation(AREAS, [])[0] == []


def test_a_pick_survives_linking_and_reports_what_ended():
    linked = fa.OperationArea(key="link:1", name="Complex",
                              members=AREAS[0].members + AREAS[1].members)
    on, _, ended = stage.split([linked], picks(AREAS[1], AREAS[2]))
    assert on == [linked] and [p["name"] for p in ended] == ["C"]


def test_a_shared_warning_does_not_put_the_neighbour_on():
    w = member("w")
    a, b = area("a", extra=[w]), area("b", extra=[w])
    assert stage.pick_for(a)["ids"] == ["a"]
    assert _keys(stage.split([a, b], picks(a))[0]) == ["a"]


def test_an_area_with_no_fire_is_picked_by_its_warning_not_its_context():
    alone = fa.OperationArea(key="w", name="W", members=[member("w"),
                                                          member("tree", "other")])
    assert stage.pick_for(alone)["ids"] == ["w"]


@pytest.mark.parametrize("junk", [None, "x", {}, [1, None, {"ids": "a"}, {"ids": []}]])
def test_malformed_picks_are_ignored(junk):
    assert stage.split(AREAS, junk) == ([], AREAS, [])


def test_only_the_stage_can_take_over():
    now = time.time()
    flash = [{"key": "k", "member": "a", "kind": "warning",
              "level": "Emergency Warning", "at": now}]
    assert fiw.hot_flash(flash, AREAS, now)[1] is AREAS[0]
    on, _ = fiw.staged_rotation(AREAS, picks(AREAS[2]))
    assert fiw.hot_flash(flash, on, now) == (None, None)


def test_list_buttons_and_ended_picks():
    gone = {"ids": ["gone"], "name": "Old Fire"}
    snap = {"ok": True, "areas": AREAS}
    text = str(fiw.area_list(snap, [], now=NOW, picks=picks(AREAS[0]) + [gone]))
    assert "On the stage (1)" in text and "Not on the stage (2)" in text
    assert text.count("'data-stage-action': 'add'") == 2 or text.count("data-stage-action='add'") == 2
    assert "No longer active (1)" in text and "Old Fire" in text
    broken = str(fiw.area_list({"ok": False, "areas": []}, [], picks=[gone]))
    assert "No longer active" not in broken
    assert "data-stage-action" not in str(fiw.area_list(snap, [], now=NOW))


def test_options_are_remembered_apart_from_the_fire_wall(db):
    import plotly.utils
    dump = lambda page: json.dumps(page, cls=plotly.utils.PlotlyJSONEncoder)
    board, fire = dump(stage_wall.layout()), dump(fiw.layout())
    assert '"persistence": true' not in board
    assert '"persistence": "stage"' not in fire
    assert "Clear stage" in board and "Clear stage" not in fire


def test_browser_script_matches_the_store():
    js = open(os.path.join(os.path.dirname(__file__), "..", "assets",
                           "stage_board.js"), encoding="utf-8").read()
    assert '"fiw-pick-click"' in js and "data-stage-action" in js
