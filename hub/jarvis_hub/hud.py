"""The desktop orb: an arc-reactor in the corner of the screen with a holographic card beside it.

* Colours and motion show the state: cyan idle, bright pulse listening, amber spin thinking, teal pulse
  speaking, red for approvals, dim when in quiet mode.
* Click the orb to talk; double-click opens the Command Center; right-click for the menu; drag to move.
* Tkinter on the main thread; other threads post to a queue. Items are created once and moved each frame
  (cheap), and it animates slowly when idle to save CPU.
"""
from __future__ import annotations

import logging
import math
import queue
import sys
import threading
import time
import webbrowser

log = logging.getLogger("jarvis.hud")

KEY = "#010203"   # transparent colour (Windows)
COL = {"idle": "#38d6ff", "listening": "#7df9ff", "thinking": "#ffb547", "speaking": "#4dffd2",
       "confirm": "#ff4d6a", "offline": "#5a6470", "quiet": "#3a6f86"}
DIM = {"idle": "#0f4a5c", "listening": "#1d6a7a", "thinking": "#6b4a12", "speaking": "#12604f",
       "confirm": "#6b1a26", "offline": "#2a3036", "quiet": "#17323e"}


class HUD:
    def __init__(self, hub, on_quit):
        import tkinter as tk
        self.tk = tk
        self.hub = hub
        self.on_quit = on_quit
        self.q: queue.Queue = queue.Queue()
        self.state = "offline"
        self.status_text = "Starting…"
        self.body_text = ""
        self.confirm_id: str | None = None
        self.card_until = 0.0
        self.level = 0.0
        self._t0 = time.time()
        self._frame = 0

        r = self.root = tk.Tk()
        r.title("JARVIS")
        r.overrideredirect(True)
        r.attributes("-topmost", True)
        k = self.k = max(1.0, r.winfo_fpixels("1i") / 96.0)
        self.D = int(118 * k)                 # orb diameter
        self.CW = int(330 * k)                # card width
        self.W, self.H = self.CW + self.D + int(14 * k), int(150 * k)
        transparent = sys.platform == "win32"
        bg = KEY if transparent else "#05080d"
        if transparent:
            try:
                r.attributes("-transparentcolor", KEY)
            except tk.TclError:
                bg = "#05080d"
        r.configure(bg=bg)
        sw, sh = r.winfo_screenwidth(), r.winfo_screenheight()
        corner = hub.s.get("hud", {}).get("corner", "bottom-right")
        x = int(16 * k) if "left" in corner else sw - self.W - int(16 * k)
        y = int(16 * k) if "top" in corner else sh - self.H - int(64 * k)
        r.geometry(f"{self.W}x{self.H}+{x}+{y}")
        c = self.c = tk.Canvas(r, width=self.W, height=self.H, bg=bg, highlightthickness=0, bd=0)
        c.pack(fill="both", expand=True)
        self.font_title = ("Segoe UI Semibold", 9)
        self.font_status = ("Segoe UI", 8)
        self.font_body = ("Segoe UI", 9)
        self._build()
        c.tag_bind("orb", "<ButtonPress-1>", self._press)
        c.tag_bind("orb", "<B1-Motion>", self._drag)
        c.tag_bind("orb", "<ButtonRelease-1>", self._release)
        c.tag_bind("orb", "<Double-Button-1>", lambda _e: self._open_dashboard())
        c.tag_bind("orb", "<ButtonPress-3>", lambda _e: self._menu())
        c.tag_bind("card", "<ButtonPress-3>", lambda _e: self._menu())
        c.tag_bind("yes", "<ButtonPress-1>", lambda _e: self._answer(True))
        c.tag_bind("no", "<ButtonPress-1>", lambda _e: self._answer(False))
        c.tag_bind("card", "<ButtonPress-1>", lambda _e: self._hide_card())
        r.after(60, self._tick)

    # ── drawing (items created once) ──
    def _build(self):
        c, k, D = self.c, self.k, self.D
        cx, cy = self.W - D / 2 - 6 * k, self.H / 2
        self.cx, self.cy = cx, cy
        R = D / 2 - 4 * k
        self.R = R
        # card (hidden until there's something to say)
        x0, x1 = 6 * k, self.CW
        y0, y1 = cy - 52 * k, cy + 52 * k
        cut = 12 * k
        pts = [x0 + cut, y0, x1, y0, x1, y1 - cut, x1 - cut, y1, x0, y1, x0, y0 + cut]
        self.card = [
            c.create_polygon(*pts, fill="#06131b", outline="#1d7f9c", width=1, tags=("card",)),
            c.create_line(x0 + cut, y0 + 1, x0 + 120 * k, y0 + 1, fill="#38d6ff", width=2, tags=("card",)),
            c.create_line(x1 - 60 * k, y1 - 1, x1 - cut, y1 - 1, fill="#38d6ff", width=2, tags=("card",)),
            c.create_line(x1, cy - 8 * k, cx - R - 2 * k, cy, fill="#1d7f9c", tags=("card",)),
        ]
        self.t_title = c.create_text(x0 + 16 * k, y0 + 12 * k, text="J.A.R.V.I.S.", anchor="w", fill="#5fd3ff",
                                     font=self.font_title, tags=("card",))
        self.t_status = c.create_text(x1 - 10 * k, y0 + 12 * k, text="", anchor="e", fill="#7fb4c8",
                                      font=self.font_status, tags=("card",))
        self.t_body = c.create_text(x0 + 16 * k, y0 + 26 * k, text="", anchor="nw", fill="#dff6ff",
                                    width=x1 - x0 - 28 * k, font=self.font_body, tags=("card",))
        bw, bh, by = 86 * k, 20 * k, y1 - 26 * k
        self.btn = [
            c.create_rectangle(x1 - 2 * bw - 22 * k, by, x1 - bw - 22 * k, by + bh, fill="#0f5132", outline="#4dffb0",
                               tags=("yes", "btn")),
            c.create_text(x1 - 1.5 * bw - 22 * k, by + bh / 2, text="APPROVE", fill="white", font=self.font_status,
                          tags=("yes", "btn")),
            c.create_rectangle(x1 - bw - 12 * k, by, x1 - 12 * k, by + bh, fill="#5c1420", outline="#ff4d6a",
                               tags=("no", "btn")),
            c.create_text(x1 - 0.5 * bw - 12 * k, by + bh / 2, text="DENY", fill="white", font=self.font_status,
                          tags=("no", "btn")),
        ]
        # orb
        self.halo = [c.create_oval(0, 0, 1, 1, outline="", fill="", tags=("orb",)) for _ in range(3)]
        self.ring_out = c.create_oval(cx - R, cy - R, cx + R, cy + R, outline="#0f4a5c", width=1, tags=("orb",))
        self.ticks = [c.create_line(0, 0, 1, 1, fill="#1d7f9c", width=1, tags=("orb",)) for _ in range(48)]
        self.arcs1 = [c.create_arc(cx - R * 0.86, cy - R * 0.86, cx + R * 0.86, cy + R * 0.86, start=0, extent=70,
                                   style="arc", outline="#38d6ff", width=max(2, int(3 * k)), tags=("orb",)) for _ in range(3)]
        self.arcs2 = [c.create_arc(cx - R * 0.66, cy - R * 0.66, cx + R * 0.66, cy + R * 0.66, start=0, extent=40,
                                   style="arc", outline="#38d6ff", width=max(1, int(2 * k)), tags=("orb",)) for _ in range(4)]
        self.ring_in = c.create_oval(0, 0, 1, 1, outline="#38d6ff", width=max(1, int(1.5 * k)), tags=("orb",))
        self.core = [c.create_oval(0, 0, 1, 1, outline="", fill="#000", tags=("orb",)) for _ in range(3)]
        self.tri = c.create_polygon(0, 0, 0, 0, 0, 0, fill="", outline="#bff7ff", width=1, tags=("orb",))
        self._show_card(False)

    def _show_card(self, on: bool):
        st = "normal" if on else "hidden"
        for i in self.card + [self.t_title, self.t_status, self.t_body]:
            self.c.itemconfigure(i, state=st)
        for i in self.btn:
            self.c.itemconfigure(i, state="normal" if (on and self.confirm_id) else "hidden")

    def _draw(self):
        c, k, cx, cy, R = self.c, self.k, self.cx, self.cy, self.R
        t = time.time() - self._t0
        st = "quiet" if (self.state == "idle" and self.hub.is_quiet()) else self.state
        col, dim = COL.get(st, COL["idle"]), DIM.get(st, DIM["idle"])
        speed = {"thinking": 2.6, "listening": 1.2, "speaking": 1.0, "confirm": 1.5}.get(st, 0.25)
        if st == "speaking":
            target = 0.55 + 0.45 * abs(math.sin(t * 9.0) * math.sin(t * 3.1 + 1))
        elif st == "listening":
            target = 0.5 + 0.5 * math.sin(t * 6)
        elif st in ("thinking", "confirm"):
            target = 0.45 + 0.25 * math.sin(t * 4)
        else:
            target = 0.25 + 0.08 * math.sin(t * 1.4)
        self.level += (target - self.level) * 0.35
        lv = self.level
        # halo
        for i, h in enumerate(self.halo):
            rr = R * (0.55 + 0.12 * i) + lv * 6 * k
            c.coords(h, cx - rr, cy - rr, cx + rr, cy + rr)
            c.itemconfigure(h, outline=dim if i else col, width=1)
        c.itemconfigure(self.ring_out, outline=dim)
        # ticks
        a0 = t * speed * 0.25
        for i, tk_ in enumerate(self.ticks):
            a = a0 + i * (2 * math.pi / len(self.ticks))
            long_ = i % 4 == 0
            r1, r2 = R * (0.92 if long_ else 0.95), R * 0.99
            c.coords(tk_, cx + r1 * math.cos(a), cy + r1 * math.sin(a), cx + r2 * math.cos(a), cy + r2 * math.sin(a))
            c.itemconfigure(tk_, fill=col if long_ else dim)
        for i, a in enumerate(self.arcs1):
            c.itemconfigure(a, start=(t * speed * 60 + i * 120) % 360, outline=col)
        for i, a in enumerate(self.arcs2):
            c.itemconfigure(a, start=(-t * speed * 95 + i * 90) % 360, outline=col if i % 2 else dim)
        ri = R * (0.44 + 0.05 * lv)
        c.coords(self.ring_in, cx - ri, cy - ri, cx + ri, cy + ri)
        c.itemconfigure(self.ring_in, outline=col)
        for i, (o, fill) in enumerate(zip(self.core, (dim, col, "#e9fdff"))):
            rr = R * (0.34 - 0.1 * i) * (0.85 + 0.3 * lv)
            c.coords(o, cx - rr, cy - rr, cx + rr, cy + rr)
            c.itemconfigure(o, fill=fill)
        tr = R * 0.24 * (0.9 + 0.2 * lv)
        a = -t * speed * 0.8
        c.coords(self.tri, *[v for j in range(3) for v in (cx + tr * math.cos(a + j * 2.094),
                                                           cy + tr * math.sin(a + j * 2.094))])

    # ── thread-safe API (same as before) ──
    def _post(self, fn, *args):
        self.q.put((fn, args))

    def idle(self, hint: str | None = None):
        default = f'Say "{self.hub.voice.wake.phrase}"' if self.hub.voice else "Ready"
        self._post(self._set, "idle", hint or default, None)

    def listening(self, hint: str | None = None):
        self._post(self._set, "listening", hint or "Listening…", None)

    def status(self, text: str):
        self._post(self._set, None, text, None)

    def heard(self, text: str):
        self._post(self._set, "thinking", "Thinking…", f"“{text}”")

    def thinking(self, text: str):
        self._post(self._set, "thinking", "Thinking…", f"“{text}”")

    def reply(self, text: str):
        self._post(self._set, "speaking", "Speaking", text[:420])

    def activity(self, text: str):
        self._post(self._set, None, text[:48], None)

    def confirm(self, cid: str, question: str):
        self._post(self._confirm, cid, question)

    def confirm_done(self, cid: str):
        self._post(self._confirm_done, cid)

    def offline(self, text: str):
        self._post(self._set, "offline", text, text)

    # ── Tk side ──
    def _set(self, state, status, body):
        if state:
            self.state = "confirm" if self.confirm_id and state in ("idle", "speaking") else state
        if status is not None:
            self.status_text = status
            self.c.itemconfigure(self.t_status, text=status.upper()[:40])
        if body is not None:
            self.c.itemconfigure(self.t_body, text=body)
            self.card_until = time.time() + (14 if state == "speaking" else 30)
            self._show_card(True)

    def _confirm(self, cid, question):
        self.confirm_id = cid
        self.state = "confirm"
        self.c.itemconfigure(self.t_status, text="APPROVAL NEEDED")
        self.c.itemconfigure(self.t_body, text=f"May I {question}?"[:300])
        self.card_until = time.time() + 120
        self._show_card(True)
        self.root.deiconify()
        self.root.lift()

    def _confirm_done(self, cid):
        if self.confirm_id == cid:
            self.confirm_id = None
            self.state = "idle"
            self.card_until = time.time() + 2
            self._show_card(True)

    def _answer(self, ok: bool):
        if self.confirm_id:
            self.hub.confirm.resolve(self.confirm_id, ok, "pc")

    def _hide_card(self):
        if not self.confirm_id:
            self.card_until = 0
            self._show_card(False)

    # ── mouse ──
    def _press(self, e):
        self._dx, self._dy = e.x_root - self.root.winfo_x(), e.y_root - self.root.winfo_y()
        self._moved = False
        self._p0 = (e.x_root, e.y_root)

    def _drag(self, e):
        if abs(e.x_root - self._p0[0]) + abs(e.y_root - self._p0[1]) > 6:
            self._moved = True
            self.root.geometry(f"+{e.x_root - self._dx}+{e.y_root - self._dy}")

    def _release(self, _e):
        if not getattr(self, "_moved", False) and self.hub.voice:
            self.hub.voice.push_to_talk()

    def _menu(self):
        m = self.tk.Menu(self.root, tearoff=0)
        m.add_command(label="Open Command Center", command=self._open_dashboard)
        quiet = self.hub.is_quiet()
        m.add_command(label="Quiet mode off" if quiet else "Quiet mode (4 hours)",
                      command=lambda: self.hub.set_quiet(not quiet))
        m.add_command(label="New conversation",
                      command=lambda: threading.Thread(target=self.hub.conversation.reset, daemon=True).start())
        m.add_command(label="Hide for 30 minutes", command=self._hide)
        m.add_command(label="Pair a phone…", command=self._pair)
        m.add_separator()
        m.add_command(label="Quit Jarvis", command=self.on_quit)
        m.tk_popup(self.root.winfo_pointerx(), self.root.winfo_pointery())

    def _open_dashboard(self):
        try:
            from .app import open_dashboard
            threading.Thread(target=open_dashboard, args=(int(self.hub.s["gateway"]["port"]),), daemon=True).start()
        except Exception:
            webbrowser.open(f"http://127.0.0.1:{self.hub.s['gateway']['port']}/")

    def _hide(self):
        self.root.withdraw()
        self.root.after(30 * 60 * 1000, self.root.deiconify)

    def _pair(self):
        webbrowser.open(f"http://127.0.0.1:{self.hub.s['gateway']['port']}/pair")

    def _tick(self):
        try:
            while True:
                fn, args = self.q.get_nowait()
                fn(*args)
        except queue.Empty:
            pass
        if self.card_until and time.time() > self.card_until and not self.confirm_id:
            self.card_until = 0
            self._show_card(False)
            if self.state == "speaking":
                self.state = "idle"
        self._draw()
        busy = self.state in ("listening", "thinking", "speaking", "confirm")
        self.root.after(33 if busy else 90, self._tick)    # ~30 fps when active, ~11 fps idle

    def mainloop(self):
        self.root.mainloop()

    def quit(self):
        self.root.after(0, self.root.destroy)
