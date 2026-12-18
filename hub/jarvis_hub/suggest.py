"""Proactive suggestions and daily briefings, tailored to your profile and what you're doing.

How often Jarvis speaks up is set by 'proactivity' (off / gentle / balanced / proactive), quiet hours
and per-category switches in the Command Center. Your 👍/👎 on suggestions steers future ones.
"""
from __future__ import annotations

import datetime as dt
import logging
import re
import threading
import time

from .db import new_id

log = logging.getLogger("jarvis.suggest")

IDEA_INTERVAL = {"off": None, "gentle": 6 * 3600, "balanced": 2 * 3600, "proactive": 45 * 60}
SPEAK_GAP = {"off": None, "gentle": 3 * 3600, "balanced": 3600, "proactive": 20 * 60}
CATS = ["music", "studies", "shopping", "health", "productivity", "news", "entertainment"]

IDEA_SYSTEM = (
    "You are JARVIS, a thoughtful personal assistant. Propose up to {n} genuinely useful, specific "
    "suggestions for the user right now, based on their profile, what they're doing, the time, their "
    "calendar and the news. Good suggestions are concrete and actionable (a playlist that fits their taste "
    "and current activity, a study technique for their actual subject, a deal on something they want, a "
    "plan for an upcoming event, a news story on their interests). Avoid generic advice, avoid repeating "
    "recent suggestions, and favour categories they liked. Allowed categories: {cats}. 'action' is an "
    "instruction the assistant can carry out if the user taps 'Do it' (e.g. 'Search YouTube for a lo-fi "
    "jazz study mix', 'Find the current best price for Sony WH-1000XM5 in India and compare stores'). "
    "Return JSON: [{{\"category\": \"...\", \"title\": \"short headline\", \"body\": \"one or two friendly "
    "sentences addressed to the user as {address}\", \"action\": \"...\", \"priority\": 1}}]. Return [] if "
    "nothing is worth suggesting."
)

BRIEFING_SYSTEM = (
    "You are JARVIS, a calm, witty personal assistant. Write a spoken {kind} briefing for the user "
    "(address them as {address}) from the data below. 90-150 words, natural speech, no lists or markdown. "
    "Lead with what matters most (important messages, first events), then weather, then 2-3 headlines that "
    "match their interests, then one personal suggestion. {extra}"
)


def _hm(s: str) -> int:
    h, m = (s or "00:00").split(":")
    return int(h) * 60 + int(m)


