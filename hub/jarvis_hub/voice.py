"""Voice at the PC: wake word -> listen -> OpenJarvis speech-to-text -> agent -> spoken reply."""
from __future__ import annotations

import collections
import glob
import io
import logging
import os
import queue
import re
import threading
import time

import numpy as np

log = logging.getLogger("jarvis.voice")
RATE = 16000
BLOCK = 512  # 32 ms


def to_wav(samples: np.ndarray) -> bytes:
    import soundfile as sf
    buf = io.BytesIO()
    sf.write(buf, samples, RATE, format="WAV", subtype="PCM_16")
    return buf.getvalue()


class AudioIO:
    """One always-open microphone stream shared by wake word, listening and approvals."""

    def __init__(self, device: str = ""):
        import sounddevice as sd
        self.sd = sd
        self.q: queue.Queue = queue.Queue(maxsize=400)
        self.lock = threading.RLock()  # whoever holds this owns mic + speaker
        dev = int(device) if str(device).isdigit() else (device or None)
        self.stream = sd.InputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=BLOCK,
                                     device=dev, callback=self._cb)
        self.stream.start()

    def _cb(self, indata, _frames, _t, _status) -> None:
        block = indata[:, 0].copy()
        try:
            self.q.put_nowait(block)
        except queue.Full:
            try:
                self.q.get_nowait()
                self.q.put_nowait(block)
            except (queue.Empty, queue.Full):
                pass

    def read(self, timeout: float = 0.5):
        try:
            return self.q.get(timeout=timeout)
        except queue.Empty:
            return None

    def flush(self) -> None:
        while not self.q.empty():
            try:
                self.q.get_nowait()
            except queue.Empty:
                break

    def record(self, max_seconds: float = 20, start_timeout: float = 6, silence_ms: int = 900) -> bytes | None:
        """Wait for speech, record until a pause. Returns WAV bytes, or None if nobody spoke."""
        pre: collections.deque = collections.deque(maxlen=8)
        frames: list[np.ndarray] = []
        noise, started, silent, t0 = None, False, 0, time.time()
        block_ms = BLOCK * 1000 / RATE
        while True:
            f = self.read(0.5)
            if f is None:
                if not started and time.time() - t0 > start_timeout:
                    return None
                continue
            rms = float(np.sqrt(np.mean(f.astype(np.float32) ** 2)))
            noise = rms if noise is None else noise
            thresh = max(noise * 3.0, 250.0)
            if not started:
                if rms < thresh:
                    noise = 0.9 * noise + 0.1 * rms
                pre.append(f)
                if rms >= thresh:
                    started, frames = True, list(pre)
                elif time.time() - t0 > start_timeout:
                    return None
            else:
                frames.append(f)
                silent = silent + block_ms if rms < thresh else 0
                if silent >= silence_ms or len(frames) * block_ms / 1000 > max_seconds:
                    break
        audio = np.concatenate(frames)
        if len(audio) < RATE * 0.35:
            return None
        return to_wav(audio)

    def play(self, wav: bytes, interrupted=lambda: False) -> None:
        import soundfile as sf
        data, sr = sf.read(io.BytesIO(wav), dtype="float32")
        self.play_array(data, sr, interrupted)

    def play_array(self, data, sr: int, interrupted=lambda: False) -> None:
        self.sd.play(data, sr)
        end = time.time() + len(data) / sr + 0.2
        while time.time() < end:
            if interrupted():
                self.sd.stop()
                break
            time.sleep(0.03)
        self.sd.wait()

    def chime(self, rising: bool = True) -> None:
        t = np.linspace(0, 0.07, int(RATE * 0.07), False)
        env = np.minimum(1, np.minimum(t, 0.07 - t) * 60)
        a, b = (880, 1320) if rising else (1320, 880)
        tone = np.concatenate([np.sin(2 * np.pi * a * t) * env, np.sin(2 * np.pi * b * t) * env]) * 0.25
        self.play_array(tone.astype(np.float32), RATE)


