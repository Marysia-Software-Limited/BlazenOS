"""Weather adapter — current conditions via Open-Meteo (keyless, on-device).

The "jaka pogoda" / "what's the weather" intent. Open-Meteo needs **no API
key** and is a plain HTTP+JSON service (not a cloud LLM), so it fits the
on-device contract better than routing weather through Gemini. Default location
is **Kraków** (Polish-first, per ``configs/weather.yaml``); other cities are
resolved by name via Open-Meteo's geocoding endpoint.

No SDK — just ``urllib`` — and the HTTP ``transport`` is injectable so tests run
fully offline and deterministically (mirrors :mod:`blazend.domains.ai_orchestrator.adapters.rpi5.assistant.gemini`).
"""

from __future__ import annotations

import json
import logging
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from blazend.config import load
from blazend.i18n import msg, table

log = logging.getLogger(__name__)

_FORECAST = (
    "https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}"
    "&current=temperature_2m,apparent_temperature,weather_code,wind_speed_10m"
    "&daily=precipitation_probability_max,temperature_2m_max,temperature_2m_min,weather_code"
    "&forecast_days={days}&wind_speed_unit={wind}&temperature_unit={temp}&timezone=auto"
)
# Rain-focused query: daily max probability across `days`, plus an hourly
# probability track so Jessica can say WHEN it will rain ("koło 15:00"). `current`
# is fetched only for its `time` (to locate "now" in the hourly arrays — no local
# clock math). timezone=auto so hourly times are local.
_RAIN = (
    "https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}"
    "&current=temperature_2m"
    "&hourly=precipitation_probability"
    "&daily=precipitation_probability_max"
    "&forecast_days={days}&timezone=auto"
)
_GEOCODE = "https://geocoding-api.open-meteo.com/v1/search?name={q}&count=1&language={lang}&format=json"

# "pogoda jutro w nocy", "tomorrow in the morning": a time after "w"/"in", never
# a city to look up.
_NOT_A_PLACE = re.compile(
    r"(nocy|dzie(ń|n)|po(ł|l)udnie|ci(ą|a)gu \w+|weekend|(the )?(morning|afternoon|evening)"
    r"|(poniedzia(ł|l)ek|wtorek|(ś|s)rod(ę|e)|czwartek|pi(ą|a)tek|sobot(ę|e)|niedziel(ę|e))( .*)?"
    r"|(tym|przysz(ł|l)ym) tygodniu|najbli(ż|z)sz\w+ \w+|tej chwili)",
    re.IGNORECASE,
)


def names_a_place(text: str | None) -> bool:
    """Whether the words caught after "w" / "in" can be a city at all — a time
    ("w nocy", "w sobotę", "in the morning") is not."""
    words = (text or "").strip()
    return bool(words) and not _NOT_A_PLACE.fullmatch(words)

# "w Gdańsku", "w Warszawie": after "w" a Polish city stands in the locative, which
# the geocoder does not know (2026-12-26: every such question was answered for the
# default place). Endings → what to try in their place, the likeliest first.
_LOCATIVE: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("owie", ("ów", "owo")),      # Krakowie → Kraków, Wejherowie → Wejherowo
    ("awiu", ("aw",)),            # Wrocławiu → Wrocław
    ("niu", ("ń", "nie")),        # Poznaniu → Poznań, Zakopaniu
    ("ach", ("e", "y", "i")),     # Katowicach → Katowice, Tychach → Tychy
    ("odzi", ("ódź",)),           # Łodzi → Łódź
    ("cie", ("t", "ta")),         # Sopocie → Sopot
    ("nie", ("n", "no", "na")),   # Londynie → Londyn, Gnieźnie, Gdyni(e)
    ("ie", ("a", "", "o")),       # Warszawie → Warszawa, Rzymie → Rzym, Lublinie
    ("em", ("e",)),               # Zakopanem → Zakopane
    ("ni", ("nia",)),             # Gdyni → Gdynia
    ("y", ("", "a")),             # Bydgoszczy → Bydgoszcz
    ("u", ("",)),                 # Gdańsku → Gdańsk
)


_ADJECTIVE: tuple[tuple[str, str], ...] = (  # "Nowym Sączu", "Zielonej Górze", "Tarnowskich Górach"
    ("ym", "y"), ("im", "i"), ("ej", "a"), ("ych", "e"), ("ich", "ie"),
)
_LAST_WORD: tuple[tuple[str, tuple[str, ...]], ...] = (("rze", ("ra", "r")), *_LOCATIVE)  # Górze → Góra


