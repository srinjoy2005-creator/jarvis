"""The brain connection.

Lite mode (default, ~300 MB RAM): the hub talks straight to an AI provider (Groq, Gemini, Claude,
OpenAI, OpenRouter or a local Ollama) and runs the tool loop itself. Speech-to-text is Groq/OpenAI
Whisper in the cloud or a small local Whisper; the voice is Microsoft's online neural voice with the
built-in Windows voice as a fallback.

OpenJarvis mode: everything goes through a local OpenJarvis server (see openjarvis.py).
"""
from __future__ import annotations

import asyncio
import base64
import html as htmlmod
import io
import json
import logging
import os
import re
import tempfile
import threading
import time
from urllib.parse import parse_qs, quote_plus, unquote, urlparse

import httpx

log = logging.getLogger("jarvis.engine")

PROVIDERS = {
    "groq": {"base": "https://api.groq.com/openai/v1", "key": "GROQ_API_KEY", "style": "openai"},
    "gemini": {"base": "https://generativelanguage.googleapis.com/v1beta/openai", "key": "GEMINI_API_KEY",
               "style": "openai"},
    "anthropic": {"base": "https://api.anthropic.com/v1", "key": "ANTHROPIC_API_KEY", "style": "anthropic"},
    "openai": {"base": "https://api.openai.com/v1", "key": "OPENAI_API_KEY", "style": "openai"},
    "openrouter": {"base": "https://openrouter.ai/api/v1", "key": "OPENROUTER_API_KEY", "style": "openai"},
    "ollama": {"base": "http://127.0.0.1:11434/v1", "key": "", "style": "openai"},
}
DEFAULT_MODELS = {"anthropic": "claude-haiku-5-5", "openai": "gpt-5-mini"}
MODEL_PREFS = {
    "groq": [r"kimi-k2-instruct", r"llama-3\.3-70b", r"llama-4-maverick", r"qwen3-32b", r"gpt-oss-120b", r"70b"],
    "openrouter": [r"anthropic/claude-sonnet", r"google/gemini.*flash", r"openai/gpt-5-mini"],
    "ollama": [r"qwen3", r"qwen2\.5", r"llama3\.[123]", r"mistral", r"gemma", r"."],
    "openai": [r"^gpt-5-mini", r"^gpt-5", r"^gpt-4\.1-mini", r"^gpt-4o-mini"],
}
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/131.0 Safari/537.36"}

# Groups keep requests small for free tiers: only tools relevant to the request are sent.
CORE_TOOLS = {"read_screen", "look_at_screen", "click_element", "type_text", "press_keys", "open_app",
              "open_url", "web_answer", "deep_research", "remember_preference", "reminder", "play_music",
              "window_action", "media_control", "quiet_mode", "calendar_add", "calendar_list",
              "request_user_approval", "hand_to_claude"}
GROUPS = [
    (r"file|folder|document|download|desktop|save|write|note|read .*(txt|pdf|doc)|find",
     {"open_file", "list_folder", "read_text_file", "find_files", "write_text_file"}),
    (r"window|close|minimi|maximi|tab|scroll|click|button|screen|copy|paste|clipboard|screenshot",
     {"click_at", "scroll", "list_windows", "clipboard", "save_screenshot", "presence_status"}),
    (r"cpu|ram|memory|battery|disk|system|slow|shut ?down|restart|reboot|sleep|lock|sign out|log ?off|"
     r"command|powershell|terminal|install|process|kill", {"system_status", "power_action", "run_powershell"}),
    (r"calendar|schedule|event|meeting|appointment|class|exam|tomorrow|today|tonight|week|plan|agenda|busy|free",
     {"calendar_add", "calendar_list", "calendar_delete", "briefing"}),
    (r"inbox|message|notification|whatsapp|telegram|sms|chat|email|mail|reply|send|missed|important",
     {"check_inbox", "read_message", "search_email", "send_email", "reply_email", "notify_phone"}),
    (r"news|headline|happening|latest|update|world|weather|rain|temperature|forecast",
     {"news", "weather", "briefing"}),
    (r"research|deep|claude|chatgpt|gpt|perplexity|compare|best .* (for|under)|review|browser|website|site|link|page",
     {"deep_search", "browser_search", "fetch_page", "open_website", "web_search"}),
    (r"routine|automat|every (day|morning|night|week)|whenever|when i (open|leave|come)|trigger",
     {"routine_create", "routine_list", "routine_toggle", "routine_delete"}),
    (r"suggest|recommend|idea|proactiv|focus|do not disturb|dnd|quiet|insight|time spent|how long|"
     r"study time|productiv|advis|tips|briefing", {"suggestions", "set_proactivity", "focus_mode",
                                                   "activity_insights", "advisor_mode", "briefing"}),
    (r"remember|forget|prefer|profile|about me|know me|my (taste|likes)", {"forget_preference", "get_profile"}),
    (r"phone|mobile", {"notify_phone"}),
    (r"sound|volume|loud|quiet|mute|audio|speaker|headphone|earbud|airpod|buds|bluetooth|pair|wi-?fi|internet|"
     r"bright|dim|screen", {"sound", "bluetooth", "wifi", "brightness"}),
]


