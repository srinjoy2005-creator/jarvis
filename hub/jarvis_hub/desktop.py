"""Windows eyes and hands: screen, UI Automation, mouse/keyboard, apps, windows, presence.

All UI work runs on one dedicated thread (UI Automation is COM and thread-bound).
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes
import difflib
import io
import json
import logging
import os
import pathlib
import subprocess
import sys
import threading
import time
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote_plus

IS_WIN = sys.platform == "win32"
log = logging.getLogger("jarvis.desktop")

if IS_WIN:  # physical pixels everywhere (screenshots, UIA rectangles, mouse) must agree
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _ui_thread_init() -> None:
    if IS_WIN:
        import uiautomation as auto
        threading.current_thread()._uia_init = auto.UIAutomationInitializerInThread()  # keep alive


_UI = ThreadPoolExecutor(max_workers=1, thread_name_prefix="jarvis-ui", initializer=_ui_thread_init)


def on_ui_thread(fn, *args, **kwargs):
    """Run fn on the UI thread and wait for the result."""
    return _UI.submit(fn, *args, **kwargs).result(timeout=55)


def _need_windows() -> None:
    if not IS_WIN:
        raise RuntimeError("This action needs Windows.")


# ───────────────────────────── presence ─────────────────────────────

def idle_seconds() -> float:
    if not IS_WIN:
        return 0.0

    class LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]

    li = LASTINPUTINFO()
    li.cbSize = ctypes.sizeof(li)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(li)):
        return 0.0
    now = ctypes.windll.kernel32.GetTickCount() & 0xFFFFFFFF
    return ((now - li.dwTime) & 0xFFFFFFFF) / 1000.0


def is_locked() -> bool:
    """True when the Windows lock screen is up."""
    if not IS_WIN:
        return False
    user32 = ctypes.windll.user32
    hdesk = user32.OpenInputDesktop(0, False, 0x0100)  # DESKTOP_SWITCHDESKTOP
    if not hdesk:
        return True
    try:
        return not user32.SwitchDesktop(hdesk)
    finally:
        user32.CloseDesktop(hdesk)


def active_window_title() -> str:
    if not IS_WIN:
        return ""
    u = ctypes.windll.user32
    h = u.GetForegroundWindow()
    n = u.GetWindowTextLengthW(h)
    buf = ctypes.create_unicode_buffer(n + 1)
    u.GetWindowTextW(h, buf, n + 1)
    return buf.value


def foreground_fullscreen() -> bool:
    """True while a full-screen app (video, game, presentation) is in front."""
    if not IS_WIN:
        return False
    try:
        u = ctypes.windll.user32
        h = u.GetForegroundWindow()
        if not h or h in (u.GetDesktopWindow(), u.GetShellWindow()):
            return False
        cls = ctypes.create_unicode_buffer(64)
        u.GetClassNameW(h, cls, 64)
        if cls.value in ("WorkerW", "Progman"):
            return False
        r = ctypes.wintypes.RECT()
        u.GetWindowRect(h, ctypes.byref(r))
        mon = u.MonitorFromWindow(h, 2)

        class MI(ctypes.Structure):
            _fields_ = [("cbSize", ctypes.c_ulong), ("rcMonitor", ctypes.wintypes.RECT),
                        ("rcWork", ctypes.wintypes.RECT), ("dwFlags", ctypes.c_ulong)]
        mi = MI()
        mi.cbSize = ctypes.sizeof(MI)
        u.GetMonitorInfoW(mon, ctypes.byref(mi))
        m = mi.rcMonitor
        return r.left <= m.left and r.top <= m.top and r.right >= m.right and r.bottom >= m.bottom
    except Exception:
        return False


def list_windows() -> list[dict]:
    if not IS_WIN:
        return []
    u = ctypes.windll.user32
    out: list[dict] = []
    proto = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def cb(hwnd, _):
        if u.IsWindowVisible(hwnd) and not u.GetWindow(hwnd, 4):  # GW_OWNER: skip owned popups
            n = u.GetWindowTextLengthW(hwnd)
            if n:
                buf = ctypes.create_unicode_buffer(n + 1)
                u.GetWindowTextW(hwnd, buf, n + 1)
                title = buf.value.strip()
                if title and title not in ("Program Manager", "Windows Input Experience"):
                    out.append({"hwnd": hwnd, "title": title, "minimized": bool(u.IsIconic(hwnd))})
        return True

    u.EnumWindows(proto(cb), 0)
    return out


def _find_window(title_query: str) -> dict | None:
    wins = list_windows()
    q = title_query.lower().strip()
    hits = [w for w in wins if q in w["title"].lower()]
    if hits:
        return hits[0]
    best = difflib.get_close_matches(q, [w["title"].lower() for w in wins], n=1, cutoff=0.4)
    return next((w for w in wins if best and w["title"].lower() == best[0]), None)


# ───────────────────────────── screen ─────────────────────────────

def grab_screen(max_width: int = 1280):
    """Return (PIL image of the primary monitor, scale) where scale maps image px -> screen px."""
    import mss
    from PIL import Image
    with mss.mss() as s:
        mon = s.monitors[1]
        raw = s.grab(mon)
    img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
    scale = 1.0
    if img.width > max_width:
        scale = img.width / max_width
        img = img.resize((max_width, int(img.height / scale)))
    return img, scale


def screen_jpeg(max_width: int = 1280, quality: int = 70) -> bytes:
    img, _ = grab_screen(max_width)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=quality)
    return buf.getvalue()


def save_screenshot() -> str:
    import mss
    folder = pathlib.Path.home() / "Pictures" / "Jarvis"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / time.strftime("screenshot-%Y%m%d-%H%M%S.png")
    with mss.mss() as s:
        s.shot(mon=1, output=str(path))
    return str(path)


# ───────────────────────── UI Automation elements ─────────────────────────

_INTERACTIVE = {
    "ButtonControl", "EditControl", "HyperlinkControl", "MenuItemControl", "ListItemControl",
    "TabItemControl", "CheckBoxControl", "RadioButtonControl", "ComboBoxControl", "TreeItemControl",
    "SplitButtonControl", "DataItemControl", "MenuBarControl", "DocumentControl", "SliderControl",
}
_elements: dict[int, dict] = {}


def _scan(max_items: int, budget: float) -> tuple[str, list[dict]]:
    _need_windows()
    import uiautomation as auto
    root = auto.GetForegroundControl()
    title = root.Name if root else ""
    items: list[dict] = []
    deadline = time.time() + budget
    if root:
        for ctrl, _depth in auto.WalkControl(root, includeTop=False, maxDepth=40):
            if time.time() > deadline or len(items) >= max_items:
                break
            try:
                ctype = ctrl.ControlTypeName
                if ctype not in _INTERACTIVE:
                    continue
                name = (ctrl.Name or "").strip()
                if not name and ctype not in ("EditControl", "DocumentControl", "ComboBoxControl"):
                    continue
                if ctrl.IsOffscreen:
                    continue
                r = ctrl.BoundingRectangle
                if r.width() < 3 or r.height() < 3:
                    continue
                value = ""
                if ctype == "EditControl":
                    try:
                        value = (ctrl.GetValuePattern().Value or "")[:60]
                    except Exception:
                        pass
                items.append({"type": ctype.replace("Control", ""), "name": name[:80], "value": value,
                              "x": r.xcenter(), "y": r.ycenter(), "enabled": bool(ctrl.IsEnabled)})
            except Exception:
                continue
    return title, items


def read_screen(max_items: int = 120) -> str:
    title, items = on_ui_thread(_scan, max_items, 4.0)
    _elements.clear()
    lines = [f"Active window: {title or active_window_title() or '(none)'}",
             "Elements (use the number with click_element / type_text):"]
    for i, it in enumerate(items, 1):
        _elements[i] = it
        extra = f' value="{it["value"]}"' if it["value"] else ""
        dis = " (disabled)" if not it["enabled"] else ""
        lines.append(f'[{i}] {it["type"]} "{it["name"]}"{extra}{dis}')
    if not items:
        lines.append("(no accessible elements found; use look_at_screen and click_at instead)")
    return "\n".join(lines)


def element(i: int) -> dict:
    if i not in _elements:
        raise ValueError(f"Unknown element {i}. Call read_screen first (element numbers change).")
    return _elements[i]


def label_at(x: int, y: int) -> str:
    if not IS_WIN:
        return ""

    def _f():
        import uiautomation as auto
        c = auto.ControlFromPoint(x, y)
        return f"{c.ControlTypeName} {c.Name}" if c else ""
    try:
        return on_ui_thread(_f)
    except Exception:
        return ""


# ───────────────────────────── input ─────────────────────────────

def _pg():
    import pyautogui
    pyautogui.FAILSAFE = True  # slam the mouse into a screen corner to abort
    pyautogui.PAUSE = 0.05
    return pyautogui


def click(x: int, y: int, button: str = "left", double: bool = False) -> None:
    on_ui_thread(lambda: _pg().click(x, y, clicks=2 if double else 1, button=button))


def type_text(text: str) -> None:
    def _f():
        pg = _pg()
        if text.isascii() and len(text) < 400:
            pg.write(text, interval=0.008)
        else:  # unicode or long text: paste, then restore the clipboard
            import pyperclip
            old = None
            try:
                old = pyperclip.paste()
            except Exception:
                pass
            pyperclip.copy(text)
            pg.hotkey("ctrl", "v")
            time.sleep(0.15)
            if old is not None:
                try:
                    pyperclip.copy(old)
                except Exception:
                    pass
    on_ui_thread(_f)


def press(keys: str) -> None:
    parts = [k.strip().lower() for k in keys.split("+") if k.strip()]
    alias = {"win": "winleft", "windows": "winleft", "control": "ctrl", "escape": "esc",
             "return": "enter", "del": "delete", "pgup": "pageup", "pgdn": "pagedown"}
    parts = [alias.get(p, p) for p in parts]
    on_ui_thread(lambda: _pg().hotkey(*parts) if len(parts) > 1 else _pg().press(parts[0]))


def scroll(amount: int) -> None:
    on_ui_thread(lambda: _pg().scroll(int(amount) * 120))


# ───────────────────────────── windows ─────────────────────────────

def focus_window(query: str) -> str:
    _need_windows()
    w = _find_window(query)
    if not w:
        return f"No window matching '{query}'."
    u = ctypes.windll.user32

    def _f():
        if w["minimized"]:
            u.ShowWindow(w["hwnd"], 9)  # SW_RESTORE
        _pg().press("alt")  # lets SetForegroundWindow succeed from a background process
        u.SetForegroundWindow(w["hwnd"])
    on_ui_thread(_f)
    return f"Focused: {w['title']}"


def window_action(query: str, action: str) -> str:
    _need_windows()
    w = _find_window(query)
    if not w:
        return f"No window matching '{query}'."
    u = ctypes.windll.user32
    cmds = {"minimize": 6, "maximize": 3, "restore": 9}
    if action in cmds:
        u.ShowWindow(w["hwnd"], cmds[action])
    elif action == "close":
        u.PostMessageW(w["hwnd"], 0x0010, 0, 0)  # WM_CLOSE: app may still ask to save
    else:
        return f"Unknown action {action}"
    return f"{action.capitalize()}d: {w['title']}"


# ───────────────────────────── apps & web ─────────────────────────────

_start_apps: list[dict] = []
_start_apps_at = 0.0


def _powershell(cmd: str, timeout: int = 30) -> subprocess.CompletedProcess:
    return subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd],
                          capture_output=True, text=True, timeout=timeout,
                          creationflags=0x08000000 if IS_WIN else 0)


def start_apps() -> list[dict]:
    global _start_apps, _start_apps_at
    if IS_WIN and (not _start_apps or time.time() - _start_apps_at > 600):
        r = _powershell("Get-StartApps | Select-Object Name, AppID | ConvertTo-Json -Compress")
        try:
            data = json.loads(r.stdout or "[]")
            _start_apps = data if isinstance(data, list) else [data]
            _start_apps_at = time.time()
        except json.JSONDecodeError:
            pass
    return _start_apps


def open_app(name: str) -> str:
    from .apps import open_any
    return open_any(name)


SEARCH_URLS = {
    "google": "https://www.google.com/search?q={}",
    "youtube": "https://www.youtube.com/results?search_query={}",
    "maps": "https://www.google.com/maps/search/{}",
    "wikipedia": "https://en.wikipedia.org/w/index.php?search={}",
    "amazon": "https://www.amazon.in/s?k={}",
    "github": "https://github.com/search?q={}",
    "news": "https://news.google.com/search?q={}",
}


def open_url(url: str) -> str:
    if not url.lower().startswith(("http://", "https://")):
        url = "https://" + url
    webbrowser.open(url)
    return f"Opened {url}"


def browser_search(query: str, site: str = "google") -> str:
    tpl = SEARCH_URLS.get(site.lower(), SEARCH_URLS["google"])
    webbrowser.open(tpl.format(quote_plus(query)))
    return f"Searching {site} for '{query}'."


def open_path(path: str) -> str:
    _need_windows()
    os.startfile(os.path.expanduser(path))
    return f"Opened {path}"


# ───────────────────────────── files ─────────────────────────────

def expand(path: str) -> pathlib.Path:
    p = path.strip().strip('"')
    known = {"desktop": "Desktop", "documents": "Documents", "downloads": "Downloads",
             "pictures": "Pictures", "music": "Music", "videos": "Videos"}
    if p.lower() in known:
        return pathlib.Path.home() / known[p.lower()]
    return pathlib.Path(os.path.expandvars(os.path.expanduser(p)))


def list_dir(path: str) -> str:
    p = expand(path)
    entries = []
    for e in sorted(p.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower()))[:200]:
        if e.is_dir():
            entries.append(f"{e.name}/")
        else:
            try:
                entries.append(f"{e.name}  ({e.stat().st_size:,} bytes)")
            except OSError:
                entries.append(e.name)
    return f"{p}:\n" + ("\n".join(entries) or "(empty)")


def read_text(path: str, max_chars: int = 15000) -> str:
    p = expand(path)
    with open(p, "r", encoding="utf-8", errors="replace") as f:
        text = f.read(max_chars + 1)
    return text[:max_chars] + ("\n…(truncated)" if len(text) > max_chars else "")


_SKIP_DIRS = {"appdata", "node_modules", ".git", "$recycle.bin", "windows", "program files",
              "program files (x86)", "programdata", ".cache", "venv", ".venv", "__pycache__"}


def find_files(query: str, folder: str = "~", max_results: int = 25, budget: float = 8.0) -> str:
    root = expand(folder)
    q = query.lower()
    hits: list[str] = []
    deadline = time.time() + budget
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d.lower() not in _SKIP_DIRS and not d.startswith(".")]
        for n in filenames + dirnames:
            if q in n.lower():
                hits.append(os.path.join(dirpath, n))
                if len(hits) >= max_results:
                    break
        if len(hits) >= max_results or time.time() > deadline:
            break
    note = "" if time.time() <= deadline else " (search stopped early; try a narrower folder)"
    return ("\n".join(hits) or f"Nothing matching '{query}' under {root}.") + note


def jarvis_notes_dir() -> pathlib.Path:
    d = pathlib.Path.home() / "Documents" / "Jarvis"
    d.mkdir(parents=True, exist_ok=True)
    return d


# ───────────────────────────── system ─────────────────────────────

def system_status() -> str:
    import psutil
    parts = [time.strftime("Time: %A %d %B %Y, %H:%M"),
             f"CPU: {psutil.cpu_percent(interval=0.5):.0f}%",
             f"Memory: {psutil.virtual_memory().percent:.0f}% used"]
    try:
        d = psutil.disk_usage(os.path.expanduser("~"))
        parts.append(f"Disk: {d.free / 1e9:.0f} GB free of {d.total / 1e9:.0f} GB")
    except Exception:
        pass
    b = psutil.sensors_battery() if hasattr(psutil, "sensors_battery") else None
    if b:
        parts.append(f"Battery: {b.percent:.0f}% ({'charging' if b.power_plugged else 'on battery'})")
    up = time.time() - psutil.boot_time()
    parts.append(f"Up: {int(up // 3600)}h {int(up % 3600 // 60)}m")
    top = sorted(psutil.process_iter(["name", "memory_percent"]),
                 key=lambda p: p.info.get("memory_percent") or 0, reverse=True)[:5]
    parts.append("Top memory: " + ", ".join(f"{p.info['name']} {p.info['memory_percent']:.1f}%" for p in top))
    return "\n".join(parts)


def media(action: str, steps: int = 5) -> str:
    keys = {"play_pause": "playpause", "next": "nexttrack", "previous": "prevtrack",
            "mute": "volumemute", "volume_up": "volumeup", "volume_down": "volumedown"}
    if action not in keys:
        return f"Unknown media action {action}"
    n = max(1, min(int(steps), 50)) if action.startswith("volume_") else 1
    on_ui_thread(lambda: _pg().press(keys[action], presses=n, interval=0.02))
    return f"Done: {action}"


def set_volume(percent: int) -> str:
    percent = max(0, min(100, int(percent)))

    def _f():
        pg = _pg()
        pg.press("volumedown", presses=50, interval=0.01)
        pg.press("volumeup", presses=round(percent / 2), interval=0.01)
    on_ui_thread(_f)
    return f"Volume set to about {percent}%."


def lock_pc() -> str:
    _need_windows()
    ctypes.windll.user32.LockWorkStation()
    return "Locked."


def power(action: str) -> str:
    _need_windows()
    cmds = {"sleep": ["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"],
            "restart": ["shutdown", "/r", "/t", "5"],
            "shutdown": ["shutdown", "/s", "/t", "5"],
            "sign_out": ["shutdown", "/l"]}
    subprocess.Popen(cmds[action])
    return f"{action} in a few seconds."


def run_powershell(command: str, timeout: int = 25) -> str:
    _need_windows()
    try:
        r = _powershell(command, timeout=timeout)
    except subprocess.TimeoutExpired:
        return f"Still running after {timeout}s; stopped waiting."
    out = (r.stdout or "") + (r.stderr or "")
    return out[-4000:].strip() or f"(finished, exit code {r.returncode}, no output)"


def clipboard_get() -> str:
    import pyperclip
    return pyperclip.paste()[:5000]


def clipboard_set(text: str) -> None:
    import pyperclip
    pyperclip.copy(text)
