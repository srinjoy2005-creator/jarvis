"""Inbox: phone notifications (WhatsApp, SMS, calls, Gmail…) and email, sorted by importance.

Important things are announced at the PC when you're there; the rest wait in the Command Center.
One-time codes and verification messages are never stored.
"""
from __future__ import annotations

import hashlib
import logging
import re
import threading
import time

from .db import new_id

log = logging.getLogger("jarvis.inbox")

SECRET = re.compile(r"\b(otp|one[- ]time|verification code|security code|passcode|pin is|login code|"
                    r"auth(entication)? code|\d{4,8} is your)\b", re.I)
LOW = re.compile(r"\b(sale|% ?off|offer|cashback|deal|discount|coupon|subscribe|newsletter|unsubscribe|"
                 r"recommended for you|trending|limited time|win|reward points)\b", re.I)
HIGH = re.compile(r"\b(urgent|asap|emergency|immediately|missed call|call me|interview|exam|result|"
                  r"deadline|due (today|tomorrow)|offer letter|hospital|accident)\b", re.I)

TRIAGE_SYSTEM = (
    "You triage notifications and emails for a busy person. Use their profile (important people, goals, "
    "studies, work) to judge. 'high' = needs attention soon (people they care about, deadlines, exams, "
    "money problems, time-sensitive plans). 'low' = promotions, social noise, automated updates. Otherwise "
    "'normal'. Write a short one-line summary for each (who + what), no more than 15 words. "
    "Return JSON: [{\"id\": \"...\", \"importance\": \"high|normal|low\", \"summary\": \"...\"}]."
)


