# Passive Monitor — Copyright (c) 2026 SirTophamMatt. All rights reserved.
"""Incident links: fire incidents (and burn areas) an admin has said are ONE
incident.

The feed often publishes one fire as several records (a CFA job, a DEECA fire,
a repeat Triple Zero event), and nothing in it says so. The fire wall never
guesses — two fires a few km apart stay two areas — so an admin links the
records by hand (Admin -> "Linked incidents"). A link is a named set of feed
ids; the fire wall then shows them as one incident with one area of operation.

`mode` says how the linked records' hectares combine:

* SAME — the records describe the same fire: count the largest one only.
* SUM  — separate fires run as one incident (a complex): add them.

A linked burn area is that fire's own ground at any distance. DEECA re-issues a
burn area under a NEW id each time it re-maps it, so a link also covers every
burn area of the same name that overlaps a linked one (`_follow_remaps`). That
is worked out when links are read; only what the admin picked is stored.

An admin can also leave a burn area OUT of the burnt-area figures (`exclude`),
linked or not: one fire can be mapped as two burn areas a few km apart while its
reported size already covers both. It is still drawn.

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
    members: list = field(default_factory=list)   # [{source_id, label, active, burn}]
    remaps: list = field(default_factory=list)    # ids of followed burn areas

    @property
    def key(self):
        return f"link:{self.id}"


def _text(value):
    return "" if value is None or value != value else str(value)


def _name(value):
    return " ".join(_text(value).split())[:NAME_MAX]


def _is_burn(row):
    return _text(row.get("feed_type")).strip().lower() == "burn-area"


def _burn_name(row):
    return " ".join((_text(row.get("headline"))
                     or _text(row.get("location"))).lower().split())


def label_for(row):
    """'Walwa - Murray River Rd · Bushfire · DEECA · 197.97 Ha.' for a feed row."""
    if _is_burn(row):
        from app.fire_areas import area_ha, polygons_only
        dated = _text(row.get("created")) or _text(row.get("first_seen"))
        return " · ".join([
            _text(row.get("headline")) or _text(row.get("location")) or "Unnamed",
            "Burn area", f"{area_ha(polygons_only(row.get('geometry'))):,.0f} ha",
            f"dated {dated[:10]}"])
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
        "f.resolved, f.feed_type FROM incident_links l "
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
                             "active": r["resolved"] == 0, "burn": _is_burn(r)})
    links_ = list(out.values())
    try:
        _follow_remaps(links_)
    except Exception:                   # the links themselves still stand
        log.exception("Incident links: following re-mapped burn areas failed")
    return links_


def _follow_remaps(links_):
    """Fill `Link.remaps`: the other mappings of each link's burn areas."""
    burns = [[m["source_id"] for m in link.members if m["burn"]] for link in links_]
    taken = {m["source_id"] for link in links_ for m in link.members}
    for link, found in zip(links_, _remaps_of(burns, taken)):
        link.remaps = found


def _remaps_of(seed_lists, taken):
    """For each list of burn-area ids, the ids of its other mappings: burn areas
    with the same name as one of them whose ground overlaps it, or overlaps one
    already followed (a fire's perimeter can move well away from its first
    shape). An id in `taken`, or followed for an earlier list, is not repeated."""
    out = [[] for _ in seed_lists]
    if not any(seed_lists):
        return out
    from app.fire_areas import polygons_only, to_metric
    taken = set(taken)
    names = database.read_df("SELECT source_id, headline, location FROM fire_incidents "
                             "WHERE feed_type = 'burn-area' AND geometry IS NOT NULL")
    by_name, name_of = {}, {}
    for r in names.to_dict("records"):
        sid, name = str(r["source_id"]), _burn_name(r)
        name_of[sid] = name
        by_name.setdefault(name, []).append(sid)
    for found, burns in zip(out, seed_lists):
        ids = sorted({sid for b in burns if name_of.get(b)
                      for sid in by_name[name_of[b]]})
        if len(ids) < 2:
            continue
        shapes = {}
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            df = database.read_df(
                "SELECT source_id, geometry FROM fire_incidents WHERE source_id IN "
                f"({','.join('?' * len(chunk))})", chunk)
            for sid, geometry in zip(df["source_id"].astype(str), df["geometry"]):
                shape = to_metric(polygons_only(geometry))
                if shape is not None:
                    shapes[sid] = shape
        reached = [b for b in burns if b in shapes]
        waiting = [s for s in shapes if s not in taken]
        while reached and waiting:
            at = reached.pop()
            hits = [s for s in waiting if name_of[s] == name_of[at]
                    and shapes[s].intersection(shapes[at]).area > 0]
            found += hits
            taken.update(hits)
            reached += hits
            waiting = [s for s in waiting if s not in taken]
    return out


def by_incident():
    """{source_id: Link} for every linked incident and burn area, re-mapped
    versions included."""
    return {sid: link for link in links()
            for sid in [m["source_id"] for m in link.members] + link.remaps}


def linkable():
    """[(source_id, label)] of what is in the feed now and not in a link yet:
    fire incidents, then burn areas."""
    rows = [r for r in fire_data.active_incidents().to_dict("records")
            if fire_data.is_fire(r)]
    rows += database.read_df(
        "SELECT * FROM fire_incidents WHERE feed_type = 'burn-area' "
        "AND resolved = 0 AND geometry IS NOT NULL").to_dict("records")
    taken = by_incident()
    rows = sorted((_is_burn(r), label_for(r).lower(), str(r["source_id"]), label_for(r))
                  for r in rows if str(r["source_id"]) not in taken)
    return [(sid, label) for _, _, sid, label in rows]


