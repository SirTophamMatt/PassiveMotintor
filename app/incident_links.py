# Passive Monitor — Copyright (c) 2026 SirTophamMatt. All rights reserved.
"""Incident links: fire incidents an admin has said are ONE incident.

The feed often publishes one fire as several records (a CFA job, a DEECA fire,
a repeat Triple Zero event), and nothing in it says so. The fire wall never
guesses — two fires a few km apart stay two areas — so an admin links the
records by hand (Admin -> "Linked incidents"). A link is a named set of feed
ids; the fire wall then shows them as one incident with one area of operation.

`mode` says how the linked records' hectares combine:

* SAME — the records describe the same fire: count the largest one only.
* SUM  — separate fires run as one incident (a complex): add them.

UI-free. Nothing here touches the collected incidents: unlinking restores
exactly what the feed published. Links are kept after the incidents close, so
the financial-year burnt area keeps counting the fire once.
"""
import logging
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime

from app import database
from app.modules.fire import data as fire_data

log = logging.getLogger(__name__)

SAME = "same"
SUM = "sum"
MODES = {
    SAME: "Same fire reported more than once — count the largest size only",
    SUM: "Separate fires run as one incident — add their sizes together",
}
NAME_MAX = 80
_TS = "%Y-%m-%d %H:%M:%S"


class LinkError(ValueError):
    """A link that cannot be made, with a message fit to show the admin."""


@dataclass
class Link:
    id: int
    name: str = ""                 # "" = named after its largest fire
    mode: str = SAME
    created_at: str = None
    members: list = field(default_factory=list)   # [{source_id, label, active}]

    @property
    def key(self):
        return f"link:{self.id}"


def _text(value):
    return "" if value is None or value != value else str(value)


def _name(value):
    return " ".join(_text(value).split())[:NAME_MAX]


def label_for(row):
    """'Walwa - Murray River Rd · Bushfire · DEECA · 197.97 Ha.' for a feed row."""
    started = _text(row.get("created")) or _text(row.get("first_seen"))
    bits = [_text(row.get("location")) or _text(row.get("headline")) or "Unknown location",
            _text(row.get("category2")) or _text(row.get("category1")),
            _text(row.get("source_org")).split("/")[-1], _text(row.get("size")),
            f"started {started[:16]}" if started else ""]
    return " · ".join(b for b in bits if b)


# --------------------------------------------------------------------------- #
# Reading
# --------------------------------------------------------------------------- #
def links():
    """Every link, newest first, with its members' labels and live state."""
    df = database.read_df(
        "SELECT l.id, l.name, l.mode, l.created_at, m.source_id, m.label, "
        "f.resolved FROM incident_links l "
        "JOIN incident_link_members m ON m.link_id = l.id "
        "LEFT JOIN fire_incidents f ON f.source_id = m.source_id "
        "ORDER BY l.id DESC, m.added_at, m.source_id")
    out = {}
    for r in df.to_dict("records"):
        link = out.setdefault(int(r["id"]), Link(
            int(r["id"]), _text(r["name"]),
            r["mode"] if r["mode"] in MODES else SAME, _text(r["created_at"])))
        link.members.append({"source_id": str(r["source_id"]),
                             "label": _text(r["label"]) or str(r["source_id"]),
                             "active": r["resolved"] == 0})
    return list(out.values())


def by_incident():
    """{source_id: Link} for every linked incident."""
    return {m["source_id"]: link for link in links() for m in link.members}


def linkable():
    """[(source_id, label)] of active fire incidents not in a link yet."""
    df = fire_data.active_incidents()
    if df.empty:
        return []
    taken = by_incident()
    rows = [(str(r["source_id"]), label_for(r)) for r in df.to_dict("records")
            if fire_data.is_fire(r) and str(r["source_id"]) not in taken]
    return sorted(rows, key=lambda x: x[1].lower())


# --------------------------------------------------------------------------- #
# Writing (callers check auth; every write is one transaction)
# --------------------------------------------------------------------------- #
def _changed():
    """The walls cache their snapshot: drop it so an edit shows on the next
    refresh rather than after the cache runs out."""
    from app import fire_areas, stats
    fire_areas.reset_cache()
    stats.reset_fy_burnt_cache()


def _fire_rows(ids):
    marks = ",".join("?" * len(ids))
    df = database.read_df(
        f"SELECT * FROM fire_incidents WHERE source_id IN ({marks})", ids)
    rows = {str(r["source_id"]): r for r in df.to_dict("records")}
    for i in ids:
        if i not in rows or not fire_data.is_fire(rows[i]):
            raise LinkError("Only fire incidents can be linked.")
    return rows


def save(ids, name="", mode=SAME, link_id=None):
    """Make a new link, or add `ids` to an existing one. Returns the link id."""
    ids = list(dict.fromkeys(str(i) for i in (ids or []) if i))
    if link_id is None and len(ids) < 2:
        raise LinkError("Choose at least two incidents to link.")
    if not ids:
        raise LinkError("Choose at least one incident to add.")
    rows = _fire_rows(ids)
    now = datetime.now().strftime(_TS)
    conn = database.get_connection()
    try:
        with conn:                          # commits, or rolls back on error
            marks = ",".join("?" * len(ids))
            if conn.execute("SELECT 1 FROM incident_link_members "
                            f"WHERE source_id IN ({marks})", ids).fetchone():
                raise LinkError("One of those incidents is already linked — "
                                "remove it from that link first.")
            if link_id is None:
                link_id = conn.execute(
                    "INSERT INTO incident_links (name, mode, created_at) "
                    "VALUES (?, ?, ?)",
                    [_name(name), mode if mode in MODES else SAME, now]).lastrowid
            elif not conn.execute("SELECT 1 FROM incident_links WHERE id = ?",
                                  [link_id]).fetchone():
                raise LinkError("That link no longer exists.")
            conn.executemany(
                "INSERT INTO incident_link_members "
                "(source_id, link_id, label, added_at) VALUES (?, ?, ?, ?)",
                [(i, link_id, label_for(rows[i]), now) for i in ids])
    except sqlite3.IntegrityError:          # linked by someone else just now
        raise LinkError("One of those incidents is already linked.") from None
    finally:
        conn.close()
    _changed()
    return link_id


def set_mode(link_id, mode):
    if mode not in MODES:
        raise LinkError("Unknown way of combining sizes.")
    database.execute("UPDATE incident_links SET mode = ? WHERE id = ?",
                     [mode, link_id])
    _changed()


def remove(source_id):
    """Take one incident out of its link. A link left with a single incident
    links nothing, so it goes too."""
    conn = database.get_connection()
    try:
        with conn:
            row = conn.execute("SELECT link_id FROM incident_link_members "
                               "WHERE source_id = ?", [str(source_id)]).fetchone()
            if row is None:
                return
            conn.execute("DELETE FROM incident_link_members WHERE source_id = ?",
                         [str(source_id)])
            left = conn.execute("SELECT COUNT(*) FROM incident_link_members "
                                "WHERE link_id = ?", row).fetchone()[0]
            if left < 2:
                _delete(conn, row[0])
    finally:
        conn.close()
    _changed()


def unlink(link_id):
    conn = database.get_connection()
    try:
        with conn:
            _delete(conn, link_id)
    finally:
        conn.close()
    _changed()


def _delete(conn, link_id):
    conn.execute("DELETE FROM incident_link_members WHERE link_id = ?", [link_id])
    conn.execute("DELETE FROM incident_links WHERE id = ?", [link_id])
