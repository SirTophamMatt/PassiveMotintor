"""Filling gaps from the FDR Daily Statistics workbook."""
from datetime import date, datetime, timedelta
from io import BytesIO

import openpyxl
import pytest

from app import fire_season
from app.modules.fdr import model, parse, resolve, store, workbook, workbook_import as wi
from app.pages import fdr as intel_page, fire_danger

D = date(2026, 12, 1)
NOW = datetime(2026, 12, 4, 12, tzinfo=model.TZ)
ORDER = ["Mallee", "Wimmera", "South West", "Northern Country", "North Central", "Central",
         "North East", "West and South Gippsland", "East Gippsland "]


def book(*rows):
    """rows: (date, tfb, multi, {district: value} over No Rating, comment)."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["TFB declared (Yes/No)", "Multi Day", "Date", *ORDER, "Comments"])
    for d, tfb, multi, over, comment in rows:
        ws.append([tfb, multi, datetime(d.year, d.month, d.day),
                   *[over.get(n.strip(), over.get("*", "No Rating")) for n in ORDER], comment])
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def feed(d, district, rating, ban="NO", seen=None):
    conn = store.connect()
    when = seen or datetime(d.year, d.month, d.day, 6, tzinfo=model.TZ)
    ratings, ok = model.parse_ratings(rating)
    store.record_rating(conn, d, district, "cfa-state",
                        parse.DistrictRating(raw=rating, ratings=ratings, recognised=ok),
                        issued=None, when=when)
    store.record_tfb(conn, d, district, "cfa-state",
                     parse.TfbStatus(status=ban, basis="district", raw=ban),
                     issued=None, when=when)
    conn.commit()
    conn.close()


@pytest.fixture(autouse=True)
def fresh():
    fire_season.clear_cache()
    yield
    fire_season.clear_cache()


@pytest.mark.parametrize("text,want", [
    ("TFB in Mallee", ["Mallee"]),
    ("TFB in Mallee, Wimmera and Northern Country", ["Mallee", "Wimmera", "Northern Country"]),
    ("TFB Mallee, Wimmera, South West, Northern Country, North Central and Central",
     ["Mallee", "Wimmera", "South West", "Northern Country", "North Central", "Central"]),
    ("Windy. Total Fire Ban for the Central district; crews on standby", ["Central"]),
    ("Statewide TFB", model.DISTRICTS),
    ("TFB in Mallee | [FDR] Central: High → Extreme at 13:30", ["Mallee"]),
    ("Hot | [FDR] TFB in Mallee and Central; Central: High → Extreme at 13:30",
     ["Mallee", "Central"]),
    ("[FDR] TFB in Mallee (other districts not confirmed)", None),
    ("TFB in Mallee but not Wimmera", None),
    ("TFB in part of Mallee", None),
    ("TFB", None),
    ("Extreme in Mallee", None),
    (None, None),
])
def test_ban_districts_are_read_plainly_or_not_at_all(text, want):
    assert workbook.ban_districts(text) == want


def test_fills_only_what_the_feed_did_not_settle(db):
    feed(D, "Mallee", "High")                                   # confirmed: kept
    feed(D, "Wimmera", "High", seen=NOW - timedelta(days=6))    # early forecast only
    r = wi.import_bytes(book((D, "YES", "NO", {"*": "Extreme"}, "TFB in Mallee")), "b.xlsx", NOW)
    assert (r.fills, r.ban_fills, r.agree) == (8, 8, 0)
    assert r.differ == [(D, "Mallee", "Rating", "High", "Extreme"),
                        (D, "Mallee", "Total Fire Ban", "NO", "YES")]
    day = resolve.resolve_day(D, now=NOW).districts
    assert (day["Mallee"].latest, day["Mallee"].source, day["Mallee"].tfb) == (
        ["High"], "cfa-state", "NO")
    assert (day["Wimmera"].latest, day["Wimmera"].source) == (["Extreme"], "workbook")
    assert day["Central"].tfb == "NO" and day["Central"].tfb_state == "confirmed"


def test_feed_and_corrections_win_later_too(db):
    wi.import_bytes(book((D, "NO", "NO", {"*": "Moderate"}, None)), "b.xlsx", NOW)
    feed(D, "Mallee", "High")
    store.add_override(D, "Central", "rating", "Extreme", "checked")
    day = resolve.resolve_day(D, now=NOW).districts
    assert [day[k].source for k in ("Mallee", "Central", "Wimmera")] == [
        "cfa-state", "override", "workbook"]


def test_a_conflict_still_needs_a_person(db):
    feed(D, "Mallee", "High")
    conn = store.connect()
    store.record_rating(conn, D, "Mallee", "cfa-district",
                        parse.DistrictRating(raw="Extreme", ratings=["Extreme"], recognised=True),
                        issued=None, when=datetime(2026, 12, 1, 6, tzinfo=model.TZ))
    conn.commit()
    conn.close()
    wi.import_bytes(book((D, "NO", "NO", {"*": "Extreme"}, None)), "b.xlsx", NOW)
    assert resolve.resolve_day(D, now=NOW).districts["Mallee"].state == "conflict"


def test_future_days_and_forecast_values_are_not_records(db):
    r = wi.import_bytes(book(
        (D, "NO", "NO", {"*": "High (forecast)"}, None),
        (NOW.date() + timedelta(1), "NO", "NO", {"*": "High"}, None)), "b.xlsx", NOW)
    assert r.fills == 0 and not [k for k in r.values if k[2] == "rating"]
    assert {k[0] for k in r.values} == {D}


def test_unreadable_values_are_listed_not_guessed(db):
    r = wi.import_bytes(book((D, "YES", "YES", {"Mallee": "Severe"}, "hot day")), "b.xlsx", NOW)
    assert r.fills == 8 and r.ban_fills == 0 and len(r.skipped) == 2
    rec = resolve.resolve_day(D, now=NOW)
    assert rec.districts["Mallee"].state == "none" and rec.tfb_any is None
    assert (rec.multi, rec.multi_source) == ("YES", "workbook")


def test_not_a_workbook(db):
    assert "Upload an .xlsx" in wi.import_bytes(b"x", "b.csv").error
    assert wi.import_bytes(b"x", "b.xlsx").error
    assert store.workbook_import_info() is None


def test_reimport_replaces_and_remove_undoes(db):
    wi.import_bytes(book((D, "NO", "NO", {}, None)), "old.xlsx", NOW)
    r = wi.import_bytes(book((D, "NO", "NO", {"*": "High"}, None)), "new.xlsx",
                        NOW + timedelta(hours=1))
    assert r.fills == 9 and store.workbook_import_info()["name"] == "new.xlsx"
    assert resolve.resolve_day(D, now=NOW).districts["Mallee"].latest == ["High"]
    store.clear_workbook_values()
    assert resolve.resolve_day(D, now=NOW).no_data


def test_season_page_fills_and_says_where_from(db):
    feed(D + timedelta(1), "Mallee", "High")
    wi.import_bytes(book((date(2026, 7, 1), "NO", "NO", {}, None),
                         (D, "YES", "NO", {"Mallee": "Extreme"}, "TFB in Mallee")), "b.xlsx", NOW)
    m = fire_season.build(2026, NOW)
    assert m["days"][0] == date(2026, 7, 1) and not m["partial"]
    assert m["totals"]["Mallee"] == {"high": 1, "extreme": 1, "catastrophic": 0, "bans": 1}
    assert m["workbook"] == 18 and "18 district-days come from" in fire_danger.notes(m)
    assert "From the FDR Daily Statistics workbook" in fire_danger.figure(m, True).to_json()


def test_workbook_values_are_never_written_to_a_workbook(db, tmp_path):
    wi.import_bytes(book((D, "NO", "NO", {"*": "High"}, None)), "b.xlsx", NOW)
    path = tmp_path / "blank.xlsx"
    path.write_bytes(book((D, None, None, {"*": None}, None)))
    recs = workbook.records_for(workbook.inspect(str(path)), now=NOW)
    assert recs[D].no_data


def test_preview_words(db):
    r = wi.read(book((D, "NO", "NO", {"*": "High"}, None)), "b.xlsx", NOW)
    assert "9 missing rating(s) and 9 missing" in str(intel_page.import_view(r))
    assert store.workbook_import_info() is None                  # a preview stores nothing


def filled_comment(tmp_path, comment, tfb=None, now=NOW, day=D):
    path = tmp_path / "w.xlsx"
    path.write_bytes(book((D - timedelta(1), "NO", "NO", {}, None),
                          (day, tfb, None, {"*": None}, comment)))
    lay = workbook.inspect(str(path))
    p = workbook.plan(lay, workbook.records_for(lay, now=now), {})
    cells = {c.cell: c.new for c in p.changes if c.valid_date == day}
    r = lay.rows[day]
    return cells.get(f"{lay.tfb_col}{r}"), cells.get(f"{lay.comment_col}{r}"), p.review


def test_filled_workbook_names_the_ban_districts(db, tmp_path):
    for k in model.DISTRICTS:
        feed(D, k, "Extreme", "YES" if k in ("Mallee", "Wimmera") else "NO")
    assert filled_comment(tmp_path, None)[:2] == ("YES", "[FDR] TFB in Mallee and Wimmera")
    # Already said by a person: nothing to add.
    assert filled_comment(tmp_path, "TFB in Wimmera and Mallee")[1] is None
    # Said differently: theirs is kept, CFA's added, and it is flagged.
    _, text, review = filled_comment(tmp_path, "TFB in Wimmera", "YES")
    assert text == "TFB in Wimmera | [FDR] TFB in Mallee and Wimmera"
    assert any("different Total Fire Ban districts" in n for _, n in review)


def test_ban_comment_says_when_districts_are_unknown(db, tmp_path):
    feed(D, "Mallee", "Extreme", "YES")
    assert filled_comment(tmp_path, None)[1] == (
        "[FDR] TFB in Mallee (other districts not confirmed)")


def test_ban_declared_for_tomorrow_is_in_the_forecast_comment(db, tmp_path):
    day = NOW.date() + timedelta(1)
    for k in model.DISTRICTS:
        feed(day, k, "Extreme", "YES" if k == "Mallee" else "NO", seen=NOW)
    tfb, text, _ = filled_comment(tmp_path, None, day=day)
    assert tfb == "YES (forecast)" and text.startswith("[FDR] TFB in Mallee; Forecast")
