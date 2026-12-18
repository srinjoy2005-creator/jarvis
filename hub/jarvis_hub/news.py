"""World updates: headlines from Google News RSS by topic and region, plus weather (Open-Meteo, no key)."""
from __future__ import annotations

import email.utils
import html
import logging
import re
import threading
import time
import xml.etree.ElementTree as ET
from urllib.parse import quote_plus

import httpx

log = logging.getLogger("jarvis.news")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) JarvisHub/2.0"}
SECTIONS = {"world": "WORLD", "nation": "NATION", "business": "BUSINESS", "technology": "TECHNOLOGY",
            "science": "SCIENCE", "health": "HEALTH", "sports": "SPORTS", "entertainment": "ENTERTAINMENT"}
WMO = {0: "clear sky", 1: "mainly clear", 2: "partly cloudy", 3: "overcast", 45: "fog", 48: "fog",
       51: "light drizzle", 53: "drizzle", 55: "heavy drizzle", 61: "light rain", 63: "rain", 65: "heavy rain",
       71: "light snow", 73: "snow", 75: "heavy snow", 80: "rain showers", 81: "rain showers",
       82: "violent showers", 95: "thunderstorm", 96: "thunderstorm with hail", 99: "thunderstorm with hail"}


def parse_rss(xml_text: str, topic: str) -> list[dict]:
    out = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return out
    for item in root.iter("item"):
        title = html.unescape(item.findtext("title") or "").strip()
        src_el = item.find("source")
        source = (src_el.text or "").strip() if src_el is not None else ""
        if source and title.endswith(" - " + source):
            title = title[: -len(source) - 3]
        try:
            ts = email.utils.parsedate_to_datetime(item.findtext("pubDate")).timestamp()
        except Exception:
            ts = time.time()
        out.append({"title": title, "source": source, "link": (item.findtext("link") or "").strip(),
                    "ts": ts, "topic": topic})
    return out


class News:
    def __init__(self, hub):
        self.hub = hub
        self.cache: dict[str, tuple[float, list]] = {}
        self.lock = threading.Lock()
        self.weather_cache: tuple[float, dict] | None = None
        self.geo_cache: dict[str, dict] = {}

    def _locale(self):
        s = self.hub.db.settings()
        region, lang = (s.get("news_region") or "IN").upper(), (s.get("news_language") or "en").lower()
        return region, lang, f"hl={lang}-{region}&gl={region}&ceid={region}:{lang}"

    def feed_url(self, topic: str) -> str:
        region, lang, loc = self._locale()
        t = topic.strip().lower()
        if t in ("top", "top stories", "headlines"):
            return f"https://news.google.com/rss?{loc}"
        if t in SECTIONS:
            return f"https://news.google.com/rss/headlines/section/topic/{SECTIONS[t]}?{loc}"
        return f"https://news.google.com/rss/search?q={quote_plus(topic)}+when:2d&{loc}"

    def headlines(self, topic: str = "top", limit: int = 10, max_age: float = 1800) -> list[dict]:
        key = f"{self._locale()[2]}|{topic.lower()}"
        with self.lock:
            hit = self.cache.get(key)
            if hit and time.time() - hit[0] < max_age:
                return hit[1][:limit]
        try:
            r = httpx.get(self.feed_url(topic), headers=UA, timeout=15, follow_redirects=True)
            r.raise_for_status()
            items = parse_rss(r.text, topic)
        except Exception as e:
            log.warning("news fetch failed for %s: %s", topic, e)
            return hit[1][:limit] if hit else []
        seen, uniq = set(), []
        for it in sorted(items, key=lambda i: -i["ts"]):
            k = re.sub(r"\W+", "", it["title"].lower())[:60]
            if k not in seen:
                seen.add(k)
                uniq.append(it)
        with self.lock:
            self.cache[key] = (time.time(), uniq)
        return uniq[:limit]

    def for_you(self, per_topic: int = 4) -> dict[str, list[dict]]:
        topics = ["Top"] + list(self.hub.db.settings().get("news_topics") or [])
        return {t: self.headlines(t, per_topic) for t in topics[:8]}

    def describe(self, topic: str = "top", limit: int = 8) -> str:
        items = self.headlines(topic, limit)
        if not items:
            return f"Couldn't fetch headlines for '{topic}' right now."
        return "\n".join(f"- {i['title']} ({i['source']}, {time.strftime('%d %b %H:%M', time.localtime(i['ts']))})"
                         for i in items)

    # ── weather ──
    def geocode(self, place: str) -> dict | None:
        if place in self.geo_cache:
            return self.geo_cache[place]
        r = httpx.get("https://geocoding-api.open-meteo.com/v1/search",
                      params={"name": place, "count": 1, "language": "en"}, timeout=10)
        res = (r.json().get("results") or [None])[0]
        if res:
            self.geo_cache[place] = res
        return res

    def weather(self, place: str = "", max_age: float = 1200) -> dict:
        place = place or self.hub.db.settings().get("location") or ""
        if not place:
            return {"error": "Set your city in Command Center > Settings to get weather."}
        if self.weather_cache and time.time() - self.weather_cache[0] < max_age and \
                self.weather_cache[1].get("place_query") == place:
            return self.weather_cache[1]
        try:
            g = self.geocode(place)
            if not g:
                return {"error": f"Couldn't find '{place}'."}
            r = httpx.get("https://api.open-meteo.com/v1/forecast", params={
                "latitude": g["latitude"], "longitude": g["longitude"], "timezone": "auto",
                "current": "temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m",
                "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max,weather_code",
                "forecast_days": 3}, timeout=10)
            d = r.json()
            cur, daily = d.get("current", {}), d.get("daily", {})
            w = {"place": f"{g.get('name')}, {g.get('country_code', '')}".strip(", "), "place_query": place,
                 "temp": cur.get("temperature_2m"), "feels": cur.get("apparent_temperature"),
                 "humidity": cur.get("relative_humidity_2m"), "wind": cur.get("wind_speed_10m"),
                 "code": cur.get("weather_code"), "text": WMO.get(cur.get("weather_code"), ""),
                 "days": [{"date": daily["time"][i], "max": daily["temperature_2m_max"][i],
                           "min": daily["temperature_2m_min"][i],
                           "rain": daily["precipitation_probability_max"][i],
                           "text": WMO.get(daily["weather_code"][i], "")} for i in range(len(daily.get("time", [])))]}
            self.weather_cache = (time.time(), w)
            return w
        except Exception as e:
            log.warning("weather failed: %s", e)
            return {"error": "Weather is unavailable right now."}

    def weather_text(self) -> str:
        w = self.weather()
        if "error" in w:
            return w["error"]
        today = w["days"][0] if w.get("days") else {}
        return (f"{w['place']}: {w['temp']}°C, {w['text']}, feels like {w['feels']}°C. "
                f"Today {today.get('min')}–{today.get('max')}°C, {today.get('rain', 0)}% chance of rain.")
