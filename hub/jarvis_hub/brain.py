"""Background thinking: short, tool-free model calls for learning, triage and suggestions.

These calls never include tools, so a background job can never click, type or run anything.
"""
from __future__ import annotations

import json
import logging
import re
import threading

log = logging.getLogger("jarvis.brain")

def extract_json(text: str):
    """Find the first JSON object/array in model output (tolerates code fences and chatter)."""
    if not text:
        return None
    t = re.sub(r"```(?:json)?", "", text).strip()
    for opener, closer in (("[", "]"), ("{", "}")):
        start = t.find(opener)
        while start != -1:
            depth, in_str, esc = 0, False, False
            for i in range(start, len(t)):
                ch = t[i]
                if in_str:
                    if esc:
                        esc = False
                    elif ch == "\\":
                        esc = True
                    elif ch == '"':
                        in_str = False
                elif ch == '"':
                    in_str = True
                elif ch == opener:
                    depth += 1
                elif ch == closer:
                    depth -= 1
                    if depth == 0:
                        try:
                            return json.loads(t[start:i + 1])
                        except json.JSONDecodeError:
                            break
            start = t.find(opener, start + 1)
    return None


class Brain:
    def __init__(self, hub):
        self.hub = hub
        self.lock = threading.Semaphore(2)  # at most two background calls at once

    def complete(self, system: str, prompt: str, max_tokens: int = 700, temperature: float = 0.4) -> str:
        """One-shot text completion with no tools. Returns '' if the brain isn't available."""
        if not self.hub.ready.is_set():
            return ""
        with self.lock:
            try:
                return self.hub.engine.complete(system, prompt, max_tokens, temperature) or ""
            except Exception as e:
                log.warning("background brain call failed: %s", e)
                return ""

    def json(self, system: str, prompt: str, max_tokens: int = 900):
        text = self.complete(system + "\nReply with JSON only, no other text.", prompt, max_tokens, 0.2)
        data = extract_json(text)
        if data is None and text:
            log.debug("could not parse JSON from: %s", text[:300])
        return data
