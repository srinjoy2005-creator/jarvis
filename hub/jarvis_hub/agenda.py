"""Calendar: Jarvis's own events + events synced from your phone's calendar (Google Calendar etc.).
Reminds you before things start: by voice at the PC, or on your phone when you're away."""
from __future__ import annotations

import datetime as dt
import logging
import threading
import time

from .db import new_id

log = logging.getLogger("jarvis.agenda")


def parse_time(value) -> float:
    """Accepts epoch seconds/ms, ISO 8601 ('2026-12-17T15:00', '2026-12-17 15:00', '2026-12-17')."""
    if isinstance(value, (int, float)):
        return float(value) / (1000.0 if value > 1e11 else 1.0)
    s = str(value).strip().replace("Z", "+00:00")
    try:
        d = dt.datetime.fromisoformat(s)
    except ValueError:
        d = dt.datetime.strptime(s, "%Y-%m-%d %H:%M")
    return d.timestamp()


def fmt(ts: float, all_day: bool = False) -> str:
    d = dt.datetime.fromtimestamp(ts)
    today = dt.date.today()
    day = "today" if d.date() == today else "tomorrow" if d.date() == today + dt.timedelta(days=1) else d.strftime("%a %d %b")
    return day if all_day else f"{day} {d.strftime('%H:%M')}"


class Agenda(threading.Thread):
    def __init__(self, hub):
        super().__init__(daemon=True, name="agenda")
        self.hub = hub
        self.db = hub.db

    def add(self, title: str, start, end=None, all_day: bool = False, location: str = "", notes: str = "",
            remind_minutes: int = 15, source: str = "jarvis", external_id: str = "") -> dict:
        st = parse_time(start)
        en = parse_time(end) if end else st + (86400 if all_day else 3600)
        eid = new_id()
        self.db.x("INSERT INTO events(id,title,start,end,all_day,location,notes,source,remind_minutes,external_id) "
                  "VALUES(?,?,?,?,?,?,?,?,?,?)", (eid, title, st, en, int(all_day), location, notes, source,
                                                  int(remind_minutes), external_id))
        ev = self.db.one("SELECT * FROM events WHERE id=?", (eid,))
        self.hub.broadcast({"type": "agenda_changed"})
        if source == "jarvis" and self.db.settings().get("phone_calendar_write"):
            self.hub.broadcast({"type": "calendar_insert", "event": {
                "id": eid, "title": title, "start": int(st * 1000), "end": int(en * 1000), "all_day": all_day,
                "location": location, "notes": notes}})
        return ev

    def delete(self, eid: str) -> bool:
        ok = self.db.x("DELETE FROM events WHERE id=?", (eid,)) > 0
        if ok:
            self.hub.broadcast({"type": "agenda_changed"})
        return ok

    def upcoming(self, days: float = 7, limit: int = 50) -> list[dict]:
        now = time.time()
        rows = self.db.q("SELECT * FROM events WHERE end >= ? AND start <= ? ORDER BY start LIMIT ?",
                         (now - 3600, now + days * 86400, limit))
        for r in rows:
            r["when"] = fmt(r["start"], bool(r["all_day"]))
        return rows

    def describe(self, days: float = 7) -> str:
        evs = self.upcoming(days)
        if not evs:
            return f"Nothing on the calendar in the next {int(days)} days."
        return "\n".join(f"{e['id']}: {e['when']} - {e['title']}" + (f" @ {e['location']}" if e["location"] else "")
                         + (" (phone)" if e["source"] == "phone" else "") for e in evs)

    def sync_phone(self, events: list[dict]) -> int:
        """Replace phone-sourced events in the synced window with the phone's current list."""
        self.db.put("phone_calendar_last", time.time())
        if not events:
            self.db.x("DELETE FROM events WHERE source='phone' AND start >= ?", (time.time() - 86400,))
            return 0
        reminded = {r["external_id"]: r["reminded"] for r in self.db.q(
            "SELECT external_id, reminded FROM events WHERE source='phone'")}
        self.db.x("DELETE FROM events WHERE source='phone' AND start >= ?", (time.time() - 86400,))
        n = 0
        for e in events[:500]:
            try:
                st, en = parse_time(e["start"]), parse_time(e.get("end") or e["start"])
                ext = str(e.get("id", "")) + ":" + str(int(st))
                self.db.x("INSERT INTO events(id,title,start,end,all_day,location,notes,source,remind_minutes,"
                          "reminded,external_id) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                          (new_id(), str(e.get("title") or "(busy)")[:200], st, en, int(bool(e.get("all_day"))),
                           str(e.get("location") or "")[:200], "", "phone", 15, reminded.get(ext, 0), ext))
                n += 1
            except (KeyError, ValueError, TypeError):
                continue
        self.hub.broadcast({"type": "agenda_changed"})
        return n

    def run(self) -> None:
        while True:
            try:
                now = time.time()
                for e in self.db.q("SELECT * FROM events WHERE reminded=0 AND start > ? AND start < ?",
                                   (now - 300, now + 6 * 3600)):
                    if e["all_day"]:
                        nine = dt.datetime.fromtimestamp(e["start"]).replace(hour=9, minute=0).timestamp()
                        due = now >= nine
                        msg = f"Today: {e['title']}."
                    else:
                        due = now >= e["start"] - e["remind_minutes"] * 60
                        mins = max(0, round((e["start"] - now) / 60))
                        msg = (f"{e['title']} starts in {mins} minute{'s' if mins != 1 else ''}"
                               if mins else f"{e['title']} is starting now") + \
                              (f", at {e['location']}." if e["location"] else ".")
                    if due:
                        self.db.x("UPDATE events SET reminded=1 WHERE id=?", (e["id"],))
                        self.hub.notify(f"{self.hub.address.capitalize()}, {msg}", title="Calendar", priority=2)
            except Exception:
                log.exception("agenda reminder check failed")
            time.sleep(20)
