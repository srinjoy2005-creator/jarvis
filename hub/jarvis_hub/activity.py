"""What you're doing on the PC: the app in front, sampled every 15 s while you're present.

Only window titles and app names are kept, locally, for 30 days. Private/incognito windows and
password managers are never recorded. Turn it off in Command Center > Settings.
"""
from __future__ import annotations

import collections
import logging
import re
import threading
import time

from . import desktop

log = logging.getLogger("jarvis.activity")
SAMPLE = 15

RULES = [
    ("music", r"spotify|youtube music|jiosaavn|gaana|wynk|apple music|soundcloud|amazon music", ""),
    ("studies", r"lecture|course|coursera|udemy|edx|khan academy|nptel|unacademy|physics ?wallah|byju|"
                r"assignment|syllabus|exam|chapter|textbook|notes|study|quiz|anki|quizlet|\.pdf|tutorial|"
                r"wikipedia|geeksforgeeks|w3schools|brilliant|duolingo", r"acrobat|sumatra|onenote|anki|obsidian"),
    ("coding", r"visual studio|vs ?code|github|stack ?overflow|leetcode|hackerrank|codeforces|jupyter|"
               r"pycharm|intellij|terminal|powershell|command prompt", r"code|devenv|idea64|pycharm64|windowsterminal"),
    ("shopping", r"amazon|flipkart|myntra|meesho|ajio|nykaa|croma|reliance digital|tata cliq|snapdeal|"
                 r"shopping cart|add to cart|buy now|swiggy instamart|blinkit|zepto|bigbasket", ""),
    ("social", r"whatsapp|instagram|facebook|twitter|\bx\b|reddit|discord|telegram|snapchat|linkedin|threads",
     r"whatsapp|telegram|discord"),
    ("video", r"youtube|netflix|prime video|hotstar|jiocinema|zee5|sonyliv|twitch|vlc", r"vlc"),
    ("work", r"word|excel|powerpoint|google docs|google sheets|google slides|outlook|teams|slack|zoom|"
             r"meet\.google|notion|trello|jira|canva", r"winword|excel|powerpnt|outlook|teams|zoom|slack"),
    ("games", r"steam|epic games|riot|valorant|minecraft|roblox|genshin|bgmi|fortnite", r"steam|epicgameslauncher"),
]
PRIVATE = re.compile(r"inprivate|incognito|private browsing|1password|bitwarden|keepass|lastpass|dashlane|"
                     r"password|sign in|log ?in", re.I)


def classify(app: str, title: str) -> str:
    t, a = title.lower(), app.lower()
    for cat, title_re, app_re in RULES:
        if re.search(title_re, t) or (app_re and re.search(app_re, a)):
            if cat == "video" and re.search(r"lofi|lo-fi|music|playlist|song|album", t):
                return "music"
            return cat
    if re.search(r"chrome|msedge|firefox|brave|opera", a):
        return "browsing"
    return "other"


def foreground_app() -> tuple[str, str]:
    title = desktop.active_window_title()
    app = ""
    if desktop.IS_WIN:
        try:
            import ctypes

            import psutil
            pid = ctypes.c_ulong()
            ctypes.windll.user32.GetWindowThreadProcessId(ctypes.windll.user32.GetForegroundWindow(), ctypes.byref(pid))
            app = psutil.Process(pid.value).name().removesuffix(".exe")
        except Exception:
            pass
    return app, title


def now_playing(title: str, app: str) -> str:
    """Spotify shows 'Artist - Song' as its window title while playing."""
    if app.lower() == "spotify" and " - " in title and not title.lower().startswith("spotify"):
        return title
    m = re.match(r"(.+?) - YouTube Music", title)
    return m.group(1) if m else ""


