"""Total Fire Ban declarations are not fires (found live 2026-12-03).

VicEmergency publishes each district's TFB as an INCIDENT with category1
"Fire" and the WHOLE fire district as its polygon. Counted as a fire, the
Mallee TFB became a 4.4-million-hectare "burnt area" on the fire wall, an area
of operation, an Active Fire and a "new incident" webhook. The fixture is the
real feature from the live feed that morning.
"""
import json
import os
from datetime import datetime, timedelta

import pytest

from app import database, fire_areas as fa
from app.modules.fire import data as fire_data, scraper

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures",
                       "osom_tfb_mallee_20261203.json")


def tfb_feature():
    with open(FIXTURE, encoding="utf-8") as fh:
        return json.load(fh)["features"][0]


def fire_feature(sid="F1", lon=141.5, lat=-36.2):
    return {"type": "Feature",
            "geometry": {"type": "Point", "coordinates": [lon, lat]},
            "properties": {"feedType": "incident", "id": sid, "sourceOrg": "VIC/CFA",
                           "sourceFeed": "cfa-incident", "category1": "Fire",
                           "category2": "Bushfire", "status": "Going",
                           "location": "Netherby", "sizeFmt": "12 ha",
                           "created": "2026-12-03T10:00:00+11:00",
                           "updated": "2026-12-03T10:00:00+11:00"}}


def stored(sid):
    return database.read_df("SELECT * FROM fire_incidents WHERE source_id = ?", [sid])


@pytest.fixture
def old_scraper(monkeypatch):
    """The scraper as it was before the fix: it stored TFBs like any incident."""
    monkeypatch.setattr(scraper, "_is_fire_ban_feature", lambda feature, row: False)


# --------------------------------------------------------------------------- #
# Recognising one
# --------------------------------------------------------------------------- #
def test_the_fixture_is_a_whole_district():
    f = tfb_feature()
    assert f["properties"]["category1"] == "Fire"
    assert fa.area_ha(fa.polygons_only(f["geometry"])) > 4_000_000


@pytest.mark.parametrize("row", [
    tfb_feature()["properties"],                                  # the feed
    {"source_id": "tfb/Mallee/03-12-2026", "category1": "Fire"},  # stored row
    {"category1": "Fire", "category2": " total fire ban "},       # journal state
    {"id": "x", "sourceFeed": "cfa-fdrtfb"},
    {"source_id": "x", "source_feed": "CFA-FDRTFB"},
])
def test_is_fire_ban(row):
    assert fire_data.is_fire_ban(row)


@pytest.mark.parametrize("row", [
    {"source_id": "F1", "category1": "Fire", "category2": "Bushfire"},
    {"source_id": "F1", "category1": "Fire", "category2": float("nan")},
    {"source_id": None, "category1": "Fire", "category2": None},
    {"source_id": "ESTA:261203001", "category1": "Fire",
     "category2": "Structure Fire"},
])
def test_an_ordinary_incident_is_not_a_fire_ban(row):
    assert not fire_data.is_fire_ban(row)


def test_a_fire_ban_is_neither_a_fire_nor_an_incident():
    row = {"source_id": "tfb/Mallee/03-12-2026", "feed_type": "incident",
           "category1": "Fire", "category2": "Total Fire Ban"}
    assert not fire_data.is_fire(row)
    assert not fire_data.is_incident(row)
    assert fire_data.is_fire({**row, "source_id": "F1", "category2": "Bushfire"})


# --------------------------------------------------------------------------- #
# Collection
# --------------------------------------------------------------------------- #
def test_the_scraper_does_not_store_a_fire_ban(db, monkeypatch):
    monkeypatch.setattr(scraper, "_fetch_feed",
                        lambda: [tfb_feature(), fire_feature()])
    scraper.fetch_fire_data()
    assert stored("tfb/Mallee/03-12-2026").empty
    assert len(stored("F1")) == 1
    ts = database.read_df("SELECT * FROM fire_timeseries")
    assert ts["active_fires"].tolist() == [1]
    assert ts["total_active"].tolist() == [1]


