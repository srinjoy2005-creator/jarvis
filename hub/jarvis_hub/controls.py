"""Laptop controls: sound (exact volume, mute, output device), Bluetooth, Wi-Fi radio and screen brightness.

Sound uses Windows Core Audio (pycaw). Bluetooth/Wi-Fi on/off use the Windows Radio API through
Windows PowerShell 5.1. Connecting a specific Bluetooth device is done in Windows Settings with
UI Automation (Windows has no public command for it).
"""
from __future__ import annotations

import difflib
import json
import logging
import re
import subprocess
import time

from . import desktop

log = logging.getLogger("jarvis.controls")

_RADIO_PS = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await($op, $type) { $t = $asTask.MakeGenericMethod($type).Invoke($null, @($op)); $t.Wait(-1) | Out-Null; $t.Result }
[Windows.Devices.Radios.Radio,Windows.System.Devices,ContentType=WindowsRuntime] | Out-Null
[Windows.Devices.Radios.RadioAccessStatus,Windows.System.Devices,ContentType=WindowsRuntime] | Out-Null
[Windows.Devices.Radios.RadioState,Windows.System.Devices,ContentType=WindowsRuntime] | Out-Null
Await ([Windows.Devices.Radios.Radio]::RequestAccessAsync()) ([Windows.Devices.Radios.RadioAccessStatus]) | Out-Null
$radios = Await ([Windows.Devices.Radios.Radio]::GetRadiosAsync()) ([System.Collections.Generic.IReadOnlyList[Windows.Devices.Radios.Radio]])
$r = $radios | Where-Object { $_.Kind -eq '__KIND__' } | Select-Object -First 1
if (-not $r) { Write-Output 'NONE'; exit }
if ('__STATE__' -ne '') { Await ($r.SetStateAsync('__STATE__')) ([Windows.Devices.Radios.RadioAccessStatus]) | Out-Null; Start-Sleep -Milliseconds 400 }
Write-Output $r.State
"""


def _ps(script: str, timeout: int = 25) -> str:
    """Run Windows PowerShell 5.1 (needed for the WinRT radio API) and return stdout."""
    desktop._need_windows()
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
                       capture_output=True, text=True, timeout=timeout, creationflags=0x08000000)
    if r.returncode != 0 and not r.stdout.strip():
        raise RuntimeError((r.stderr or "PowerShell failed").strip().splitlines()[-1][:200])
    return r.stdout.strip()


# ───────────────────────────── sound ─────────────────────────────

def _audio(fn):
    """Core Audio is COM: run on the hub's UI thread, which has COM initialised."""
    desktop._need_windows()
    return desktop.on_ui_thread(fn)


def _speakers():
    from pycaw.pycaw import AudioUtilities
    return AudioUtilities.GetSpeakers()


def _endpoint(dev):
    ev = getattr(dev, "EndpointVolume", None)
    if ev is not None:
        return ev
    from ctypes import POINTER, cast

    from comtypes import CLSCTX_ALL
    from pycaw.pycaw import IAudioEndpointVolume
    iface = dev.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
    return cast(iface, POINTER(IAudioEndpointVolume))


def sound_state() -> dict:
    def f():
        dev = _speakers()
        ev = _endpoint(dev)
        return {"volume": round(ev.GetMasterVolumeLevelScalar() * 100), "muted": bool(ev.GetMute()),
                "output": getattr(dev, "FriendlyName", "") or "Speakers"}
    return _audio(f)


def set_volume(percent: float) -> str:
    percent = max(0.0, min(100.0, float(percent)))

    def f():
        ev = _endpoint(_speakers())
        ev.SetMasterVolumeLevelScalar(percent / 100.0, None)
        if percent > 0:
            ev.SetMute(0, None)
    try:
        _audio(f)
    except Exception as e:  # fall back to media keys
        log.warning("exact volume failed (%s); using volume keys", e)
        return desktop.set_volume(int(percent))
    return f"Volume {round(percent)}%."


def change_volume(delta: float) -> str:
    cur = sound_state()["volume"]
    return set_volume(cur + delta)


def set_mute(mute: bool) -> str:
    _audio(lambda: _endpoint(_speakers()).SetMute(1 if mute else 0, None))
    return "Muted." if mute else "Unmuted."


