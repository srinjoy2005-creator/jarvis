"""Instant commands: understood on the PC with no AI call at all (so they're fast and never rate-limited).

route(hub, text) -> Route:
  kind "done"  : handled here; .reply is what to say
  kind "web"   : a quick factual lookup (research.quick)
  kind "deep"  : open-ended research (background report)
  kind "agent" : a multi-step PC task for Claude Code
  kind "chat"  : everything else goes to the AI with tools
"""
from __future__ import annotations

import datetime as dt
import logging
import re
import time
from dataclasses import dataclass

log = logging.getLogger("jarvis.router")


@dataclass
class Route:
    kind: str
    reply: str = ""
    query: str = ""


WAKE = re.compile(r"^\W*(?:(?:hey|ok|okay|hi|hello|yo|oi|so|and|um|uh|well|yes|yeah|no|alright|right)\W+)*"
                  r"(?:j\w{0,2}r?v[iy]s|jarvi|javis|jervis|jarwis)\b[\s,.!?:-]*", re.I)
SPOTIFY_MISHEARD = re.compile(r"\b(spotty ?swipe|spot ?if ?i|spot ?ify|spotfy|spotty fi|spotify app)\b", re.I)
FILLER_MID = re.compile(r"\s+(?:for me|for once|please)\b", re.I)
POLITE = re.compile(r"^(?:(?:can|could|would|will) you(?: please)?|please|kindly|i want you to|i'?d like you to|"
                    r"i would like you to|i need you to|just|go ahead and|now)\s+", re.I)
TAIL = re.compile(r"[\s,]*(?:for me|for once|please|right now|now|thanks|thank you|jarvis)?[\s.!?]*$", re.I)


def clean(text: str) -> str:
    t = WAKE.sub("", text.strip())
    for _ in range(3):
        t2 = POLITE.sub("", t)
        if t2 == t:
            break
        t = t2
    t = TAIL.sub("", t)
    t = SPOTIFY_MISHEARD.sub("spotify", t)
    t = FILLER_MID.sub("", t)
    return re.sub(r"\s+", " ", t).strip()


NUM_WORDS = {"zero": 0, "one": 1, "a": 1, "an": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
             "seven": 7, "eight": 8, "nine": 9, "ten": 10, "fifteen": 15, "twenty": 20, "thirty": 30,
             "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90, "hundred": 100,
             "half an": 30, "half a": 30}


def num(s: str) -> float | None:
    s = s.strip().lower()
    try:
        return float(s)
    except ValueError:
        return NUM_WORDS.get(s)


# ── patterns ──
QUIET_ON = re.compile(r"\b(keep (quiet|shut|silent)|be quiet|stay (quiet|silent)|shut up|let me be|leave me alone|"
                      r"stop talking|don'?t (talk|disturb|interrupt)|sit quietly|quiet mode|silent mode|"
                      r"do not disturb|go to sleep|sleep mode|mute yourself|stop listening)\b", re.I)
QUIET_OFF = re.compile(r"\b(you can (talk|speak)( again)?|talk to me( again)?|quiet mode off|wake up|"
                       r"i'?m back|start listening|resume listening|you can come back)\b", re.I)
MEDIA_WORDS = r"(?:the |my |this |that )?(?:music|song|songs|track|playback|video|movie|spotify|audio|it|show|podcast)"
PAUSE = re.compile(rf"^(?:pause|stop|halt)(?: {MEDIA_WORDS})?(?: playing)?$|^(?:pause|stop) (?:the )?(?:music|song)", re.I)
RESUME = re.compile(rf"^(?:resume|unpause|continue|keep playing)(?: {MEDIA_WORDS})?$|"
                    rf"^(?:play|start|turn on|put on)(?: {MEDIA_WORDS})?(?: again| back)?$|"
                    r"^(?:play|put on|turn on)(?: some)? music(?: again)?$|^(?:turn|put) (?:the )?music (?:back )?on$", re.I)