def test_a_fire_ban_stored_earlier_is_resolved_on_the_next_cycle(db, monkeypatch):
    fixed = scraper._is_fire_ban_feature
    monkeypatch.setattr(scraper, "_fetch_feed",
                        lambda: [tfb_feature(), fire_feature()])
    monkeypatch.setattr(scraper, "_is_fire_ban_feature", lambda feature, row: False)
    scraper.fetch_fire_data()                       # the scraper before the fix
    assert stored("tfb/Mallee/03-12-2026")["resolved"].tolist() == [0]
    monkeypatch.setattr(scraper, "_is_fire_ban_feature", fixed)
    scraper.fetch_fire_data()
    assert stored("tfb/Mallee/03-12-2026")["resolved"].tolist() == [1]
    assert stored("F1")["resolved"].tolist() == [0]


# --------------------------------------------------------------------------- #
# A row stored before the fix never counts, even before it is resolved
# --------------------------------------------------------------------------- #
@pytest.fixture
def legacy(db, monkeypatch, old_scraper):
    monkeypatch.setattr(scraper, "_fetch_feed",
                        lambda: [tfb_feature(), fire_feature()])
    scraper.fetch_fire_data()
    assert stored("tfb/Mallee/03-12-2026")["resolved"].tolist() == [0]
    return db


def test_live_counts_and_lists_leave_it_out(legacy):
    c = fire_data.latest_counts()
    assert c["active_fires"] == 1 and c["incidents"] == 1
    assert "tfb/Mallee/03-12-2026" not in fire_data.active_incidents()["source_id"].tolist()


def test_fire_wall_burnt_area_is_not_the_mallee(legacy):
    if not fa.HAVE_SHAPELY:
        pytest.skip("shapely not installed")
    snap = fa.compute(now=datetime.now())
    assert snap["ok"]
    assert [m.id for a in snap["areas"] for m in a.fires] == ["F1"]
    assert sum(a.area_ha for a in snap["areas"]) == pytest.approx(12.0)
    # Nor is its polygon recorded as a fire shape.
    hist = database.read_df("SELECT source_id FROM fire_area_history")
    assert "tfb/Mallee/03-12-2026" not in hist["source_id"].tolist()


def test_replay_does_not_draw_the_journalled_fire_ban(legacy):
    from app import history, replay
    journal = history.state_at(history.FIRE, datetime.now() + timedelta(seconds=1))
    assert "tfb/Mallee/03-12-2026" in journal["entity_key"].tolist()   # it was
    frame = replay.fire_at(datetime.now() + timedelta(seconds=1))
    assert frame["entity_key"].tolist() == ["F1"]


def test_stats_period_counts_leave_it_out(legacy):
    from app import stats
    created = datetime.fromisoformat(stored("tfb/Mallee/03-12-2026")["created"][0])
    df = stats.incidents_started(created - timedelta(days=1),
                                 created + timedelta(days=1))
    assert df["source_id"].tolist() == ["F1"]


def test_sidebar_incident_log_leaves_it_out(legacy):
    from app import ticker
    assert "Mallee" not in str(ticker.incident_log())
    assert "Netherby" in str(ticker.incident_log())


def test_api_leaves_it_out(legacy):
    from app import api_intel
    for include_resolved in (False, True):
        text = json.dumps(api_intel._vic_emergency(include_resolved), default=str)
        assert "tfb/Mallee" not in text and "TOTAL FIRE BAN" not in text
        assert "Netherby" in text


def test_replay_export_leaves_out_the_journalled_fire_ban(legacy):
    from app import replay_export
    now = datetime.now()
    ents = replay_export.fire_entities(now - timedelta(hours=1),
                                       now + timedelta(hours=1),
                                       replay_export._Geoms())
    assert [e["k"] for e in ents] == ["F1"]