def outputs() -> list[dict]:
    def f():
        from pycaw.pycaw import AudioUtilities
        default = getattr(_speakers(), "id", "")
        out = []
        for d in AudioUtilities.GetAllDevices(0, 1):  # render devices, active only
            name = getattr(d, "FriendlyName", None)
            if name:
                out.append({"id": d.id, "name": name, "default": d.id == default})
        return out
    return _audio(f)


def set_output(name: str) -> str:
    devs = outputs()
    if not devs:
        return "No sound output devices found."
    q = name.lower()
    pick = next((d for d in devs if q in d["name"].lower()), None)
    if not pick:
        close = difflib.get_close_matches(name, [d["name"] for d in devs], n=1, cutoff=0.3)
        pick = next((d for d in devs if close and d["name"] == close[0]), None)
    if not pick:
        return "No output called '%s'. Available: %s" % (name, ", ".join(d["name"] for d in devs))

    def f():
        from pycaw.pycaw import AudioUtilities
        try:
            from pycaw.constants import ERole
            roles = [ERole.eConsole, ERole.eMultimedia, ERole.eCommunications]
        except ImportError:
            roles = None
        AudioUtilities.SetDefaultDevice(pick["id"], roles) if roles else AudioUtilities.SetDefaultDevice(pick["id"])
    try:
        _audio(f)
    except Exception as e:
        log.warning("switching output failed: %s", e)
        subprocess.Popen(["explorer.exe", "ms-settings:sound"])
        return f"I couldn't switch automatically ({e}); I've opened Sound settings so you can pick {pick['name']}."
    return f"Sound now plays through {pick['name']}."


# ───────────────────────────── radios ─────────────────────────────

def radio(kind: str, state: str = "") -> str:
    """kind: Bluetooth | WiFi; state: '' (query) | On | Off. Returns On / Off / Disabled / NONE."""
    desktop._need_windows()
    return _ps(_RADIO_PS.replace("__KIND__", kind).replace("__STATE__", state)).splitlines()[-1].strip()


def bluetooth_devices() -> list[dict]:
    desktop._need_windows()
    script = (r"Get-PnpDevice -Class Bluetooth -ErrorAction SilentlyContinue | Where-Object { $_.InstanceId -match "
              r"'^(BTHENUM|BTHLE)\\DEV_' -and $_.FriendlyName } | Select-Object FriendlyName, Status, InstanceId | "
              r"ConvertTo-Json -Compress")
    raw = _ps(script) or "[]"
    data = json.loads(raw)
    data = data if isinstance(data, list) else [data]
    seen, out = set(), []
    try:
        active_audio = {o["name"].lower() for o in outputs()}
    except Exception:
        active_audio = set()
    for d in data:
        name = d.get("FriendlyName", "").strip()
        if not name or name.lower() in seen:
            continue
        seen.add(name.lower())
        playing = any(name.lower() in a for a in active_audio)
        out.append({"name": name, "status": d.get("Status", ""), "audio_connected": playing})
    return out


def _settings_click(device: str, want: str) -> str:
    """Open Settings > Bluetooth & devices and press Connect/Disconnect for `device` with UI Automation."""
    subprocess.Popen(["explorer.exe", "ms-settings:bluetooth"])

    def f():
        import uiautomation as auto
        win = auto.WindowControl(searchDepth=1, Name="Settings")
        if not win.Exists(8, 0.5):
            return False
        win.SetActive()
        time.sleep(1.5)
        target = None
        for ctrl, _ in auto.WalkControl(win, maxDepth=25):
            if device.lower() in (ctrl.Name or "").lower():
                target = ctrl
                break
        if not target:
            return False
        group = target.GetParentControl() or target
        for _ in range(3):  # look around the device's card for the button
            for ctrl, _ in auto.WalkControl(group, maxDepth=6):
                if ctrl.ControlTypeName in ("ButtonControl", "MenuItemControl") and (ctrl.Name or "").strip().lower() == want:
                    ctrl.Click(simulateMove=False)
                    return True
            group = group.GetParentControl() or group
        if want == "disconnect":  # Windows 11 hides it in the card's "More options" menu
            for ctrl, _ in auto.WalkControl(target.GetParentControl() or target, maxDepth=6):
                if ctrl.ControlTypeName == "ButtonControl" and "more" in (ctrl.Name or "").lower():
                    ctrl.Click(simulateMove=False)
                    item = auto.MenuItemControl(searchDepth=8, Name="Disconnect")
                    if item.Exists(3, 0.3):
                        item.Click(simulateMove=False)
                        return True
        return False
    try:
        ok = desktop.on_ui_thread(f)
    except Exception as e:
        log.warning("bluetooth settings automation failed: %s", e)
        ok = False
    if ok:
        return f"{want.capitalize()}ing {device}… give it a few seconds."
    return (f"I've opened Bluetooth settings but couldn't find a '{want}' button for {device}. "
            "Use read_screen and click_element on the Settings window to finish.")


