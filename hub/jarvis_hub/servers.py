"""Two small web servers:

* MCP tool server on 127.0.0.1 - OpenJarvis connects here to use the desktop tools.
* Phone gateway on the LAN     - the Android app talks to Jarvis here (token protected).
"""
from __future__ import annotations

import asyncio
import html as htmlmod
import hmac
import ipaddress
import json
import logging
import pathlib
import secrets
import socket
import threading
import time

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse, Response
from starlette.concurrency import run_in_threadpool

log = logging.getLogger("jarvis.servers")
PROTOCOL_VERSION = "2025-06-18"


def _bearer_ok(header: str | None, token: str) -> bool:
    return bool(header) and hmac.compare_digest(header.encode(), f"Bearer {token}".encode())


def _is_loopback(host: str | None) -> bool:
    try:
        return ipaddress.ip_address(host or "").is_loopback
    except ValueError:
        return host == "testclient"


# ───────────────────────────── MCP (Streamable HTTP, JSON responses) ─────────────────────────────

def create_mcp_app(hub, tools: list, token: str) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    by_name = {t.name: t for t in tools}
    session_id = secrets.token_hex(16)

    def handle(msg: dict) -> dict | None:
        mid, method, params = msg.get("id"), msg.get("method", ""), msg.get("params") or {}
        if mid is None:  # notification (e.g. notifications/initialized)
            return None
        if method == "initialize":
            result = {"protocolVersion": params.get("protocolVersion") or PROTOCOL_VERSION,
                      "capabilities": {"tools": {"listChanged": False}},
                      "serverInfo": {"name": "jarvis-desktop", "version": "1.0.0"},
                      "instructions": "Windows desktop control for Jarvis: see, click, type, open apps, "
                                      "manage windows/files, presence, reminders, phone notifications."}
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": [t.schema() for t in tools]}
        elif method == "tools/call":
            name, args = params.get("name", ""), params.get("arguments") or {}
            tool = by_name.get(name)
            if not tool:
                return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": f"Unknown tool {name}"}}
            try:
                if tool.activity:
                    hub.activity_note(tool.activity(args))
                text, is_error = str(tool.fn(args)), False
            except Exception as e:
                log.exception("tool %s failed", name)
                text, is_error = f"{type(e).__name__}: {e}", True
            log.info("tool %s -> %s", name, text[:160].replace("\n", " | "))
            result = {"content": [{"type": "text", "text": text}], "isError": is_error}
        else:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Method not found: {method}"}}
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    @app.post("/mcp")
    async def mcp(request: Request):
        if not _is_loopback(request.client.host if request.client else None):
            return Response(status_code=403)
        if not _bearer_ok(request.headers.get("authorization"), token):
            return Response(status_code=401)
        try:
            body = await request.json()
        except json.JSONDecodeError:
            return JSONResponse({"jsonrpc": "2.0", "id": None,
                                 "error": {"code": -32700, "message": "Parse error"}}, status_code=400)
        headers = {"Mcp-Session-Id": session_id}
        if isinstance(body, list):
            out = [r for r in [await run_in_threadpool(handle, m) for m in body] if r is not None]
            return JSONResponse(out, headers=headers) if out else Response(status_code=202, headers=headers)
        resp = await run_in_threadpool(handle, body)
        if resp is None:
            return Response(status_code=202, headers=headers)
        return JSONResponse(resp, headers=headers)

    @app.get("/mcp")
    async def mcp_get():
        return Response(status_code=405)  # no server-initiated stream

    @app.delete("/mcp")
    async def mcp_delete():
        return Response(status_code=200)

    return app


# ───────────────────────────── Phone gateway ─────────────────────────────

def lan_addresses() -> list[str]:
    """LAN first, then Tailscale (100.64/10), for the pairing code."""
    import psutil
    lan, tail = [], []
    for addrs in psutil.net_if_addrs().values():
        for a in addrs:
            if a.family != socket.AF_INET:
                continue
            ip = ipaddress.ip_address(a.address)
            if ip.is_loopback or ip.is_link_local:
                continue
            if ip in ipaddress.ip_network("100.64.0.0/10"):
                tail.append(a.address)
            elif ip.is_private:
                lan.append(a.address)
    return lan + tail


LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]"}