NEXT = re.compile(r"^(?:next|skip)(?: (?:song|track|one|this(?: song)?|it))?$|^play (?:the )?next (?:song|track|one)$|"
                  r"^skip (?:this|the) (?:song|track)$", re.I)
PREV = re.compile(r"^(?:previous|go back|last|play (?:the )?previous)(?: (?:song|track|one))?$|^play that again$", re.I)
NOW_PLAYING = re.compile(r"^(?:what'?s|what is|which song is) (?:this|playing|this song)(?: song)?(?: playing| called)?$|"
                         r"^what song is (?:this|playing)$|^who sings this$", re.I)
PLAY = re.compile(r"^(?:play|put on|start playing|queue up|listen to)\s+(?:me\s+)?(?:some\s+)?(.+?)"
                  r"(?:\s+(?:on|in|via|using|from)\s+(spotify|youtube music|youtube|yt music|yt))?$", re.I)
VOL_SET = re.compile(r"^(?:set |turn |change |put |make )?(?:the )?(?:volume|sound)(?: level)?\s*(?:to|at|=)?\s*"
                     r"(\d{1,3}|[a-z]+)\s*(?:%|percent)?$|^(?:reduce|lower|increase|raise|bring) (?:the )?(?:volume|sound)"
                     r" (?:down |up )?to (\d{1,3})\s*(?:%|percent)?$", re.I)
VOL_UP = re.compile(r"^(?:turn (?:it|the volume|the sound|the music) up|volume up|louder|increase (?:the )?volume|"
                    r"raise (?:the )?volume|make it louder|a bit louder|turn up (?:the )?(?:volume|sound|music))$", re.I)
VOL_DOWN = re.compile(r"^(?:turn (?:it|the volume|the sound|the music) down|volume down|quieter|softer|"
                      r"decrease (?:the )?volume|lower (?:the )?volume|reduce (?:the )?volume|make it quieter|"
                      r"a bit quieter|turn down (?:the )?(?:volume|sound|music))$", re.I)
MUTE = re.compile(r"^(?:mute|silence)(?: (?:the )?(?:computer|pc|laptop|sound|audio|volume|speakers|system))?$", re.I)
UNMUTE = re.compile(r"^unmute(?: (?:the )?(?:computer|pc|laptop|sound|audio|volume|speakers|system))?$", re.I)
OPEN = re.compile(r"^(?:open|launch|start|run|bring up|fire up|load|switch to|go to)\s+(?:up\s+)?(.+)$", re.I)
CLOSE = re.compile(r"^(?:close|quit|exit|shut down|kill)\s+(?!(?:the )?(?:pc|computer|laptop)\b)(.+)$", re.I)
TIME_Q = re.compile(r"^(?:what(?:'?s| is) the time|what time is it|tell me the time|time(?: right now| now)?|"
                    r"current time)$", re.I)
DATE_Q = re.compile(r"^(?:what(?:'?s| is) (?:the |today'?s )?date|what day is (?:it|today)|today'?s date|"
                    r"what(?:'?s| is) today)$", re.I)
LOCK = re.compile(r"^lock (?:the |my )?(?:pc|computer|laptop|screen|system|it)$", re.I)
TIMER = re.compile(r"^(?:set |start )?(?:a |an )?(?:timer|alarm|countdown) (?:for |of )?(\w+(?: an| a)?) "
                   r"(seconds?|secs?|minutes?|mins?|hours?|hrs?)(?: (?:to|for) (.+))?$", re.I)
REMIND_IN = re.compile(r"^remind me (?:to |about )?(.+?) in (\w+(?: an| a)?) (minutes?|mins?|hours?|hrs?|seconds?)$|"
                       r"^remind me in (\w+(?: an| a)?) (minutes?|mins?|hours?|hrs?|seconds?) (?:to |about |that )?(.+)$", re.I)
