# Passive Monitor — Copyright (c) 2026 SirTophamMatt. All rights reserved.
"""Significant events: an event tag that belongs to ONE VicEmergency incident.

Tagging an incident makes an ordinary event tag (`app.tags`) carrying the
incident's feed id, so Event Replay, the fast player, exports and statistics
all work on it unchanged. What differs is where its times come from:

* start — when the incident started (the feed's `created`, or when we first saw
  it if that is earlier), fixed when it is tagged.
* finish — never stored. `app.tags` reads it from here each time, so a tag on a
  going incident is "ongoing", closes by itself when the incident closes, and
  opens again if the incident does. An end date typed in Admin wins.

A fire that is linked to others (`app.incident_links`) is one incident: its
event runs from the first record's start to the last record's finish, and it
can only be tagged once.

UI-free. Callers check auth before writing.
"""
import logging
import sqlite3
from datetime import datetime

from app import database, history, tags
from app.modules.fire import data as fire_data

log = logging.getLogger(__name__)

ALL, ACTIVE, CLOSED, SIGNIFICANT = "all", "active", "closed", "significant"
PAGE_SIZE = 50

# What the page lists: incidents only. A warning is a statement about a hazard
# and a burn area is a footprint (`fire_data.NOT_INCIDENT_FEED_TYPES`).
_INCIDENTS = (
    "LOWER(TRIM(COALESCE(feed_type, ''))) NOT IN (%s) AND NOT %s"
    % (", ".join("'%s'" % t for t in fire_data.NOT_INCIDENT_FEED_TYPES),
       fire_data.FIRE_BAN_SQL))
# The earlier of the feed's start time and when we first saw it.
_STARTED = "MIN(COALESCE(created, first_seen), COALESCE(first_seen, created))"


class EventError(ValueError):
    """An incident that cannot be tagged, with a message fit to show."""


def _marks(values):
    return ",".join("?" * len(values))


def _text(value):
    return "" if value is None or value != value else str(value).strip()


def _groups(ids):
    """{id: [ids of every fire record that is the same incident, itself
    included]}. Linked burn areas are left out: they have no start or finish
    of their own that says anything about the fire's."""
    groups = {i: {i} for i in ids}
    if ids:
        df = database.read_df(
            "SELECT m.source_id AS id, o.source_id AS mate "
            "FROM incident_link_members m "
            "JOIN incident_link_members o ON o.link_id = m.link_id "
            "JOIN fire_incidents f ON f.source_id = o.source_id "
            "WHERE f.feed_type != 'burn-area' AND m.source_id IN (%s)"
            % _marks(ids), ids)
        for sid, mate in zip(df["id"].astype(str), df["mate"].astype(str)):
            groups[sid].add(mate)
    return {i: sorted(g) for i, g in groups.items()}


def bounds(ids):
    """{id: (start, finish)} as stored timestamps; finish None while any record
    of the incident is still open. Unknown ids are absent."""
    ids = list(dict.fromkeys(str(i) for i in ids))
    if not ids:
        return {}
    groups = _groups(ids)
    members = sorted({m for g in groups.values() for m in g})
    df = database.read_df(
        "SELECT source_id, resolved, last_seen, %s AS started "
        "FROM fire_incidents WHERE source_id IN (%s)"
        % (_STARTED, _marks(members)), members)
    rows = {str(r["source_id"]): r for r in df.to_dict("records")}
    closed = history.closed_times(
        history.FIRE, [k for k, r in rows.items() if r["resolved"]])
    out = {}
    for sid, group in groups.items():
        known = [m for m in group if m in rows]
        starts = [s for s in (_text(rows[m]["started"]) for m in known) if s]
        if sid not in rows or not starts:
            continue
        finish = None
        if all(rows[m]["resolved"] for m in known):
            # Closed before the journal existed: when it left the feed.
            finish = max(closed.get(m) or _text(rows[m]["last_seen"])
                         for m in known)
            finish = max(finish, min(starts))
        out[sid] = (min(starts), finish or None)
    return out


def finishes(ids):
    """{id: finish} for the incidents that are over."""
    return {i: end for i, (_, end) in bounds(ids).items() if end}


def location(incident_id):
    """(lat, lon) to open the replay map on, or None."""
    df = database.read_df("SELECT latitude, longitude FROM fire_incidents "
                          "WHERE source_id = ?", [str(incident_id)])
    if df.empty or df.iloc[0].isna().any():
        return None
    return float(df.iloc[0]["latitude"]), float(df.iloc[0]["longitude"])