class Gateway:
    def __init__(self, hub, token: str):
        self.hub = hub
        self.token = token
        self.loop: asyncio.AbstractEventLoop | None = None
        self.clients: dict[WebSocket, dict] = {}
        self.recent: list[dict] = []
        self._lock = threading.Lock()

    def client_count(self) -> int:
        return len(self.clients)

    def phone_count(self) -> int:
        return sum(1 for c in self.clients.values() if c.get("kind") == "phone")

    def broadcast(self, msg: dict) -> None:
        if msg.get("type") == "transcript":
            with self._lock:
                self.recent = (self.recent + [msg])[-30:]
        if not self.loop:
            return
        for c in list(self.clients.values()):
            self.loop.call_soon_threadsafe(c["q"].put_nowait, msg)

    def pairing_payload(self) -> dict:
        return {"v": 2, "name": self.hub.s["persona"]["name"], "hosts": lan_addresses(),
                "port": int(self.hub.s["gateway"]["port"]), "token": self.token}

    def _auth(self, header: str | None, query_token: str | None = None) -> bool:
        if _bearer_ok(header, self.token):
            return True
        return bool(query_token) and hmac.compare_digest(query_token.encode(), self.token.encode())

    @staticmethod
    def _local_page_ok(request) -> bool:
        """Pages that embed the token: only for this PC, and only under a local host name (no DNS rebinding)."""
        host = (request.headers.get("host") or "").rsplit(":", 1)[0].lower()
        client = request.client.host if request.client else None
        return _is_loopback(client) and (host in LOCAL_HOSTS or client == "testclient")

    def create_app(self) -> FastAPI:
        app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
        hub = self.hub
        from .api import build_router
        app.include_router(build_router(self))

        @app.get("/favicon.ico")
        async def favicon():
            svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><circle cx="16" cy="16" r="13" '
                   'fill="#05080d" stroke="#38d6ff" stroke-width="3"/><circle cx="16" cy="16" r="5" fill="#9fefff"/></svg>')
            return Response(svg, media_type="image/svg+xml")

        @app.get("/api/health")
        async def health():
            return {"ok": True, "app": "jarvis-hub", "version": 2}

        @app.get("/", response_class=HTMLResponse)
        async def dashboard(request: Request):
            # On this PC the page comes with the token built in. Anywhere else (your phone's browser) it comes
            # without it: the page then uses the token from the pairing link, and every API call checks it.
            return HTMLResponse(self.dashboard_html(with_token=self._local_page_ok(request)),
                                headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})

        @app.get("/spotify/callback", response_class=HTMLResponse)
        async def spotify_callback(request: Request, code: str = "", state: str = "", error: str = ""):
            if error:
                msg, ok = f"Spotify said: {error}", False
            else:
                try:
                    await run_in_threadpool(hub.spotify.finish, code, state)
                    msg, ok = "Spotify is connected. Jarvis can now play anything for you.", True
                    hub.broadcast({"type": "settings_changed"})
                except Exception as e:
                    msg, ok = f"Couldn't connect Spotify: {e}", False
            return HTMLResponse(f"""<!doctype html><meta charset="utf-8"><title>Jarvis · Spotify</title><body
style="background:#05080d;color:#cfe9ff;font-family:Segoe UI,sans-serif;display:grid;place-items:center;height:90vh">
<div style="text-align:center"><div style="font-size:48px;color:{'#4dffd2' if ok else '#ff4d6a'}">{'✓' if ok else '!'}</div>
<h2 style="font-weight:400">{htmlmod.escape(msg)}</h2><p>You can close this tab.</p></div></body>""")

        @app.websocket("/ws")
        async def ws_endpoint(ws: WebSocket):
            if not self._auth(ws.headers.get("authorization"), ws.query_params.get("token")):
                await ws.close(code=1008)
                return
            await ws.accept()
            kind = ws.query_params.get("client", "phone")
            if kind == "phone":
                try:
                    from . import settings as _settings
                    (_settings.RUNTIME / ".paired_once").touch()
                except OSError:
                    pass
            q: asyncio.Queue = asyncio.Queue()
            self.clients[ws] = {"q": q, "kind": kind}
            log.info("%s connected (%d client(s))", kind.capitalize(), len(self.clients))
            q.put_nowait({"type": "status", "name": hub.s["persona"]["name"], "ready": hub.ready.is_set(),
                          "present": hub.presence.present, "locked": hub.presence.locked})
            with self._lock:
                q.put_nowait({"type": "history", "items": list(self.recent)})
            for c in hub.confirm.open_items():
                q.put_nowait(c)
            if kind == "phone":
                self.broadcast({"type": "phone", "connected": True})

            async def writer():
                while True:
                    await ws.send_json(await q.get())

            wtask = asyncio.create_task(writer())
            try:
                while True:
                    msg = await ws.receive_json()
                    t = msg.get("type")
                    if t == "ask" and (msg.get("text") or "").strip():
                        asyncio.create_task(self._ask(q, msg.get("id", ""), msg["text"],
                                                      "phone" if kind == "phone" else "dashboard"))
                    elif t == "confirm_reply":
                        hub.confirm.resolve(str(msg.get("id")), bool(msg.get("approve")), kind)
                    elif t == "phone_notification":
                        await run_in_threadpool(hub.inbox.add_phone, msg.get("item") or {})
                    elif t == "phone_notifications":
                        for item in (msg.get("items") or [])[:100]:
                            await run_in_threadpool(hub.inbox.add_phone, item)
                    elif t == "phone_calendar":
                        await run_in_threadpool(hub.agenda.sync_phone, msg.get("events") or [])
                    elif t == "ping":
                        q.put_nowait({"type": "pong"})
            except (WebSocketDisconnect, RuntimeError):
                pass
            except Exception:
                log.exception("socket error")
            finally:
                wtask.cancel()
                self.clients.pop(ws, None)
                log.info("%s disconnected (%d client(s))", kind.capitalize(), len(self.clients))
                if kind == "phone":
                    self.broadcast({"type": "phone", "connected": self.phone_count() > 0})

        @app.post("/api/voice")
        async def voice(request: Request):
            """Phone sends a WAV recording; we transcribe on the PC and answer."""
            if not self._auth(request.headers.get("authorization")):
                return Response(status_code=401)
            wav = await request.body()
            if len(wav) > 8_000_000:
                return Response(status_code=413)
            try:
                text = await run_in_threadpool(hub.engine.transcribe, wav, hub.s["voice"]["language"])
            except Exception as e:
                log.warning("phone transcription failed: %s", e)
                return JSONResponse({"transcript": "", "reply": "", "error": "transcription failed"}, 502)
            if not text.strip():
                return {"transcript": "", "reply": ""}
            reply = await run_in_threadpool(hub.conversation.ask, text, "phone")
            return {"transcript": text, "reply": reply}

        @app.post("/api/tts")
        async def tts(request: Request):
            if not self._auth(request.headers.get("authorization")):
                return Response(status_code=401)
            body = await request.json()
            wav = await run_in_threadpool(hub.tts_wav, str(body.get("text", ""))[:4000])
            if not wav:
                return Response(status_code=503)
            return Response(content=wav, media_type="audio/wav")

        @app.get("/app.apk")
        async def apk():
            """The phone app, so a phone on the same Wi-Fi can install it by scanning the pairing page."""
            f = pathlib.Path(__file__).resolve().parent.parent / "downloads" / "jarvis.apk"
            if not f.exists():
                return Response("The phone app hasn't been added to this PC yet.", status_code=404)
            return Response(f.read_bytes(), media_type="application/vnd.android.package-archive",
                            headers={"Content-Disposition": 'attachment; filename="Jarvis.apk"'})

        @app.get("/pair", response_class=HTMLResponse)
        async def pair(request: Request):
            if not self._local_page_ok(request):
                return Response(status_code=403)
            return HTMLResponse(self.pair_html())

        return app

    async def _ask(self, q: asyncio.Queue, mid: str, text: str, source: str) -> None:
        q.put_nowait({"type": "thinking", "id": mid})
        reply = await run_in_threadpool(self.hub.conversation.ask, text, source)
        q.put_nowait({"type": "reply", "id": mid, "text": reply})

    def dashboard_html(self, with_token: bool = True) -> str:
        page = (pathlib.Path(__file__).parent / "web" / "dashboard.html").read_text(encoding="utf-8")
        boot = json.dumps({"token": self.token if with_token else "", "name": self.hub.s["persona"]["name"],
                           "address": self.hub.address, "port": int(self.hub.s["gateway"]["port"]),
                           "remote": not with_token})
        return page.replace("/*__JARVIS_BOOT__*/null", boot, 1)

    def pair_html(self) -> str:
        import qrcode
        import qrcode.image.svg

        def qr(data: str) -> str:
            return qrcode.make(data, image_factory=qrcode.image.svg.SvgPathImage, box_size=10).to_string(
                encoding="unicode")
        payload = json.dumps(self.pairing_payload(), separators=(",", ":"))
        hosts = self.pairing_payload()["hosts"]
        port = self.hub.s["gateway"]["port"]
        apk = pathlib.Path(__file__).resolve().parent.parent / "downloads" / "jarvis.apk"
        step1 = (f"""<div class="step"><h2>1 · Install the app</h2><p>Scan with your phone's camera and open the link.
<br>Android may ask to allow installs from your browser: allow it.</p><div class="qr">{qr(f"http://{hosts[0]}:{port}/app.apk")}</div>
<p class="small">http://{hosts[0]}:{port}/app.apk</p></div>""" if apk.exists() and hosts else
                 """<div class="step"><h2>1 · Install the app</h2><p>The app file isn't on this PC yet.</p></div>""")
        ts = [h for h in hosts if h.startswith("100.")]
        web_host = (ts or hosts or ["127.0.0.1"])[0]
        step3 = f"""<div class="step"><h2>Or · Use it in the browser</h2><p>No app needed: scan to open the Command Center
on your phone. {'This uses Tailscale, so it works from anywhere.' if ts else 'Works on the same Wi-Fi; install Tailscale on both devices to use it from anywhere.'}</p>
<div class="qr">{qr(f"http://{web_host}:{port}/#token={self.token}")}</div><p class="small">Then use your browser's
"Add to Home screen".</p></div>"""
        return f"""<!doctype html><html><head><meta charset="utf-8"><title>Pair your phone with Jarvis</title>
<style>body{{background:#05080d;color:#cfe9ff;font-family:Segoe UI,system-ui,sans-serif;display:flex;flex-direction:column;
align-items:center;padding:28px}}h1{{font-weight:300;letter-spacing:.3em;color:#5fd3ff}}h2{{font-weight:500;color:#5fd3ff}}
.steps{{display:flex;gap:28px;flex-wrap:wrap;justify-content:center}}.step{{background:#0d1620;border:1px solid #1c3446;
border-radius:16px;padding:20px;max-width:360px;text-align:center}}.qr{{background:#fff;padding:14px;border-radius:12px;
display:inline-block}}.qr svg{{width:260px;height:260px}}.small{{font-size:12px;color:#7f9db3}}code{{color:#9fe6ff}}</style>
</head><body><h1>J.A.R.V.I.S.</h1><p>Your phone must be on the same Wi-Fi as this PC (or on Tailscale).</p><div class="steps">{step1}
<div class="step"><h2>2 · Pair</h2><p>Open the Jarvis app and tap <b>Scan pairing code</b>.</p><div class="qr">{qr(payload)}</div>
<p class="small">PC: <code>{", ".join(hosts) or "no network found"}</code> · port <code>{port}</code><br>Keep this code private: it lets a phone
control this PC. Revoke with <code>start-jarvis.bat reset-token</code>.</p></div>{step3}</div></body></html>"""