def route_tools(text: str, names: list[str]) -> set[str]:
    t = text.lower()
    chosen = set(CORE_TOOLS)
    for pattern, group in GROUPS:
        if re.search(pattern, t):
            chosen |= group
    return {n for n in names if n in chosen}


# ───────────────────────────── web tools (shared with research.py) ─────────────────────────────

from .research import fetch_page, web_search  # noqa: E402,F401


# ───────────────────────────── speech ─────────────────────────────

class LocalWhisper:
    """Small local Whisper (int8, CPU). Loaded on first use and unloaded after 10 idle minutes to save RAM."""

    def __init__(self, model: str = "base.en"):
        self.model_name = model
        self.model = None
        self.last = 0.0
        self.lock = threading.Lock()
        threading.Thread(target=self._reaper, daemon=True).start()

    def _reaper(self):
        while True:
            time.sleep(60)
            with self.lock:
                if self.model is not None and time.time() - self.last > 600:
                    self.model = None
                    log.info("Unloaded local speech model to free memory")

    def transcribe(self, wav: bytes, language: str = "") -> str:
        from faster_whisper import WhisperModel
        with self.lock:
            if self.model is None:
                self.model = WhisperModel(self.model_name, device="cpu", compute_type="int8", cpu_threads=4)
            self.last = time.time()
            segs, _ = self.model.transcribe(io.BytesIO(wav), language=(language or None), beam_size=1,
                                            vad_filter=False, initial_prompt="Jarvis")
            return " ".join(s.text.strip() for s in segs).strip()


def edge_tts_mp3(text: str, voice: str) -> bytes:
    import edge_tts

    async def go():
        buf = bytearray()
        async for chunk in edge_tts.Communicate(text, voice).stream():
            if chunk.get("type") == "audio":
                buf += chunk["data"]
        return bytes(buf)

    return asyncio.run(go())


def sapi_wav(text: str) -> bytes:
    import pyttsx3
    try:
        import comtypes
        comtypes.CoInitialize()
    except Exception:
        pass
    eng = pyttsx3.init()
    for v in eng.getProperty("voices"):
        if re.search(r"george|ryan|united kingdom|en-gb", f"{v.name} {v.id}", re.I):
            eng.setProperty("voice", v.id)
            break
    eng.setProperty("rate", 185)
    fd, path = tempfile.mkstemp(suffix=".wav")
    os.close(fd)
    try:
        eng.save_to_file(text, path)
        eng.runAndWait()
        with open(path, "rb") as f:
            return f.read()
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


# ───────────────────────────── Lite engine ─────────────────────────────

class BrainError(RuntimeError):
    """kind: rate | large | server | tool | auth | other"""

    def __init__(self, provider: str, kind: str, msg: str, retry_after: float = 0):
        super().__init__(msg)
        self.provider, self.kind, self.retry_after = provider, kind, retry_after


class BrainBusy(RuntimeError):
    pass


HALLUCINATED_TOOL = re.compile(r"tool_use_failed|(browser|python|repo_browser|container)\.\w+|tool which was not enabled|"
                               r"not enabled for this request|did not match schema|tool call validation|"
                               r"failed to call a function", re.I)
STT_HALLUCINATIONS = re.compile(
    r"^\W*(thank you|thanks|thank you for watching|thanks for watching|please subscribe|subscribe|bye|you|"
    r"so|okay|ok|hmm+|uh+|um+|music|applause|silence|\[.*\]|\(.*\)|the end|subtitles by.*|amara\.org.*)\W*$", re.I)