class Suggestions(threading.Thread):
    def __init__(self, hub):
        super().__init__(daemon=True, name="suggestions")
        self.hub = hub
        self.db = hub.db
        self.last_spoken = 0.0
        self.last_idea = time.time() - 3000
        self.marks: dict[str, float] = {}

    # ── state helpers ──
    def level(self) -> str:
        return self.db.settings().get("proactivity", "balanced")

    def quiet(self) -> bool:
        s = self.db.settings()
        if time.time() < float(self.db.get("quiet_until", 0) or 0) or self.hub.is_quiet():
            return True
        try:   # don't interrupt meetings, calls or full-screen video/games
            from . import desktop
            title = desktop.active_window_title().lower()
            if any(w in title for w in ("zoom meeting", "microsoft teams", "meet -", "google meet", "webex",
                                        "discord", "obs ")) or desktop.foreground_fullscreen():
                return True
        except Exception:
            pass
        start, end = (s.get("quiet_hours") or ["23:00", "07:00"])[:2]
        now = dt.datetime.now().hour * 60 + dt.datetime.now().minute
        a, b = _hm(start), _hm(end)
        return (a <= now < b) if a < b else (now >= a or now < b)

    def once(self, key: str, every: float) -> bool:
        """True at most once per `every` seconds for this key."""
        now = time.time()
        if now - self.marks.get(key, 0) < every:
            return False
        self.marks[key] = now
        return True

    # ── store + deliver ──
    def add(self, category: str, title: str, body: str, action: str = "", source: str = "rule",
            priority: int = 1) -> dict | None:
        s = self.db.settings()
        if category in CATS and not s["categories"].get(category, True):
            return None
        if self.db.one("SELECT id FROM suggestions WHERE lower(title)=lower(?) AND created > ?",
                       (title, time.time() - 20 * 3600)):
            return None
        sid = new_id()
        self.db.x("INSERT INTO suggestions(id,created,category,title,body,action,source,priority) VALUES(?,?,?,?,?,?,?,?)",
                  (sid, time.time(), category, title[:120], body[:600], action[:500], source, int(priority)))
        item = self.db.one("SELECT * FROM suggestions WHERE id=?", (sid,))
        self.hub.broadcast({"type": "suggestion", "item": item})
        self.deliver(item)
        return item

    def deliver(self, item: dict) -> None:
        lvl = self.level()
        if lvl == "off" and item["priority"] < 2:
            return
        gap = SPEAK_GAP.get(lvl) or 10 ** 9
        speak_ok = (self.db.settings().get("speak_suggestions", True) and not self.quiet()
                    and (item["priority"] >= 2 or time.time() - self.last_spoken > gap))
        if speak_ok and self.hub.presence.present:
            self.last_spoken = time.time()
            self.hub.say(item["body"] or item["title"])
        elif not self.hub.presence.present and item["priority"] >= 2:
            self.hub.notify(item["body"] or item["title"], title=item["title"], priority=1)

    def list(self, limit: int = 30) -> list[dict]:
        return self.db.q("SELECT * FROM suggestions WHERE status IN ('new','later') AND created > ? "
                         "ORDER BY status='later', priority DESC, created DESC LIMIT ?",
                         (time.time() - 3 * 86400, limit))

    def feedback(self, sid: str, kind: str) -> str:
        item = self.db.one("SELECT * FROM suggestions WHERE id=?", (sid,))
        if not item:
            return "Unknown suggestion."
        status = {"do": "done", "like": "liked", "dislike": "dismissed", "dismiss": "dismissed",
                  "later": "later"}.get(kind, "dismissed")
        self.db.x("UPDATE suggestions SET status=?, feedback=? WHERE id=?", (status, kind, sid))
        scores = self.db.get("suggestion_scores", {}) or {}
        delta = {"do": 2, "like": 1, "dislike": -2, "dismiss": -0.5}.get(kind, 0)
        scores[item["category"]] = scores.get(item["category"], 0) + delta
        self.db.put("suggestion_scores", scores)
        self.hub.broadcast({"type": "suggestions_changed"})
        if kind == "do" and item["action"]:
            threading.Thread(target=self._do, args=(item,), daemon=True).start()
            return "On it."
        return "Noted."

    def _do(self, item: dict) -> None:
        reply = self.hub.conversation.ask(item["action"], "suggestion")
        if self.hub.presence.present:
            self.hub.say(reply)
        else:
            self.hub.notify(reply, title=item["title"], priority=2)

    # ── engine ──
    def run(self) -> None:
        time.sleep(90)
        while True:
            try:
                self.tick()
            except Exception:
                log.exception("suggestion tick failed")
            time.sleep(60)

    def tick(self) -> None:
        hub, s = self.hub, self.db.settings()
        now = dt.datetime.now()
        today = now.strftime("%Y-%m-%d")
        hm = now.strftime("%H:%M")
        # daily briefings
        if hm >= s.get("briefing_time", "08:00") and self.db.get("briefed_morning") != today and now.hour < 14:
            if hub.presence.present or hm >= "10:30":
                self.db.put("briefed_morning", today)
                threading.Thread(target=self.briefing, args=("morning",), daemon=True).start()
        if hm >= s.get("recap_time", "21:30") and self.db.get("briefed_evening") != today:
            self.db.put("briefed_evening", today)
            threading.Thread(target=self.briefing, args=("evening",), daemon=True).start()
        if self.level() == "off" or not hub.ready.is_set():
            return
        self.context_rules(s)
        interval = IDEA_INTERVAL.get(self.level())
        if interval and hub.presence.present and time.time() - self.last_idea > interval and not self.quiet():
            self.last_idea = time.time()
            threading.Thread(target=self.generate, daemon=True).start()

    def context_rules(self, s: dict) -> None:
        hub = self.hub
        if not hub.presence.present:
            return
        act = hub.activity
        streak = act.streak()
        if streak >= 50 and self.once("break", 50 * 60):
            self.add("health", "Time for a short break",
                     f"{hub.address.capitalize()}, you've been focused for {streak} minutes. A five-minute break "
                     "will help it stick. Shall I set a timer?", "Set a 5 minute break reminder", priority=1)
        cur = act.current
        if (cur.get("category") in ("studies", "coding") and time.time() - cur.get("since", time.time()) > 600
                and not act.playing and self.once("focus_music", 3 * 3600)):
            taste = [f["text"] for f in hub.db.q("SELECT text FROM facts WHERE category='music' LIMIT 3")]
            self.add("music", "Focus music?",
                     "Some background music might help you concentrate. Want me to put on something you'd like?",
                     "Play focus music that suits my taste" + (f" ({'; '.join(taste)})" if taste else
                                                              " (lo-fi or instrumental)"), priority=0)
        h = dt.datetime.now().hour
        quiet_start = _hm((s.get("quiet_hours") or ["23:00"])[0]) // 60
        if h == quiet_start and self.once("winddown", 20 * 3600):
            self.add("health", "Wind-down time", f"It's getting late, {hub.address}. Want a quick recap of "
                     "tomorrow so you can switch off?", "Tell me what I have tomorrow and remind me to sleep",
                     priority=1)
        # shopping: same product page seen on 2+ different days
        rows = hub.db.q("SELECT title, count(DISTINCT minute/1440) days FROM activity WHERE category='shopping' "
                        "AND minute > ? GROUP BY title HAVING days >= 2 ORDER BY days DESC LIMIT 3",
                        (int(time.time() // 60) - 7 * 1440,))
        for r in rows:
            product = re.sub(r"\s*[-|:]\s*(amazon|flipkart|myntra|croma).*$", "", r["title"], flags=re.I).strip()
            if len(product) > 8 and self.once(f"shop:{product.lower()[:40]}", 5 * 86400):
                self.add("shopping", "Still thinking about it?",
                         f"You've looked at {product[:70]} on {r['days']} different days. Want me to compare "
                         "prices and reviews?", f"Compare current prices, reviews and alternatives for: {product}",
                         priority=0)

    def generate(self, n: int = 2) -> list[dict]:
        hub, s = self.hub, self.db.settings()
        cats = [c for c in CATS if s["categories"].get(c, True)]
        if not cats:
            return []
        scores = self.db.get("suggestion_scores", {}) or {}
        recent = [r["title"] for r in self.db.q("SELECT title FROM suggestions WHERE created > ?",
                                                (time.time() - 2 * 86400,))]
        heads = []
        for t in (s.get("news_topics") or [])[:4]:
            heads += [h["title"] for h in hub.news.headlines(t, 2)]
        prompt = "\n\n".join([
            f"Now: {dt.datetime.now().strftime('%A %d %B %Y, %H:%M')}",
            f"Profile:\n{hub.profile.digest() or '(still learning about the user)'}",
            f"Recent activity (last 3h):\n{hub.activity.summary_text(3) or '(none)'}",
            f"Now playing: {hub.activity.playing or 'nothing'}",
            f"Next 24h calendar:\n{hub.agenda.describe(1)}",
            f"Category preferences (higher = liked): {scores}",
            f"Recent suggestions (don't repeat): {recent[-15:]}",
            f"Headlines on their topics: {heads[:8]}",
        ])
        ideas = hub.brain.json(IDEA_SYSTEM.format(n=n, cats=", ".join(cats), address=hub.address), prompt) or []
        out = []
        for i in ideas if isinstance(ideas, list) else []:
            if isinstance(i, dict) and i.get("title") and i.get("category") in cats:
                item = self.add(i["category"], str(i["title"]), str(i.get("body", "")), str(i.get("action", "")),
                                source="ai", priority=min(1, int(i.get("priority", 1) or 1)))
                if item:
                    out.append(item)
        return out

    # ── briefings ──
    def briefing_data(self, kind: str = "morning") -> str:
        hub = self.hub
        parts = [f"Now: {dt.datetime.now().strftime('%A %d %B %Y, %H:%M')}",
                 f"Weather: {hub.news.weather_text()}",
                 f"Calendar ({'today and tomorrow' if kind == 'morning' else 'tomorrow'}):\n{hub.agenda.describe(2)}",
                 f"Messages:\n{hub.inbox.digest(12 if kind == 'morning' else 8)}",
                 f"Reminders:\n{hub.reminders.describe()}",
                 "Headlines:\n" + "\n".join(f"[{t}] " + "; ".join(h["title"] for h in hs[:3])
                                            for t, hs in hub.news.for_you(3).items() if hs)]
        if kind == "evening":
            parts.append(f"Today's computer activity:\n{hub.activity.summary_text(14) or '(none)'}")
        parts.append(f"About the user:\n{hub.profile.digest(900)}")
        return "\n\n".join(parts)

    def briefing(self, kind: str = "morning", deliver: bool = True) -> str:
        hub = self.hub
        data = self.briefing_data(kind)
        extra = ("Also mention how their day went (study/focus time) and what's first tomorrow."
                 if kind == "evening" else "")
        text = hub.brain.complete(BRIEFING_SYSTEM.format(kind=kind, address=hub.address, extra=extra), data, 500)
        if not text:
            w = hub.news.weather_text()
            text = (f"{hub.greeting()} Here's your {kind} briefing. {w} "
                    f"{hub.agenda.describe(1).splitlines()[0]} {hub.inbox.digest(12).splitlines()[0]}")
        self.db.x("INSERT INTO suggestions(id,created,category,title,body,action,source,priority) VALUES(?,?,?,?,?,?,?,?)",
                  (new_id(), time.time(), "briefing", f"{kind.capitalize()} briefing", text, "", "briefing", 2))
        hub.broadcast({"type": "suggestions_changed"})
        if deliver:
            hub.notify(text, title=f"{kind.capitalize()} briefing", priority=2)
        return text