def _basic(word: str, table: tuple[tuple[str, tuple[str, ...]], ...]) -> list[str]:
    low = word.lower()
    for ending, swaps in table:
        if low.endswith(ending) and len(word) > len(ending) + 1:
            return [word[: -len(ending)] + swap for swap in swaps]
    return []


def nominatives(place: str) -> list[str]:
    """``place`` and what it may be the Polish locative of: one word by its ending,
    two words as adjective + noun. At most five names."""
    out = [place]
    words = place.split()
    if len(words) == 1 and len(place) > 4:
        low = place.lower()
        for ending, swaps in _LOCATIVE:
            if low.endswith(ending):
                out += [place[: -len(ending)] + swap for swap in swaps]
    elif len(words) == 2:
        first = _basic(words[0], tuple((e, (s,)) for e, s in _ADJECTIVE))
        if first:
            out += [f"{first[0]} {last}" for last in _basic(words[1], _LAST_WORD)]
    return list(dict.fromkeys(out))[:5]


# A transport takes a URL and returns parsed JSON (GET only — Open-Meteo).
Transport = Callable[[str], dict[str, Any]]

def describe_code(code: int, lang: str) -> str:
    """WMO weather-code → short spoken description, from the message catalog
    (``tables.weather_codes``; unknown codes → ``weather.unknown_conditions``)."""
    return table("weather_codes", code, lang,
                 default=msg("weather.unknown_conditions", lang))


# The weekdays as a question names them, Monday first ("w sobotę", "on Saturday").
_WEEKDAYS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(rf"\b(?:{names})\b", re.IGNORECASE) for names in (
        "poniedzia[łl]ek|monday", "wtorek|tuesday", "[śs]rod[aęe]|wednesday", "czwartek|thursday",
        "pi[ąa]tek|friday", "sobot[aęe]|saturday", "niedziel[aęe]|sunday",
    )
)


def _near_day(text: str) -> int:
    """1 for "jutro" / "tomorrow", 2 for "pojutrze" / "the day after tomorrow", else 0."""
    if re.search(r"\bpojutrze\b|\bday after tomorrow\b", text, re.IGNORECASE):
        return 2
    return 1 if re.search(r"\bjutro\b|\btomorrow\b", text, re.IGNORECASE) else 0


def named_weekday(text: str) -> int | None:
    """The weekday (0 Monday … 6 Sunday) a weather question asks about: the first one
    named, or ``None`` — also when "jutro" / "pojutrze" says the day."""
    if _near_day(text):
        return None
    found = [(m.start(), i) for i, day in enumerate(_WEEKDAYS) if (m := day.search(text))]
    return min(found)[1] if found else None


def without_weekday(text: str) -> str:
    """The question without its weekdays ("w sobotę", "on Saturday"), so that what is
    left after "w" / "in" is the city."""
    for day in _WEEKDAYS:
        text = re.sub(rf"(?:\b(?:we?|na|on|for)\s+)?(?:\bthis\s+)?{day.pattern}", " ", text, flags=re.IGNORECASE)
    return " ".join(text.split())


def days_ahead(text: str, today: date | None = None) -> int:
    """Which day a weather question is about: 0 today, 1 "jutro" / "tomorrow",
    2 "pojutrze" / "the day after tomorrow"; a weekday is the next such day counted
    from ``today`` (default: the local date), 0 when today is one."""
    weekday = named_weekday(text)
    if weekday is None:
        return _near_day(text)
    return (weekday - (today or date.today()).weekday()) % 7


class WeatherError(RuntimeError):
    """Raised when a weather lookup cannot be performed."""


@dataclass
class Conditions:
    """A resolved current-weather snapshot plus today's forecast (rain + range)."""

    place: str
    temperature: float
    feels_like: float
    wind_speed: float
    code: int
    units_temp: str = "°C"
    units_wind: str = "km/h"
    rain_prob: int | None = None   # today's max precipitation probability, %
    temp_max: float | None = None  # today's high
    temp_min: float | None = None  # today's low


@dataclass
class DayForecast:
    """The forecast for one coming day, from the daily data alone."""

    place: str
    code: int
    temp_min: float
    temp_max: float
    units_temp: str = "°C"
    rain_prob: int | None = None   # the day's max precipitation probability, %


@dataclass
class RainOutlook:
    """A rain-focused forecast: today's + tomorrow's max chance, and when it peaks.

    ``next_hours`` is ``[(local_hour, prob_pct)]`` over the coming window; ``peak_*``
    is the highest-probability hour in that window (``None`` when no hourly data or
    the window is dry). ``today_max`` / ``tomorrow_max`` are the daily maxima."""

    place: str
    today_max: int | None = None
    tomorrow_max: int | None = None
    day_after_max: int | None = None  # asked for only with ``ahead=2``
    asked_max: int | None = None      # the day ``ahead`` days from today
    next_hours: list[tuple[int, int]] = field(default_factory=list)
    peak_hour: int | None = None
    peak_prob: int | None = None


