# Passive Monitor — Copyright (c) 2026 SirTophamMatt. All rights reserved.
"""Fire danger season (UI-free): every district's rating on every day, how often
the forecast held, and the worst days. The `/fire-danger` page renders it.

A day's rating is what `fdr.resolve` says it was (the same answer as the Intel
Tool and the workbook): confirmed only, and the LATEST rating where it changed
during the day. A day nobody saw confirmed is "not recorded", never No Rating.
"""
import json
import threading
import time
from datetime import datetime, time as clock, timedelta

from app import database
from app.modules.fdr import model, resolve, store

EXTREME = model.RANK["Extreme"]
CATASTROPHIC = model.RANK["Catastrophic"]
# The forecast "N days ahead" is what CFA was showing at this hour that day.
FORECAST_HOUR = 17
MAX_LEAD = 4
WORST_LIMIT = 5
CACHE_SECONDS = 120

_cache = {}
_lock = threading.Lock()


def season_year(d):
    """The year a season starts in. Seasons run 1 July to 30 June."""
    return d.year if d.month >= 7 else d.year - 1


def season_label(year):
    return "%d–%02d season" % (year, (year + 1) % 100)


def _first_date():
    df = database.read_df(
        "SELECT MIN(d) AS d FROM (SELECT MIN(valid_date) AS d FROM fdr_forecasts "
        "UNION ALL SELECT MIN(valid_date) FROM fdr_workbook_values "
        "UNION ALL SELECT MIN(valid_date) FROM fdr_overrides WHERE active = 1 "
        "AND field IN ('rating', 'tfb'))")
    value = None if df.empty else df.iloc[0]["d"]
    return model.as_date(value) if isinstance(value, str) else None


def options(now=None):
    """[(label, start year)], newest first; the current season is always there."""
    this = season_year((now or model.now()).date())
    first = _first_date()
    oldest = min(this, season_year(first)) if first else this
    return [(season_label(y), y) for y in range(this, oldest - 1, -1)]


def _day(dd):
    """One district on one day. rank None = not recorded; ban None = not known."""
    ok = dd.state == "confirmed" and bool(dd.latest)
    why = None if ok else {
        "preliminary": "only an early forecast was seen",
        "conflict": "CFA's feeds disagree",
        "unrecognised": "CFA's wording was not understood",
    }.get(dd.state, "nothing was collected")
    return {
        "rank": model.rank_of(dd.latest) if ok else None,
        "label": model.display(dd.latest) if ok else None,
        "ban": (dd.tfb == model.TFB_YES) if dd.tfb_state == "confirmed" else None,
        "why": why,
        "change": dd.multi_detail if ok and dd.multi else None,
        "corrected": dd.source == "override" or dd.tfb_source == "override",
        "workbook": dd.source == "workbook",
        "source": dd.source,
    }


def _forecast_check(days, cells):
    """[{lead, n, lower, same, higher, extreme, extreme_seen}]: the rating CFA
    was showing 1..4 days before against the rating on the day. `extreme` is the
    district-days that reached Extreme; `extreme_seen` those already forecast
    at Extreme or above."""
    out = [dict(lead=n, n=0, lower=0, same=0, higher=0, extreme=0, extreme_seen=0)
           for n in range(1, MAX_LEAD + 1)]
    by = {}
    for r in store.forecasts(days[0], days[-1]).to_dict("records"):
        if r["status"] == "ok":
            by.setdefault((r["valid_date"], r["district"], r["source"]), []).append(r)
    for i, d in enumerate(days):
        # A forecast counts only if it was still being read near that hour.
        moments = [datetime.combine(d - timedelta(days=n), clock(FORECAST_HOUR),
                                    tzinfo=model.TZ) for n in range(1, MAX_LEAD + 1)]
        for district, row in cells.items():
            actual = row[i]["rank"]
            if actual is None:
                continue
            source = row[i]["source"]
            if source not in resolve.SOURCE_PRIORITY:      # corrected, or from the workbook
                source = resolve.SOURCE_PRIORITY[0]
            revisions = by.get((d.isoformat(), district, source), [])
            for o, at in zip(out, moments):
                t, oldest = at.timestamp(), (at - timedelta(hours=12)).timestamp()
                shown = [r for r in revisions if r["retrieved_epoch"] <= t]
                if not shown or shown[-1]["last_seen_epoch"] < oldest:
                    continue
                forecast = model.rank_of(json.loads(shown[-1]["ratings_json"]))
                o["n"] += 1
                o["lower" if actual < forecast else
                  "higher" if actual > forecast else "same"] += 1
                if actual >= EXTREME:
                    o["extreme"] += 1
                    o["extreme_seen"] += forecast >= EXTREME
    return [o for o in out if o["n"]]


def _worst(days, cells):
    rows = []
    for i, d in enumerate(days):
        ranks = [row[i]["rank"] for row in cells.values() if row[i]["rank"] is not None]
        extreme = sum(r >= EXTREME for r in ranks)
        bans = sum(bool(row[i]["ban"]) for row in cells.values())
        if extreme or bans:
            rows.append({"date": d, "rank": max(ranks) if ranks else None,
                         "extreme": extreme, "bans": bans})
    rows.sort(key=lambda r: (-(-1 if r["rank"] is None else r["rank"]),
                             -r["extreme"], -r["bans"], -r["date"].toordinal()))
    return rows[:WORST_LIMIT]


def build(year, now=None):
    """The season so far, or None when nothing was collected in it."""
    now = now or model.now()
    first = _first_date()
    if first is None:
        return None
    start = max(first, model.as_date("%d-07-01" % year))
    end = min(now.date(), model.as_date("%d-06-30" % (year + 1)))
    if start > end:
        return None
    records = resolve.resolve_range(start, end, now=now)
    days = sorted(records)
    cells = {k: [_day(records[d].districts[k]) for d in days] for k in model.DISTRICTS}
    totals = {k: {"high": sum(c["rank"] == model.RANK["High"] for c in row),
                  "extreme": sum(c["rank"] == EXTREME for c in row),
                  "catastrophic": sum(c["rank"] == CATASTROPHIC for c in row),
                  "bans": sum(bool(c["ban"]) for c in row)}
              for k, row in cells.items()}
    return {
        "year": year, "label": season_label(year), "days": days, "cells": cells,
        "totals": totals, "ongoing": end == now.date(), "partial": start == first
        and (start.month, start.day) != (7, 1),
        "missing": sum(c["rank"] is None for row in cells.values() for c in row),
        "workbook": sum(c["workbook"] for row in cells.values() for c in row),
        "bans_unknown": sum(c["ban"] is None for row in cells.values() for c in row),
        "check": _forecast_check(days, cells), "worst": _worst(days, cells),
    }


def leaders(m):
    """([districts], days): most days at Extreme or above. ([], 0) = none yet."""
    counts = {k: t["extreme"] + t["catastrophic"] for k, t in m["totals"].items()}
    top = max(counts.values())
    return ([k for k, v in counts.items() if v == top], top) if top else ([], 0)


def months(m):
    """[(first day in the month, [indexes into days])]."""
    out = []
    for i, d in enumerate(m["days"]):
        if not out or (out[-1][0].year, out[-1][0].month) != (d.year, d.month):
            out.append((d, []))
        out[-1][1].append(i)
    return out


def current(year):
    """`build`, shared by every viewer for a couple of minutes."""
    with _lock:
        hit = _cache.get(year)
        if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
            return hit[1]
        m = build(year)
        _cache[year] = (time.monotonic(), m)
        return m


def clear_cache():
    with _lock:
        _cache.clear()
