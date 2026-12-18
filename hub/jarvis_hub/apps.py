"""Fast, reliable app launching.

The app list is built from Start-menu shortcuts (instant, read straight from disk) plus `Get-StartApps`
(Store apps such as WhatsApp or Spotify from the Store), cached in runtime/apps.json and refreshed in the
background. Matching is forgiving ("vs code", "chrome", "whats app"), an app that's already open is brought
to the front instead of starting a second copy, and well-known sites (YouTube, Hotstar, Gmail…) open in
the browser when there's no app of that name.
"""
from __future__ import annotations

import difflib
import json
import logging
import os
import pathlib
import re
import subprocess
import sys
import threading
import time
import webbrowser

from .settings import RUNTIME

log = logging.getLogger("jarvis.apps")
IS_WIN = sys.platform == "win32"
CACHE = RUNTIME / "apps.json"

ALIASES = {
    "chrome": "google chrome", "google": "google chrome", "vs code": "visual studio code",
    "vscode": "visual studio code", "code": "visual studio code", "edge": "microsoft edge",
    "explorer": "file explorer", "files": "file explorer", "my files": "file explorer",
    "file manager": "file explorer", "calc": "calculator", "cmd": "command prompt",
    "ppt": "powerpoint", "powerpoint": "powerpoint", "word": "word", "excel": "excel",
    "outlook": "outlook", "onenote": "onenote", "teams": "microsoft teams", "store": "microsoft store",
    "whats app": "whatsapp", "whatsapp": "whatsapp", "opera": "opera", "opera gx": "opera gx",
    "spotify": "spotify", "epic": "epic games launcher", "epic games": "epic games launcher",
    "steam": "steam", "zoom": "zoom", "discord": "discord", "telegram": "telegram",
    "camera": "camera", "photos": "photos", "clock": "clock", "alarms": "clock", "mail": "outlook",
    "terminal": "terminal", "powershell": "windows powershell", "snipping tool": "snipping tool",
    "claude": "claude", "chatgpt": "chatgpt", "notepad": "notepad", "paint": "paint",
}
# Things Windows can always start, even if they aren't in the Start menu.
BUILTIN = {
    "file explorer": "explorer.exe", "task manager": "taskmgr.exe", "control panel": "control.exe",
    "command prompt": "cmd.exe", "settings": "ms-settings:", "calculator": "calc.exe",
    "notepad": "notepad.exe", "paint": "mspaint.exe", "snipping tool": "ms-screenclip:",
    "bluetooth settings": "ms-settings:bluetooth", "sound settings": "ms-settings:sound",
    "wifi settings": "ms-settings:network-wifi", "display settings": "ms-settings:display",
    "windows update": "ms-settings:windowsupdate", "clock": "ms-clock:", "camera": "microsoft.windows.camera:",
}
SITES = {
    "youtube": "https://www.youtube.com", "youtube music": "https://music.youtube.com",
    "gmail": "https://mail.google.com", "google mail": "https://mail.google.com",
    "google calendar": "https://calendar.google.com", "calendar": "https://calendar.google.com",
    "google drive": "https://drive.google.com", "drive": "https://drive.google.com",
    "google docs": "https://docs.google.com", "google sheets": "https://sheets.google.com",
    "google maps": "https://maps.google.com", "maps": "https://maps.google.com",
    "netflix": "https://www.netflix.com", "prime video": "https://www.primevideo.com",
    "amazon prime": "https://www.primevideo.com", "hotstar": "https://www.hotstar.com",
    "jio hotstar": "https://www.hotstar.com", "jiohotstar": "https://www.hotstar.com",
    "instagram": "https://www.instagram.com", "facebook": "https://www.facebook.com",
    "linkedin": "https://www.linkedin.com", "twitter": "https://x.com", "x": "https://x.com",
    "reddit": "https://www.reddit.com", "github": "https://github.com", "chatgpt": "https://chatgpt.com",
    "claude": "https://claude.ai", "gemini": "https://gemini.google.com", "perplexity": "https://www.perplexity.ai",
    "whatsapp web": "https://web.whatsapp.com", "amazon": "https://www.amazon.in",
    "flipkart": "https://www.flipkart.com", "myntra": "https://www.myntra.com", "swiggy": "https://www.swiggy.com",
    "zomato": "https://www.zomato.com", "notion": "https://www.notion.so", "canva": "https://www.canva.com",
    "cricbuzz": "https://www.cricbuzz.com", "espn": "https://www.espn.in", "wikipedia": "https://www.wikipedia.org",
    "makemytrip": "https://www.makemytrip.com", "booking": "https://www.booking.com",
    "irctc": "https://www.irctc.co.in", "naukri": "https://www.naukri.com", "internshala": "https://internshala.com",
    "coursera": "https://www.coursera.org", "lovable": "https://lovable.dev", "spotify web": "https://open.spotify.com",
}
_SKIP = re.compile(r"uninstall|readme|read me|help|documentation|release notes|license|website|"
                   r"manual|changelog|support|repair|safe mode|\(x86\) setup", re.I)