@dataclass
class Place:
    name: str
    latitude: float
    longitude: float


def _http_get(url: str) -> dict[str, Any]:
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:  # noqa: S310 (fixed host)
            result: dict[str, Any] = json.loads(resp.read().decode("utf-8"))
            return result
    except urllib.error.HTTPError as e:  # pragma: no cover - network path
        raise WeatherError(f"weather HTTP {e.code}") from e
    except urllib.error.URLError as e:  # pragma: no cover - network path
        raise WeatherError(f"weather service unreachable: {e.reason}") from e


class WeatherClient:
    """Thin Open-Meteo client. Default location + units from ``weather.yaml``."""

    def __init__(self, *, config_name: str = "weather", transport: Transport | None = None) -> None:
        self._transport = transport or _http_get
        # Load defaults defensively — works even with no config root (tests).
        name, lat, lon, units, geo = "Kraków", 50.0614, 19.9366, "metric", True
        days, window, peak = 2, 8, 40
        try:
            cfg = load(config_name)
            loc = cfg.get("default_location", {}) or {}
            name = str(loc.get("name", name))
            lat = float(loc.get("latitude", lat))
            lon = float(loc.get("longitude", lon))
            units = str(cfg.get("units", units))
            geo = bool(cfg.get("allow_geocoding", geo))
            days = int(cfg.get("forecast_days", days))
            window = int(cfg.get("hourly_window_h", window))
            peak = int(cfg.get("rain_peak_threshold", peak))
        except Exception:  # noqa: BLE001 — missing/unreadable config → Kraków defaults
            pass
        self.default_place = Place(name, lat, lon)
        self._metric = units != "imperial"
        self._allow_geocoding = geo
        self._forecast_days = max(1, min(days, 7))       # Open-Meteo daily cap
        self._hourly_window = max(1, min(window, 24))
        self._peak_threshold = peak                       # below this, "kiedy" says "raczej sucho"

    @property
    def available(self) -> bool:
        return True  # keyless; only the network itself can fail (raised at call)

    def geocode(self, place: str, lang: str = "pl") -> Place | None:
        """Resolve a city name → coordinates (or ``None`` if not found/disabled)."""
        if not self._allow_geocoding or not names_a_place(place):
            return None
        # The geocoder also matches by prefix ("Krakowie" → Krakowiec), so a result
        # with exactly the asked name wins over the first result of an earlier form.
        first: Place | None = None
        for name in nominatives(place.strip()) if lang == "pl" else [place.strip()]:
            url = _GEOCODE.format(q=urllib.parse.quote(name), lang=lang)
            for r in self._transport(url).get("results") or []:
                found = Place(str(r.get("name", name)), float(r["latitude"]), float(r["longitude"]))
                if found.name.casefold() == name.casefold():
                    return found
                first = first or found
        return first

    def _fetch(self, p: Place, *, days: int) -> dict[str, Any]:
        temp_unit = "celsius" if self._metric else "fahrenheit"
        wind_unit = "kmh" if self._metric else "mph"
        return self._transport(_FORECAST.format(
            lat=p.latitude, lon=p.longitude, wind=wind_unit, temp=temp_unit, days=days))

    def current(self, place: Place | None = None) -> Conditions:
        """Fetch current conditions for ``place`` (default location if None)."""
        p = place or self.default_place
        data = self._fetch(p, days=1)
        cur = data.get("current") or {}
        daily = data.get("daily") or {}

        def _first(key: str) -> float | None:
            seq = daily.get(key) or []
            try:
                return float(seq[0]) if seq else None
            except (TypeError, ValueError):
                return None

        rain = _first("precipitation_probability_max")
        try:
            return Conditions(
                place=p.name,
                temperature=float(cur["temperature_2m"]),
                feels_like=float(cur.get("apparent_temperature", cur["temperature_2m"])),
                wind_speed=float(cur.get("wind_speed_10m", 0.0)),
                code=int(cur.get("weather_code", -1)),
                units_temp="°C" if self._metric else "°F",
                units_wind="km/h" if self._metric else "mph",
                rain_prob=int(rain) if rain is not None else None,
                temp_max=_first("temperature_2m_max"),
                temp_min=_first("temperature_2m_min"),
            )
        except (KeyError, TypeError, ValueError) as e:
            raise WeatherError(f"unexpected weather response: {data!r}"[:200]) from e

    def day(self, ahead: int, place: Place | None = None) -> DayForecast | None:
        """The forecast ``ahead`` days from today, or ``None`` when the service
        has no sky or no temperatures for that day — never another day's numbers."""
        p = place or self.default_place
        daily = self._fetch(p, days=ahead + 1).get("daily") or {}

        def _at(key: str) -> float | None:
            seq = daily.get(key) or []
            try:
                return float(seq[ahead])
            except (IndexError, TypeError, ValueError):
                return None

        code, low, high = _at("weather_code"), _at("temperature_2m_min"), _at("temperature_2m_max")
        if code is None or low is None or high is None:
            return None
        rain = _at("precipitation_probability_max")
        return DayForecast(
            place=p.name,
            code=int(code),
            units_temp="°C" if self._metric else "°F",
            rain_prob=int(rain) if rain is not None else None,
            temp_min=low,
            temp_max=high,
        )

    def say_day(self, ahead: int, place: Place | None, lang: str, *,
                weekday: int | None = None) -> tuple[str, str, dict[str, Any]]:
        """The spoken forecast ``ahead`` days from today, as ``(action, text,
        payload)`` — one answer for the tools and the engine. A day asked for by its
        ``weekday`` (0 Monday) is said that way: "w sobotę", not "jutro"."""
        try:
            f = self.day(ahead, place)
        except WeatherError as e:
            log.warning("weather lookup failed (%s)", e)
            return "error", msg("weather.unavailable", lang), {"reason": "weather_failed"}
        if f is None:
            text = (msg("weather.day_unavailable", lang, day=table("forecast_days", ahead, lang))
                    if weekday is None else
                    msg("weather.weekday_unavailable", lang, day=table("for_days", weekday, lang)))
            return "error", text, {"reason": "no_forecast"}
        day = (table("forecast_days", ahead, lang) if weekday is None
               else table("on_days", weekday, lang))
        lo, hi = round(f.temp_min), round(f.temp_max)
        rain = (msg("weather.day_rain_prefix", lang, prob=f.rain_prob)
                if f.rain_prob is not None else "")
        text = msg("weather.day", lang, place=f.place, day=day, rain=rain,
                   desc=describe_code(f.code, lang),
                   rng=msg("weather.range_suffix", lang, lo=lo, hi=hi, units=f.units_temp))
        return "weather", text, {"place": f.place, "days_ahead": ahead, "temp_min": lo,
                                 "temp_max": hi, "code": f.code, "rain_prob": f.rain_prob}

    def rain(self, place: Place | None = None, *, ahead: int = 0) -> RainOutlook:
        """Rain-focused outlook for ``place``: today's + tomorrow's max chance, and
        the peak hour over the coming ``hourly_window_h`` (so Jessica can say WHEN).
        ``ahead`` ("pojutrze", a weekday) asks for that day too, when it is further than
        ``forecast_days`` gives."""
        p = place or self.default_place
        url = _RAIN.format(lat=p.latitude, lon=p.longitude, days=max(self._forecast_days, ahead + 1))
        data = self._transport(url)
        cur = data.get("current") or {}
        daily = data.get("daily") or {}
        hourly = data.get("hourly") or {}

        def _daymax(i: int) -> int | None:
            seq = daily.get("precipitation_probability_max") or []
            try:
                return int(seq[i]) if i < len(seq) and seq[i] is not None else None
            except (TypeError, ValueError):
                return None

        # Locate "now" in the hourly track by matching the current hour (string
        # compare on "YYYY-MM-DDTHH" — no local clock arithmetic).
        times = hourly.get("time") or []
        probs = hourly.get("precipitation_probability") or []
        now_key = str(cur.get("time", ""))[:13]
        start = next((i for i, t in enumerate(times) if str(t)[:13] >= now_key), 0) if now_key else 0

        next_hours: list[tuple[int, int]] = []
        for t, pr in zip(times[start:start + self._hourly_window],
                         probs[start:start + self._hourly_window], strict=False):
            if pr is None:
                continue
            try:
                next_hours.append((int(str(t)[11:13]), int(pr)))
            except (TypeError, ValueError):
                continue

        peak_hour = peak_prob = None
        if next_hours:
            peak_hour, peak_prob = max(next_hours, key=lambda hp: hp[1])

        return RainOutlook(
            place=p.name,
            today_max=_daymax(0),
            tomorrow_max=_daymax(1),
            day_after_max=_daymax(2) if ahead >= 2 else None,
            asked_max=_daymax(ahead),
            next_hours=next_hours,
            peak_hour=peak_hour,
            peak_prob=peak_prob,
        )


__all__ = [
    "WeatherClient",
    "Conditions",
    "DayForecast",
    "RainOutlook",
    "Place",
    "WeatherError",
    "days_ahead",
    "describe_code",
    "named_weekday",
    "without_weekday",
]