class Provider:
    """One AI service (Gemini, Groq, Claude API…), with its own key, model and cool-down."""

    def __init__(self, eng: "LiteEngine", name: str, model: str = "", base: str = "", key_name: str = ""):
        p = PROVIDERS.get(name, PROVIDERS["openai"])
        self.eng, self.name, self.style = eng, name, p["style"]
        self.base = (base or p["base"]).rstrip("/")
        self.key_name = key_name or p["key"]
        self._model = model or DEFAULT_MODELS.get(name, "")
        self.cool_until = 0.0
        self.no_reasoning_param = False

    def key(self) -> str:
        return self.eng.key(self.key_name) if self.key_name else ""

    def usable(self) -> bool:
        return (not self.key_name or bool(self.key())) and time.time() >= self.cool_until

    def cool(self, seconds: float) -> None:
        self.cool_until = max(self.cool_until, time.time() + seconds)

    def headers(self) -> dict:
        k = self.key()
        if self.style == "anthropic":
            return {"x-api-key": k, "anthropic-version": "2023-06-01", "content-type": "application/json"}
        return {"Authorization": f"Bearer {k}"} if k else {}

    def list_models(self) -> list[str]:
        r = self.eng.http.get(f"{self.base}/models", headers=self.headers(), timeout=15)
        r.raise_for_status()
        return [str(m.get("id", "")).removeprefix("models/") for m in r.json().get("data", [])]

    def model(self) -> str:
        if self._model:
            return self._model
        ids = self.list_models()
        if self.name == "gemini":
            def ver(i):
                v = re.findall(r"gemini-(\d+(?:\.\d+)?)", i)
                return float(v[0]) if v else 0.0
            stable = [i for i in ids if re.fullmatch(r"gemini-\d+(?:\.\d+)?-flash", i)]
            other = [i for i in ids if re.search(r"gemini-.*flash", i) and not re.search(
                r"lite|image|tts|audio|live|embed|thinking|exp", i)]
            picks = sorted(stable or other, key=lambda i: (-ver(i), "preview" in i))
            pick = (picks or ids or [""])[0]
        else:
            usable = [i for i in ids if not re.search(r"whisper|embed|tts|guard|vision-only|audio|compound|"
                                                       r"prompt-guard|orpheus|playai", i)]
            pick = next((i for pat in MODEL_PREFS.get(self.name, [r"."]) for i in usable if re.search(pat, i)),
                        usable[0] if usable else "")
        if not pick:
            raise RuntimeError(f"No models available from {self.name}.")
        self._model = pick
        log.info("Using model %s from %s", pick, self.name)
        return pick

    # ── one HTTP call, classified errors, no long waits (the next provider is faster than waiting) ──
    def post(self, path: str, body: dict, timeout: float = 90) -> dict:
        for attempt in range(2):
            try:
                r = self.eng.http.post(f"{self.base}{path}", headers=self.headers(), json=body, timeout=timeout)
            except httpx.TimeoutException:
                raise BrainError(self.name, "server", f"{self.name} timed out")
            if r.status_code == 429:
                ra = float(r.headers.get("retry-after", 0) or 0)
                if attempt == 0 and 0 < ra <= 3:
                    time.sleep(ra)
                    continue
                raise BrainError(self.name, "rate", f"{self.name} is rate-limited", ra or 30)
            if r.status_code == 413 or (r.status_code == 400 and "too large" in r.text.lower()):
                raise BrainError(self.name, "large", f"{self.name}: request too large for the free tier")
            if r.status_code >= 500:
                if attempt == 0:
                    time.sleep(1)
                    continue
                raise BrainError(self.name, "server", f"{self.name} server error {r.status_code}")
            if r.status_code in (401, 403):
                raise BrainError(self.name, "auth", f"{self.name} rejected the API key ({r.status_code})")
            if r.status_code == 400 and HALLUCINATED_TOOL.search(r.text):
                raise BrainError(self.name, "tool", f"{self.name} tool-call error: {r.text[:200]}")
            if r.status_code == 400 and "reasoning" in r.text.lower() and "reasoning_effort" in body:
                self.no_reasoning_param = True
                body = {k: v for k, v in body.items() if k != "reasoning_effort"}
                continue
            if r.status_code >= 400:
                raise BrainError(self.name, "other", f"{self.name} error {r.status_code}: {r.text[:300]}")
            return r.json()
        raise BrainError(self.name, "server", f"{self.name} didn't answer")