def tagged():
    """{incident id: tag id} for every tagged incident and its linked records."""
    df = database.read_df("SELECT id, incident_id FROM event_tags "
                          "WHERE incident_id IS NOT NULL ORDER BY id")
    own = {str(i): int(t) for t, i in zip(df["id"], df["incident_id"])}
    out = {}
    for sid, group in _groups(list(own)).items():
        for mate in group:
            out.setdefault(mate, own[sid])
    return {**out, **own}


# --------------------------------------------------------------------------- #
# The list
# --------------------------------------------------------------------------- #
def categories():
    """Every incident category ever stored, Fire first."""
    df = database.read_df(
        "SELECT DISTINCT category1 FROM fire_incidents WHERE category1 IS NOT NULL "
        "AND %s ORDER BY category1 != 'Fire', category1" % _INCIDENTS)
    return df["category1"].tolist()


def search(text="", category=None, state=ALL, page=0):
    """(rows, total) — one page of incidents, newest first. A row is a dict of
    the incident plus `started`, `finished` (None = still open) and `tag_id`."""
    where, params = [_INCIDENTS], []
    tag_ids = tagged()
    for word in _text(text).split():
        where.append("(COALESCE(location, '') || ' ' || COALESCE(headline, '') || ' ' "
                     "|| COALESCE(category1, '') || ' ' || COALESCE(category2, '') "
                     "|| ' ' || COALESCE(source_org, '')) LIKE ? ESCAPE '\\'")
        for ch in "\\%_":
            word = word.replace(ch, "\\" + ch)
        params.append("%" + word + "%")
    if category:
        where.append("category1 = ?")
        params.append(category)
    if state in (ACTIVE, CLOSED):
        where.append("resolved = %d" % (state == CLOSED))
    elif state == SIGNIFICANT:
        where.append("source_id IN (%s)" % _marks(tag_ids))
        params += list(tag_ids)
    clause = " AND ".join(where)
    total = int(database.read_df(
        "SELECT COUNT(*) AS n FROM fire_incidents WHERE " + clause,
        params).iloc[0]["n"])
    page = clamp_page(page, total)
    df = database.read_df(
        "SELECT source_id, category1, category2, status, size, location, headline, "
        "source_org, resolved, last_seen, %s AS started FROM fire_incidents "
        "WHERE %s ORDER BY started DESC, id DESC LIMIT ? OFFSET ?"
        % (_STARTED, clause), params + [PAGE_SIZE, page * PAGE_SIZE])
    rows = [{k: (v if v == v else None) for k, v in r.items()}
            for r in df.to_dict("records")]
    closed = history.closed_times(
        history.FIRE, [r["source_id"] for r in rows if r["resolved"]])
    for r in rows:
        r["finished"] = (closed.get(str(r["source_id"])) or r["last_seen"]
                         if r["resolved"] else None)
        r["tag_id"] = tag_ids.get(str(r["source_id"]))
    return rows, total


def clamp_page(page, total):
    return max(0, min(int(page or 0), max(0, (total - 1) // PAGE_SIZE)))


# --------------------------------------------------------------------------- #
# Tagging
# --------------------------------------------------------------------------- #
def name_for(row):
    """'Walwa - Murray River Rd (Bushfire)'."""
    place = _text(row.get("location")) or _text(row.get("headline")) or "Unknown location"
    kind = _text(row.get("category2")) or _text(row.get("category1"))
    return f"{place} ({kind})" if kind else place


def tag(incident_id):
    """Make the incident a significant event. Returns the event tag's name."""
    sid = str(incident_id)
    df = database.read_df(
        "SELECT source_id, location, headline, category1, category2 "
        f"FROM fire_incidents WHERE source_id = ? AND {_INCIDENTS}", [sid])
    if df.empty:
        raise EventError("That incident is not in the database.")
    if sid in tagged():
        raise EventError("That incident is already a significant event.")
    span = bounds([sid]).get(sid)
    if not span:
        raise EventError("That incident has no start time, so it cannot be replayed.")
    name = name_for(df.iloc[0].to_dict())
    try:
        tags.create_tag(name, span[0], incident_id=sid)
    except sqlite3.IntegrityError:          # tagged by someone else just now
        raise EventError("That incident is already a significant event.") from None
    return name


def untag(tag_id):
    """Remove an incident's event. Never touches a tag made by hand in Admin."""
    database.execute("DELETE FROM event_tags WHERE id = ? "
                     "AND incident_id IS NOT NULL", [int(tag_id)])


def duration(started, finished):
    """Elapsed time between two stored timestamps, to now while open."""
    fmt = "%Y-%m-%d %H:%M:%S"
    try:
        start = datetime.strptime(str(started), fmt)
        end = datetime.strptime(str(finished), fmt) if finished else datetime.now()
    except ValueError:
        return None
    return end - start