REMIND_AT = re.compile(r"^(?:remind me|set (?:a |an )?(?:reminder|alarm)) (?:to |about )?(.+?) at "
                       r"(\d{1,2}(?:[:.]\d{2})?\s*(?:am|pm|a\.m\.|p\.m\.)?)(?: (today|tomorrow))?$|"
                       r"^(?:remind me|set (?:a |an )?(?:reminder|alarm)) at (\d{1,2}(?:[:.]\d{2})?\s*(?:am|pm|a\.m\.|p\.m\.)?)"
                       r"(?: (today|tomorrow))? (?:to |about |for )?(.+)$", re.I)
BT = re.compile(r"^(?:turn |switch )?(?:the )?bluetooth (on|off)$|^(?:turn|switch) (on|off) (?:the )?bluetooth$", re.I)
WIFI = re.compile(r"^(?:turn |switch )?(?:the )?wi-?fi (on|off)$|^(?:turn|switch) (on|off) (?:the )?wi-?fi$", re.I)
BRIGHT = re.compile(r"^(?:set |turn |change )?(?:the )?(?:screen )?brightness (?:to |at )?(\d{1,3})\s*(?:%|percent)?$", re.I)
SITE_SEARCH = re.compile(r"^(?:search|look up|find)\s+(?:on\s+)?(youtube|amazon|flipkart|google maps|maps|google|"
                         r"wikipedia|github|myntra)\s+(?:for\s+)?(.+)$|^(?:search|look up|find)\s+(.+?)\s+on\s+"
                         r"(youtube|amazon|flipkart|google maps|maps|google|wikipedia|github|myntra)$", re.I)
SAY = re.compile(r"^(?:say|tell (?:him|her|them|everyone|everybody|my (?:dad|father|mom|mother|mum|friend|"
                 r"brother|sister|roommate|parents|family)))\s+(?:that\s+)?(.+)$", re.I)

# research routing
DEEP = re.compile(
    r"\b(research|in[- ]depth|detailed (report|analysis|comparison)|write (me )?a report|report on|deep dive|"
    r"compare|comparison|pros and cons|opportunit\w*|options for|career|internships?|jobs? (in|for|abroad|at)|"
    r"scholarships?|universit\w+|colleges?|masters? (in|of)|mba programs?|study abroad|abroad|"
    r"plan (a|my|our) (trip|vacation|holiday|itinerary|visit)|itinerary|trip to|travel plan|budget (trip|travel)|"
    r"best .{3,40} (under|below|within|for)|which .{3,30} should i buy|buying guide|recommend (me )?(a|some|the best)|"
    r"shortlist|market research|how (do|can|should) i (apply|get into|become|prepare for|start)|roadmap|"
    r"step[- ]by[- ]step plan|find (me )?(the best|options|places|courses|programs|companies))\b", re.I)
LOOKUP = re.compile(
    r"^(?:find out|look up|check|search(?: for)?|google|tell me|do you know|can you find|figure out)\b|"
    r"\b(today|tonight|tomorrow|yesterday|right now|currently|latest|recent|this (week|month|year|season)|"
    r"score|scores|playing|match|fixture|results?|won|winner|live|stadium|venue|price of|cost of|stock|"
    r"news about|weather in|released|release date|when is|when does|who is the (current|new)|how much is|"
    r"exchange rate|is it open|opening hours|20[2-3]\d)\b", re.I)
QUESTION = re.compile(r"^(who|what|when|where|which|how|is|are|was|were|did|does|do|will|can|has|have)\b", re.I)
AGENT = re.compile(
    r"\b(and then|after that|then (open|send|book|fill|download|save)|fill (in|out) (the|this|a) form|"
    r"book (a|me|the)|order (me|a|the)|apply (for|to) (this|the|it)|download (the|all|my)|organi[sz]e my|"
    r"clean up my|rename (all|these)|go through (my|the)|sign me up)\b", re.I)


def route(hub, text: str) -> Route:
    r = _route(hub, clean(text))
    if r.kind in ("chat", "web") and re.search(r"[.!?]\s+\S", text.strip()):
        # "I'm going to watch a movie. Can you reduce the volume to 40%?" -> act on the last sentence
        last = clean(re.split(r"(?<=[.!?])\s+", text.strip())[-1])
        r2 = _route(hub, last)
        if r2.kind == "done":
            return r2
    return r