_FILLER = re.compile(r"\b(the|app|application|program|for me|please|my|on (my )?(pc|laptop|computer))\b", re.I)


def norm(s: str) -> str:
    s = _FILLER.sub(" ", s.lower())
    s = re.sub(r"[^a-z0-9+#. ]", " ", s)
    return re.sub(r"\s+", " ", s).strip(" .")


class AppIndex:
    def __init__(self):
        self.apps: list[dict] = []       # {"name", "kind": "lnk"|"appid", "target"}
        self.lock = threading.Lock()
        self.built = 0.0
        try:
            self.apps = json.loads(CACHE.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            self.apps = []
        if IS_WIN:
            threading.Thread(target=self.refresh, daemon=True, name="app-index").start()

    # ── building ──
    @staticmethod
    def _start_menu_dirs() -> list[pathlib.Path]:
        dirs = []
        for env in ("ProgramData", "APPDATA"):
            base = os.environ.get(env)
            if base:
                dirs.append(pathlib.Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs")
        dirs.append(pathlib.Path.home() / "Desktop")
        pub = os.environ.get("PUBLIC")
        if pub:
            dirs.append(pathlib.Path(pub) / "Desktop")
        return dirs

    def _scan_shortcuts(self) -> list[dict]:
        out = []
        for d in self._start_menu_dirs():
            if not d.exists():
                continue
            for p in d.rglob("*"):
                if p.suffix.lower() in (".lnk", ".url", ".appref-ms") and not _SKIP.search(p.stem):
                    out.append({"name": p.stem, "kind": "lnk", "target": str(p)})
        return out

    @staticmethod
    def _store_apps() -> list[dict]:
        try:
            r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                                "Get-StartApps | Select-Object Name, AppID | ConvertTo-Json -Compress"],
                               capture_output=True, text=True, timeout=40, creationflags=0x08000000)
            data = json.loads(r.stdout or "[]")
            data = data if isinstance(data, list) else [data]
            return [{"name": a["Name"], "kind": "appid", "target": a["AppID"]} for a in data
                    if a.get("Name") and a.get("AppID") and not _SKIP.search(a["Name"])]
        except Exception as e:
            log.debug("Get-StartApps failed: %s", e)
            return []

    def refresh(self) -> None:
        lnk = self._scan_shortcuts()
        with self.lock:   # shortcuts first: they're usable within a second of startup
            self.apps = self._dedupe(lnk + [a for a in self.apps if a["kind"] == "appid"])
        store = self._store_apps()
        with self.lock:
            self.apps = self._dedupe(lnk + store)
            self.built = time.time()
        try:
            CACHE.write_text(json.dumps(self.apps), encoding="utf-8")
        except OSError:
            pass
        log.info("App index: %d apps", len(self.apps))

    @staticmethod
    def _dedupe(apps: list[dict]) -> list[dict]:
        seen, out = set(), []
        for a in apps:
            k = a["name"].lower()
            if k not in seen:
                seen.add(k)
                out.append(a)
        return out

    # ── matching ──
    def match(self, query: str) -> tuple[dict | None, int]:
        q = norm(query)
        if not q:
            return None, 0
        q = ALIASES.get(q, q)
        with self.lock:
            apps = list(self.apps)
        best, best_score = None, 0
        qt = q.split()
        for a in apps:
            n = norm(a["name"])
            if not n:
                continue
            if n == q:
                score = 100
            elif n.startswith(q + " ") or n.endswith(" " + q):
                score = 92 - min(len(n) - len(q), 20) // 4
            elif all(t in n.split() for t in qt):
                score = 84 - min(len(n) - len(q), 30) // 5
            elif q in n:
                score = 72 - min(len(n) - len(q), 30) // 5
            else:
                score = int(difflib.SequenceMatcher(None, q, n).ratio() * 70)
            if a["kind"] == "appid" and score == 100:
                score = 101   # Store/registered entry beats a shortcut of the same name
            if score > best_score:
                best, best_score = a, score
        return best, best_score

    def names(self) -> list[str]:
        with self.lock:
            return [a["name"] for a in self.apps]


