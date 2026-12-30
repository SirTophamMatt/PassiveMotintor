# Passive Monitor — Copyright (c) 2026 SirTophamMatt. All rights reserved.
"""Read the FDR Daily Statistics workbook INTO Passive Monitor, to fill days the
CFA feed was never collected for (before collection began, or an outage).

The values are kept as their own layer (``fdr_workbook_values``). `resolve` uses
one only where CFA's feed left no confirmed answer, so a workbook value never
replaces what the feed or a correction says, and importing again is harmless.
"""
import os
import re
import tempfile
from dataclasses import dataclass, field

from app.config import load_config
from app.modules.fdr import model, resolve, store, workbook


@dataclass
class Reading:
    name: str = ""
    error: str = None
    values: dict = field(default_factory=dict)      # (date, district | "*", field) -> value
    skipped: list = field(default_factory=list)     # [(date, why)] needing a person
    fills: int = 0            # district-days with a rating only the workbook has
    fill_dates: list = field(default_factory=list)
    ban_fills: int = 0        # district-days of TFB status only the workbook has
    agree: int = 0
    differ: list = field(default_factory=list)      # [(date, district, what, ours, workbook)]


_BAN_RE = re.compile(r"\b(?:tfbs?|total fire bans?)\b", re.I)
_STATEWIDE_RE = re.compile(r"\b(?:state\s*-?wide|whole (?:of )?(?:the )?state|"
                           r"all (?:nine )?districts|entire state)\b", re.I)


def ban_districts(comment):
    """The districts a Comments cell says had a Total Fire Ban, or None when it
    does not say so plainly. Only the sentence about the ban is read, and
    anything in it beyond district names and joining words is refused."""
    text = re.sub(re.escape(workbook.TAG) + r".*$", "", comment or "", flags=re.S)
    hits = [s for s in re.split(r"[.;|\n]+", text) if _BAN_RE.search(s)]
    if len(hits) != 1:
        return None
    said = _BAN_RE.sub(" ", hits[0])
    if _STATEWIDE_RE.search(said):
        found, said = list(model.DISTRICTS), _STATEWIDE_RE.sub(" ", said)
    else:
        found = model.districts_in(said)
        said = model.strip_districts(said)
    rest = re.sub(r"(?i)\b(in|for|the|and|declared|districts?|was|were)\b", " ", said)
    return found if found and not re.sub(r"[\s,/&+:()\-–—]+", "", rest) else None


def _yes_no(v):
    return {"yes": "YES", "y": "YES", "true": "YES",
            "no": "NO", "n": "NO", "false": "NO"}.get(str(v or "").strip().lower())


def _extract(lay, out, today, suffix):
    def cell(col, r):
        v = lay.values.get(f"{col}{r}") if col else None
        text = "" if v is None else str(v).strip()
        # A prompt, or this tool's own "(forecast)" value, is not a record.
        if text.lower() in lay.placeholders or (suffix and text.lower().endswith(suffix)):
            return ""
        return text

    for d, r in sorted(lay.rows.items()):
        if d > today:
            continue
        for district, col in lay.district_cols.items():
            text = cell(col, r)
            if not text:
                continue
            ratings, ok = model.parse_ratings(text)
            if ok:
                out.values[(d, district, "rating")] = ratings
            else:
                out.skipped.append((d, f"{district}: {text[:60]!r} is not a rating"))
        multi = _yes_no(cell(lay.multi_col, r))
        if multi:
            out.values[(d, "*", "multi")] = multi
        text, bans = cell(lay.tfb_col, r), None
        if lay.tfb_mode == "any":
            flag = _yes_no(text)
            if flag == "NO":
                bans = []
            elif flag == "YES":
                bans = ban_districts(cell(lay.comment_col, r))
                if bans is None:
                    out.skipped.append((d, "a Total Fire Ban, but Comments does not say "
                                           "plainly which districts"))
        elif lay.tfb_mode == "districts" and text:
            bans = ban_districts("TFB " + text)
            if bans is None:
                out.skipped.append((d, f"Total Fire Ban {text[:60]!r} not understood"))
        if bans is not None:
            for district in model.DISTRICTS:
                out.values[(d, district, "tfb")] = (model.TFB_YES if district in bans
                                                    else model.TFB_NO)


def _compare(out, now):
    """What each value would do, against the record WITHOUT the workbook."""
    days = sorted({d for d, _, _ in out.values})
    if not days:
        return
    records = resolve.resolve_range(days[0], days[-1], now=now, use_workbook=False)
    filled = set()
    for (d, district, what), value in sorted(out.values.items()):
        if what == "multi":
            continue
        dd = records[d].districts[district]
        if what == "rating":
            if dd.state == "conflict":
                continue
            ours = dd.latest if dd.state == "confirmed" else None
            same = ours and sorted(ours) == sorted(value)
            shown = (model.display(ours) if ours else None, model.display(value))
        else:
            ours = dd.tfb if dd.tfb_state == "confirmed" else None
            same, shown = ours == value, (ours, value)
        if not ours:
            if what == "rating":
                out.fills += 1
                filled.add(d)
            else:
                out.ban_fills += 1
        elif same:
            out.agree += 1
        else:
            out.differ.append((d, district, "Rating" if what == "rating"
                               else "Total Fire Ban", *shown))
    out.fill_dates = sorted(filled)


def read(data, filename, now=None):
    """Uploaded bytes -> Reading. Stores nothing."""
    now = now or model.now()
    out = Reading(name=os.path.basename(filename or "workbook.xlsx")[:200])
    ext = os.path.splitext(out.name)[1].lower()
    if ext not in (".xlsx", ".xlsm"):
        out.error = "Upload an .xlsx or .xlsm workbook."
        return out
    cfg = load_config()
    with tempfile.TemporaryDirectory(prefix="fdr-in-") as tmp:
        path = os.path.join(tmp, "in" + ext)
        with open(path, "wb") as fh:
            fh.write(data)
        try:
            lay = workbook.inspect(path, cfg)
        except workbook.WorkbookError as e:
            out.error = str(e)
            return out
    _extract(lay, out, now.date(), (cfg["fdr"].get("forecast_suffix") or "").strip().lower())
    _compare(out, now)
    return out


def import_bytes(data, filename, now=None):
    """Read and store. Returns the Reading (its counts are from before)."""
    out = read(data, filename, now)
    if not out.error and out.values:
        store.save_workbook_values(out.values, out.name, now)
    return out
