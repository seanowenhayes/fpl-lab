"""Chip state by gameweek.

FPL issues each chip twice, one set per half of the season, and an unplayed
chip does not carry over. Bootstrap ``chips`` gives each set's window, so "is my
Free Hit available?" only has an answer for a given gameweek.

A snapshot stores a list of entries (:func:`from_payload`). Older snapshots hold
one ``{name: status}`` dict; both are accepted everywhere.
"""
from __future__ import annotations


def status_of(chip):
    """'available', 'played@N', or 'blocked (...)' for one my-team chip."""
    played = chip.get("played_by_entry") or []
    state = chip.get("status_for_entry")
    if state == "available":
        return "available"
    if played:
        return f"played@{','.join(map(str, played))}"
    # Not played, just blocked (e.g. another chip is active this gameweek).
    return f"blocked ({state})"


def from_payload(raw):
    return [{"name": c["name"], "status": status_of(c),
             "start": c.get("start_event"), "stop": c.get("stop_event")}
            for c in raw or []]


def _rows(saved):
    if isinstance(saved, dict):
        return [{"name": n, "status": s, "start": None, "stop": None}
                for n, s in saved.items()]
    return list(saved or [])


def _played_in(row):
    if not row["status"].startswith("played@"):
        return None
    return int(row["status"].split("@")[1].split(",")[-1])


def in_gameweek(saved, windows, gw):
    """{chip: status} for the set that covers ``gw``.

    A chip played in the other half says nothing about this set, which is then
    unplayed. ``windows`` is bootstrap ``chips``.
    """
    rows = _rows(saved)
    if not rows:
        return {}                      # no snapshot: unknown, not available
    out = {}
    for w in windows:
        lo, hi = w["start_event"], w["stop_event"]
        if not lo <= gw <= hi:
            continue
        mine = [r for r in rows if r["name"] == w["name"]]
        exact = [r for r in mine if r.get("stop") == hi]
        played = [r for r in mine if r.get("stop") is None
                  and _played_in(r) is not None and lo <= _played_in(r) <= hi]
        undated = [r for r in mine if r.get("stop") is None
                   and _played_in(r) is None]
        hit = exact or played or undated
        out[w["name"]] = hit[0]["status"] if hit else "available"
    return out


def window_end(windows, gw):
    """Last gameweek of the chip set in play at ``gw``."""
    return max((w["stop_event"] for w in windows
                if w["start_event"] <= gw <= w["stop_event"]), default=38)


def held(status):
    """Unplayed: usable now, or blocked only by another chip this gameweek."""
    return status == "available" or str(status).startswith("blocked")