# --------------------------------------------------------------------------- #
# Burn areas left out of the burnt-area figures
# --------------------------------------------------------------------------- #
def exclusions():
    """[{source_id, label, active, remaps}] of the burn areas an admin left out,
    newest first. Like a link, one covers the burn area's re-mapped versions."""
    df = database.read_df(
        "SELECT e.source_id, e.label, f.resolved FROM burn_area_exclusions e "
        "LEFT JOIN fire_incidents f ON f.source_id = e.source_id "
        "ORDER BY e.added_at DESC, e.source_id")
    out = [{"source_id": str(r["source_id"]),
            "label": _text(r["label"]) or str(r["source_id"]),
            "active": r["resolved"] == 0, "remaps": []} for r in df.to_dict("records")]
    try:
        ids = [e["source_id"] for e in out]
        for e, found in zip(out, _remaps_of([[i] for i in ids], ids)):
            e["remaps"] = found
    except Exception:                   # those picked still stand
        log.exception("Burn areas left out: following re-mapped versions failed")
    return out


def excluded_ids(items=None):
    """Every burn-area id left out, re-mapped versions included."""
    return {sid for e in (exclusions() if items is None else items)
            for sid in [e["source_id"]] + e["remaps"]}


def countable(left_out=None):
    """[(source_id, label)] of the burn areas in the feed now that count."""
    left_out = excluded_ids() if left_out is None else left_out
    rows = database.read_df(
        "SELECT * FROM fire_incidents WHERE feed_type = 'burn-area' "
        "AND resolved = 0 AND geometry IS NOT NULL").to_dict("records")
    return sorted(((str(r["source_id"]), label_for(r)) for r in rows
                   if str(r["source_id"]) not in left_out),
                  key=lambda o: (o[1].lower(), o[0]))


def exclude(ids):
    """Leave burn areas out of the burnt-area figures."""
    ids = list(dict.fromkeys(str(i) for i in (ids or []) if i))
    if not ids:
        raise LinkError("Choose at least one burn area.")
    rows = _rows(ids)
    if not all(_is_burn(r) for r in rows.values()):
        raise LinkError("Only burn areas can be left out.")
    now = datetime.now().strftime(_TS)
    database.insert_rows("burn_area_exclusions", [
        {"source_id": i, "label": label_for(rows[i]), "added_at": now}
        for i in ids], ignore_duplicates=True)
    _changed()


def include(source_id):
    """Count a burn area again, whichever of its mappings was left out."""
    sid = str(source_id)
    for e in exclusions():
        if sid == e["source_id"] or sid in e["remaps"]:
            database.execute("DELETE FROM burn_area_exclusions WHERE source_id = ?",
                             [e["source_id"]])
    _changed()


# --------------------------------------------------------------------------- #
# Writing (callers check auth; every write is one transaction)
# --------------------------------------------------------------------------- #
def _changed():
    """The walls cache their snapshot: drop it so an edit shows on the next
    refresh rather than after the cache runs out."""
    from app import fire_areas, stats
    fire_areas.reset_cache()
    stats.reset_fy_burnt_cache()


def _rows(ids):
    marks = ",".join("?" * len(ids))
    df = database.read_df(
        f"SELECT * FROM fire_incidents WHERE source_id IN ({marks})", ids)
    rows = {str(r["source_id"]): r for r in df.to_dict("records")}
    for i in ids:
        if i not in rows or not (fire_data.is_fire(rows[i]) or _is_burn(rows[i])):
            raise LinkError("Only fire incidents and burn areas can be linked.")
    return rows


def save(ids, name="", mode=SAME, link_id=None):
    """Make a new link, or add `ids` to an existing one. Returns the link id."""
    ids = list(dict.fromkeys(str(i) for i in (ids or []) if i))
    if link_id is None and len(ids) < 2:
        raise LinkError("Choose at least two to link.")
    if not ids:
        raise LinkError("Choose at least one to add.")
    rows = _rows(ids)
    if link_id is None and all(_is_burn(r) for r in rows.values()):
        raise LinkError("Choose at least one fire incident: burn areas are linked "
                        "to a fire.")
    followed = {sid for link in links() for sid in link.remaps}
    if followed & set(ids):
        raise LinkError("One of those burn areas already follows another link.")
    now = datetime.now().strftime(_TS)
    conn = database.get_connection()
    try:
        with conn:                          # commits, or rolls back on error
            marks = ",".join("?" * len(ids))
            if conn.execute("SELECT 1 FROM incident_link_members "
                            f"WHERE source_id IN ({marks})", ids).fetchone():
                raise LinkError("One of those is already linked — "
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
        raise LinkError("One of those is already linked.") from None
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
    """Take one member out of its link. A link left with a single member, or
    with no fire, links nothing, so it goes too."""
    conn = database.get_connection()
    try:
        with conn:
            row = conn.execute("SELECT link_id FROM incident_link_members "
                               "WHERE source_id = ?", [str(source_id)]).fetchone()
            if row is None:
                return
            conn.execute("DELETE FROM incident_link_members WHERE source_id = ?",
                         [str(source_id)])
            left, burns = conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(f.feed_type = 'burn-area'), 0) "
                "FROM incident_link_members m LEFT JOIN fire_incidents f "
                "ON f.source_id = m.source_id WHERE m.link_id = ?", row).fetchone()
            if left < 2 or left == burns:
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
