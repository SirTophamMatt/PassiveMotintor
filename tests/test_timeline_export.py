"""Event Timeline export: one self-contained file that agrees with the page."""
import json
from datetime import datetime

import pytest

from app import event_timeline as et, history, tags, timeline_export as tx
from app.pages import timeline as page
from tests.test_event_timeline import _gauge, _warning, at, event  # noqa: F401


@pytest.fixture(autouse=True)
def fresh():
    tx.clear_cache()
    yield
    tx.clear_cache()


def _data(html):
    body = html.split('id="timeline-data">')[1]
    return json.loads(body[:body.index("</script>")])


def test_every_stop_says_what_the_page_says(event):  # noqa: F811
    _warning("w1", 63, "Emergency Warning")
    _gauge("Ovens River at Wangaratta", [(0, 0.5), (307, 1.2), (600, 2.5), (900, 1.1)])
    m = et.current(event)
    m["from"]["warnings"] = 0
    p = tx.build_package(m)
    assert p["moments"][0] == 0 and p["moments"][-1] == m["minutes"]
    assert {63, 307} <= set(p["moments"])          # clicks land exactly
    for t, i in list(zip(p["moments"], p["index"]))[::20]:
        assert p["words"][i] == [page.knew(m, t), page._counts(et.at_moment(m, t))]


def test_file_is_self_contained_and_feed_text_cannot_escape(event):  # noqa: F811
    history.record_state(history.FIRE, "w1", {
        "feed_type": "warning", "category1": "Advice", "warning_level": "Advice",
        "location": "</script><img src=x onerror=alert(1)>"}, effective_ts=at(5))
    name, html = tx.export(event)
    assert name == "timeline_Test_Flood_2026-09-18.html"
    assert "{{" not in html.split('id="timeline-data"')[0].split("<script>")[0]
    assert "<img src=x" not in html
    assert _data(html)["name"] == "Test Flood"
    shell = tx.TEMPLATE.read_text(encoding="utf-8")
    assert "http://" not in shell and "https://" not in shell


def test_each_lane_is_labelled_so_the_file_can_restack(event):  # noqa: F811
    p = tx.build_package(et.current(event))
    for fig in p["figs"].values():
        named = [a["name"] for a in fig["layout"]["annotations"] if a.get("name")]
        assert named == page.LANES
        for i in range(len(page.LANES)):
            assert "yaxis%s" % (i + 1 if i else "") in fig["layout"]
    assert [k for k, _ in p["lanes"]] == page.LANES


def test_long_event_stays_bounded(db):
    et.clear_cache()
    tags.create_tag("Season", "2026-01-01", "2026-04-30")
    p = tx.build_package(et.build(tags.list_tags()[0]["id"]))
    assert len(p["moments"]) <= tx.MAX_STEPS + 60


def test_says_when_it_was_exported_and_that_it_is_not_live(event):  # noqa: F811
    p = tx.build_package(et.current(event), now=datetime(2026, 12, 29, 9, 5))
    assert "29 Dec 2026 09:05" in p["meta"][-1] and "not live" in p["meta"][-1]


def test_route_opens_downloads_and_404s(event):  # noqa: F811
    from app.factory import create_app
    client = create_app(autostart=False).server.test_client()
    url = "%s/%d" % (page.EXPORT_ROUTE, event)
    opened = client.get(url)
    assert opened.status_code == 200 and "Content-Disposition" not in opened.headers
    assert "attachment" in client.get(url + "?download=1").headers["Content-Disposition"]
    assert client.get(page.EXPORT_ROUTE + "/9999").status_code == 404


def test_desktop_build_ships_both_templates():
    spec = (tx.TEMPLATE.parents[1] / "PassiveMonitor.spec").read_text(encoding="utf-8")
    assert "app/timeline_player.html" in spec and "app/replay_player.html" in spec
