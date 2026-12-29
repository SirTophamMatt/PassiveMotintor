# Passive Monitor — Copyright (c) 2026 SirTophamMatt. All rights reserved.
"""Stage board picks (/wall/stage): which areas of operation a viewer put on
the stage. UI-free.

A pick is {"ids": [feed ids], "name": str}, kept in the viewer's browser. It
holds the ids of the area's FIRES, not the area's key: the key moves when an
admin links or unlinks incidents, a fire's own id does not. An area with no
fire (a warning or burn area on its own) is picked by those ids instead.
"""


def pick_for(area):
    anchors = area.fires or [m for m in area.members if m.fire_related] or area.members
    return {"ids": sorted(m.id for m in anchors), "name": area.name}


def _clean(picks):
    """The browser sends these, so anything malformed is ignored."""
    out = []
    for p in picks if isinstance(picks, list) else []:
        if isinstance(p, dict) and isinstance(p.get("ids"), list):
            ids = [str(i) for i in p["ids"]]
            if ids:
                out.append({"ids": ids, "name": str(p.get("name") or ids[0])})
    return out


def split(areas, picks):
    """(areas on the stage, areas off it, picks matching no current area)."""
    picks = _clean(picks)
    wanted = {i for p in picks for i in p["ids"]}
    on, off, current = [], [], set()
    for area in areas or []:
        ids = area.member_ids()
        current |= ids
        (on if ids & wanted else off).append(area)
    return on, off, [p for p in picks if not current & set(p["ids"])]
