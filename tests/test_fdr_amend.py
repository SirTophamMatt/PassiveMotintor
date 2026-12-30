"""Amending a whole day's ratings and Total Fire Bans on /intel/fdr."""
from datetime import timedelta

import pytest

from app import fire_season
from app.modules.fdr import model, resolve, store
from app.pages import fdr as page
from tests.test_fdr_workbook_import import D, NOW, feed


@pytest.fixture(autouse=True)
def fresh():
    fire_season.clear_cache()
    yield
    fire_season.clear_cache()


def load():
    base = page.day_values(resolve.resolve_day(D, now=NOW))
    return base, {k: v[0] for k, v in base.items()}, {k: v[1] for k, v in base.items()}


def test_missed_bans_are_added_and_nothing_else_is_touched(db):
    for k in model.DISTRICTS:
        feed(D, k, "Extreme")
    base, ratings, bans = load()
    bans.update({"Mallee": "YES", "Wimmera": "YES"})
    assert page.save_day(D.isoformat(), base, ratings, bans, "missed") == (
        "Saved for 01/12/2026: 2 Total Fire Ban values.")
    rec = resolve.resolve_day(D, now=NOW)
    assert rec.tfb_districts == ["Mallee", "Wimmera"] and rec.tfb_any == "YES"
    assert len(store.overrides()) == 2 and rec.districts["Mallee"].source == "cfa-state"
    assert fire_season.build(2026, NOW)["totals"]["Mallee"]["bans"] == 1


def test_reason_is_required_and_no_change_saves_nothing(db):
    feed(D, "Mallee", "High")
    base, ratings, bans = load()
    assert "Nothing to save" in page.save_day(D.isoformat(), base, ratings, bans, "x")
    bans["Mallee"] = "YES"
    assert "give a reason" in page.save_day(D.isoformat(), base, ratings, bans, "  ")
    assert store.overrides().empty


def test_a_bad_value_saves_none_of_them(db):
    base, ratings, bans = load()
    ratings["Mallee"], bans["Mallee"] = "Severe", "YES"
    assert page.save_day(D.isoformat(), base, ratings, bans, "x").startswith("Not saved")
    assert store.overrides().empty


def test_early_forecast_starts_blank_so_it_can_be_recorded(db):
    feed(D, "Mallee", "Extreme", "YES", seen=NOW - timedelta(days=6))
    base, ratings, bans = load()
    assert base["Mallee"] == [None, None]
    assert "only an early forecast (Extreme)" in str(
        page.day_form(resolve.resolve_day(D, now=NOW)))
    ratings["Mallee"], bans["Mallee"] = "Extreme", "YES"
    page.save_day(D.isoformat(), base, ratings, bans, "checked with CFA")
    assert load()[0]["Mallee"] == ["Extreme", "YES"]
