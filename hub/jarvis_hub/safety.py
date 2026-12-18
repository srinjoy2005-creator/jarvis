"""Rules that decide when Jarvis must ask you before acting.

These checks run inside the hub, so they hold even if the model forgets its instructions.
"""
from __future__ import annotations

import re

# Clicking a control whose label matches one of these asks first.
RISKY_CONTROL = re.compile(
    r"\b(send|delete|remove|erase|discard|empty|uninstall|install|buy|purchase|pay|checkout|"
    r"check out|place order|order now|subscribe|transfer|submit|post|publish|tweet|reply all|"
    r"share|sign out|log ?out|format|reset|wipe|confirm|accept|agree|allow|approve|"
    r"move to trash|permanently|unfollow|block)\b",
    re.IGNORECASE,
)

# Pressing Enter in one of these windows usually sends a message.
MESSAGING_WINDOW = re.compile(
    r"whatsapp|telegram|signal|messenger|discord|slack|teams|outlook|gmail|mail|"
    r"instagram|linkedin|twitter|\bx\b|skype|zoom|google chat|wechat|line",
    re.IGNORECASE,
)

RISKY_HOTKEYS = {"alt+f4", "ctrl+shift+delete", "shift+delete", "ctrl+alt+delete"}

EXECUTABLE_EXT = {
    ".exe", ".msi", ".bat", ".cmd", ".ps1", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh",
    ".scr", ".com", ".pif", ".reg", ".lnk", ".hta", ".cpl", ".msc", ".jar",
}


def control_is_risky(label: str) -> bool:
    return bool(label and RISKY_CONTROL.search(label))


def window_is_messaging(title: str) -> bool:
    return bool(title and MESSAGING_WINDOW.search(title))


def normalize_keys(keys: str) -> str:
    return "+".join(k.strip().lower() for k in keys.replace(" ", "").split("+") if k.strip())


def hotkey_is_risky(keys: str) -> bool:
    return normalize_keys(keys) in RISKY_HOTKEYS


_PS_SAFE = re.compile(r"^\s*(get|test|measure|select|resolve|find|show)-[a-z]+\b", re.I)
_PS_RISKY = re.compile(r"(set|remove|stop|start|new|invoke|add|clear|disable|enable|restart|register|unregister|"
                       r"install|uninstall|rename|move|copy|out|export|import|format|update|mount|dismount)-[a-z]|"
                       r"[;&>`]|\$\(|\bdel\b|\brm\b|\brd\b|\bformat\b|\bshutdown\b|iex\b|downloadstring|"
                       r"start-process|\bcmd\b|\bpowershell\b", re.I)


def powershell_read_only(cmd: str) -> bool:
    """Read-only lookups (Get-Process, Test-Connection…) don't need approval in balanced mode."""
    return bool(_PS_SAFE.match(cmd or "")) and not _PS_RISKY.search(cmd or "")