class WakeWord:
    """'Jarvis' via Picovoice Porcupine (free key) or 'Hey Jarvis' via openWakeWord (no key)."""

    def __init__(self, cfg: dict):
        self.pv = None
        self.oww = None
        self.buf = np.empty(0, dtype=np.int16)
        engine = cfg.get("wake_engine", "auto")
        key = cfg.get("picovoice_access_key", "")
        sens = float(cfg.get("wake_sensitivity", 0.5))
        if engine in ("auto", "porcupine") and key:
            try:
                import pvporcupine
                self.pv = pvporcupine.create(access_key=key, keywords=["jarvis"], sensitivities=[sens])
                self.frame = self.pv.frame_length
                self.phrase = "Jarvis"
            except Exception as e:
                if engine == "porcupine":
                    raise
                log.warning("Porcupine unavailable (%s); using openWakeWord", e)
        if self.pv is None:
            import sys
            import types
            if "openwakeword.custom_verifier_model" not in sys.modules:
                # openWakeWord imports scikit-learn + SciPy (~100 MB RAM) only for training custom verifiers,
                # which Jarvis never does. A stub keeps them out of memory.
                stub = types.ModuleType("openwakeword.custom_verifier_model")
                stub.train_custom_verifier = None
                sys.modules["openwakeword.custom_verifier_model"] = stub
            import openwakeword
            import openwakeword.utils
            models = os.path.join(os.path.dirname(openwakeword.__file__), "resources", "models")
            needed = ("hey_jarvis*.onnx", "melspectrogram.onnx", "embedding_model.onnx")
            if not all(glob.glob(os.path.join(models, n)) for n in needed) and hasattr(
                    openwakeword.utils, "download_models"):
                log.info("Downloading the 'Hey Jarvis' wake word model (one time)…")
                openwakeword.utils.download_models(["hey_jarvis"], target_directory=models)
            path = sorted(glob.glob(os.path.join(models, "hey_jarvis*.onnx")))[-1]
            self.oww = None
            for kwargs in ({"wakeword_models": [path], "inference_framework": "onnx", "vad_threshold": 0.4},
                           {"wakeword_models": [path], "inference_framework": "onnx"},
                           {"wakeword_model_paths": [path]}):
                try:   # with the built-in voice detector first: music/TV without speech can't trigger it
                    self.oww = openwakeword.Model(**kwargs)
                    break
                except TypeError:
                    continue
                except Exception as e:
                    log.debug("openWakeWord option %s failed: %s", list(kwargs), e)
            if self.oww is None:
                raise RuntimeError("openWakeWord couldn't load the wake word model")
            self.frame = 1280
            self.threshold = 0.9 - 0.6 * sens   # sensitivity 0.5 -> 0.6 on two frames in a row
            self.strong = max(self.threshold + 0.2, 0.85)
            self.streak = 0
            self.phrase = "Hey Jarvis"
        self.kind = "porcupine" if self.pv else "openwakeword"

    def process(self, block: np.ndarray) -> bool:
        self.buf = np.concatenate([self.buf, block])
        hit = False
        while len(self.buf) >= self.frame:
            chunk, self.buf = self.buf[: self.frame], self.buf[self.frame:]
            if self.pv is not None:
                hit = hit or self.pv.process(chunk) >= 0
            else:
                scores = self.oww.predict(chunk)
                top = max(scores.values()) if scores else 0.0
                self.streak = self.streak + 1 if top >= self.threshold else 0
                if top >= self.strong or self.streak >= 2:
                    hit = True
        if hit:
            self.reset()
        return hit

    def reset(self) -> None:
        self.buf = np.empty(0, dtype=np.int16)
        self.streak = 0
        if self.oww is not None and hasattr(self.oww, "reset"):
            self.oww.reset()


# ───────────────────────────── speech text helpers ─────────────────────────────

_YES = re.compile(r"\b(yes|yeah|yep|yup|sure|go ahead|do it|proceed|confirm(ed)?|affirmative|approved?|"
                  r"ok(ay)?|please do|absolutely|of course|go for it|haan|ha)\b", re.I)
_NO = re.compile(r"\b(no|nope|don'?t|do not|stop|cancel|negative|deny|wait|hold on|abort|never ?mind|nahi|mat)\b", re.I)
_JUNK = {"", "you", "thank you", "thanks", "thanks for watching", "bye", "okay", "ok", "uh", "um", "hmm",
         "so", "the", "a", "i", "oh", "mhm", "mm", "yeah", "yes", "no", "right", "huh", "what", "hm", "ah"}
_ADDRESSED = re.compile(r"\b(j\w{0,2}r?v[iy]s|javis|you|your|can|could|would|please|play|open|stop|pause|set|"
                        r"remind|what|who|when|where|how|why|tell|show|turn|search|find|yes|no|yeah|sure|ok|okay|"
                        r"thanks|thank)\b", re.I)
