"""Entry point:  python -m jarvis_hub [run | dashboard | pair | doctor | configure | set-secret | reset-token]"""
from __future__ import annotations

import argparse
import atexit
import logging
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import webbrowser

from .settings import RUNTIME, load_secrets, load_settings, reset_gateway_token

log = logging.getLogger("jarvis")


def setup_logging(verbose: bool = False) -> None:
    RUNTIME.mkdir(exist_ok=True)
    if sys.stdout is None:  # started with pythonw (no console)
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(RUNTIME / "stderr.log", "a", encoding="utf-8")
    for stream in (sys.stdout, sys.stderr):   # never crash on Hindi, emoji or other non-ASCII text
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s", "%H:%M:%S")
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    from logging.handlers import RotatingFileHandler
    fh = RotatingFileHandler(RUNTIME / "hub.log", maxBytes=2_000_000, backupCount=2, encoding="utf-8")
    fh.setFormatter(fmt)
    root.handlers[:] = [sh, fh]
    for noisy in ("httpx", "httpcore", "uvicorn.access", "comtypes", "faster_whisper"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def open_dashboard(port: int) -> None:
    """Open the Command Center as a clean app window (Edge/Chrome), or a normal browser tab."""
    url = f"http://127.0.0.1:{port}/"
    candidates = [shutil.which("msedge"), shutil.which("chrome")]
    for base in (os.environ.get("ProgramFiles(x86)", ""), os.environ.get("ProgramFiles", ""),
                 os.environ.get("LOCALAPPDATA", "")):
        if base:
            candidates += [os.path.join(base, r"Microsoft\Edge\Application\msedge.exe"),
                           os.path.join(base, r"Google\Chrome\Application\chrome.exe")]
    for exe in candidates:
        if exe and os.path.exists(exe):
            subprocess.Popen([exe, f"--app={url}", "--window-size=1440,900"])
            return
    webbrowser.open(url)


def already_running(port: int) -> bool:
    import httpx
    try:
        return httpx.get(f"http://127.0.0.1:{port}/api/health", timeout=1.5).json().get("app") == "jarvis-hub"
    except Exception:
        return False


def run(args) -> int:
    from . import desktop  # noqa: F401  (sets DPI awareness before any window/screen work)
    from .core import Hub
    from .openjarvis import Launcher, build_config, render_persona
    from .servers import Gateway, run_servers
    from .tools import build_tools

    settings = load_settings()
    port = int(settings["gateway"]["port"])
    if already_running(port):
        log.info("Jarvis is already running; opening the Command Center.")
        open_dashboard(port)
        return 0
    secrets_ = load_secrets()
    hub = Hub(settings, secrets_)
    tools = build_tools(hub)
    hub.engine.tools = tools
    hub.engine.system_prompt = render_persona(settings).read_text(encoding="utf-8")
    hub.gateway = Gateway(hub, secrets_["gateway_token"])

    started = threading.Event()
    threading.Thread(target=run_servers, args=(hub, tools, hub.gateway, started), daemon=True,
                     name="servers").start()
    if not started.wait(15):
        log.error("Couldn't start the web server. Is port %s already in use?", port)
        return 1
    log.info("Command Center: http://127.0.0.1:%s/  (brain: %s / %s)", port, hub.engine.mode,
             getattr(hub.engine, "provider", ""))

    launcher = None
    if hub.engine.mode == "openjarvis" and settings["openjarvis"]["launch"]:
        cfg_path = build_config(settings, secrets_["mcp_token"], [t.name for t in tools])
        if not hub.engine.healthy():
            launcher = Launcher(settings, cfg_path)
            try:
                launcher.start()
                atexit.register(launcher.stop)
            except FileNotFoundError as e:
                log.error("%s", e)
                launcher = None

    stop = threading.Event()

    def bring_up_brain():
        alive = launcher.alive if launcher else (lambda: True)
        wait = 600 if hub.engine.mode == "openjarvis" else 10 ** 9
        log.info("Connecting to the brain…")
        if hub.engine.wait_until_ready(wait, alive):
            hub.ready.set()
            hub.hud.idle()
            hub.broadcast({"type": "status", "ready": True, "present": hub.presence.present,
                           "locked": hub.presence.locked, "name": settings["persona"]["name"]})
            log.info("Brain online.")
            hub.say(f"{hub.greeting()} All systems are online.")
        else:
            msg = getattr(hub.engine, "last_error", "") or "see runtime/openjarvis.log"
            log.error("Brain offline: %s", msg)
            hub.hud.offline("Brain offline")

    def report_brain_problem():
        time.sleep(20)
        if not hub.ready.is_set() and getattr(hub.engine, "last_error", ""):
            log.error("Brain not ready: %s", hub.engine.last_error)
            hub.hud.offline("Brain offline - check the API key in Settings")

    threading.Thread(target=bring_up_brain, daemon=True, name="brain-up").start()
    threading.Thread(target=report_brain_problem, daemon=True).start()
    hub.start_background()

    if settings["voice"]["enabled"] and not args.no_voice:
        try:
            from .voice import VoiceLoop
            hub.voice = VoiceLoop(hub)
            hub.voice.start()
        except Exception as e:
            log.warning("Voice disabled: %s. Jarvis still works from the Command Center and the phone.", e)

    first_run = not (RUNTIME / ".opened_once").exists()
    if first_run or args.dashboard or (args.no_hud or not settings["hud"]["enabled"]) and not args.background:
        (RUNTIME / ".opened_once").touch()
        threading.Timer(2.0, open_dashboard, args=(port,)).start()

    hud = None

    def quit_all(*_):
        stop.set()
        if hud:
            hud.quit()

    if settings["hud"]["enabled"] and not args.no_hud:
        try:
            from .hud import HUD
            hud = HUD(hub, quit_all)
            hub.hud = hud
        except Exception as e:
            log.warning("Status panel unavailable: %s", e)
    signal.signal(signal.SIGINT, quit_all)

    if hud:
        hud.idle("Starting up…")
        hud.mainloop()
    else:
        while not stop.is_set():
            time.sleep(0.5)
    log.info("Shutting down.")
    if launcher:
        launcher.stop()
    return 0


def dashboard(_args) -> int:
    settings = load_settings()
    port = int(settings["gateway"]["port"])
    if not already_running(port):
        print("Jarvis isn't running yet. Start it with the JARVIS shortcut first.")
        return 1
    open_dashboard(port)
    return 0


def pair(_args) -> int:
    settings = load_settings()
    url = f"http://127.0.0.1:{settings['gateway']['port']}/pair"
    print(f"Opening {url} (Jarvis must be running).")
    webbrowser.open(url)
    return 0


def doctor(_args) -> int:
    import httpx

    from .engine import PROVIDERS
    settings = load_settings()
    secrets_ = load_secrets()
    ok = True

    def check(name, fn, required=True):
        nonlocal ok
        try:
            print(f"  [ok]   {name}: {fn()}")
        except Exception as e:
            if required:
                ok = False
            print(f"  [{'fail' if required else 'info'}] {name}: {type(e).__name__}: {e}")

    print("JARVIS doctor\n")
    b = settings["brain"]
    print(f"  Brain mode: {b.get('mode')}  provider: {b.get('provider')}  model: {b.get('model') or '(automatic)'}")

    if b.get("mode") == "openjarvis":
        from .openjarvis import OpenJarvisClient, find_openjarvis_cli
        check("OpenJarvis CLI", lambda: find_openjarvis_cli(settings["openjarvis"]["command"]) or (_ for _ in ()).throw(
            FileNotFoundError("not found; install OpenJarvis or switch to Lite mode")))
        oj = OpenJarvisClient(f"http://127.0.0.1:{settings['openjarvis']['port']}", settings["openjarvis"]["api_key"])
        check("OpenJarvis server", lambda: "online" if oj.healthy() else (_ for _ in ()).throw(
            RuntimeError("not running (start Jarvis first)")))
    else:
        class _H:  # minimal stand-in so the engine can be checked without starting Jarvis
            s, secrets = settings, secrets_

            def activity_note(self, _):
                pass
        from .engine import LiteEngine
        eng = LiteEngine(_H())
        check("AI keys", lambda: ", ".join(p.name for p in eng.available()) or
              (_ for _ in ()).throw(RuntimeError("no AI key set (a free Gemini key is recommended)")))
        check("Brain", lambda: f"{eng.provider} / {eng.model()}")
        check("Brain reply", lambda: (eng.complete("Reply with one word.", "Say OK.", 10) or "(empty)") +
              f" (via {eng.last_provider})")
        from .research import find_claude, find_codex
        check("Claude (your Pro plan) for research", lambda: find_claude() or (_ for _ in ()).throw(
            FileNotFoundError("Claude Code not installed (optional; setup can install it)")), required=False)
        check("ChatGPT (Codex) for research", lambda: find_codex() or (_ for _ in ()).throw(
            FileNotFoundError("Codex not installed (optional)")), required=False)
        stt = settings["voice"].get("stt", "auto")
        if stt == "auto":
            stt = "groq" if eng.key("GROQ_API_KEY") else "openai" if eng.key("OPENAI_API_KEY") else "local"
        if stt == "local":
            check("Speech recognition", lambda: (__import__("faster_whisper") and "local Whisper installed"))
        else:
            check("Speech recognition", lambda: f"{stt} Whisper (cloud)")
        check("Voice", lambda: f"{len(eng.synthesize('Systems check complete.'))} bytes of audio")
    check("Port", lambda: "Jarvis is running" if already_running(int(settings["gateway"]["port"])) else
          f"{settings['gateway']['port']} free (Jarvis not running)", required=False)

    def mic():
        import sounddevice as sd
        return sd.query_devices(kind="input")["name"]
    check("Microphone", mic)

    def wake():
        from .voice import WakeWord
        w = WakeWord(settings["voice"])
        return f'"{w.phrase}" via {w.kind}'
    check("Wake word", wake)

    def uia():
        import uiautomation  # noqa: F401
        return "available"
    check("Screen control", uia, required=sys.platform == "win32")
    check("Internet", lambda: f"HTTP {httpx.get('https://news.google.com/rss', timeout=8).status_code}",
          required=False)
    _ = PROVIDERS
    print("\nAll good." if ok else "\nSome checks failed; see above. Logs: hub\\runtime\\hub.log")
    return 0 if ok else 1


def configure(args) -> int:
    from .settings import set_value
    for item in args.set:
        target, _, raw = item.partition("=")
        section, _, key = target.rpartition(".")
        if not section or not key:
            print(f"Bad --set {item!r}; use section.key=value")
            return 2
        value = {"true": True, "false": False}.get(raw.lower(), raw)
        if isinstance(value, str) and raw.replace(".", "", 1).isdigit():
            value = float(raw) if "." in raw else int(raw)
        set_value(section, key, value)
        print(f"  {section}.{key} = {value!r}")
    return 0


def set_secret(args) -> int:
    """Store an API key in runtime/secrets.json. The value is read from stdin so it never appears on a command line."""
    import json
    name = (args.name or "").strip()
    if not name:
        print("usage: python -m jarvis_hub set-secret NAME   (value on stdin)")
        return 2
    value = sys.stdin.readline().strip()
    data = load_secrets()
    if value:
        data[name] = value
    else:
        data.pop(name, None)
    (RUNTIME / "secrets.json").write_text(json.dumps(data, indent=2))
    print(f"  {name} {'saved' if value else 'removed'}.")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="jarvis_hub", description="JARVIS")
    p.add_argument("command", nargs="?", default="run",
                   choices=["run", "dashboard", "pair", "doctor", "reset-token", "configure", "set-secret"])
    p.add_argument("name", nargs="?", help="with set-secret: the key name, e.g. GROQ_API_KEY")
    p.add_argument("--no-voice", action="store_true", help="don't use the microphone")
    p.add_argument("--no-hud", action="store_true", help="don't show the status panel")
    p.add_argument("--dashboard", action="store_true", help="open the Command Center after starting")
    p.add_argument("--background", action="store_true", help="start quietly (used when Windows starts)")
    p.add_argument("-v", "--verbose", action="store_true")
    p.add_argument("--set", action="append", default=[], metavar="SECTION.KEY=VALUE",
                   help="with 'configure': change a jarvis.toml setting, e.g. brain.provider=groq")
    args = p.parse_args(argv)
    setup_logging(args.verbose)
    cmds = {"dashboard": dashboard, "pair": pair, "doctor": doctor, "configure": configure, "set-secret": set_secret}
    if args.command in cmds:
        return cmds[args.command](args)
    if args.command == "reset-token":
        reset_gateway_token()
        print("New pairing token created. Restart Jarvis and pair your phone again.")
        return 0
    return run(args)
