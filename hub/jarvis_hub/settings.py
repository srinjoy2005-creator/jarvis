"""Settings (jarvis.toml) and secrets (runtime/secrets.json)."""
from __future__ import annotations

import copy
import json
import os
import pathlib
import secrets
import tomllib

HUB_DIR = pathlib.Path(__file__).resolve().parent.parent
RUNTIME = HUB_DIR / "runtime"
SETTINGS_FILE = HUB_DIR / "jarvis.toml"

DEFAULTS: dict = {
    "persona": {"name": "JARVIS", "address": "sir"},
    "brain": {"mode": "lite", "provider": "gemini", "model": "", "background_model": "", "base_url": "",
              "api_key_env": "", "tool_routing": "auto", "engine": ""},
    "openjarvis": {
        "launch": True, "command": "jarvis", "port": 8010, "api_key": "",
        "agent": "orchestrator", "extra_tools": "",
    },
    "voice": {
        "enabled": True, "wake_engine": "auto", "picovoice_access_key": "",
        "wake_sensitivity": 0.5, "hotkey": "<ctrl>+<alt>+j", "language": "en",
        "stt": "auto", "local_stt_model": "base.en", "tts": "edge", "edge_voice": "en-GB-RyanNeural",
        "voice_id": "bm_george", "follow_up_seconds": 5, "max_utterance_seconds": 20, "input_device": "",
        "follow_up": "smart", "barge_in": True,
    },
    "presence": {"away_after_seconds": 300, "webcam": False, "greet_on_return": True},
    "advisor": {"enabled": False, "interval_minutes": 10},
    "vision": {
        "backend": "auto", "model": "", "anthropic_model": "claude-haiku-5-5",
        "ollama_model": "qwen2.5vl:3b", "ollama_url": "http://127.0.0.1:11434",
    },
    "hud": {"enabled": True, "style": "orb", "corner": "bottom-right"},
    "gateway": {"host": "0.0.0.0", "port": 8765, "mcp_port": 8766},
    "safety": {"confirm_timeout_seconds": 30, "autonomy": "balanced"},
    "research": {"engine": "auto"},
}


def _merge(base: dict, over: dict) -> dict:
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _merge(base[k], v)
        else:
            base[k] = v
    return base


def load_settings(path: pathlib.Path | None = None) -> dict:
    data = copy.deepcopy(DEFAULTS)
    p = path or SETTINGS_FILE
    if p.exists():
        _merge(data, tomllib.loads(p.read_text(encoding="utf-8")))
    # environment overrides for secrets people prefer not to keep in files
    if os.environ.get("PICOVOICE_ACCESS_KEY"):
        data["voice"]["picovoice_access_key"] = os.environ["PICOVOICE_ACCESS_KEY"]
    if os.environ.get("OPENJARVIS_API_KEY") and not data["openjarvis"]["api_key"]:
        data["openjarvis"]["api_key"] = os.environ["OPENJARVIS_API_KEY"]
    RUNTIME.mkdir(exist_ok=True)
    return data


def load_secrets() -> dict:
    """Pairing token (phone) and MCP token (OpenJarvis -> hub). Created once."""
    RUNTIME.mkdir(exist_ok=True)
    p = RUNTIME / "secrets.json"
    data = json.loads(p.read_text()) if p.exists() else {}
    changed = False
    for key in ("gateway_token", "mcp_token"):
        if not data.get(key):
            data[key] = secrets.token_urlsafe(32)
            changed = True
    if changed:
        p.write_text(json.dumps(data, indent=2))
    return data


def reset_gateway_token() -> str:
    p = RUNTIME / "secrets.json"
    data = load_secrets()
    data["gateway_token"] = secrets.token_urlsafe(32)
    p.write_text(json.dumps(data, indent=2))
    return data["gateway_token"]


def set_value(section: str, key: str, value) -> None:
    """Edit one `key = value` line inside [section] of jarvis.toml, keeping comments intact."""
    import re
    text = SETTINGS_FILE.read_text(encoding="utf-8")
    lit = ("true" if value else "false") if isinstance(value, bool) else (
        str(value) if isinstance(value, (int, float)) else json.dumps(str(value)))
    m = re.search(rf"^\[{re.escape(section)}\]\s*$", text, re.M)
    if not m:
        text = text.rstrip() + f"\n\n[{section}]\n{key} = {lit}\n"
    else:
        nxt = re.search(r"^\[", text[m.end():], re.M)
        end = m.end() + (nxt.start() if nxt else len(text) - m.end())
        body = text[m.end():end]
        line = re.compile(rf"^(\s*{re.escape(key)}\s*=\s*)(\"[^\"]*\"|[^#\n]*?)(\s*(#.*)?)$", re.M)
        if line.search(body):
            body = line.sub(lambda mm: mm.group(1) + lit + mm.group(3), body, count=1)
        else:
            body = f"\n{key} = {lit}" + body
        text = text[:m.end()] + body + text[end:]
    tomllib.loads(text)  # never write a broken file
    SETTINGS_FILE.write_text(text, encoding="utf-8")
