"""REST API for the Command Center (PC) and the phone app. Every route needs the pairing token."""
from __future__ import annotations

import logging
import os
import time

from fastapi import APIRouter, Depends, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from . import mail as mailmod
from . import settings as settings_mod
from .search import ENGINES, deep_link, open_deep_search

log = logging.getLogger("jarvis.api")


def build_router(gateway) -> APIRouter:
    hub = gateway.hub

    def auth(request: Request):
        if not gateway._auth(request.headers.get("authorization"), request.query_params.get("token")):
            raise HTTPException(401)

    r = APIRouter(prefix="/api", dependencies=[Depends(auth)])

    # ── overview ──
    @r.get("/state")
    def state():
        v = hub.voice
        return {
            "name": hub.s["persona"]["name"], "address": hub.address, "ready": hub.ready.is_set(),
            "present": hub.presence.present, "locked": hub.presence.locked, "presence": hub.presence.describe(),
            "voice": {"enabled": bool(v), "phrase": v.wake.phrase if v else "", "hotkey": hub.s["voice"]["hotkey"]},
            "phone_connected": gateway.phone_count() > 0, "settings": public_settings(),
            "ui": hub.db.get("ui", {}), "quiet": hub.suggestions.quiet(), "quiet_mode": hub.is_quiet(),
            "quiet_until": hub.db.get("quiet_until", 0), "mail_error": hub.db.get("mail_error", ""),
            "onboarded": hub.db.settings().get("onboarded", False),
            "brain": {"mode": hub.engine.mode, "provider": getattr(hub.engine, "provider", ""),
                      "model": getattr(hub.engine, "_model", "") or hub.s["brain"].get("model", ""),
                      "error": getattr(hub.engine, "last_error", ""),
                      "has_key": bool(getattr(hub.engine, "key", lambda: "x")())},
            "vision": hub.vision.backend,
        }

    def public_settings():
        s = hub.db.settings()
        s["mail"] = {k: v for k, v in s["mail"].items()}
        s["mail"]["has_password"] = bool(s["mail"].get("address")) and bool(
            mailmod.load_password(s["mail"]["address"], hub.db))
        return s

    @r.get("/system")
    def system():
        import psutil
        b = psutil.sensors_battery() if hasattr(psutil, "sensors_battery") else None
        d = psutil.disk_usage(os.path.expanduser("~"))
        return {"cpu": psutil.cpu_percent(interval=None), "ram": psutil.virtual_memory().percent,
                "disk_free_gb": round(d.free / 1e9), "disk_pct": d.percent,
                "battery": round(b.percent) if b else None, "plugged": bool(b.power_plugged) if b else None,
                "uptime_h": round((time.time() - psutil.boot_time()) / 3600, 1)}

    @r.get("/transcript")
    def transcript(limit: int = 60):
        return hub.conversation.recent_log()[-limit:]

    # ── talk ──
    @r.post("/ask")
    async def ask(body: dict):
        text = str(body.get("text", "")).strip()
        source = body.get("source") if body.get("source") in ("dashboard", "search", "phone") else "dashboard"
        return {"reply": await run_in_threadpool(hub.conversation.ask, text, source)}

    @r.post("/talk")
    def talk():
        if not hub.voice:
            raise HTTPException(409, "Microphone is not available on the PC.")
        hub.voice.push_to_talk()
        return {"ok": True}

    @r.post("/new-conversation")
    def new_conversation():
        hub.conversation.reset()
        return {"ok": True}

    # ── settings + ui ──
    @r.get("/settings")
    def get_settings():
        return public_settings()

    @r.patch("/settings")
    def patch_settings(body: dict):
        body.pop("onboarded", None)
        if isinstance(body.get("mail"), dict):
            body["mail"].pop("has_password", None)
        hub.db.update_settings(body)
        hub.broadcast({"type": "settings_changed"})
        return public_settings()

    @r.post("/settings/mail")
    async def set_mail(body: dict):
        addr = str(body.get("address", "")).strip()
        if not addr:
            hub.db.update_settings({"mail": {"enabled": False}})
            return {"ok": True, "message": "Email disconnected."}
        preset = mailmod.preset_for(addr) or ("", 993, "", 465)
        cfg = {"enabled": True, "address": addr, "imap_host": body.get("imap_host") or preset[0],
               "imap_port": int(body.get("imap_port") or preset[1]), "smtp_host": body.get("smtp_host") or preset[2],
               "smtp_port": int(body.get("smtp_port") or preset[3])}
        if not cfg["imap_host"]:
            raise HTTPException(400, "Unknown provider: please enter the IMAP and SMTP servers.")
        if body.get("password"):
            mailmod.save_password(addr, str(body["password"]), hub.db)
        hub.db.update_settings({"mail": cfg})
        hub.db.put("mail_last_uid", None)
        try:
            msg = await run_in_threadpool(hub.mail.test)
            hub.inbox.wake.set()
            return {"ok": True, "message": msg}
        except Exception as e:
            hub.db.update_settings({"mail": {"enabled": False}})
            return {"ok": False, "message": f"Couldn't sign in: {e}. Use an app password, not your normal one."}

    @r.post("/settings/brain")
    async def set_brain(body: dict):
        """Change AI provider/model/key from the Command Center. Keys are stored in runtime/secrets.json."""
        import json as _json

        from .engine import PROVIDERS
        from .settings import RUNTIME, set_value
        key_for = str(body.get("key_for") or "")
        if key_for:   # just add/replace a backup key; keep the main brain as it is
            if key_for not in PROVIDERS or not PROVIDERS[key_for]["key"]:
                raise HTTPException(400, "Unknown provider")
            val = str(body.get("api_key") or "").strip()
            if val:
                hub.secrets[PROVIDERS[key_for]["key"]] = val
            else:
                hub.secrets.pop(PROVIDERS[key_for]["key"], None)
            (RUNTIME / "secrets.json").write_text(_json.dumps(hub.secrets, indent=2))
            hub.reload_engine()
            return {"ok": True, "message": f"{key_for.capitalize()} key {'saved' if val else 'removed'}."}
        provider = str(body.get("provider") or hub.s["brain"].get("provider", "gemini"))
        if provider not in PROVIDERS:
            raise HTTPException(400, "Unknown provider")
        if body.get("api_key"):
            name = PROVIDERS[provider]["key"]
            hub.secrets[name] = str(body["api_key"]).strip()
            (RUNTIME / "secrets.json").write_text(_json.dumps(hub.secrets, indent=2))
        for k in ("provider", "model"):
            if k in body:
                v = provider if k == "provider" else str(body.get("model") or "")
                hub.s["brain"][k] = v
                set_value("brain", k, v)
        hub.s["brain"]["mode"] = "lite"
        set_value("brain", "mode", "lite")
        hub.reload_engine()
        ok = await run_in_threadpool(hub.engine.healthy)
        return {"ok": ok, "message": "Brain connected." if ok else (hub.engine.last_error or "Couldn't connect."),
                "provider": provider, "model": getattr(hub.engine, "_model", "")}

    @r.get("/ui")
    def get_ui():
        return hub.db.get("ui", {})

    @r.put("/ui")
    def put_ui(body: dict):
        hub.db.put("ui", body)
        return {"ok": True}

    @r.post("/focus")
    def focus(body: dict):
        minutes = float(body.get("minutes", 60))
        hub.db.put("quiet_until", time.time() + minutes * 60 if minutes > 0 else 0)
        hub.broadcast({"type": "settings_changed"})
        return {"quiet_until": hub.db.get("quiet_until", 0)}

    # ── profile ──
    @r.get("/profile")
    def profile():
        return {"facts": hub.profile.all(), "onboarding": hub.profile.onboarding(),
                "important_people": hub.db.settings().get("important_people", [])}

    @r.post("/profile/facts")
    def add_fact(body: dict):
        return hub.profile.add(str(body.get("category", "other")), str(body["text"]), source="told")

    @r.patch("/profile/facts/{fid}")
    def edit_fact(fid: str, body: dict):
        f = hub.profile.update(fid, body.get("text"), body.get("category"), body.get("pinned"))
        if not f:
            raise HTTPException(404)
        return f

    @r.delete("/profile/facts/{fid}")
    def del_fact(fid: str):
        return {"ok": hub.profile.delete(fid)}

    @r.post("/profile/onboarding")
    def onboarding(body: dict):
        return {"saved": hub.profile.save_onboarding(body.get("answers") or {})}

    @r.post("/profile/learn")
    async def learn_now():
        return {"added": await run_in_threadpool(hub.learner.learn_once)}

    # ── suggestions ──
    @r.get("/suggestions")
    def suggestions():
        return hub.suggestions.list()

    @r.post("/suggestions/generate")
    async def generate():
        return await run_in_threadpool(hub.suggestions.generate, 3)

    @r.post("/suggestions/{sid}")
    def suggestion_feedback(sid: str, body: dict):
        return {"message": hub.suggestions.feedback(sid, str(body.get("action", "dismiss")))}

    @r.post("/briefing")
    async def briefing(body: dict):
        kind = body.get("kind", "morning")
        return {"text": await run_in_threadpool(hub.suggestions.briefing, kind, bool(body.get("speak", True)))}

    # ── agenda ──
    @r.get("/agenda")
    def agenda(days: float = 14):
        return hub.agenda.upcoming(days, 200)

    @r.post("/agenda")
    def agenda_add(body: dict):
        try:
            return hub.agenda.add(body["title"], body["start"], body.get("end"), bool(body.get("all_day")),
                                  body.get("location", ""), body.get("notes", ""), int(body.get("remind_minutes", 15)))
        except (KeyError, ValueError) as e:
            raise HTTPException(400, f"Bad event: {e}")

    @r.delete("/agenda/{eid}")
    def agenda_del(eid: str):
        return {"ok": hub.agenda.delete(eid)}

    @r.get("/reminders")
    def reminders():
        return hub.reminders.items

    # ── inbox ──
    @r.get("/inbox")
    def inbox(hours: float = 48, importance: str = ""):
        return hub.inbox.items(hours, importance)

    @r.post("/inbox/{iid}")
    def inbox_status(iid: str, body: dict):
        ok = hub.inbox.set_status(iid, str(body.get("status", "read")))
        hub.broadcast({"type": "inbox_changed"})
        return {"ok": ok}

    # ── news, weather, search ──
    @r.get("/news")
    async def news(topic: str = "top", limit: int = 12):
        return await run_in_threadpool(hub.news.headlines, topic, limit)

    @r.get("/news/foryou")
    async def news_foryou():
        return await run_in_threadpool(hub.news.for_you, 5)

    @r.get("/weather")
    async def weather():
        return await run_in_threadpool(hub.news.weather)

    @r.post("/search")
    async def search(body: dict):
        """The search box: quick answer with sources, or a research report for big questions."""
        q = str(body.get("q", "")).strip()
        if not q:
            raise HTTPException(400)
        mode = str(body.get("mode", "auto"))
        links = {e: deep_link(q, e) for e in ENGINES}
        from .router import route
        r = route(hub, q) if mode == "auto" else None
        if mode == "deep" or (r and r.kind in ("deep", "agent")):
            it = hub.research.start(q, kind="research", source="search")
            return {"answer": "", "job": it, "links": links}
        if r and r.kind == "done":
            return {"answer": r.reply, "links": links}
        answer, sources = await run_in_threadpool(hub.research.quick, q)
        return {"answer": answer, "sources": sources, "links": links}

    # ── research reports ──
    @r.get("/reports")
    def reports():
        return {"items": hub.research.list(), "engines": hub.research.engines(),
                "preferred": hub.research.preferred()}

    @r.get("/reports/{rid}")
    def report(rid: str):
        it = hub.research.get(rid)
        if not it:
            raise HTTPException(404)
        return it

    @r.delete("/reports/{rid}")
    def report_del(rid: str):
        return {"ok": hub.research.delete(rid)}

    @r.post("/reports/{rid}/cancel")
    def report_cancel(rid: str):
        return {"ok": hub.research.cancel(rid)}

    @r.post("/research")
    def research_start(body: dict):
        task = str(body.get("task", "")).strip()
        if not task:
            raise HTTPException(400)
        kind = "agent" if body.get("kind") == "agent" else "research"
        return hub.research.start(task, kind=kind, source="dashboard", engine=str(body.get("engine", "") or ""))

    # ── music & media ──
    @r.get("/media")
    def media_state():
        from . import media
        n = media.now_playing() or {}
        return {"now": n, "spotify": {"connected": hub.spotify.connected(), "client_id": bool(hub.spotify.client_id),
                                      "redirect_uri": hub.spotify.redirect_uri(),
                                      "installed": media.spotify_installed()}}

    @r.post("/media")
    def media_action(body: dict):
        from . import media
        if body.get("query") is not None or body.get("action") == "play_query":
            return {"message": media.play(hub, str(body.get("query", "")), str(body.get("service", "")))}
        act = str(body.get("action", "toggle"))
        return {"message": media.control(act).replace("NOTHING", "Nothing to resume.")}

    @r.post("/spotify")
    def spotify_setup(body: dict):
        from .settings import RUNTIME  # noqa: F401
        if body.get("disconnect"):
            hub.spotify.disconnect()
            return {"ok": True, "message": "Spotify disconnected."}
        if body.get("client_id"):
            cid = str(body["client_id"]).strip()
            if not (20 <= len(cid) <= 64 and cid.isalnum()):
                raise HTTPException(400, "That doesn't look like a Spotify Client ID (32 letters and numbers).")
            hub.secrets["SPOTIFY_CLIENT_ID"] = cid
            hub.spotify._save()
        try:
            return {"ok": True, "auth_url": hub.spotify.auth_url()}
        except RuntimeError as e:
            raise HTTPException(400, str(e))

    # ── quiet mode & brains ──
    @r.post("/quiet")
    def quiet(body: dict):
        hub.set_quiet(bool(body.get("on", True)), float(body.get("hours", 4)))
        return {"on": hub.is_quiet(), "until": hub.quiet_until}

    @r.get("/brains")
    def brains():
        eng = hub.engine
        return {"providers": eng.status() if hasattr(eng, "status") else [],
                "last_used": getattr(eng, "last_provider", ""), "research": hub.research.engines(),
                "research_preferred": hub.research.preferred(),
                "keys": {k: bool(hub.secrets.get(v) or os.environ.get(v)) for k, v in (
                    ("gemini", "GEMINI_API_KEY"), ("groq", "GROQ_API_KEY"), ("anthropic", "ANTHROPIC_API_KEY"),
                    ("openai", "OPENAI_API_KEY"), ("openrouter", "OPENROUTER_API_KEY"))}}

    @r.post("/search/open")
    def search_open(body: dict):
        return {"message": open_deep_search(str(body.get("q", "")), str(body.get("engine", "claude")))}

    # ── insights ──
    @r.get("/insights")
    def insights(days: int = 7):
        return hub.activity.insights(days)

    # ── routines ──
    @r.get("/routines")
    def routines():
        return hub.routines.list()

    @r.post("/routines")
    def routine_add(body: dict):
        try:
            return hub.routines.create(body["name"], body["trigger"], body["action"], bool(body.get("enabled", True)))
        except (KeyError, ValueError) as e:
            raise HTTPException(400, str(e))

    @r.patch("/routines/{rid}")
    def routine_edit(rid: str, body: dict):
        try:
            res = hub.routines.update(rid, **{k: v for k, v in body.items()
                                              if k in ("name", "enabled", "trigger", "action")})
        except ValueError as e:
            raise HTTPException(400, str(e))
        if not res:
            raise HTTPException(404)
        return res

    @r.delete("/routines/{rid}")
    def routine_del(rid: str):
        return {"ok": hub.routines.delete(rid)}

    @r.post("/routines/{rid}/run")
    def routine_run(rid: str):
        return {"message": hub.routines.run_now(rid)}

    # ── laptop controls ──
    @r.get("/controls")
    async def controls_state():
        from . import controls
        return await run_in_threadpool(controls.state)

    @r.post("/controls")
    async def controls_action(body: dict):
        from . import controls, desktop
        act, val = str(body.get("action", "")), body.get("value")
        fns = {
            "volume": lambda: controls.set_volume(float(val)),
            "mute": lambda: controls.set_mute(bool(val)),
            "output": lambda: controls.set_output(str(val)),
            "bluetooth": lambda: controls.bluetooth("on" if val else "off"),
            "bt_connect": lambda: controls.bluetooth("connect", str(val)),
            "bt_disconnect": lambda: controls.bluetooth("disconnect", str(val)),
            "wifi": lambda: controls.wifi("on" if val else "off"),
            "brightness": lambda: controls.brightness(float(val)),
            "lock": desktop.lock_pc,
            "media": lambda: __import__("jarvis_hub.media", fromlist=["control"]).control(
                {"play_pause": "toggle"}.get(str(val), str(val))),
            "open_app": lambda: desktop.open_app(str(val)),
            "open_url": lambda: desktop.open_url(str(val)),
        }
        if act not in fns:
            raise HTTPException(400, "Unknown control")
        try:
            return {"message": await run_in_threadpool(fns[act])}
        except Exception as e:
            return {"message": f"Couldn't do that: {e}", "error": True}

    # ── connections ──
    @r.get("/connections")
    def connections():
        s = hub.db.settings()
        eng = hub.engine
        return {
            "brain": {"mode": eng.mode, "provider": getattr(eng, "provider", ""), "ready": hub.ready.is_set(),
                      "model": getattr(eng, "_model", ""), "error": getattr(eng, "last_error", "")},
            "email": {"enabled": s["mail"].get("enabled", False), "address": s["mail"].get("address", ""),
                      "error": hub.db.get("mail_error", "")},
            "phone": {"connected": gateway.phone_count() > 0,
                      "paired_once": (settings_mod.RUNTIME / ".paired_once").exists(),
                      "notifications_last": hub.db.get("phone_notif_last", 0),
                      "calendar_last": hub.db.get("phone_calendar_last", 0)},
            "sites": s.get("sites", []),
            "deep_search_engine": s.get("deep_search_engine", "claude"),
            "voice": {"enabled": bool(hub.voice), "phrase": hub.voice.wake.phrase if hub.voice else "",
                      "stt": hub.s["voice"].get("stt"), "tts": hub.s["voice"].get("tts")},
        }

    @r.put("/sites")
    def put_sites(body: dict):
        sites = [{"name": str(x.get("name", ""))[:40], "url": str(x.get("url", ""))[:300]}
                 for x in (body.get("sites") or []) if x.get("name") and x.get("url")]
        hub.db.update_settings({"sites": sites})
        return {"sites": sites}

    # ── phone ──
    @r.get("/today")
    async def today():
        w = await run_in_threadpool(hub.news.weather)
        return {"agenda": hub.agenda.upcoming(1.5, 20), "important": hub.inbox.items(24, "high")[:10],
                "suggestions": hub.suggestions.list(8), "weather": w, "presence": hub.presence.describe()}

    @r.post("/phone/notifications")
    def phone_notifications(body: dict):
        n = sum(1 for item in (body.get("items") or [])[:100] if hub.inbox.add_phone(item))
        return {"accepted": n}

    @r.post("/phone/calendar")
    def phone_calendar(body: dict):
        return {"synced": hub.agenda.sync_phone(body.get("events") or [])}

    return r