_STOP = re.compile(r"^(never ?mind|cancel|stop|that'?s all|nothing|go to sleep|thank you,? jarvis)\W*$", re.I)


def parse_yes_no(text: str):
    if _NO.search(text):
        return False
    if _YES.search(text):
        return True
    return None


def is_junk(text: str) -> bool:
    return re.sub(r"[^a-z ]", "", text.lower()).strip() in _JUNK


def looks_addressed(text: str) -> bool:
    """In follow-up listening (no wake word), only react to things plausibly said TO Jarvis: short, and
    a question, command or answer. Long rambling sentences are usually the TV or other people."""
    words = text.split()
    if len(words) > 22 or is_junk(text):
        return False
    return bool(_ADDRESSED.search(text)) or len(words) <= 4


def for_speech(text: str, limit: int = 420) -> str:
    """Make agent text pleasant to hear: no markdown, no URLs, no code, bounded length."""
    t = re.sub(r"```.*?```", " I've put the code in the transcript. ", text, flags=re.S)
    t = re.sub(r"`([^`]*)`", r"\1", t)
    t = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", t)
    t = re.sub(r"https?://\S+", "the link", t)
    t = re.sub(r"^\s{0,3}#+\s*", "", t, flags=re.M)
    t = re.sub(r"^\s*[-*•]\s+", "", t, flags=re.M)
    t = re.sub(r"[*_~>|]", "", t)
    t = re.sub(r"\s+", " ", t).strip()
    if len(t) > limit:
        cut = t[:limit]
        cut = cut[: max(cut.rfind(". "), cut.rfind("? "), cut.rfind("! "), limit // 2) + 1]
        t = cut + " The details are on your screen."
    return t


def chunks(text: str, min_len: int = 40) -> list[str]:
    parts = re.split(r"(?<=[.!?…])\s+", text)
    out, cur = [], ""
    for p in parts:
        cur = f"{cur} {p}".strip()
        if len(cur) >= min_len:
            out.append(cur)
            cur = ""
    if cur:
        out.append(cur)
    return out


class Speaker:
    """Gets speech audio from the engine (online neural voice / OpenJarvis Kokoro / Windows voice)."""

    def __init__(self, hub, cfg: dict):
        self.hub = hub
        self.cfg = cfg

    def synth(self, text: str) -> bytes | None:
        try:
            return self.hub.engine.synthesize(text, self.cfg.get("voice_id", ""))
        except Exception as e:
            log.warning("speech synthesis failed: %s", e)
            return None


class VoiceLoop(threading.Thread):
    def __init__(self, hub):
        super().__init__(daemon=True, name="voice")
        self.hub = hub
        self.cfg = hub.s["voice"]
        self.audio = AudioIO(self.cfg.get("input_device", ""))
        self.wake = WakeWord(self.cfg)
        self.speaker = Speaker(hub, self.cfg)
        self.trigger = threading.Event()
        self.interrupt = threading.Event()
        self.speaking = False
        self._hotkey()
        log.info("Voice ready: say \"%s\" (%s) or press %s", self.wake.phrase, self.wake.kind, self.cfg["hotkey"])

    def _hotkey(self) -> None:
        try:
            from pynput import keyboard
            keyboard.GlobalHotKeys({self.cfg["hotkey"]: self.push_to_talk}).start()
        except Exception as e:
            log.warning("Hotkey unavailable: %s", e)

    def push_to_talk(self) -> None:
        if self.speaking:
            self.interrupt.set()
        self.trigger.set()

    # ── main loop ──
    def run(self) -> None:
        self.hub.hud.idle(f'Say "{self.wake.phrase}"')
        while True:
            try:
                with self.audio.lock:
                    block = self.audio.read(0.25)
                    locked = self.hub.presence.locked
                    woke = block is not None and not locked and self.wake.process(block)
                if woke or self.trigger.is_set():
                    self.trigger.clear()
                    self.turn()
                    self.wake.reset()
                    self.audio.flush()
            except Exception:
                log.exception("voice loop error")
                time.sleep(1)

    def turn(self) -> None:
        follow_up, rounds = False, 0
        while True:
            with self.audio.lock:
                self.audio.flush()
                if not follow_up:
                    self.audio.chime()
                    self.audio.flush()
                self.hub.hud.listening()
                wav = self.audio.record(float(self.cfg["max_utterance_seconds"]),
                                        start_timeout=float(self.cfg["follow_up_seconds"]) if follow_up else 6.0)
            if not wav:
                self.hub.hud.idle()
                return
            self.hub.hud.status("Transcribing…")
            try:
                text = self.hub.engine.transcribe(wav, self.cfg.get("language", ""))
            except Exception as e:
                log.warning("transcription failed: %s", e)
                self.speak("I couldn't make that out; my speech recognition isn't responding.")
                return
            log.info("Heard%s: %s", " (follow-up)" if follow_up else "", text)
            if not text or (follow_up and not looks_addressed(text)):
                if text:
                    log.info("Ignored (doesn't sound addressed to me)")
                self.hub.hud.idle()
                return
            if _STOP.match(text.strip()):
                if not follow_up:
                    self.speak(f"Very well, {self.hub.address}.")
                self.hub.hud.idle()
                return
            self.hub.hud.heard(text)
            reply = self.hub.conversation.ask(text, "pc")
            if not reply:
                self.hub.hud.idle()
                return
            self.speak(reply)
            if self.trigger.is_set():     # interrupted by the wake word: start a fresh turn
                return
            rounds += 1
            if not self._wants_follow_up(reply, rounds):
                return
            follow_up = True

    def _wants_follow_up(self, reply: str, rounds: int) -> bool:
        """Keep listening without the wake word only when Jarvis asked something (Alexa-style), never in
        quiet mode, and at most a few rounds, so a TV in the background can't keep a conversation going."""
        mode = self.cfg.get("follow_up", "smart")
        if mode == "off" or float(self.cfg["follow_up_seconds"]) <= 0 or self.hub.is_quiet() or rounds >= 4:
            return False
        if mode == "always":
            return True
        return reply.rstrip().endswith("?")

    # ── speaking ──
    def speak(self, text: str) -> None:
        spoken = for_speech(text)
        if not spoken:
            return
        with self.audio.lock:
            self.hub.hud.reply(text)
            self.speaking = True
            self.interrupt.clear()
            parts = chunks(spoken)
            q: queue.Queue = queue.Queue(maxsize=2)

            def produce():
                for p in parts:
                    if self.interrupt.is_set():
                        break
                    audio = self.speaker.synth(p)
                    if audio:
                        q.put(audio)
                q.put(None)

            threading.Thread(target=produce, daemon=True).start()
            try:
                while True:
                    wav = q.get(timeout=90)
                    if self.interrupt.is_set():
                        break
                    if wav is None:
                        break
                    try:
                        self.audio.play(wav, self._interrupted)
                    except Exception as e:
                        log.warning("couldn't play audio: %s", e)
            except queue.Empty:
                log.warning("speech synthesis timed out")
            finally:
                self.speaking = False
                self.audio.flush()  # drop our own voice picked up by the mic
                self.hub.hud.idle()

    def _interrupted(self) -> bool:
        """Stop talking when the hotkey is pressed or you say the wake word over Jarvis ("barge-in")."""
        if self.interrupt.is_set():
            return True
        if not self.cfg.get("barge_in", True):
            return False
        try:
            while True:
                block = self.audio.q.get_nowait()
                if self.wake.process(block):
                    log.info("Interrupted by the wake word")
                    self.interrupt.set()
                    self.trigger.set()
                    return True
        except queue.Empty:
            return False

    # ── approvals by voice ──
    def ask_yes_no(self, cid: str, question: str, expires: float) -> None:
        with self.audio.lock:
            if not self.hub.confirm.is_pending(cid):
                return
            self.speak(f"{self.hub.address.capitalize()}, I need your approval to {question}. Shall I proceed?")
            for _ in range(2):
                remaining = expires - time.time() - 2
                if remaining < 2 or not self.hub.confirm.is_pending(cid):
                    return
                self.hub.hud.listening("Yes or no?")
                wav = self.audio.record(6, start_timeout=min(6.0, remaining), silence_ms=700)
                if not self.hub.confirm.is_pending(cid):
                    return
                if not wav:
                    continue
                try:
                    text = self.hub.engine.transcribe(wav, self.cfg.get("language", ""))
                except Exception:
                    return
                answer = parse_yes_no(text)
                if answer is not None:
                    if self.hub.confirm.resolve(cid, answer, "voice"):
                        self.speak("Right away." if answer else "Understood. I won't.")
                    return
                self.speak("Sorry, was that a yes or a no?")
