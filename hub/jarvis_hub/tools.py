"""Desktop tools exposed to OpenJarvis over MCP. Risky ones ask you first (safety.py rules)."""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Callable

from . import desktop, safety
from .tools_life import build_life_tools

log = logging.getLogger("jarvis.tools")


@dataclass
class Tool:
    name: str
    description: str
    properties: dict
    required: list
    fn: Callable[[dict], str]
    activity: Callable[[dict], str] | None = None

    def schema(self) -> dict:
        return {"name": self.name, "description": self.description,
                "inputSchema": {"type": "object", "properties": self.properties, "required": self.required}}


S = {"type": "string"}
N = {"type": "number"}
I = {"type": "integer"}
B = {"type": "boolean"}


def _enum(*values: str) -> dict:
    return {"type": "string", "enum": list(values)}


def build_tools(hub) -> list[Tool]:
    def approve(question: str) -> str | None:
        """None if approved, else a message explaining why nothing happened."""
        ok, by = hub.confirm.ask(question)
        if ok:
            return None
        if by == "timeout":
            return "No answer from the user in time, so I did NOT do it. Tell them and ask if they still want it."
        return "The user declined, so I did NOT do it."

    def locked_note() -> str:
        return " (Note: the PC is locked, so the screen can't be seen or controlled.)" if desktop.is_locked() else ""

    # ── seeing ──
    def read_screen(a):
        return desktop.read_screen(int(a.get("max_items", 120))) + locked_note()

    def look_at_screen(a):
        if desktop.is_locked():
            return "The PC is locked; the screen is not visible."
        title = desktop.active_window_title()
        desc = hub.vision.ask(desktop.screen_jpeg(), a.get("question", ""))
        return f"Active window: {title}\n{desc}"

    # ── acting ──
    def click_element(a):
        el = desktop.element(int(a["element"]))
        label = f'{el["type"]} "{el["name"]}"'
        if safety.control_is_risky(el["name"]):
            if (msg := approve(f'click {label} in "{desktop.active_window_title()[:60]}"')):
                return msg
        desktop.click(el["x"], el["y"], a.get("button", "left"), bool(a.get("double", False)))
        return f"Clicked {label}. Call read_screen to see the result."

    def click_at(a):
        x, y = int(a["x"]), int(a["y"])
        label = desktop.label_at(x, y)
        if safety.control_is_risky(label):
            if (msg := approve(f'click "{label}" at ({x},{y})')):
                return msg
        desktop.click(x, y, a.get("button", "left"), bool(a.get("double", False)))
        return f"Clicked at ({x},{y}){' on ' + label if label else ''}."

    def type_text(a):
        text = a["text"]
        if a.get("element"):
            el = desktop.element(int(a["element"]))
            desktop.click(el["x"], el["y"])
        desktop.type_text(text)
        if a.get("press_enter"):
            title = desktop.active_window_title()
            if safety.window_is_messaging(title):
                if (msg := approve(f'send this in "{title[:50]}": "{text[:150]}"')):
                    return "Typed the text but did not press Enter. " + msg
            desktop.press("enter")
            return "Typed and pressed Enter."
        return "Typed."

    def press_keys(a):
        keys = a["keys"]
        norm = safety.normalize_keys(keys)
        title = desktop.active_window_title()
        if safety.hotkey_is_risky(norm):
            if (msg := approve(f'press {keys} in "{title[:60]}"')):
                return msg
        elif norm == "enter" and safety.window_is_messaging(title):
            if (msg := approve(f'press Enter in "{title[:60]}" (this may send a message)')):
                return msg
        desktop.press(keys)
        return f"Pressed {keys}."

    def scroll(a):
        desktop.scroll(int(a.get("amount", -5)))
        return "Scrolled."

    # ── windows & apps ──
    def list_windows(_a):
        wins = desktop.list_windows()
        return "\n".join(f"- {w['title']}{' (minimized)' if w['minimized'] else ''}" for w in wins) or "No windows."

    careful = hub.s["safety"].get("autonomy", "balanced") == "careful"

    def window_action(a):
        action = a["action"]
        if action == "focus":
            return desktop.focus_window(a["window"])
        if action == "close" and careful:
            if (msg := approve(f'close the window "{a["window"]}"')):
                return msg
        return desktop.window_action(a["window"], action)

    def open_file(a):
        path = desktop.expand(a["path"])
        if path.suffix.lower() in safety.EXECUTABLE_EXT:
            if (msg := approve(f"run the program {path}")):
                return msg
        return desktop.open_path(str(path))

    # ── files ──
    def write_text_file(a):
        path = desktop.expand(a["path"])
        if not path.is_absolute():
            path = desktop.jarvis_notes_dir() / path
        append = bool(a.get("append", False))
        in_notes = desktop.jarvis_notes_dir() in path.parents
        if not in_notes or (path.exists() and not append):
            verb = "append to" if append else "overwrite" if path.exists() else "create"
            if (msg := approve(f"{verb} the file {path}")):
                return msg
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a" if append else "w", encoding="utf-8") as f:
            f.write(a["content"])
        return f"Saved {path}"

    def run_powershell(a):
        cmd = a["command"]
        if not (safety.powershell_read_only(cmd) and not careful):
            if (msg := approve(f"run this PowerShell command: {cmd[:300]}")):
                return msg
        return desktop.run_powershell(cmd)

    # ── system ──
    def media_control(a):
        from . import controls, media
        action = a["action"]
        if action == "set_volume":
            return controls.set_volume(float(a.get("level", 50)))
        if action in ("volume_up", "volume_down"):
            return controls.change_volume(2 * int(a.get("steps", 5)) * (1 if action == "volume_up" else -1))
        if action == "mute":
            return controls.set_mute(True)
        if action == "now_playing":
            n = media.now_playing()
            return (f"{'Playing' if n.get('playing') else 'Paused'}: {n.get('title')} by {n.get('artist')} "
                    f"({n.get('app')})") if n and n.get("title") else "Nothing is playing."
        return media.control({"play_pause": "toggle"}.get(action, action))

    def play_music(a):
        from . import media
        return media.play(hub, a.get("query", ""), a.get("service", ""))

    def web_answer(a):
        ans, src = hub.research.quick(a["query"])
        return ans + ("\nSources: " + "; ".join(s_["url"] for s_ in src[:4] if s_.get("url")) if src else "")

    def deep_research(a):
        it = hub.research.start(a["task"], kind="research", source="tool")
        who = {"claude": "Claude", "codex": "ChatGPT", "builtin": "Jarvis's own web search"}.get(it["engine"], "")
        return (f"Started research job {it['id']} with {who}. It runs in the background (a minute or two) and the user "
                "will be told when the report is ready. Tell the user that, briefly.")

    def hand_to_claude(a):
        if not hub.research.engines()["claude"]:
            return "Claude Code isn't installed on this PC, so do it yourself with your own tools."
        it = hub.research.start(a["task"], kind="agent", source="tool")
        return f"Handed to Claude (job {it['id']}). Tell the user briefly; they'll be told when it's done."

    def quiet_mode(a):
        on = bool(a.get("on", True))
        hub.set_quiet(on, float(a.get("hours", 4)))
        return "Quiet mode on." if on else "Quiet mode off."

    def power_action(a):
        action = a["action"]
        if action == "lock":
            return desktop.lock_pc()
        if (msg := approve(f"{action.replace('_', ' ')} the PC")):
            return msg
        return desktop.power(action)

    def clipboard(a):
        if a["action"] == "read":
            return desktop.clipboard_get() or "(clipboard is empty)"
        desktop.clipboard_set(a.get("text", ""))
        return "Copied to the clipboard."

    # ── you ──
    def presence_status(_a):
        p = hub.presence
        return (f"At the PC: {p.describe()}. Phone connected: "
                f"{'yes' if hub.gateway and hub.gateway.client_count() else 'no'}.")

    def notify_phone(a):
        if not (hub.gateway and hub.gateway.client_count()):
            return "The phone app isn't connected right now."
        hub.broadcast({"type": "notify", "title": a.get("title") or "Jarvis", "text": a["message"]})
        return "Sent to the phone."

    def reminder(a):
        action = a["action"]
        if action == "list":
            return hub.reminders.describe()
        if action == "cancel":
            return "Cancelled." if hub.reminders.cancel(a.get("id", "")) else "No reminder with that id."
        item = hub.reminders.add(a.get("message", "Reminder"), a.get("minutes"), a.get("at"), a.get("do", ""))
        return (f"Reminder {item['id']} set for {time.strftime('%a %d %b %H:%M', time.localtime(item['due']))}"
                + (f"; then I'll {item['do']}." if item.get("do") else "."))

    def advisor_mode(a):
        return hub.advisor.set(bool(a["enabled"]), a.get("interval_minutes"))

    def request_user_approval(a):
        return "approved" if approve(a["question"]) is None else "declined"

    T = Tool
    tools = [
        T("read_screen", "List the clickable/typeable elements of the window in front, numbered. "
          "Use before click_element/type_text; numbers change after every action.",
          {"max_items": I}, [], read_screen),
        T("look_at_screen", "Look at the screen and describe it, or answer a question about it "
          "(text, images, layout, errors). Use when the user asks about what's on screen or for advice.",
          {"question": S}, [], look_at_screen),
        T("click_element", "Click an element number from read_screen.",
          {"element": I, "double": B, "button": _enum("left", "right")}, ["element"], click_element,
          lambda a: f"Clicking element {a.get('element')}"),
        T("click_at", "Click at screen pixel coordinates (only when read_screen has no suitable element).",
          {"x": I, "y": I, "double": B, "button": _enum("left", "right")}, ["x", "y"], click_at,
          lambda a: f"Clicking at {a.get('x')},{a.get('y')}"),
        T("type_text", "Type text into the focused field, or into an element number first. "
          "press_enter=true submits (asks first in messaging apps).",
          {"text": S, "element": I, "press_enter": B}, ["text"], type_text,
          lambda a: f"Typing: {a.get('text', '')[:40]}"),
        T("press_keys", "Press a key or shortcut, e.g. 'enter', 'ctrl+s', 'alt+tab', 'win+d'.",
          {"keys": S}, ["keys"], press_keys, lambda a: f"Pressing {a.get('keys')}"),
        T("scroll", "Scroll the window under the mouse; negative = down.", {"amount": I}, [], scroll),
        T("list_windows", "List open windows.", {}, [], list_windows),
        T("window_action", "Focus, minimize, maximize, restore or close a window by (part of) its title.",
          {"window": S, "action": _enum("focus", "minimize", "maximize", "restore", "close")},
          ["window", "action"], window_action, lambda a: f"{a.get('action', '').capitalize()} {a.get('window')}"),
        T("open_app", "Open an installed app (or bring it to the front if it's open), or a well-known site by name "
          "(e.g. 'Spotify', 'Word', 'Chrome', 'WhatsApp', 'Hotstar', 'YouTube').",
          {"name": S}, ["name"], lambda a: desktop.open_app(a["name"]), lambda a: f"Opening {a.get('name')}"),
        T("play_music", "Play a song, artist, album, playlist or mood (e.g. 'Anirudh Ravichander', 'lofi for "
          "studying', 'Blinding Lights'). Empty query = resume / their favourites. service: spotify (default), "
          "youtube, youtube music.", {"query": S, "service": _enum("spotify", "youtube", "youtube music")}, [],
          play_music, lambda a: f"Playing {a.get('query') or 'music'}"),
        T("web_answer", "Look something up on the web NOW and get a short, current answer with sources (scores, "
          "fixtures, news, prices, dates, facts, 'who/what/when/where' questions). Use this for any question "
          "about the real world that may have changed. Fast (a few seconds).", {"query": S}, ["query"], web_answer,
          lambda a: f"Searching: {a.get('query', '')[:60]}"),
        T("deep_research", "Start a thorough background research job that produces a report with sources "
          "(opportunities, careers, shopping comparisons, trip plans, universities, 'find me the best…'). "
          "Use for open-ended or multi-part questions instead of answering from memory.",
          {"task": S}, ["task"], deep_research, lambda a: f"Researching: {a.get('task', '')[:60]}"),
        T("hand_to_claude", "Hand a long multi-step task on the PC (many clicks/steps across apps and websites) to "
          "Claude, which carries it out with Jarvis's tools in the background.", {"task": S}, ["task"],
          hand_to_claude, lambda a: "Handing to Claude"),
        T("quiet_mode", "Turn quiet mode on (no chatter, no suggestions, no follow-up listening) or off.",
          {"on": B, "hours": N}, ["on"], quiet_mode),
        T("open_url", "Open a web address in the user's browser.", {"url": S}, ["url"],
          lambda a: desktop.open_url(a["url"]), lambda a: f"Opening {a.get('url')}"),
        T("browser_search", "Search in the user's browser and show the results on screen.",
          {"query": S, "site": _enum(*desktop.SEARCH_URLS)}, ["query"],
          lambda a: desktop.browser_search(a["query"], a.get("site", "google")),
          lambda a: f"Searching {a.get('site', 'google')} for {a.get('query')}"),
        T("open_file", "Open a file or folder with its default app. Paths may use ~, Desktop, Documents, Downloads.",
          {"path": S}, ["path"], open_file, lambda a: f"Opening {a.get('path')}"),
        T("list_folder", "List a folder's contents.", {"path": S}, ["path"],
          lambda a: desktop.list_dir(a["path"])),
        T("read_text_file", "Read a text file (txt, md, csv, json, code…).", {"path": S}, ["path"],
          lambda a: desktop.read_text(a["path"])),
        T("find_files", "Find files/folders whose name contains the query.",
          {"query": S, "folder": S}, ["query"], lambda a: desktop.find_files(a["query"], a.get("folder", "~"))),
        T("write_text_file", "Save text to a file. Relative paths go to Documents/Jarvis (free); "
          "anything else asks the user first.", {"path": S, "content": S, "append": B},
          ["path", "content"], write_text_file, lambda a: f"Saving {a.get('path')}"),
        T("run_powershell", "Run a PowerShell command and return its output (always asks the user first).",
          {"command": S}, ["command"], run_powershell, lambda a: "Running a PowerShell command"),
        T("system_status", "Time, CPU, memory, disk, battery, uptime and heaviest apps.", {}, [],
          lambda a: desktop.system_status()),
        T("media_control", "Control whatever is playing (exactly: pause really pauses) and the volume.",
          {"action": _enum("play", "pause", "next", "previous", "now_playing", "mute", "volume_up", "volume_down",
                           "set_volume"), "steps": I, "level": I}, ["action"], media_control),
        T("power_action", "Lock the PC, or sleep/restart/shut down/sign out (those ask first).",
          {"action": _enum("lock", "sleep", "restart", "shutdown", "sign_out")}, ["action"], power_action,
          lambda a: f"Power: {a.get('action')}"),
        T("clipboard", "Read or set the clipboard.", {"action": _enum("read", "write"), "text": S},
          ["action"], clipboard),
        T("save_screenshot", "Save a screenshot to Pictures/Jarvis and return its path.", {}, [],
          lambda a: f"Saved {desktop.save_screenshot()}"),
        T("presence_status", "Whether the user is at the PC (or away/locked) and whether the phone is connected.",
          {}, [], presence_status),
        T("notify_phone", "Send a notification to the user's phone.", {"message": S, "title": S},
          ["message"], notify_phone),
        T("reminder", "Set (minutes from now, or at='18:30'/'7pm'/'2026-12-18T10:30'), list or cancel reminders. "
          "Optional 'do': an instruction to carry out at that time (e.g. 'open hotstar.com', 'play lofi on "
          "Spotify'). Delivered by voice at the PC, or to the phone if the user is away.",
          {"action": _enum("set", "list", "cancel"), "message": S, "minutes": N, "at": S, "do": S, "id": S},
          ["action"], reminder),
        T("advisor_mode", "Turn on/off watching the screen and offering occasional tips.",
          {"enabled": B, "interval_minutes": N}, ["enabled"], advisor_mode),
        *build_life_tools(hub, Tool, approve),
        T("request_user_approval", "Ask the user yes/no ONLY before something irreversible or outward-facing that "
          "isn't already protected (posting, buying, deleting, submitting forms). Never for safe actions like "
          "opening, playing, searching, adding reminders or calendar events. Returns approved/declined.",
          {"question": S}, ["question"], request_user_approval),
    ]
    if not careful:   # risky tools ask by themselves; the AI shouldn't add extra "shall I?" prompts
        tools = [t for t in tools if t.name != "request_user_approval"]
    return tools