class Inbox(threading.Thread):
    def __init__(self, hub):
        super().__init__(daemon=True, name="inbox")
        self.hub = hub
        self.db = hub.db
        self.seen: dict[str, float] = {}
        self.wake = threading.Event()

    # ── ingest ──
    def add_phone(self, n: dict) -> str | None:
        app, title, text = str(n.get("app", ""))[:60], str(n.get("title", ""))[:200], str(n.get("text", ""))[:1500]
        if not (title or text) or SECRET.search(f"{title} {text}"):
            return None
        key = hashlib.sha1(f"{n.get('package')}|{title}|{text}".encode()).hexdigest()
        now = time.time()
        self.seen = {k: t for k, t in self.seen.items() if now - t < 900}
        if key in self.seen:
            return None
        self.seen[key] = now
        self.db.put("phone_notif_last", now)
        return self._insert("phone", app, title, title, text, float(n.get("ts") or now * 1000) / 1000, key)

    def add_mail(self, m: dict) -> str:
        return self._insert("mail", "Email", m["from"], m["subject"], m["text"][:1500], m["ts"], str(m["uid"]))

    def _insert(self, kind, app, sender, title, text, ts, ref) -> str:
        iid = new_id()
        importance = self._rule(app, sender, title, text)
        if kind == "mail":
            summary = f"Email from {sender}: {title}"
        else:
            body = text if title in ("", sender) else f"{title}: {text}"
            summary = f"{app} from {sender}: {body}" if sender else f"{app}: {body}"
        self.db.x("INSERT INTO inbox(id,kind,app,sender,title,text,ts,importance,summary,ref) "
                  "VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (iid, kind, app, sender, title, text, ts, importance, summary[:200].strip(": "), ref))
        self.hub.broadcast({"type": "inbox_changed"})
        self.wake.set()
        return iid

    def _rule(self, app: str, sender: str, title: str, text: str) -> str:
        blob = f"{sender} {title} {text}"
        people = [p.lower() for p in self.db.settings().get("important_people", []) if p.strip()]
        if any(p in blob.lower() for p in people) or re.search(r"missed (voice |video )?call", blob, re.I):
            return "high"
        if LOW.search(blob) and not HIGH.search(blob):
            return "low"
        return ""  # let the brain decide

    # ── triage + alerts ──
    def run(self) -> None:
        last_mail = 0.0
        while True:
            self.wake.wait(60)
            self.wake.clear()
            try:
                if self.hub.mail.configured() and time.time() - last_mail > 180:
                    last_mail = time.time()
                    self.poll_mail()
                self.triage()
            except Exception:
                log.exception("inbox cycle failed")

    def poll_mail(self) -> int:
        last = self.db.get("mail_last_uid")
        try:
            if last is None:
                last = max(0, self.hub.mail.latest_uid() - 20)
            msgs, top = self.hub.mail.fetch_new(int(last))
        except Exception as e:
            log.warning("mail check failed: %s", e)
            self.db.put("mail_error", str(e)[:200])
            return 0
        self.db.put("mail_error", "")
        for m in msgs:
            self.add_mail(m)
        self.db.put("mail_last_uid", top)
        return len(msgs)

    def triage(self) -> None:
        rows = self.db.q("SELECT * FROM inbox WHERE importance='' ORDER BY ts LIMIT 15")
        if rows:
            items = "\n".join(f"- id={r['id']} | {r['app']} | from: {r['sender']} | {r['title']} | {r['text'][:300]}"
                              for r in rows)
            result = self.hub.brain.json(TRIAGE_SYSTEM, f"Profile:\n{self.hub.profile.digest(800)}\n\nItems:\n{items}")
            verdict = {str(v.get("id")): v for v in result if isinstance(v, dict)} if isinstance(result, list) else {}
            for r in rows:
                v = verdict.get(r["id"], {})
                imp = v.get("importance") if v.get("importance") in ("high", "normal", "low") else (
                    "high" if HIGH.search(f"{r['title']} {r['text']}") else "normal")
                summary = str(v.get("summary") or r["summary"] or f"{r['sender']}: {r['text'][:80]}")[:200]
                self.db.x("UPDATE inbox SET importance=?, summary=? WHERE id=?", (imp, summary, r["id"]))
            self.hub.broadcast({"type": "inbox_changed"})
        self.alert()

    def alert(self) -> None:
        if not self.db.settings().get("inbox_alerts", True):
            return
        rows = self.db.q("SELECT * FROM inbox WHERE importance='high' AND status='new' AND ts > ? ORDER BY ts",
                         (time.time() - 6 * 3600,))
        if not rows:
            return
        self.db.x(f"UPDATE inbox SET status='alerted' WHERE id IN ({','.join('?' * len(rows))})",
                  tuple(r["id"] for r in rows))
        lines = [r["summary"] or f"{r['sender']}: {r['text'][:80]}" for r in rows[-4:]]
        intro = "Something important" if len(rows) == 1 else f"{len(rows)} important messages"
        # phone notifications are already on the phone, so only email alerts are forwarded there
        to_phone = any(r["kind"] == "mail" for r in rows)
        self.hub.notify(f"{intro}: " + "; ".join(lines), title="Important", priority=2, phone=to_phone)

    # ── reading ──
    def items(self, hours: float = 48, importance: str = "", limit: int = 80) -> list[dict]:
        sql, args = "SELECT * FROM inbox WHERE ts > ?", [time.time() - hours * 3600]
        if importance:
            sql += " AND importance = ?"
            args.append(importance)
        return self.db.q(sql + " AND status != 'dismissed' ORDER BY ts DESC LIMIT ?", (*args, limit))

    def set_status(self, iid: str, status: str) -> bool:
        return self.db.x("UPDATE inbox SET status=? WHERE id=?", (status, iid)) > 0

    def digest(self, hours: float = 12) -> str:
        rows = self.items(hours)
        if not rows:
            return "No new messages or notifications."
        high = [r for r in rows if r["importance"] == "high"]
        counts: dict[str, int] = {}
        for r in rows:
            counts[r["app"] or r["kind"]] = counts.get(r["app"] or r["kind"], 0) + 1
        out = [f"In the last {int(hours)} hours: " + ", ".join(f"{n} from {a}" for a, n in
                                                               sorted(counts.items(), key=lambda x: -x[1])[:6]) + "."]
        if high:
            out.append("Important:")
            out += [f"- [{r['id']}] {r['summary'] or r['sender'] + ': ' + r['title']}" for r in high[:8]]
        normal = [r for r in rows if r["importance"] == "normal"][:6]
        if normal:
            out.append("Other:")
            out += [f"- [{r['id']}] {r['summary'] or r['sender'] + ': ' + r['title']}" for r in normal]
        return "\n".join(out)
