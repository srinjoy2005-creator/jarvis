"""Music & media.

* Exact control of whatever is playing (Spotify, a browser tab, Prime Video…) through Windows' own media
  sessions (GlobalSystemMediaTransportControls): "pause" really pauses instead of toggling, and Jarvis
  knows what's playing. Falls back to the media keys if that API isn't available.
* Spotify: with a one-time "Connect Spotify" (Command Center > Connections) Jarvis searches and starts
  songs, artists and playlists itself on your Spotify app. Without it, it finds the song and opens it in
  Spotify, and checks whether it started.
* YouTube / YouTube Music: finds the video and opens it (it autoplays).
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import os
import re
import secrets
import sys
import threading
import time
import webbrowser
from urllib.parse import quote_plus, urlencode

import httpx

log = logging.getLogger("jarvis.media")
IS_WIN = sys.platform == "win32"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/131.0 Safari/537.36", "Accept-Language": "en-IN,en;q=0.9"}

# ───────────────────────────── Windows media sessions ─────────────────────────────

_PLAYING, _PAUSED = 4, 5


def _run(coro):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    box: dict = {}   # called from inside an event loop: run it on a helper thread instead

    def go():
        try:
            box["v"] = asyncio.run(coro)
        except Exception as e:  # noqa: BLE001
            box["e"] = e
    t = threading.Thread(target=go)
    t.start()
    t.join(15)
    if "e" in box:
        raise box["e"]
    return box.get("v")


def _gsmtc_manager():
    from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as M  # type: ignore
    return M


async def _sessions():
    M = _gsmtc_manager()
    mgr = await M.request_async()
    cur = mgr.get_current_session()
    try:
        all_ = list(mgr.get_sessions())
    except Exception:
        all_ = [cur] if cur else []
    return cur, all_


def _status(s) -> int:
    try:
        return int(s.get_playback_info().playback_status)
    except Exception:
        return 0


async def _info(s) -> dict:
    try:
        p = await s.try_get_media_properties_async()
        return {"title": p.title or "", "artist": p.artist or "", "app": s.source_app_user_model_id or "",
                "playing": _status(s) == _PLAYING}
    except Exception:
        return {}


def gsmtc_available() -> bool:
    if not IS_WIN:
        return False
    try:
        _gsmtc_manager()
        return True
    except Exception:
        return False


def now_playing() -> dict | None:
    if not gsmtc_available():
        return None

    async def go():
        cur, all_ = await _sessions()
        playing = [s for s in all_ if _status(s) == _PLAYING]
        s = (playing or [cur] or [None])[0]
        return await _info(s) if s else None
    try:
        return _run(go())
    except Exception as e:
        log.debug("now_playing failed: %s", e)
        return None


def control(action: str) -> str:
    """play | pause | toggle | next | previous | stop. Exact when Windows media sessions are available."""
    if gsmtc_available():
        async def go():
            cur, all_ = await _sessions()
            playing = [s for s in all_ if _status(s) == _PLAYING]
            if action == "pause" or action == "stop":
                if not playing:
                    return "Nothing is playing."
                for s in playing:
                    await s.try_pause_async()
                return "Paused."
            if action == "play":
                if playing:
                    i = await _info(playing[0])
                    return f"Already playing{(': ' + i['title']) if i.get('title') else ''}."
                target = cur or (all_[0] if all_ else None)
                if not target:
                    return "NOTHING"
                await target.try_play_async()
                i = await _info(target)
                return f"Playing{(' ' + i['title']) if i.get('title') else ''}."
            target = (playing or [cur] or [None])[0]
            if not target:
                return "NOTHING"
            if action == "next":
                await target.try_skip_next_async()
                time.sleep(0.8)
                i = await _info(target)
                return f"Next: {i['title']}" + (f" by {i['artist']}" if i.get("artist") else "") + "." \
                    if i.get("title") else "Skipped."
            if action == "previous":
                await target.try_skip_previous_async()
                return "Going back."
            if action == "toggle":
                await target.try_toggle_play_pause_async()
                return "Done."
            return f"Unknown media action {action}."
        try:
            out = _run(go())
            if out != "NOTHING":
                return out
            if action == "play":
                return "NOTHING"
        except Exception as e:
            log.debug("media session control failed (%s); using media keys", e)
    return _keys(action)


def _keys(action: str) -> str:
    keys = {"play": "playpause", "pause": "playpause", "toggle": "playpause", "stop": "stop",
            "next": "nexttrack", "previous": "prevtrack"}
    if action not in keys:
        return f"Unknown media action {action}."
    from . import desktop
    desktop.on_ui_thread(lambda: desktop._pg().press(keys[action]))
    return {"play": "Playing.", "pause": "Paused.", "next": "Skipped.", "previous": "Going back."}.get(action, "Done.")


# ───────────────────────────── finding music on the web ─────────────────────────────

def _find_links(query: str, pattern: str, site: str) -> list[str]:
    q = f"site:{site} {query}"
    out: list[str] = []
    for url, data in (("https://html.duckduckgo.com/html/", {"q": q}), ("https://www.bing.com/search", None)):
        try:
            if data:
                r = httpx.post(url, data=data, headers=UA, timeout=12, follow_redirects=True)
            else:
                r = httpx.get(url, params={"q": q}, headers=UA, timeout=12, follow_redirects=True)
            from urllib.parse import unquote
            out += re.findall(pattern, unquote(r.text))
            if out:
                break
        except Exception as e:
            log.debug("search for %s failed: %s", site, e)
    seen, uniq = set(), []
    for x in out:
        if x not in seen:
            seen.add(x)
            uniq.append(x)
    return uniq


def youtube_first(query: str) -> str | None:
    try:
        r = httpx.get(f"https://www.youtube.com/results?search_query={quote_plus(query)}", headers=UA,
                      timeout=12, follow_redirects=True)
        ids = re.findall(r'"videoId":"([\w-]{11})"', r.text)
        return ids[0] if ids else None
    except Exception as e:
        log.debug("youtube search failed: %s", e)
        return None


def play_youtube(query: str, music: bool = False) -> str:
    vid = youtube_first(query + (" official audio" if music else ""))
    if not vid:
        webbrowser.open(f"https://www.youtube.com/results?search_query={quote_plus(query)}")
        return f"I couldn't pick a video, so I've opened YouTube results for {query}."
    webbrowser.open(f"https://{'music' if music else 'www'}.youtube.com/watch?v={vid}")
    return f"Playing {query} on {'YouTube Music' if music else 'YouTube'}."


# ───────────────────────────── Spotify ─────────────────────────────

SCOPES = ("user-read-playback-state user-modify-playback-state user-read-currently-playing "
          "playlist-read-private user-library-read user-top-read user-read-recently-played")
API = "https://api.spotify.com/v1"


class Spotify:
    def __init__(self, hub):
        self.hub = hub
        self.http = httpx.Client(timeout=15)
        self._verifier = ""
        self._state = ""
        self.lock = threading.Lock()

    # ── connection (Authorization Code + PKCE: no client secret needed) ──
    @property
    def client_id(self) -> str:
        return self.hub.secrets.get("SPOTIFY_CLIENT_ID", "")

    def redirect_uri(self) -> str:
        return f"http://127.0.0.1:{self.hub.s['gateway']['port']}/spotify/callback"

    def connected(self) -> bool:
        return bool(self.client_id and self.hub.secrets.get("SPOTIFY_REFRESH_TOKEN"))

    def auth_url(self) -> str:
        if not self.client_id:
            raise RuntimeError("Add your Spotify Client ID first.")
        self._verifier = secrets.token_urlsafe(64)[:96]
        self._state = secrets.token_urlsafe(16)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(self._verifier.encode()).digest()).decode().rstrip("=")
        return "https://accounts.spotify.com/authorize?" + urlencode({
            "client_id": self.client_id, "response_type": "code", "redirect_uri": self.redirect_uri(),
            "code_challenge_method": "S256", "code_challenge": challenge, "scope": SCOPES, "state": self._state})

    def finish(self, code: str, state: str) -> None:
        if not self._state or state != self._state:
            raise RuntimeError("That sign-in link has expired; click Connect Spotify again.")
        r = self.http.post("https://accounts.spotify.com/api/token", data={
            "grant_type": "authorization_code", "code": code, "redirect_uri": self.redirect_uri(),
            "client_id": self.client_id, "code_verifier": self._verifier})
        r.raise_for_status()
        self._store(r.json())
        self._state = ""

    def disconnect(self) -> None:
        for k in ("SPOTIFY_REFRESH_TOKEN", "SPOTIFY_ACCESS_TOKEN", "SPOTIFY_EXPIRES"):
            self.hub.secrets.pop(k, None)
        self._save()

    def _store(self, tok: dict) -> None:
        self.hub.secrets["SPOTIFY_ACCESS_TOKEN"] = tok["access_token"]
        self.hub.secrets["SPOTIFY_EXPIRES"] = time.time() + int(tok.get("expires_in", 3600)) - 60
        if tok.get("refresh_token"):
            self.hub.secrets["SPOTIFY_REFRESH_TOKEN"] = tok["refresh_token"]
        self._save()

    def _save(self) -> None:
        import json
        from .settings import RUNTIME
        p = RUNTIME / "secrets.json"
        try:
            data = json.loads(p.read_text()) if p.exists() else {}
        except ValueError:
            data = {}
        for k in ("SPOTIFY_CLIENT_ID", "SPOTIFY_ACCESS_TOKEN", "SPOTIFY_EXPIRES", "SPOTIFY_REFRESH_TOKEN"):
            if k in self.hub.secrets:
                data[k] = self.hub.secrets[k]
            else:
                data.pop(k, None)
        p.write_text(json.dumps(data, indent=2))

    def _token(self) -> str:
        with self.lock:
            if time.time() < float(self.hub.secrets.get("SPOTIFY_EXPIRES", 0) or 0):
                return self.hub.secrets["SPOTIFY_ACCESS_TOKEN"]
            r = self.http.post("https://accounts.spotify.com/api/token", data={
                "grant_type": "refresh_token", "refresh_token": self.hub.secrets["SPOTIFY_REFRESH_TOKEN"],
                "client_id": self.client_id})
            if r.status_code >= 400:
                raise RuntimeError("Spotify sign-in expired; reconnect it in the Command Center.")
            self._store(r.json())
            return self.hub.secrets["SPOTIFY_ACCESS_TOKEN"]

    def api(self, method: str, path: str, **kw) -> httpx.Response:
        r = self.http.request(method, API + path, headers={"Authorization": f"Bearer {self._token()}"}, **kw)
        if r.status_code == 401:
            self.hub.secrets["SPOTIFY_EXPIRES"] = 0
            r = self.http.request(method, API + path, headers={"Authorization": f"Bearer {self._token()}"}, **kw)
        return r

    # ── playing ──
    def _device(self) -> str | None:
        devs = self.api("GET", "/me/player/devices").json().get("devices", [])
        if not devs and IS_WIN:
            try:
                os.startfile("spotify:")  # noqa: S606  start the desktop app so it shows up as a device
            except OSError:
                pass
            for _ in range(12):
                time.sleep(1)
                devs = self.api("GET", "/me/player/devices").json().get("devices", [])
                if devs:
                    break
        if not devs:
            return None
        pc = [d for d in devs if d.get("type") == "Computer"]
        active = [d for d in devs if d.get("is_active")]
        return (active or pc or devs)[0]["id"]

    def search(self, query: str, kind: str = "") -> dict | None:
        types = kind or "track,artist,playlist,album"
        r = self.api("GET", "/search", params={"q": query, "type": types, "limit": 5})
        r.raise_for_status()
        d = r.json()
        ql = query.lower()
        tracks = [t for t in (d.get("tracks") or {}).get("items") or [] if t]
        artists = [a for a in (d.get("artists") or {}).get("items") or [] if a]
        playlists = [p for p in (d.get("playlists") or {}).get("items") or [] if p]
        albums = [a for a in (d.get("albums") or {}).get("items") or [] if a]
        if kind == "playlist" or re.search(r"\b(playlist|mix|songs|hits|vibes|lofi|lo-fi|music for)\b", ql):
            if playlists:
                p = playlists[0]
                return {"uri": p["uri"], "context": True, "label": f"the playlist {p['name']}"}
        if artists and (kind == "artist" or artists[0]["name"].lower() == ql.strip() or
                        (not tracks or artists[0]["name"].lower() in ql and len(ql.split()) <= 4)):
            a = artists[0]
            return {"uri": a["uri"], "context": True, "label": a["name"]}
        if tracks:
            t = tracks[0]
            return {"uri": t["uri"], "context": False,
                    "label": f"{t['name']} by {', '.join(x['name'] for x in t.get('artists', [])[:2])}"}
        if albums:
            return {"uri": albums[0]["uri"], "context": True, "label": f"the album {albums[0]['name']}"}
        if playlists:
            return {"uri": playlists[0]["uri"], "context": True, "label": f"the playlist {playlists[0]['name']}"}
        return None

    def play(self, query: str, kind: str = "") -> str:
        hit = self.search(query, kind)
        if not hit:
            return f"Spotify found nothing for {query}."
        dev = self._device()
        if not dev:
            return "Spotify isn't open on any device. Open the Spotify app and ask me again."
        body = {"context_uri": hit["uri"]} if hit["context"] else {"uris": [hit["uri"]]}
        r = self.api("PUT", "/me/player/play", params={"device_id": dev}, json=body)
        if r.status_code == 403:
            return "Spotify says playback control needs Spotify Premium on this account."
        if r.status_code >= 400:
            return f"Spotify refused ({r.status_code}): {r.text[:120]}"
        if hit["context"]:
            self.api("PUT", "/me/player/shuffle", params={"state": "true", "device_id": dev})
        return f"Playing {hit['label']} on Spotify."

    def liked_or_top(self) -> str:
        """'Play some music' with nothing specific: their own top tracks / liked songs."""
        dev = self._device()
        if not dev:
            return "Spotify isn't open on any device."
        top = self.api("GET", "/me/top/tracks", params={"limit": 30, "time_range": "short_term"}).json()
        uris = [t["uri"] for t in top.get("items", [])]
        if not uris:
            liked = self.api("GET", "/me/tracks", params={"limit": 30}).json()
            uris = [i["track"]["uri"] for i in liked.get("items", []) if i.get("track")]
        if not uris:
            return "NOTHING"
        import random
        random.shuffle(uris)
        r = self.api("PUT", "/me/player/play", params={"device_id": dev}, json={"uris": uris})
        return "Playing a mix of your favourites on Spotify." if r.status_code < 400 else \
            f"Spotify refused ({r.status_code})."

    def taste(self) -> str:
        """A short description of what they listen to (for suggestions)."""
        try:
            arts = self.api("GET", "/me/top/artists", params={"limit": 10, "time_range": "medium_term"}).json()
            names = [a["name"] for a in arts.get("items", [])]
            genres = sorted({g for a in arts.get("items", []) for g in a.get("genres", [])})[:8]
            return f"Top artists: {', '.join(names)}. Genres: {', '.join(genres)}." if names else ""
        except Exception:
            return ""


def spotify_installed() -> bool:
    if not IS_WIN:
        return False
    try:
        from .apps import index
        e, s = index().match("spotify")
        return bool(e and s >= 90)
    except Exception:
        return False


def play_on_spotify_app(query: str) -> str:
    """No Spotify connection: find the song's Spotify link on the web, open it in the app and check it started."""
    links = _find_links(query, r"open\.spotify\.com/(track|playlist|album|artist)/([A-Za-z0-9]{22})",
                        "open.spotify.com")
    if not links:
        os.startfile(f"spotify:search:{quote_plus(query)}")  # noqa: S606
        return f"I've opened Spotify's search for {query}; press play on the one you want."
    kind, sid = links[0]
    before = (now_playing() or {}).get("title", "")
    os.startfile(f"spotify:{kind}:{sid}")  # noqa: S606
    for _ in range(8):
        time.sleep(0.6)
        np_ = now_playing() or {}
        if np_.get("playing") and np_.get("title") and np_.get("title") != before:
            return f"Playing {np_['title']}" + (f" by {np_['artist']}" if np_.get("artist") else "") + "."
    return (f"I've opened {query} in Spotify — press play. Connect Spotify in the Command Center "
            "(Connections) and I'll start songs myself next time.")


def play(hub, query: str, service: str = "") -> str:
    """Play something: Spotify (connected API > app link), else YouTube."""
    query = query.strip()
    service = (service or "").lower()
    if service in ("youtube", "yt"):
        return play_youtube(query)
    if service in ("youtube music", "yt music"):
        return play_youtube(query, music=True)
    sp: Spotify = getattr(hub, "spotify", None)
    if not query:
        out = control("play")
        if out != "NOTHING":
            return out
        if sp and sp.connected():
            out = sp.liked_or_top()
            if out != "NOTHING":
                return out
        if spotify_installed():
            os.startfile("spotify:")  # noqa: S606
            time.sleep(4)
            return control("play").replace("NOTHING", "Spotify is open; tell me what to play.")
        return play_youtube("lofi mix", music=True)
    if sp and sp.connected():
        try:
            return sp.play(query)
        except Exception as e:
            log.warning("Spotify API play failed: %s", e)
    if service == "spotify" or spotify_installed():
        try:
            return play_on_spotify_app(query)
        except Exception as e:
            log.warning("Spotify app play failed: %s", e)
    return play_youtube(query, music=True)