def _route(hub, t: str) -> Route:
    tl = t.lower()
    if not t:
        return Route("done", f"Yes, {hub.address}?")

    # ── quiet mode ──
    if QUIET_OFF.search(tl) and len(tl.split()) <= 8:
        hub.set_quiet(False)
        return Route("done", f"I'm back, {hub.address}.")
    if QUIET_ON.search(tl) and len(tl.split()) <= 16 and not re.search(r"\b(music|song|spotify|video)\b", tl):
        hub.set_quiet(True)
        return Route("done", "Understood. I'll stay quiet until you say my name.")

    from . import controls, media
    # ── media ──
    if PAUSE.match(tl):
        return Route("done", media.control("pause"))
    if NEXT.match(tl):
        return Route("done", media.control("next"))
    if PREV.match(tl):
        return Route("done", media.control("previous"))
    if NOW_PLAYING.match(tl):
        np_ = media.now_playing()
        if np_ and np_.get("title"):
            return Route("done", f"This is {np_['title']}" + (f" by {np_['artist']}." if np_.get("artist") else "."))
        return Route("done", "I can't tell what's playing right now.")
    if RESUME.match(tl):
        return Route("done", media.play(hub, ""))
    m = PLAY.match(t)
    if m and not re.search(r"\b(game|chess|role|trick|video game|along|dumb|fair)\b", tl):
        what = re.sub(r"^(?:the |a |my )?(?:song|track|album|playlist) (?:called |named )?", "", m.group(1), flags=re.I)
        what = re.sub(r"\s+(?:songs?|music)$", "", what, flags=re.I) if len(what.split()) > 1 else what
        if what.lower().strip() in ("music", "songs", "a song", "something", "anything", "some songs", "tunes"):
            what = ""
        return Route("done", media.play(hub, what.strip(), (m.group(2) or "").lower()))
    m = SAY.match(t)
    if m:
        return Route("done", m.group(1).strip().rstrip(".") + ("" if m.group(1).strip()[-1:] in "!?." else "!"))

    # ── volume / screen / radios ──
    m = VOL_SET.match(tl)
    if m:
        v = num(m.group(1) or m.group(2) or "")
        if v is not None:
            return Route("done", controls.set_volume(v))
    if VOL_UP.match(tl):
        return Route("done", controls.change_volume(10))
    if VOL_DOWN.match(tl):
        return Route("done", controls.change_volume(-10))
    if MUTE.match(tl):
        return Route("done", controls.set_mute(True))
    if UNMUTE.match(tl):
        return Route("done", controls.set_mute(False))
    m = BRIGHT.match(tl)
    if m:
        return Route("done", controls.brightness(float(m.group(1))))
    m = BT.match(tl)
    if m:
        return Route("done", controls.bluetooth(m.group(1) or m.group(2)))
    m = WIFI.match(tl)
    if m:
        return Route("done", controls.wifi(m.group(1) or m.group(2)))
    if LOCK.match(tl):
        from . import desktop
        return Route("done", desktop.lock_pc())

    # ── time ──
    if TIME_Q.match(tl):
        return Route("done", f"It's {dt.datetime.now().strftime('%I:%M %p').lstrip('0')}.")
    if DATE_Q.match(tl):
        return Route("done", f"It's {dt.datetime.now().strftime('%A, %d %B %Y').replace(' 0', ' ')}.")

    # ── reminders & timers ──
    m = TIMER.match(tl)
    if m:
        n = num(m.group(1).replace(" an", "").replace(" a", "")) if m.group(1) else None
        if n:
            mins = n / 60 if m.group(2).startswith("s") else n * 60 if m.group(2).startswith("h") else n
            item = hub.reminders.add(m.group(3) or "Timer done", minutes=mins)
            return Route("done", f"Timer set for {_dur(mins)}.")
    m = REMIND_IN.match(t)
    if m:
        what, n, unit = (m.group(1), m.group(2), m.group(3)) if m.group(1) else (m.group(6), m.group(4), m.group(5))
        n = num(n.replace(" an", "").replace(" a", ""))
        if n and what:
            mins = n / 60 if unit.startswith("s") else n * 60 if unit.startswith("h") else n
            hub.reminders.add(what, minutes=mins)
            return Route("done", f"I'll remind you to {_you(what)} in {_dur(mins)}.")
    m = REMIND_AT.match(t)
    if m:
        what, at, day = (m.group(1), m.group(2), m.group(3)) if m.group(1) else (m.group(6), m.group(4), m.group(5))
        at = at.replace(".", ":").replace("a:m:", "am").replace("p:m:", "pm").replace(" ", "")
        try:
            due = hub.reminders.parse_when(None, at)
            day = (day or "").lower()
            if day == "tomorrow" and dt.datetime.fromtimestamp(due).date() == dt.date.today():
                due += 86400
            item = hub.reminders.add_at(what, due)
            return Route("done", f"Reminder set for {time.strftime('%I:%M %p', time.localtime(item['due'])).lstrip('0')}"
                                 f"{' tomorrow' if dt.datetime.fromtimestamp(item['due']).date() > dt.date.today() else ''}"
                                 f": {what}.")
        except ValueError:
            pass

    # ── sites & apps ──
    m = SITE_SEARCH.match(t)
    if m:
        from . import desktop
        site, q = (m.group(1), m.group(2)) if m.group(1) else (m.group(4), m.group(3))
        site = {"maps": "maps", "google maps": "maps"}.get(site.lower(), site.lower())
        if site in desktop.SEARCH_URLS:
            return Route("done", desktop.browser_search(q, site))
    m = CLOSE.match(t)
    if m and len(m.group(1).split()) <= 4 and not re.search(r"\b(door|window|eyes|deal|tab)\b", m.group(1), re.I):
        from . import apps
        out = apps.close_app(m.group(1))
        if out:
            return Route("done", out)
    m = OPEN.match(t)
    if m and len(m.group(1).split()) <= 5:
        target = re.sub(r"\s+(?:on|in) (?:my )?(?:browser|chrome|opera|edge)$", "", m.group(1), flags=re.I)
        prefer_web = bool(re.search(r"\b(on|in) (?:my )?(browser|chrome|opera|edge)\b", m.group(1), re.I))
        if not re.search(r"\b(and|then|with|search|find|about)\b", target, re.I):
            from . import apps
            out = apps.open_any(target, prefer_web, strict=True)
            if out:
                return Route("done", out)
    # a bare app name ("Spotify", "Google Chrome")
    if 1 <= len(tl.split()) <= 3 and not QUESTION.match(tl):
        from . import apps
        entry, score = apps.index().match(t)
        if entry and score >= 95:
            return Route("done", apps.open_any(t))

    # ── where should the rest go? ──
    if AGENT.search(tl) and len(tl.split()) >= 6:
        return Route("agent", query=t)
    if DEEP.search(tl) and len(tl.split()) >= 4:
        return Route("deep", query=t)
    if LOOKUP.search(tl) and (QUESTION.match(tl) or re.match(r"^(find out|look up|check|search|google|tell me|"
                                                            r"can you find|figure out|do you know)", tl)):
        if not re.search(r"\b(remind|calendar|agenda|schedule|inbox|messages?|e-?mails?|notifications?|"
                         r"reminders?|my screen|my files?|my folder|my pc|my laptop|on screen)\b", tl):
            return Route("web", query=t)
    return Route("chat", query=t)


def _dur(mins: float) -> str:
    if mins < 1:
        return f"{int(round(mins * 60))} seconds"
    if mins < 60:
        return f"{int(round(mins))} minute{'s' if round(mins) != 1 else ''}"
    h = mins / 60
    return f"{h:g} hour{'s' if h != 1 else ''}"


def _you(what: str) -> str:
    return re.sub(r"\bmy\b", "your", re.sub(r"\bme\b", "you", what, flags=re.I), flags=re.I)