class LiteEngine:
    """Talks straight to AI providers. Several can be configured: if one is busy or rate-limited, the next one
    answers immediately (no waiting). Requests are kept small so free tiers last."""
    mode = "lite"
    FALLBACK_ORDER = ["gemini", "anthropic", "openai", "openrouter", "groq"]

    def __init__(self, hub):
        self.hub = hub
        b = hub.s["brain"]
        self.http = httpx.Client(timeout=httpx.Timeout(90.0, connect=10.0))
        primary = b.get("provider") or "gemini"
        self.primary = Provider(self, primary, b.get("model") or "", b.get("base_url") or "", b.get("api_key_env") or "")
        self.chain = [self.primary] + [Provider(self, n) for n in self.FALLBACK_ORDER if n != primary]
        self.provider = primary
        self.bg_model = b.get("background_model") or ""
        self.tools: list = []          # set by the hub after tools are built
        self.system_prompt = ""        # rendered persona
        self.local_whisper: LocalWhisper | None = None
        self.last_error = ""
        self.last_provider = ""
        self._ready = None

    # ── config / compatibility ──
    @property
    def _model(self) -> str:
        return self.primary._model

    def key(self, name: str | None = None) -> str:
        name = name or self.primary.key_name
        if not name:
            return ""
        return os.environ.get(name) or self.hub.secrets.get(name, "")

    def model(self) -> str:
        return self.primary.model()

    def available(self) -> list[Provider]:
        """Providers with a key, primary first; ones cooling down after a rate limit go last."""
        have = [p for p in self.chain if (not p.key_name or p.key()) and (p.name != "ollama" or p is self.primary)]
        return sorted(have, key=lambda p: (time.time() < p.cool_until, self.chain.index(p)))

    def status(self) -> list[dict]:
        return [{"name": p.name, "model": p._model, "ready": time.time() >= p.cool_until,
                 "cooling": max(0, int(p.cool_until - time.time())), "primary": p is self.primary}
                for p in self.available()]

    # ── lifecycle ──
    def healthy(self) -> bool:
        if self._ready:
            return True
        provs = self.available()
        if not provs:
            self.last_error = "No AI key yet: add one in Command Center > Settings (Gemini is free)."
            return False
        errs = []
        for p in provs:
            try:
                p.model()
                self._ready = True
                self.last_error = ""
                return True
            except Exception as e:
                errs.append(f"{p.name}: {e}")
        self.last_error = "; ".join(errs)[:300]
        return False

    def wait_until_ready(self, timeout: float, alive=lambda: True) -> bool:
        end = time.time() + timeout
        while time.time() < end:
            if self.healthy():
                return True
            time.sleep(5)
        return False

    def _run_chain(self, fn, what: str):
        errors = []
        provs = self.available()
        if not provs:
            raise BrainBusy("No AI key is set up. Add a free Gemini key in Command Center > Settings.")
        for p in provs:
            if time.time() < p.cool_until and p is not provs[-1] and len(errors) < len(provs) - 1:
                continue
            try:
                out = fn(p)
                self.last_provider = p.name
                return out
            except BrainError as e:
                errors.append(str(e))
                p.cool({"rate": e.retry_after or 45, "large": 20, "server": 20, "tool": 0, "auth": 600}.get(e.kind, 30))
                log.warning("%s: %s — trying the next brain", what, e)
            except httpx.ConnectError:
                raise
            except Exception as e:   # model listing failed etc.
                errors.append(f"{p.name}: {e}")
                p.cool(30)
                log.warning("%s via %s failed: %s", what, p.name, e)
        raise BrainBusy("All my AI services are busy right now (" + "; ".join(errors)[:240] + ").")

    # ── chat with tools ──
    def chat(self, messages: list[dict], max_tokens: int = 1000) -> str:
        names = [t.name for t in self.tools]
        last_user = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "")
        routing = self.hub.s["brain"].get("tool_routing", "auto")

        def go(p: Provider):
            use = set(names) if (routing == "all" or (routing == "auto" and p.name == "anthropic")) \
                else route_tools(last_user[-600:], names)
            tools = [t for t in self.tools if t.name in use]
            msgs = messages
            if p.name == "groq":   # tight free-tier token budget: fewer past messages
                msgs = messages[-6:]
            if p.style == "anthropic":
                return self._chat_anthropic(p, msgs, tools, max_tokens)
            try:
                return self._chat_openai(p, msgs, tools, max_tokens)
            except BrainError as e:
                if e.kind != "tool":
                    raise
                log.info("%s made a bad tool call; retrying once with a reminder", p.name)
                return self._chat_openai(p, msgs, tools, max_tokens, nudge=True)
        return self._run_chain(go, "chat")

    def _run_tool(self, name: str, args: dict) -> str:
        if name == "web_search":
            return web_search(str(args.get("query", "")))
        if name == "fetch_page":
            try:
                return fetch_page(str(args.get("url", "")))
            except Exception as e:
                return f"Couldn't open the page: {e}"
        tool = next((t for t in self.tools if t.name == name), None)
        if not tool:
            return f"Unknown tool {name}. Use only the tools listed."
        try:
            if tool.activity:
                self.hub.activity_note(tool.activity(args))
            out = str(tool.fn(args))
        except Exception as e:
            log.exception("tool %s failed", name)
            out = f"Error: {type(e).__name__}: {e}"
        log.info("tool %s -> %s", name, out[:160].replace("\n", " | "))
        return out[:7000]

    def _chat_anthropic(self, p: Provider, messages, tools, max_tokens) -> str:
        msgs = [{"role": m["role"], "content": m["content"]} for m in messages]
        schemas = [{"name": t.name, "description": t.description,
                    "input_schema": {"type": "object", "properties": t.properties, "required": t.required}}
                   for t in tools]
        schemas += [{"type": "web_search_20250305", "name": "web_search", "max_uses": 4},
                    {"name": "fetch_page", "description": "Read the text of a web page.",
                     "input_schema": {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]}}]
        for _ in range(14):
            data = p.post("/messages", {"model": p.model(), "max_tokens": max_tokens, "system": self.system_prompt,
                                        "tools": schemas, "messages": msgs})
            content = data.get("content", [])
            msgs.append({"role": "assistant", "content": content})
            if data.get("stop_reason") == "pause_turn":
                continue
            uses = [b for b in content if b.get("type") == "tool_use"]
            if not uses:
                return " ".join(b.get("text", "") for b in content if b.get("type") == "text").strip()
            msgs.append({"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": u["id"], "content": self._run_tool(u["name"], u.get("input") or {})}
                for u in uses]})
        return "That took more steps than I allow myself; here's where I got to."

    def _openai_tools(self, p: Provider, tools) -> list:
        out = []
        extra = [_Pseudo("web_search", "Search the web (titles, links, snippets).", {"query": {"type": "string"}},
                         ["query"]),
                 _Pseudo("fetch_page", "Read the text of a web page.", {"url": {"type": "string"}}, ["url"])]
        for t in list(tools) + extra:
            fn = {"name": t.name, "description": t.description[:600]}
            if t.properties:
                props = {}
                for k, v in t.properties.items():
                    v = dict(v)
                    if p.name == "groq" and k not in (t.required or []) and isinstance(v.get("type"), str) \
                            and "enum" not in v:
                        v["type"] = [v["type"], "null"]   # Groq rejects null for optional args otherwise
                    props[k] = v
                fn["parameters"] = {"type": "object", "properties": props}
                if t.required:
                    fn["parameters"]["required"] = t.required
            out.append({"type": "function", "function": fn})
        return out

    def _chat_openai(self, p: Provider, messages, tools, max_tokens, nudge: bool = False) -> str:
        system = self.system_prompt
        if nudge:
            system += ("\n\nIMPORTANT: call ONLY the functions listed in tools, with every argument a valid value. "
                       "There is no 'browser' or 'python' tool: for anything on the web use web_answer or web_search.")
        msgs = [{"role": "system", "content": system}] + [
            {"role": m["role"], "content": m["content"]} for m in messages]
        schemas = self._openai_tools(p, tools)
        for step in range(12):
            body = {"model": p.model(), "messages": msgs, "max_tokens": max_tokens}
            if schemas:
                body["tools"], body["tool_choice"] = schemas, "auto"
            if p.name == "gemini" and not p.no_reasoning_param:
                body["reasoning_effort"] = "low"
            data = p.post("/chat/completions", body)
            msg = (data.get("choices") or [{}])[0].get("message") or {}
            calls = msg.get("tool_calls") or []
            if not calls:
                return (msg.get("content") or "").strip()
            for i, c in enumerate(calls):
                c["id"] = c.get("id") or f"call_{step}_{i}"
                c["type"] = "function"
            msgs.append({"role": "assistant", "content": msg.get("content") or "", "tool_calls": calls})
            for c in calls:
                try:
                    args = json.loads(c["function"].get("arguments") or "{}")
                except json.JSONDecodeError:
                    args = {}
                args = {k: v for k, v in (args if isinstance(args, dict) else {}).items() if v is not None}
                msgs.append({"role": "tool", "tool_call_id": c["id"],
                             "content": self._run_tool(c["function"]["name"], args)})
        return "That took more steps than I allow myself; here's where I got to."

    # ── plain completion (background jobs; no tools at all) ──
    def complete(self, system: str, prompt: str, max_tokens: int = 700, temperature: float = 0.3) -> str:
        def go(p: Provider):
            model = (self.bg_model if p is self.primary and self.bg_model else "") or p.model()
            if p.style == "anthropic":
                data = p.post("/messages", {"model": model, "max_tokens": max_tokens, "system": system,
                                            "temperature": temperature,
                                            "messages": [{"role": "user", "content": prompt}]})
                return "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text").strip()
            body = {"model": model, "max_tokens": max_tokens, "temperature": temperature,
                    "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]}
            if p.name == "gemini" and not p.no_reasoning_param:
                body["reasoning_effort"] = "low"
            data = p.post("/chat/completions", body)
            return ((data.get("choices") or [{}])[0].get("message", {}).get("content") or "").strip()
        return self._run_chain(go, "background")

    def vision(self, jpeg: bytes, prompt: str, system: str, max_tokens: int = 600) -> str:
        b64 = base64.b64encode(jpeg).decode()
        chain = [p for p in self.available() if p.name in ("anthropic", "gemini", "openai", "openrouter", "groq")]

        def go(p: Provider):
            if p.style == "anthropic":
                data = p.post("/messages", {
                    "model": p.model(), "max_tokens": max_tokens, "system": system,
                    "messages": [{"role": "user", "content": [
                        {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": b64}},
                        {"type": "text", "text": prompt}]}]})
                return "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text").strip()
            model = (self.hub.s["vision"].get("model") if p is self.primary else "") or p.model()
            if p.name == "groq":
                model = next((m for m in p.list_models() if re.search(r"llama-4|vision|scout", m)), model)
            data = p.post("/chat/completions", {"model": model, "max_tokens": max_tokens, "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": [{"type": "text", "text": prompt},
                                             {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}}]}]})
            return ((data.get("choices") or [{}])[0].get("message", {}).get("content") or "").strip()
        errors = []
        for p in chain:
            try:
                return go(p)
            except Exception as e:
                errors.append(f"{p.name}: {e}")
        raise RuntimeError("; ".join(errors)[:300] or "No AI with vision is set up.")

    # ── speech ──
    def stt_vocabulary(self) -> str:
        words = ["Jarvis", self.hub.s["persona"].get("address", "")]
        try:
            from .apps import index
            words += [n for n in index().names() if len(n) < 20][:25]
        except Exception:
            pass
        return "Jarvis. " + ", ".join(w for w in words[1:] if w)[:400]

    def transcribe(self, wav: bytes, language: str = "") -> str:
        stt = self.hub.s["voice"].get("stt", "auto")
        if stt == "auto":
            stt = "groq" if self.key("GROQ_API_KEY") else "openai" if self.key("OPENAI_API_KEY") else "local"
        if stt in ("groq", "openai"):
            base = PROVIDERS[stt]["base"]
            key = self.key(PROVIDERS[stt]["key"])
            model = "whisper-large-v3-turbo" if stt == "groq" else "whisper-1"
            data = {"model": model, "prompt": self.stt_vocabulary(), "response_format": "verbose_json",
                    "temperature": "0"}
            if language:
                data["language"] = language
            r = self.http.post(f"{base}/audio/transcriptions", headers={"Authorization": f"Bearer {key}"},
                               data=data, files={"file": ("speech.wav", wav, "audio/wav")}, timeout=60)
            if r.status_code == 404 and stt == "groq":
                data["model"] = "whisper-large-v3"
                r = self.http.post(f"{base}/audio/transcriptions", headers={"Authorization": f"Bearer {key}"},
                                   data=data, files={"file": ("speech.wav", wav, "audio/wav")}, timeout=60)
            r.raise_for_status()
            return clean_transcript(r.json())
        if self.local_whisper is None:
            self.local_whisper = LocalWhisper(self.hub.s["voice"].get("local_stt_model", "base.en"))
        return clean_transcript({"text": self.local_whisper.transcribe(wav, language)})

    def synthesize(self, text: str, voice_id: str = "") -> bytes:
        tts = self.hub.s["voice"].get("tts", "edge")
        if tts in ("edge", "openjarvis"):
            try:
                return edge_tts_mp3(text, self.hub.s["voice"].get("edge_voice", "en-GB-RyanNeural"))
            except Exception as e:
                log.warning("online voice unavailable (%s); using the Windows voice", e)
        return sapi_wav(text)