class Activity(threading.Thread):
    def __init__(self, hub):
        super().__init__(daemon=True, name="activity")
        self.hub = hub
        self.db = hub.db
        self.current = {"app": "", "title": "", "category": "", "since": time.time()}
        self.playing = ""
        self.recent_tracks: collections.deque = collections.deque(maxlen=50)
        self.listeners: list = []  # callbacks(event, data) e.g. routines, suggestions

    def run(self) -> None:
        last_cleanup = 0.0
        while True:
            time.sleep(SAMPLE)
            try:
                if time.time() - last_cleanup > 86400:
                    self.db.cleanup()
                    last_cleanup = time.time()
                if not self.hub.db.settings()["activity_tracking"] or not self.hub.presence.present:
                    continue
                app, title = foreground_app()
                if not (app or title):
                    continue
                self.record(app, title)
            except Exception:
                log.exception("activity sample failed")

    def record(self, app: str, title: str, seconds: int = SAMPLE, at: float | None = None) -> None:
        if PRIVATE.search(title) or PRIVATE.search(app):
            title = "(private)"
        cat = classify(app, title)
        minute = int((at or time.time()) // 60)
        self.db.x("INSERT INTO activity(minute,app,title,category,seconds) VALUES(?,?,?,?,?) "
                  "ON CONFLICT(minute,app,title) DO UPDATE SET seconds=seconds+excluded.seconds",
                  (minute, app[:60], title[:140], cat, seconds))
        track = now_playing(title, app)
        if track and track != self.playing:
            self.playing = track
            self.recent_tracks.append(track)
            self.hub.broadcast({"type": "now_playing", "track": track})
        if app != self.current["app"]:
            self.current = {"app": app, "title": title, "category": cat, "since": time.time()}
            for fn in self.listeners:
                try:
                    fn("app_open", {"app": app, "title": title, "category": cat})
                except Exception:
                    log.exception("activity listener failed")
        else:
            self.current.update(title=title, category=cat)

    # ── insights ──
    def streak(self, categories=("studies", "coding", "work"), gap_minutes: int = 5) -> int:
        """Minutes of continuous focus activity up to now (allowing short gaps)."""
        rows = self.db.q("SELECT minute, category FROM activity WHERE minute >= ? ORDER BY minute DESC",
                         (int(time.time() // 60) - 240,))
        focus = sorted({r["minute"] for r in rows if r["category"] in categories}, reverse=True)
        if not focus or int(time.time() // 60) - focus[0] > gap_minutes:
            return 0
        start = focus[0]
        for m in focus[1:]:
            if start - m > gap_minutes:
                break
            start = m
        return focus[0] - start + 1

    def insights(self, days: int = 7) -> dict:
        now_min = int(time.time() // 60)
        lt = time.localtime()
        today_start = int(time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1)) // 60)
        today = self.db.q("SELECT category, sum(seconds) s FROM activity WHERE minute>=? GROUP BY category "
                          "ORDER BY s DESC", (today_start,))
        apps = self.db.q("SELECT app, category, sum(seconds) s FROM activity WHERE minute>=? GROUP BY app "
                         "ORDER BY s DESC LIMIT 8", (today_start,))
        hourly = self.db.q("SELECT (minute-?)/60 h, category, sum(seconds) s FROM activity WHERE minute>=? "
                           "GROUP BY h, category", (today_start, today_start))
        week = []
        for d in range(days - 1, -1, -1):
            start = today_start - d * 1440
            rows = self.db.q("SELECT category, sum(seconds) s FROM activity WHERE minute>=? AND minute<? "
                             "GROUP BY category", (start, start + 1440))
            week.append({"day": time.strftime("%a", time.localtime(start * 60)),
                         "by": {r["category"]: round(r["s"] / 60) for r in rows}})
        return {
            "today": {r["category"]: round(r["s"] / 60) for r in today},
            "apps": [{"app": r["app"] or "?", "category": r["category"], "minutes": round(r["s"] / 60)} for r in apps],
            "hourly": [{"hour": int(r["h"]), "category": r["category"], "minutes": round(r["s"] / 60)} for r in hourly],
            "week": week,
            "focus_streak": self.streak(),
            "current": self.current,
            "now_playing": self.playing,
            "updated_minute": now_min,
        }

    def summary_text(self, hours: int = 8) -> str:
        since = int(time.time() // 60) - hours * 60
        cats = self.db.q("SELECT category, sum(seconds) s FROM activity WHERE minute>=? GROUP BY category "
                         "ORDER BY s DESC", (since,))
        titles = self.db.q("SELECT app, title, sum(seconds) s FROM activity WHERE minute>=? AND title!='(private)' "
                           "GROUP BY app, title ORDER BY s DESC LIMIT 25", (since,))
        if not cats:
            return ""
        out = ["Time by category (minutes): " + ", ".join(f"{c['category']} {round(c['s'] / 60)}" for c in cats),
               "Most-used windows:"]
        out += [f"- [{t['app']}] {t['title']} ({round(t['s'] / 60)} min)" for t in titles]
        if self.recent_tracks:
            out.append("Recently played music: " + "; ".join(list(self.recent_tracks)[-12:]))
        return "\n".join(out)
