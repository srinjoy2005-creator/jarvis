"""What Jarvis knows about you: explicit preferences, learned ones, and how it learns them."""
from __future__ import annotations

import logging
import threading
import time

from .db import new_id

log = logging.getLogger("jarvis.profile")

CATEGORIES = ["about", "people", "studies", "work", "music", "shopping", "food", "health",
              "entertainment", "routine", "goals", "other"]

ONBOARDING = [
    ("about", "What should I call you, and what do you do? (e.g. 'Arjun, 2nd-year engineering student in Pune')"),
    ("studies", "What are you studying or learning right now, and any exams or deadlines coming up?"),
    ("goals", "What are 2-3 goals you want help with over the next few months?"),
    ("music", "What music do you like, and for what moods (studying, working out, relaxing)?"),
    ("shopping", "Anything you're planning to buy, brands you like, or a budget to keep in mind?"),
    ("routine", "What does a normal day look like: wake-up time, study/work hours, bedtime?"),
    ("people", "Who are the important people whose messages should never be missed? (names as they appear)"),
    ("entertainment", "Favourite kinds of shows, games, sports or creators?"),
    ("health", "Any health or fitness habits you'd like nudges for (water, breaks, workouts, sleep)?"),
]

LEARN_SYSTEM = (
    "You maintain a personal profile for a private assistant. From the recent conversation and activity "
    "below, extract NEW durable facts about the user's preferences, interests, habits, goals, important "
    "people and plans. Only include things that are clearly supported; skip one-off trivia and anything "
    "already in the known profile. Never record passwords, codes, financial account numbers, health "
    "diagnoses or other sensitive data. Each fact is one short sentence in third person. "
    "Return a JSON array: [{\"category\": one of " + ", ".join(CATEGORIES) +
    ", \"text\": \"...\", \"confidence\": 0.0-1.0}]. Return [] if nothing new."
)


class Profile:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db

    # ── facts ──
    def add(self, category: str, text: str, source: str = "told", confidence: float = 1.0) -> dict:
        category = category if category in CATEGORIES else "other"
        text = text.strip().rstrip(".") + "."
        dup = self.db.one("SELECT * FROM facts WHERE lower(text)=lower(?)", (text,))
        now = time.time()
        if dup:
            self.db.x("UPDATE facts SET updated=?, confidence=max(confidence,?), source=CASE WHEN ?='told' "
                      "THEN 'told' ELSE source END WHERE id=?", (now, confidence, source, dup["id"]))
            return self.db.one("SELECT * FROM facts WHERE id=?", (dup["id"],))
        fid = new_id()
        self.db.x("INSERT INTO facts(id,category,text,source,confidence,created,updated) VALUES(?,?,?,?,?,?,?)",
                  (fid, category, text, source, confidence, now, now))
        self.hub.broadcast({"type": "profile_changed"})
        return self.db.one("SELECT * FROM facts WHERE id=?", (fid,))

    def update(self, fid: str, text: str | None = None, category: str | None = None, pinned: bool | None = None):
        f = self.db.one("SELECT * FROM facts WHERE id=?", (fid,))
        if not f:
            return None
        self.db.x("UPDATE facts SET text=?, category=?, pinned=?, source=CASE WHEN source='learned' THEN 'confirmed' "
                  "ELSE source END, confidence=1.0, updated=? WHERE id=?",
                  (text or f["text"], category if category in CATEGORIES else f["category"],
                   int(pinned) if pinned is not None else f["pinned"], time.time(), fid))
        self.hub.broadcast({"type": "profile_changed"})
        return self.db.one("SELECT * FROM facts WHERE id=?", (fid,))

    def delete(self, fid: str) -> bool:
        ok = self.db.x("DELETE FROM facts WHERE id=?", (fid,)) > 0
        if ok:
            self.hub.broadcast({"type": "profile_changed"})
        return ok

    def forget_matching(self, query: str) -> int:
        n = self.db.x("DELETE FROM facts WHERE lower(text) LIKE ?", (f"%{query.lower()}%",))
        if n:
            self.hub.broadcast({"type": "profile_changed"})
        return n

    def all(self) -> list[dict]:
        return self.db.q("SELECT * FROM facts ORDER BY pinned DESC, category, updated DESC")

    def digest(self, limit_chars: int = 1800) -> str:
        """Compact profile for the brain's context. Told/confirmed facts first, then confident learned ones."""
        rows = self.db.q("SELECT category, text, source FROM facts WHERE source!='learned' OR confidence>=0.6 "
                         "ORDER BY pinned DESC, (source='learned'), updated DESC")
        by_cat: dict[str, list[str]] = {}
        for r in rows:
            by_cat.setdefault(r["category"], []).append(r["text"])
        people = self.hub.db.settings().get("important_people") or []
        if people:
            by_cat.setdefault("people", []).insert(0, "Important people: " + ", ".join(people) + ".")
        out, used = [], 0
        for cat in CATEGORIES:
            for t in by_cat.get(cat, []):
                line = f"- ({cat}) {t}"
                if used + len(line) > limit_chars:
                    return "\n".join(out)
                out.append(line)
                used += len(line) + 1
        return "\n".join(out)

    def onboarding(self) -> list[dict]:
        answered = {r["category"] for r in self.db.q("SELECT DISTINCT category FROM facts WHERE source='onboarding'")}
        return [{"category": c, "question": q, "answered": c in answered} for c, q in ONBOARDING]

    def save_onboarding(self, answers: dict[str, str]) -> int:
        n = 0
        for cat, ans in answers.items():
            ans = (ans or "").strip()
            if not ans:
                continue
            self.add(cat, ans, source="onboarding")
            n += 1
            if cat == "people":
                names = [x.strip() for x in ans.replace(" and ", ",").split(",") if x.strip()]
                s = self.hub.db.settings()
                self.hub.db.update_settings({"important_people": sorted(set(s["important_people"]) | set(names))})
        self.hub.db.update_settings({"onboarded": True})
        return n


class Learner(threading.Thread):
    """Every few hours, reads the recent conversation + activity and proposes new preferences."""

    def __init__(self, hub, every_hours: float = 3.0):
        super().__init__(daemon=True, name="learner")
        self.hub = hub
        self.every = every_hours * 3600

    def run(self) -> None:
        time.sleep(300)
        while True:
            try:
                self.learn_once()
            except Exception:
                log.exception("learning failed")
            time.sleep(self.every)

    def learn_once(self) -> int:
        hub = self.hub
        s = hub.db.settings()
        since = hub.db.get("learner_since", 0.0)
        convo = [m for m in hub.conversation.recent_log() if m["ts"] > since][-40:]
        activity = hub.activity.summary_text(hours=8) if s["learn_from_activity"] else ""
        if not convo and not activity:
            return 0
        lines = "\n".join(f"{m['who']}: {m['text'][:300]}" for m in convo)
        prompt = (f"Known profile:\n{hub.profile.digest(1500) or '(empty)'}\n\n"
                  f"Recent conversation:\n{lines or '(none)'}\n\nRecent computer activity:\n{activity or '(none)'}")
        facts = hub.brain.json(LEARN_SYSTEM, prompt) or []
        added = 0
        for f in facts if isinstance(facts, list) else []:
            if isinstance(f, dict) and f.get("text") and float(f.get("confidence", 0)) >= 0.5:
                hub.profile.add(str(f.get("category", "other")), str(f["text"]), source="learned",
                                confidence=float(f.get("confidence", 0.6)))
                added += 1
        hub.db.put("learner_since", time.time())
        if added:
            log.info("Learned %d new preference(s)", added)
        return added