def clean_transcript(data: dict) -> str:
    """Drop what Whisper invents from noise: silence 'thank you's, TV murmur, other-language gibberish."""
    segs = data.get("segments")
    if isinstance(segs, list) and segs:
        keep = [s for s in segs if float(s.get("no_speech_prob", 0) or 0) < 0.6
                and float(s.get("avg_logprob", 0) or 0) > -1.0
                and float(s.get("compression_ratio", 1) or 1) < 2.4]
        text = " ".join(str(s.get("text", "")).strip() for s in keep).strip()
    else:
        text = str(data.get("text") or "").strip()
    if not text or STT_HALLUCINATIONS.match(text):
        return ""
    letters = [c for c in text if c.isalpha()]
    if letters and sum(1 for c in letters if c.isascii()) / len(letters) < 0.8:
        return ""   # mostly non-Latin script: not addressed to an English-speaking Jarvis
    return text


class _Pseudo:
    def __init__(self, name, description, properties, required):
        self.name, self.description, self.properties, self.required = name, description, properties, required


# ───────────────────────────── OpenJarvis engine (full local mode) ─────────────────────────────

class OpenJarvisEngine:
    """Adapter: the OpenJarvis HTTP client with the same interface as LiteEngine."""
    mode = "openjarvis"

    def __init__(self, hub):
        from .openjarvis import OpenJarvisClient
        oj = hub.s["openjarvis"]
        self.hub = hub
        self.client = OpenJarvisClient(f"http://127.0.0.1:{oj['port']}", oj.get("api_key", ""),
                                       model=hub.s["brain"].get("model", ""))
        self.http = self.client.http
        self.provider = "openjarvis"
        self.tools: list = []
        self.system_prompt = ""
        self.last_error = ""
        self._model = ""

    def healthy(self) -> bool:
        return self.client.healthy()

    def wait_until_ready(self, timeout, alive=lambda: True) -> bool:
        return self.client.wait_until_ready(timeout, alive)

    def chat(self, messages, max_tokens: int = 1024) -> str:
        return self.client.chat(messages, max_tokens)

    def transcribe(self, wav, language=""):
        return self.client.transcribe(wav, language)

    def synthesize(self, text, voice_id=""):
        try:
            return self.client.synthesize(text, voice_id or self.hub.s["voice"].get("voice_id", ""))
        except Exception:
            return sapi_wav(text)

    def model(self) -> str:
        if not self._model:
            try:
                self._model = self.http.get("/v1/info", timeout=5).json().get("model", "") or ""
            except Exception:
                pass
        return self.hub.s["brain"].get("background_model") or self._model or self.hub.s["brain"].get("model", "")

    def complete(self, system, prompt, max_tokens: int = 700, temperature: float = 0.3) -> str:
        model = self.model()
        if not model:
            return self.client.chat([{"role": "user", "content": f"{system}\n\nDo not use any tools.\n\n{prompt}"}],
                                    max_tokens)
        respond = {"type": "function", "function": {"name": "respond", "description": "Return your answer.",
                   "parameters": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}}}
        r = self.http.post("/v1/chat/completions", json={
            "model": model, "max_tokens": max_tokens, "temperature": temperature, "stream": False, "tools": [respond],
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]}, timeout=120)
        r.raise_for_status()
        msg = r.json()["choices"][0]["message"]
        text = msg.get("content") or ""
        for c in msg.get("tool_calls") or []:
            try:
                text = text or json.loads(c["function"].get("arguments") or "{}").get("text", "")
            except (json.JSONDecodeError, KeyError, AttributeError):
                pass
        return text.strip()

    def vision(self, jpeg, prompt, system, max_tokens: int = 600) -> str:
        raise NotImplementedError


def make_engine(hub):
    return OpenJarvisEngine(hub) if hub.s["brain"].get("mode") == "openjarvis" else LiteEngine(hub)