def bluetooth(action: str, device: str = "") -> str:
    action = action.lower()
    if action in ("on", "off"):
        state = radio("Bluetooth", "On" if action == "on" else "Off")
        if state == "NONE":
            return "This PC has no Bluetooth radio."
        return f"Bluetooth is {state.lower()}."
    if action == "status":
        state = radio("Bluetooth")
        devs = bluetooth_devices()
        audio = [d["name"] for d in devs if d["audio_connected"]]
        return (f"Bluetooth is {state.lower()}. Paired devices: {', '.join(d['name'] for d in devs) or 'none'}."
                + (f" Playing audio through: {', '.join(audio)}." if audio else ""))
    if action == "list":
        devs = bluetooth_devices()
        return "\n".join(f"- {d['name']}{' (audio connected)' if d['audio_connected'] else ''}" for d in devs) \
            or "No paired Bluetooth devices."
    if action in ("connect", "disconnect"):
        if not device:
            return "Which device?"
        names = [d["name"] for d in bluetooth_devices()]
        match = next((n for n in names if device.lower() in n.lower()), None) or (
            difflib.get_close_matches(device, names, n=1, cutoff=0.3) or [device])[0]
        if action == "connect" and radio("Bluetooth") != "On":
            radio("Bluetooth", "On")
        return _settings_click(match, action)
    return "Unknown Bluetooth action."


def wifi(action: str) -> str:
    if action in ("on", "off"):
        return f"Wi-Fi is {radio('WiFi', 'On' if action == 'on' else 'Off').lower()}."
    out = _ps("netsh wlan show interfaces")
    ssid = re.search(r"^\s*SSID\s*:\s*(.+)$", out, re.M)
    sig = re.search(r"^\s*Signal\s*:\s*(.+)$", out, re.M)
    state = radio("WiFi")
    return f"Wi-Fi is {state.lower()}" + (f", connected to {ssid.group(1).strip()} ({sig.group(1).strip()})." if ssid
                                          else ", not connected.")


# ───────────────────────────── display ─────────────────────────────

def brightness(level: float | None = None) -> str:
    desktop._need_windows()
    if level is None:
        out = _ps("(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness -ErrorAction Stop | "
                  "Select-Object -First 1).CurrentBrightness")
        return f"Brightness {out}%." if out else "This screen's brightness can't be read (external monitor?)."
    level = int(max(0, min(100, float(level))))
    _ps("$m = Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods -ErrorAction Stop; "
        f"Invoke-CimMethod -InputObject $m -MethodName WmiSetBrightness -Arguments @{{Timeout=1; Brightness={level}}} "
        "| Out-Null")
    return f"Brightness {level}%."


def state() -> dict:
    """Everything the Command Center's Laptop panel shows (each part fails independently)."""
    from concurrent.futures import ThreadPoolExecutor
    out: dict = {}
    jobs = {"sound": sound_state, "outputs": outputs, "bluetooth": lambda: radio("Bluetooth"),
            "bt_devices": bluetooth_devices, "wifi": lambda: radio("WiFi"), "brightness": lambda: brightness()}
    with ThreadPoolExecutor(4) as pool:
        futures = {k: pool.submit(fn) for k, fn in jobs.items()}
        for key, fut in futures.items():
            try:
                out[key] = fut.result(timeout=30)
            except Exception as e:
                out[key] = None
                out.setdefault("errors", {})[key] = str(e)[:120]
    b = out.get("brightness")
    m = re.search(r"(\d+)%", b or "") if isinstance(b, str) else None
    out["brightness"] = int(m.group(1)) if m else None
    return out