INDEX: AppIndex | None = None


def index() -> AppIndex:
    global INDEX
    if INDEX is None:
        INDEX = AppIndex()
    return INDEX


def _launch(entry: dict) -> None:
    if entry["kind"] == "appid":
        subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{entry['target']}"])
    else:
        os.startfile(entry["target"])  # noqa: S606 (a Start-menu shortcut)


def _running_window(name: str):
    """A visible top-level window belonging to an app with this name (by title or process name)."""
    if not IS_WIN:
        return None
    try:
        from . import desktop
        import psutil
        q = norm(name)
        key = q.split()[0] if q else ""
        wins = desktop.list_windows()
        for w in wins:
            if q and q in norm(w["title"]):
                return w
        if not key:
            return None
        import ctypes
        pid = ctypes.c_ulong()
        for w in wins:
            ctypes.windll.user32.GetWindowThreadProcessId(w["hwnd"], ctypes.byref(pid))
            try:
                pname = psutil.Process(pid.value).name().lower()
            except Exception:
                continue
            if pname.startswith(key.replace(" ", "")):
                return w
    except Exception as e:
        log.debug("running check failed: %s", e)
    return None


def _focus(w: dict) -> None:
    from . import desktop
    desktop.focus_window(w["title"])


def looks_like_url(s: str) -> bool:
    return bool(re.match(r"^(https?://)?[\w-]+(\.[\w-]+)+(/\S*)?$", s.strip()))


def open_any(query: str, prefer_web: bool = False, strict: bool = False) -> str:
    """Open an app (or bring it to the front), a website, or a known site. Returns a short sentence.

    strict: return "" instead of a "couldn't find" message (the caller will try something else)."""
    raw = query.strip().strip(".!?")
    q = norm(raw)
    if not q:
        return "Open what?"
    if looks_like_url(raw):
        url = raw if raw.lower().startswith("http") else "https://" + raw
        webbrowser.open(url)
        return f"Opening {raw}."
    site = SITES.get(q) or SITES.get(ALIASES.get(q, ""))
    if prefer_web and site:
        webbrowser.open(site)
        return f"Opening {raw} in your browser."
    if not IS_WIN:
        if site:
            webbrowser.open(site)
            return f"Opening {raw} in your browser."
        return "" if strict else f"I can only open apps on Windows; '{raw}' isn't a site I know."
    w = _running_window(ALIASES.get(q, q))
    if w and not site:
        _focus(w)
        return f"{raw.title() if raw.islower() else raw} is already open; I've brought it to the front."
    entry, score = index().match(q)
    if entry and score >= 70:
        if w:
            _focus(w)
            return f"{entry['name']} is already open; I've brought it to the front."
        _launch(entry)
        return f"Opening {entry['name']}."
    builtin = BUILTIN.get(ALIASES.get(q, q))
    if builtin:
        os.startfile(builtin)  # noqa: S606
        return f"Opening {raw}."
    if site:
        webbrowser.open(site)
        return f"{raw.title()} isn't installed as an app, so I've opened it in your browser."
    if entry and score >= 55 and not strict:
        _launch(entry)
        return f"Opening {entry['name']} (closest match to '{raw}')."
    if " " not in raw:
        try:
            os.startfile(raw)  # App Paths: chrome, excel, winword…
            return f"Opening {raw}."
        except OSError:
            pass
    if strict:
        return ""
    close = difflib.get_close_matches(raw, index().names(), n=3, cutoff=0.4)
    return f"I couldn't find an app called '{raw}'." + (f" Did you mean {', '.join(close)}?" if close else "")


def close_app(query: str) -> str:
    if not IS_WIN:
        return "Closing apps only works on Windows."
    import ctypes
    from . import desktop
    q = norm(ALIASES.get(norm(query), query))
    w = _running_window(q)
    if not w:
        return ""
    hwnds = [x["hwnd"] for x in desktop.list_windows() if q in norm(x["title"])] or [w["hwnd"]]
    for h in hwnds:
        ctypes.windll.user32.PostMessageW(h, 0x0010, 0, 0)   # WM_CLOSE: the app may still ask to save
    return f"Closed {query}."