def run_servers(hub, tools, gateway: Gateway, started: threading.Event) -> None:
    """Run both uvicorn servers on one asyncio loop (call from a background thread)."""
    import uvicorn
    g = hub.s["gateway"]
    use_mcp = True   # local-only tool server: OpenJarvis and Claude Code operate the PC through it
    mcp_cfg = uvicorn.Config(create_mcp_app(hub, tools, hub.secrets["mcp_token"]), host="127.0.0.1",
                             port=int(g["mcp_port"]), log_level="warning", lifespan="off", log_config=None)
    gw_cfg = uvicorn.Config(gateway.create_app(), host=g["host"], port=int(g["port"]), log_level="warning",
                            ws_ping_interval=20, ws_ping_timeout=20, log_config=None)
    servers = [uvicorn.Server(gw_cfg)] + ([uvicorn.Server(mcp_cfg)] if use_mcp else [])
    for s in servers:
        s.install_signal_handlers = lambda: None  # main thread owns Ctrl+C

    async def main():
        gateway.loop = asyncio.get_running_loop()
        tasks = [asyncio.create_task(s.serve()) for s in servers]
        t0 = time.time()
        while not servers[0].started:          # the Command Center/phone server must start
            if tasks[0].done():
                break
            await asyncio.sleep(0.05)
        while len(servers) > 1 and not servers[1].started and not tasks[1].done() and time.time() - t0 < 5:
            await asyncio.sleep(0.05)
        if len(servers) > 1 and not servers[1].started:
            log.warning("Local tool server (port %s) didn't start; Claude hand-offs won't be able to use the PC.",
                        g["mcp_port"])
        started.set()
        await asyncio.gather(*tasks, return_exceptions=True)

    asyncio.run(main())
