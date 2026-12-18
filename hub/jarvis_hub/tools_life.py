"""Tools for your life outside the screen: preferences, calendar, inbox & email, news, search, routines."""
from __future__ import annotations

import time

from . import desktop
from .agenda import fmt
from .profile import CATEGORIES
from .search import ENGINES, open_deep_search

S, N, I, B = {"type": "string"}, {"type": "number"}, {"type": "integer"}, {"type": "boolean"}


def _enum(*v):
    return {"type": "string", "enum": list(v)}


def build_life_tools(hub, Tool, approve) -> list:
    # ── profile ──
    def remember(a):
        f = hub.profile.add(a.get("category", "other"), a["text"], source="told")
        return f"Remembered ({f['category']}): {f['text']}"

    def forget(a):
        n = hub.profile.forget_matching(a["query"])
        return f"Forgot {n} item(s)." if n else "Nothing matched."

    # ── calendar ──
    def cal_add(a):
        e = hub.agenda.add(a["title"], a["start"], a.get("end"), bool(a.get("all_day", False)),
                           a.get("location", ""), a.get("notes", ""), int(a.get("remind_minutes", 15)))
        return f"Added '{e['title']}' {fmt(e['start'], bool(e['all_day']))} (id {e['id']})."

    # ── inbox & mail ──
    def check_inbox(a):
        return hub.inbox.digest(float(a.get("hours", 12)))

    def read_message(a):
        r = hub.db.one("SELECT * FROM inbox WHERE id=?", (a["id"],))
        if not r:
            return "No message with that id."
        hub.inbox.set_status(r["id"], "read")
        if r["kind"] == "mail" and hub.mail.configured():
            m = hub.mail.read(int(r["ref"]))
            return f"From: {m['from']}\nSubject: {m['subject']}\nDate: {m['date']}\n\n{m['text']}"
        return f"{r['app']} · {r['sender']}\n{r['title']}\n{r['text']}"

    def search_email(a):
        if not hub.mail.configured():
            return "Email isn't connected yet. The user can add it in Command Center > Settings > Email."
        res = hub.mail.search(a["query"])
        return "\n".join(f"uid {m['uid']}: {m['date'][:16]} {m['from']} - {m['subject']}" for m in res) or "No matches."

    def send_email(a):
        if not hub.mail.configured():
            return "Email isn't connected yet. The user can add it in Command Center > Settings > Email."
        preview = a["body"][:300].replace("\n", " ")
        if (msg := approve(f"send an email to {a['to']} with subject \"{a['subject']}\": \"{preview}\"")):
            return msg
        return hub.mail.send(a["to"], a["subject"], a["body"])

    def reply_email(a):
        r = hub.db.one("SELECT * FROM inbox WHERE id=? AND kind='mail'", (a["id"],))
        if not r or not hub.mail.configured():
            return "I can only reply to emails from the inbox (by id) when email is connected."
        m = hub.mail.read(int(r["ref"]))
        subject = m["subject"] if m["subject"].lower().startswith("re:") else f"Re: {m['subject']}"
        if (msg := approve(f"reply to {m['reply_to']} (\"{subject}\"): \"{a['body'][:300]}\"")):
            return msg
        return hub.mail.send(m["reply_to"], subject, a["body"], m["message_id"])

    # ── routines ──
    def routine_create(a):
        trig = {"type": a["trigger"]}
        if a["trigger"] == "time":
            trig.update(time=a.get("time", "08:00"), days=a.get("days") or None)
        if a["trigger"] == "app_open":
            trig["app"] = a.get("app", "")
        r = hub.routines.create(a["name"], trig, a["action"])
        return f"Routine '{r['name']}' created: {r['when']}."

    def quiet(a):
        minutes = float(a.get("minutes", 60))
        hub.db.put("quiet_until", time.time() + minutes * 60 if minutes > 0 else 0)
        hub.broadcast({"type": "settings_changed"})
        return f"Focus mode on for {int(minutes)} minutes: no suggestions unless it's important." if minutes > 0 \
            else "Focus mode off."

    def insights(_a):
        ins = hub.activity.insights()
        today = ", ".join(f"{k} {v} min" for k, v in sorted(ins["today"].items(), key=lambda x: -x[1])) or "nothing yet"
        return (f"Today: {today}. Current focus streak: {ins['focus_streak']} min. "
                f"Top apps: {', '.join(a['app'] + ' ' + str(a['minutes']) + 'm' for a in ins['apps'][:5])}. "
                f"Now playing: {ins['now_playing'] or 'nothing'}.")

    # ── laptop controls ──
    from . import controls

    def sound(a):
        act = a["action"]
        if act == "status":
            s = controls.sound_state()
            return f"Volume {s['volume']}%{' (muted)' if s['muted'] else ''}, playing through {s['output']}."
        if act == "set_volume":
            return controls.set_volume(float(a.get("level", 50)))
        if act in ("up", "down"):
            return controls.change_volume(float(a.get("level", 10)) * (1 if act == "up" else -1))
        if act in ("mute", "unmute"):
            return controls.set_mute(act == "mute")
        if act == "list_outputs":
            return "\n".join(f"- {d['name']}{' (current)' if d['default'] else ''}" for d in controls.outputs()) \
                or "No outputs found."
        if act == "set_output":
            return controls.set_output(a.get("device", ""))
        return "Unknown sound action."

    def open_website(a):
        q = a["site"].strip()
        sites = hub.db.settings().get("sites") or []
        hit = next((x for x in sites if x["name"].lower() == q.lower()), None) or \
            next((x for x in sites if q.lower() in x["name"].lower()), None)
        if hit:
            return desktop.open_url(hit["url"])
        if "." in q and " " not in q:
            return desktop.open_url(q)
        return desktop.browser_search(q)

    T = Tool
    return [
        T("sound", "Laptop sound: status, set_volume (level 0-100), up/down (by level), mute, unmute, "
          "list_outputs, set_output (device name, e.g. 'headphones', 'speakers', a Bluetooth headset).",
          {"action": _enum("status", "set_volume", "up", "down", "mute", "unmute", "list_outputs", "set_output"),
           "level": N, "device": S}, ["action"], sound, lambda a: f"Sound: {a.get('action')}"),
        T("bluetooth", "Bluetooth: status, on, off, list paired devices, connect or disconnect a device by name.",
          {"action": _enum("status", "on", "off", "list", "connect", "disconnect"), "device": S}, ["action"],
          lambda a: controls.bluetooth(a["action"], a.get("device", "")), lambda a: f"Bluetooth: {a.get('action')}"),
        T("wifi", "Wi-Fi: status, on or off.", {"action": _enum("status", "on", "off")}, ["action"],
          lambda a: controls.wifi(a["action"]), lambda a: f"Wi-Fi: {a.get('action')}"),
        T("brightness", "Get or set the laptop screen brightness (level 0-100; omit to read).", {"level": N}, [],
          lambda a: controls.brightness(a.get("level"))),
        T("open_website", "Open one of the user's saved sites by name (Gmail, WhatsApp Web, YouTube, Amazon, their "
          "college portal…), any web address, or search for it. Uses the browser where they're already signed in.",
          {"site": S}, ["site"], open_website, lambda a: f"Opening {a.get('site')}"),
        T("remember_preference", "Save something durable about the user (likes, dislikes, goals, people, "
          "routines, plans) so future help is tailored. Use whenever they share a preference.",
          {"category": _enum(*CATEGORIES), "text": S}, ["text"], remember),
        T("forget_preference", "Delete saved facts about the user that contain the given words.", {"query": S},
          ["query"], forget),
        T("get_profile", "Everything saved about the user's preferences.", {}, [], lambda a: hub.profile.digest(4000)
          or "Nothing saved yet."),
        T("calendar_add", "Add an event to the user's calendar. start/end as ISO local time "
          "(e.g. 2026-12-18T15:00); all_day for date-only events. Reminds before it starts.",
          {"title": S, "start": S, "end": S, "all_day": B, "location": S, "notes": S, "remind_minutes": I},
          ["title", "start"], cal_add, lambda a: f"Adding to calendar: {a.get('title')}"),
        T("calendar_list", "List upcoming events (Jarvis + phone calendar).", {"days": N}, [],
          lambda a: hub.agenda.describe(float(a.get("days", 7)))),
        T("calendar_delete", "Delete a Jarvis calendar event by id.", {"id": S}, ["id"],
          lambda a: "Deleted." if hub.agenda.delete(a["id"]) else "No such event."),
        T("check_inbox", "Summary of recent phone notifications, chats and emails, important ones first (with ids).",
          {"hours": N}, [], check_inbox),
        T("read_message", "Read a full message/notification/email from the inbox by id.", {"id": S}, ["id"],
          read_message),
        T("search_email", "Search the user's email by sender or subject.", {"query": S}, ["query"], search_email),
        T("send_email", "Send an email (asks the user first).", {"to": S, "subject": S, "body": S},
          ["to", "subject", "body"], send_email, lambda a: f"Preparing email to {a.get('to')}"),
        T("reply_email", "Reply to an email from the inbox by its inbox id (asks the user first).",
          {"id": S, "body": S}, ["id", "body"], reply_email),
        T("news", "Latest headlines for a topic ('top', 'world', 'technology', 'cricket', 'AI', a company…) "
          "in the user's region.", {"topic": S}, [], lambda a: hub.news.describe(a.get("topic") or "top")),
        T("weather", "Current weather and forecast (user's city by default).", {"place": S}, [],
          lambda a: hub.news.weather_text() if not a.get("place") else str(hub.news.weather(a["place"]))),
        T("deep_search", "Open Claude, ChatGPT, Perplexity or Google in the user's browser with a complete, "
          "well-written prompt, ONLY when the user asks to see it there. For research Jarvis should do itself, "
          "use deep_research.",
          {"query": S, "engine": _enum(*ENGINES)}, ["query"],
          lambda a: open_deep_search(a["query"], a.get("engine") or hub.db.settings()["deep_search_engine"]),
          lambda a: f"Opening {a.get('engine', 'Claude')} for deep search"),
        T("briefing", "Get the data for a morning/evening briefing (weather, calendar, important messages, "
          "headlines, reminders). Read it and brief the user conversationally.",
          {"kind": _enum("morning", "evening")}, [], lambda a: hub.suggestions.briefing_data(a.get("kind", "morning"))),
        T("suggestions", "List current personalised suggestions, or generate fresh ones now.",
          {"action": _enum("list", "generate")}, [],
          lambda a: "\n".join(f"- [{s['category']}] {s['title']}: {s['body']}" for s in (
              hub.suggestions.generate(3) if a.get("action") == "generate" else hub.suggestions.list(8)))
          or "No suggestions right now."),
        T("set_proactivity", "How often Jarvis offers suggestions on its own.",
          {"level": _enum("off", "gentle", "balanced", "proactive")}, ["level"],
          lambda a: f"Proactivity set to {hub.db.update_settings({'proactivity': a['level']})['proactivity']}."),
        T("focus_mode", "Pause non-urgent suggestions for some minutes (0 to turn off).", {"minutes": N}, [], quiet),
        T("activity_insights", "How the user has spent time on the PC today (study, coding, music, video…).",
          {}, [], insights),
        T("routine_create", "Create an automation. trigger: time (with time 'HH:MM' and optional days "
          "['mon',…]), arrive, leave, app_open (with app name) or startup. action: plain-language instruction.",
          {"name": S, "trigger": _enum("time", "arrive", "leave", "app_open", "startup"), "time": S,
           "days": {"type": "array", "items": S}, "app": S, "action": S}, ["name", "trigger", "action"],
          routine_create),
        T("routine_list", "List automations with ids.", {}, [], lambda a: hub.routines.describe()),
        T("routine_toggle", "Turn an automation on or off.", {"id": S, "enabled": B}, ["id", "enabled"],
          lambda a: "Done." if hub.routines.update(a["id"], enabled=bool(a["enabled"])) else "No such routine."),
        T("routine_delete", "Delete an automation by id.", {"id": S}, ["id"],
          lambda a: "Deleted." if hub.routines.delete(a["id"]) else "No such routine."),
    ]
