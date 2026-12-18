"""Routines: things Jarvis does on its own when something happens.

Triggers: a time of day (optionally on certain weekdays), arriving at / leaving the PC, opening an app,
or Jarvis starting up. The action is a plain-language instruction, carried out like a spoken request:
risky steps still ask for your approval.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import threading
import time

from .db import new_id

log = logging.getLogger("jarvis.routines")
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]

TEMPLATES = [
    {"name": "Focus mode", "trigger": {"type": "app_open", "app": "Code"},
     "action": "I've started coding. Put on low-volume focus music I'd like and keep suggestions to a minimum."},
    {"name": "Leaving the desk", "trigger": {"type": "leave"},
     "action": "I've stepped away from the PC. Pause any music that's playing."},
    {"name": "Evening study block", "trigger": {"type": "time", "time": "18:30", "days": DAYS[:5]},
     "action": "Remind me it's study time, tell me what I planned to study (from my profile and calendar) "
               "and set a 50 minute focus reminder."},
    {"name": "Bedtime", "trigger": {"type": "time", "time": "23:15", "days": DAYS},
     "action": "Tell me tomorrow's first event and gently remind me to sleep."},
]


def describe_trigger(t: dict) -> str:
    kind = t.get("type")
    if kind == "time":
        days = t.get("days") or DAYS
        when = "every day" if len(days) == 7 else "weekdays" if days == DAYS[:5] else ", ".join(days)
        return f"at {t.get('time')} {when}"
    return {"arrive": "when I come back to the PC", "leave": "when I leave the PC", "startup": "when Jarvis starts",
            "app_open": f"when I open {t.get('app', 'an app')}"}.get(kind, kind or "?")


class Routines(threading.Thread):
    def __init__(self, hub):
        super().__init__(daemon=True, name="routines")
        self.hub = hub
        self.db = hub.db
        self.running: set[str] = set()
        if self.db.get("routines_seeded") is None:
            for tpl in TEMPLATES:
                self.create(tpl["name"], tpl["trigger"], tpl["action"], enabled=False)
            self.db.put("routines_seeded", True)

    def _row(self, r: dict) -> dict:
        r = dict(r)
        r["trigger"] = json.loads(r["trigger"] or "{}")
        r["enabled"] = bool(r["enabled"])
        r["when"] = describe_trigger(r["trigger"])
        return r

    def create(self, name: str, trigger: dict, action: str, enabled: bool = True) -> dict:
        t = dict(trigger)
        if t.get("type") not in ("time", "arrive", "leave", "app_open", "startup"):
            raise ValueError("trigger type must be time, arrive, leave, app_open or startup")
        if t["type"] == "time":
            hh, mm = str(t.get("time", "")).split(":")
            t["time"] = f"{int(hh):02d}:{int(mm):02d}"
            t["days"] = [d[:3].lower() for d in (t.get("days") or DAYS) if d[:3].lower() in DAYS] or DAYS
        rid = new_id()
        self.db.x("INSERT INTO routines(id,name,enabled,trigger,action,created) VALUES(?,?,?,?,?,?)",
                  (rid, name[:80], int(enabled), json.dumps(t), action[:1000], time.time()))
        self.hub.broadcast({"type": "routines_changed"})
        return self.get(rid)

    def get(self, rid: str) -> dict | None:
        r = self.db.one("SELECT * FROM routines WHERE id=?", (rid,))
        return self._row(r) if r else None

    def list(self) -> list[dict]:
        return [self._row(r) for r in self.db.q("SELECT * FROM routines ORDER BY created")]

    def update(self, rid: str, **fields) -> dict | None:
        r = self.get(rid)
        if not r:
            return None
        if "trigger" in fields:
            tmp = self.create("tmp", fields["trigger"], "x", False)  # validate + normalise
            fields["trigger"] = tmp["trigger"]
            self.db.x("DELETE FROM routines WHERE id=?", (tmp["id"],))
        name = fields.get("name", r["name"])
        enabled = fields.get("enabled", r["enabled"])
        trigger = fields.get("trigger", r["trigger"])
        action = fields.get("action", r["action"])
        self.db.x("UPDATE routines SET name=?, enabled=?, trigger=?, action=? WHERE id=?",
                  (name, int(bool(enabled)), json.dumps(trigger), action, rid))
        self.hub.broadcast({"type": "routines_changed"})
        return self.get(rid)

    def delete(self, rid: str) -> bool:
        ok = self.db.x("DELETE FROM routines WHERE id=?", (rid,)) > 0
        self.hub.broadcast({"type": "routines_changed"})
        return ok

    def describe(self) -> str:
        rs = self.list()
        if not rs:
            return "No routines yet."
        return "\n".join(f"{r['id']}: {'ON ' if r['enabled'] else 'off'} {r['name']} - {r['when']}: {r['action']}"
                         for r in rs)

    # ── running ──
    def run_now(self, rid: str, background: bool = True) -> str:
        r = self.get(rid)
        if not r:
            return "No such routine."
        if background:
            threading.Thread(target=self._execute, args=(r,), daemon=True).start()
            return f"Running '{r['name']}'."
        return self._execute(r)

    def _execute(self, r: dict) -> str:
        if r["id"] in self.running:
            return "Already running."
        self.running.add(r["id"])
        try:
            self.db.x("UPDATE routines SET last_run=? WHERE id=?", (time.time(), r["id"]))
            self.hub.activity_note(f"Routine: {r['name']}")
            reply = self.hub.conversation.ask(r["action"], f"routine:{r['name']}")
            self.hub.notify(reply, title=f"Routine · {r['name']}", priority=2,
                            phone=not self.hub.presence.present)
            return reply
        finally:
            self.running.discard(r["id"])

    def on_event(self, event: str, data: dict | None = None) -> None:
        data = data or {}
        for r in self.list():
            t = r["trigger"]
            if not r["enabled"] or t.get("type") != event:
                continue
            if event == "app_open" and t.get("app", "").lower() not in (data.get("app", "") + " " +
                                                                         data.get("title", "")).lower():
                continue
            if time.time() - (r.get("last_run") or 0) < 600:
                continue
            threading.Thread(target=self._execute, args=(r,), daemon=True).start()

    def due_time_routines(self, since: float, now: float) -> list[dict]:
        """Time routines whose scheduled minute fell in (since, now] (so a slow tick never skips one)."""
        out = []
        for r in self.list():
            t = r["trigger"]
            if not r["enabled"] or t.get("type") != "time":
                continue
            hh, mm = (int(x) for x in t.get("time", "00:00").split(":"))
            for day_offset in (0, -1):
                d = dt.datetime.fromtimestamp(now) + dt.timedelta(days=day_offset)
                sched = d.replace(hour=hh, minute=mm, second=0, microsecond=0).timestamp()
                if since < sched <= now and DAYS[dt.datetime.fromtimestamp(sched).weekday()] in t.get("days", DAYS) \
                        and (r.get("last_run") or 0) < sched:
                    out.append(r)
                    break
        return out

    def run(self) -> None:
        last = time.time() - 60
        time.sleep(15)
        self.on_event("startup")
        while True:
            try:
                now = time.time()
                for r in self.due_time_routines(min(last, now - 60), now):
                    threading.Thread(target=self._execute, args=(r,), daemon=True).start()
                last = now
            except Exception:
                log.exception("routine check failed")
            time.sleep(15)
