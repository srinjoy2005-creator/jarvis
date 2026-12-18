"""Deep search: hand a complex question to Claude, ChatGPT, Perplexity or Google in your browser."""
from __future__ import annotations

import os
import sys
import webbrowser
from urllib.parse import quote

ENGINES = {
    "claude": "https://claude.ai/new?q={q}",
    "chatgpt": "https://chatgpt.com/?q={q}&hints=search",
    "perplexity": "https://www.perplexity.ai/search?q={q}",
    "google": "https://www.google.com/search?q={q}",
}


def claude_desktop_installed() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import winreg
        winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, r"claude\shell\open\command"))
        return True
    except OSError:
        return False


def deep_link(query: str, engine: str = "claude") -> str:
    engine = engine if engine in ENGINES else "claude"
    q = quote(query[:6000], safe="")
    if engine == "claude" and claude_desktop_installed():
        return f"claude://claude.ai/new?q={q}"
    return ENGINES[engine].format(q=q)


def open_deep_search(query: str, engine: str = "claude") -> str:
    url = deep_link(query, engine)
    if url.startswith("claude://") and sys.platform == "win32":
        os.startfile(url)  # Claude desktop app
    else:
        webbrowser.open(url)
    name = {"claude": "Claude", "chatgpt": "ChatGPT", "perplexity": "Perplexity", "google": "Google"}.get(engine, engine)
    return f"Opened {name} with your question ready. Press Enter there to send it." if engine in (
        "claude", "chatgpt") else f"Opened {name} with your search."
