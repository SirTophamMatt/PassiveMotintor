"""Fire danger season: every district, every day, from the stored FDR history."""
from datetime import date, datetime, timedelta

import pytest

from app import fire_season as fs
from app.modules.fdr import model, parse, store
from app.pages import fire_danger as page

D = date(2026, 12, 10)


def at(d, hh, mm=0):
    return datetime(d.year, d.month, d.day, hh, mm, tzinfo=model.TZ)


def rate(d, district, rating, when, ban=None):
    """One published rating (and optionally a TFB YES/NO), seen at `when`."""
    conn = store.connect()
    ratings, ok = model.parse_ratings(rating)
    store.record_rating(conn, d, district, "cfa-state",
                        parse.DistrictRating(raw=rating, ratings=ratings, recognised=ok),
                        issued=None, when=when)
    if ban:
        store.record_tfb(conn, d, district, "cfa-state",
                         parse.TfbStatus(status=ban, basis="district", raw=ban),
                         issued=None, when=when)
    conn.commit()
    conn.close()


@pytest.fixture(autouse=True)
def fresh():
    fs.clear_cache()
    yield
    fs.clear_cache()


def test_seasons_turn_over_on_1_july(db):
    assert fs.season_year(date(2027, 6, 30)) == 2026
    assert fs.season_year(date(2027, 7, 1)) == 2027
    assert fs.options(at(D, 9)) == [("2026–27 season", 2026)]
    rate(date(2025, 12, 1), "Mallee", "High", at(date(2025, 12, 1), 6))
    assert [y for _, y in fs.options(at(D, 9))] == [2026, 2025]


def test_nothing_collected_is_none(db):
    assert fs.build(2026, at(D, 9)) is None


def test_ratings_bans_totals_and_worst_day(db):
    rate(D, "Mallee", "Catastrophic", at(D, 6), "YES")
    rate(D, "Wimmera", "Extreme", at(D, 6), "NO")
    rate(D + timedelta(1), "Mallee", "High", at(D + timedelta(1), 6), "NO")
    m = fs.build(2026, at(D + timedelta(1), 9))
    assert m["days"] == [D, D + timedelta(1)] and m["ongoing"] and m["partial"]
    assert [c["label"] for c in m["cells"]["Mallee"]] == ["Catastrophic", "High"]
    assert m["totals"]["Mallee"] == {"high": 1, "extreme": 0, "catastrophic": 1, "bans": 1}
    assert m["worst"] == [{"date": D, "rank": 4, "extreme": 2, "bans": 1}]
    assert fs.leaders(m) == (["Mallee", "Wimmera"], 1)


def test_unseen_day_is_not_recorded_never_no_rating(db):
    rate(D, "Mallee", "No Rating", at(D, 6), "NO")
    # Forecast three days out and never read again: not the day's record.
    rate(D + timedelta(3), "Mallee", "Extreme", at(D, 6), "YES")
    m = fs.build(2026, at(D + timedelta(3), 9))
    row = m["cells"]["Mallee"]
    assert row[0]["rank"] == 0 and row[0]["why"] is None
    assert row[1]["rank"] is None and row[3]["rank"] is None
    assert row[3]["ban"] is None and "early forecast" in row[3]["why"]
    assert m["totals"]["Mallee"]["extreme"] == 0 and not m["worst"]
    assert m["missing"] == 4 * 9 - 1


def test_a_rating_changed_during_the_day_counts_as_the_latest(db):
    rate(D, "Central", "High", at(D, 5))
    rate(D, "Central", "Extreme", at(D, 13, 30))
    c = fs.build(2026, at(D, 18))["cells"]["Central"][0]
    assert c["label"] == "Extreme" and "High → Extreme at 13:30" in c["change"]


def test_forecast_is_what_cfa_showed_at_5pm(db):
    rate(D, "Mallee", "High", at(D - timedelta(2), 8))
    rate(D, "Mallee", "High", at(D - timedelta(2), 16))
    rate(D, "Mallee", "Extreme", at(D - timedelta(1), 16))      # raised before 5 pm
    rate(D, "Mallee", "Extreme", at(D, 6))
    check = {o["lead"]: o for o in fs.build(2026, at(D, 9))["check"]}
    assert set(check) == {1, 2}                                 # nothing seen earlier
    assert check[1]["same"] == 1 and check[1]["extreme_seen"] == 1
    assert check[2]["higher"] == 1 and check[2]["extreme_seen"] == 0
    assert check[2]["extreme"] == 1


def test_forecast_nobody_was_reading_is_not_scored(db):
    rate(D, "Mallee", "High", at(D - timedelta(3), 8))          # then a long outage
    rate(D, "Mallee", "Extreme", at(D, 6))
    assert [o["lead"] for o in fs.build(2026, at(D, 9))["check"]] == [3]


def test_correction_shows_but_its_reason_does_not(db):
    rate(D, "Mallee", "High", at(D, 6), "NO")
    store.add_override(D, "Mallee", "rating", "Extreme", "private reason", "someone")
    m = fs.build(2026, at(D, 9))
    assert m["cells"]["Mallee"][0]["label"] == "Extreme"
    text = page.figure(m, True).to_json() + str(page.worst_panel(m)) + page.notes(m)
    assert "Corrected by hand" in text and "private reason" not in text


def test_figures_draw_every_view(db):
    rate(D, "Mallee", "Catastrophic", at(D, 6), "YES")
    rate(D + timedelta(30), "Mallee", "Extreme", at(D + timedelta(30), 6), "NO")
    m = fs.build(2026, at(D + timedelta(30), 9))
    days = page.figure(m, True)
    assert len(days.data) == 2 and len(days.data[1].x) == 1     # one ban, one dot
    assert days.data[0].z[0][0] == 4 and days.data[0].z[0][1] == -1
    lo, hi = days.layout.xaxis.range                            # whole end cells
    assert (lo.hour, hi.hour) == (12, 12) and lo.date() == D - timedelta(1)
    bans = page.figure(m, False, bans_only=True)
    assert len(bans.data) == 1 and list(bans.data[0].z[0][:2]) == [1, -1]
    assert list(page.figure(m, True, "months").data[0].z[0]) == [1, 1]
    assert list(page.figure(m, True, "months", True).data[0].z[0]) == [1, 0]


def test_meta_words():
    def m(**n):
        zero = {"high": 0, "extreme": 0, "catastrophic": 0, "bans": 0}
        return {"days": [D], "totals": {k: dict(zero, extreme=n.get(k, 0))
                                        for k in model.DISTRICTS}}
    assert "No district has reached Extreme" in page.meta(m())
    assert "Mallee has had the most" in page.meta(m(Mallee=2, Wimmera=1))
    assert "Mallee and Wimmera have had" in page.meta(m(Mallee=2, Wimmera=2))


def test_page_is_public_and_in_the_hazards_menu():
    from app import factory, shell
    assert page.PATH in [p for p, *_ in factory.PUBLIC_PAGES]
    assert page.PATH in dict(shell.NAV_GROUPS)["Hazards"]
