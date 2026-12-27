"""Tier 0 — the Open-Meteo weather client (offline; injected HTTP transport)."""
from __future__ import annotations

from datetime import date

import pytest

from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.weather import (
    Place,
    WeatherClient,
    days_ahead,
    describe_code,
    named_weekday,
    names_a_place,
    nominatives,
)


def _client(*, forecast=None, geo=None):
    def transport(url):
        if "geocoding-api" in url:
            return {"results": geo if geo is not None else []}
        return {"current": forecast or {
            "temperature_2m": 12.5, "apparent_temperature": 11.0,
            "weather_code": 61, "wind_speed_10m": 8.0,
        }}
    return WeatherClient(transport=transport)


def test_default_location_is_krakow():
    c = WeatherClient(transport=lambda url: {"current": {}})
    assert c.default_place.name == "Kraków"
    assert round(c.default_place.latitude, 1) == 50.1


def test_current_parses_open_meteo_payload():
    cond = _client().current()
    assert cond.place == "Kraków"
    assert cond.temperature == 12.5 and cond.feels_like == 11.0
    assert cond.wind_speed == 8.0 and cond.code == 61
    assert cond.units_temp == "°C" and cond.units_wind == "km/h"


def test_current_uses_passed_place():
    cond = _client().current(Place("London", 51.5, -0.12))
    assert cond.place == "London"


def test_geocode_resolves_named_city():
    c = _client(geo=[{"name": "Warszawa", "latitude": 52.23, "longitude": 21.01}])
    place = c.geocode("Warszawa")
    assert place is not None and place.name == "Warszawa"
    assert round(place.latitude, 1) == 52.2


def test_geocode_returns_none_when_not_found():
    assert _client(geo=[]).geocode("Xyzzy") is None


def _atlas(*towns: str) -> WeatherClient:
    """A geocoder that, like Open-Meteo, also matches by prefix."""
    from urllib.parse import parse_qs, urlparse

    def transport(url: str) -> dict:
        q = parse_qs(urlparse(url).query)["name"][0].casefold()
        return {"results": [{"name": t, "latitude": 1.0, "longitude": 2.0}
                            for t in towns if t.casefold().startswith(q)]}

    return WeatherClient(transport=transport)


def test_a_city_after_w_is_found_by_its_name():
    """26.12: "pogoda w Gdańsku" was answered for the default place."""
    c = _atlas("Gdańsk", "Warszawa", "Krakowiec", "Kraków", "Łodzia", "Łódź", "Zakopane",
               "Katowice", "Poznań", "Wrocław", "Sopot", "Gdynia", "Bydgoszcz", "Londyn")
    for said, name in (("Gdańsku", "Gdańsk"), ("Warszawie", "Warszawa"), ("Krakowie", "Kraków"),
                       ("Łodzi", "Łódź"), ("Zakopanem", "Zakopane"), ("Katowicach", "Katowice"),
                       ("Poznaniu", "Poznań"), ("Wrocławiu", "Wrocław"), ("Sopocie", "Sopot"),
                       ("Gdyni", "Gdynia"), ("Bydgoszczy", "Bydgoszcz"), ("Londynie", "Londyn"),
                       ("Gdańsk", "Gdańsk"), ("Kraków", "Kraków")):
        place = c.geocode(said, "pl")
        assert place is not None and place.name == name, said
    assert c.geocode("Xyzzyqwu", "pl") is None


def test_the_asked_name_wins_and_english_is_left_alone():
    assert nominatives("Gdańsku")[0] == "Gdańsku" and "Gdańsk" in nominatives("Gdańsku")
    assert nominatives("Nowym Sączu") == ["Nowym Sączu", "Nowy Sącz"]
    assert "Zielona Góra" in nominatives("Zielonej Górze")
    assert "Tarnowskie Góry" in nominatives("Tarnowskich Górach")
    assert nominatives("New York") == ["New York"] and nominatives("Nowy Sącz") == ["Nowy Sącz"]
    asked: list[str] = []

    def transport(url: str) -> dict:
        asked.append(url)
        return {"results": []}

    assert WeatherClient(transport=transport).geocode("Bury", "en") is None
    assert len(asked) == 1  # no Polish endings tried in English
    # no exact name anywhere → the first result, as before
    only = WeatherClient(transport=lambda _u: {"results": [{"name": "Krakowiec", "latitude": 1, "longitude": 2}]})
    assert only.geocode("Krakowie", "pl").name == "Krakowiec"


def test_describe_code_is_bilingual():
    assert describe_code(0, "pl") == "bezchmurnie"
    assert describe_code(0, "en") == "clear sky"
    assert describe_code(95, "pl") == "burza"
    assert "unknown" in describe_code(123, "en")


def _rain_client(*, now="2026-07-11T11:00", days_max=(76, 40), hourly=None):
    times = ["2026-07-11T09:00", "2026-07-11T10:00", "2026-07-11T11:00",
             "2026-07-11T12:00", "2026-07-11T13:00", "2026-07-11T14:00"]
    probs = [10, 20, 30, 80, 50, 40]
    if hourly is not None:
        times, probs = hourly

    def transport(url):
        if "geocoding-api" in url:
            return {"results": []}
        return {
            "current": {"time": now, "temperature_2m": 19.0},
            "daily": {"time": ["2026-07-11", "2026-07-12"],
                      "precipitation_probability_max": list(days_max)},
            "hourly": {"time": times, "precipitation_probability": probs},
        }
    return WeatherClient(transport=transport)


def test_rain_today_and_tomorrow_maxima():
    o = _rain_client().rain()
    assert o.today_max == 76 and o.tomorrow_max == 40


def test_rain_peak_hour_from_now_onward():
    # now=11:00 → the window starts at 11:00; peak is the 12:00 bucket at 80%.
    o = _rain_client().rain()
    assert o.peak_hour == 12 and o.peak_prob == 80
    assert o.next_hours[0] == (11, 30)          # starts at "now", not midnight


def test_rain_ignores_past_hours():
    # A big spike at 10:00 (before now=11:00) must not become the peak.
    hourly = (["2026-07-11T10:00", "2026-07-11T11:00", "2026-07-11T12:00"],
              [99, 20, 45])
    o = _rain_client(hourly=hourly).rain()
    assert o.peak_hour == 12 and o.peak_prob == 45  # 99% at 10:00 is in the past


def test_rain_asks_for_a_third_day_only_for_the_day_after():
    urls: list[str] = []

    def transport(url):
        urls.append(url)
        return {"current": {}, "daily": {"precipitation_probability_max": [76, 40, 15]}}

    c = WeatherClient(transport=transport)
    assert c.rain().day_after_max is None and "forecast_days=2" in urls[-1]
    assert c.rain(ahead=2).day_after_max == 15 and "forecast_days=3" in urls[-1]


def test_rain_handles_missing_daily():
    o = _rain_client(days_max=()).rain()
    assert o.today_max is None and o.tomorrow_max is None


def _daily_client(urls, **daily):
    def transport(url):
        urls.append(url)
        return {"current": {"temperature_2m": 4.0, "weather_code": 0},
                "daily": {"precipitation_probability_max": [10, 60, 80],
                          "temperature_2m_max": [5.0, 7.4, 9.0],
                          "temperature_2m_min": [1.0, -2.2, 3.0],
                          "weather_code": [0, 61, 3], **daily}}
    return WeatherClient(transport=transport)


def test_day_reads_the_asked_day():
    urls: list[str] = []
    c = _daily_client(urls)
    f = c.day(1, Place("Gdańsk", 54.35, 18.65))
    assert f is not None and f.place == "Gdańsk"
    assert (f.code, f.rain_prob, f.temp_min, f.temp_max) == (61, 60, -2.2, 7.4)
    assert "forecast_days=2&" in urls[-1]          # the request covers tomorrow
    after = c.day(2)
    assert after is not None and (after.code, after.temp_max) == (3, 9.0)
    assert "forecast_days=3&" in urls[-1]


def test_day_is_none_when_the_day_is_missing():
    assert _client().day(1) is None                                   # no daily data
    assert _daily_client([], temperature_2m_max=[5.0]).day(1) is None  # today only
    assert _daily_client([], weather_code=[0, None]).day(1) is None


def test_day_without_rain_data_still_answers():
    f = _daily_client([], precipitation_probability_max=[10, None]).day(1)
    assert f is not None and f.rain_prob is None


def test_days_ahead():
    for text, n in (("", 0), ("dziś", 0), ("jutro", 1), ("tomorrow", 1),
                    ("pojutrze", 2), ("the day after tomorrow", 2)):
        assert days_ahead(text) == n, text


def test_a_part_of_the_day_is_not_looked_up_as_a_city():
    c = _client(geo=[{"name": "Nocy", "latitude": 1.0, "longitude": 1.0}])
    for text in ("nocy", "południe", "the morning"):
        assert c.geocode(text) is None, text


def test_imperial_units_when_configured(monkeypatch, tmp_path):
    # A weather.yaml with imperial units flips the unit labels.
    (tmp_path / "weather.yaml").write_text(
        "version: 1\nunits: imperial\ndefault_location:\n"
        "  name: Kraków\n  latitude: 50.06\n  longitude: 19.94\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("BLAZEN_CONFIG_ROOT", str(tmp_path))
    c = _client(forecast={"temperature_2m": 60.0, "apparent_temperature": 58.0,
                          "weather_code": 0, "wind_speed_10m": 5.0})
    cond = c.current()
    assert cond.units_temp == "°F" and cond.units_wind == "mph"


def test_a_time_after_w_is_not_a_city() -> None:
    for t in ("nocy", "sobotę", "piątek", "tym tygodniu", "ciągu dnia", "najbliższych dniach",
              "weekend", "the morning", "", None):
        assert not names_a_place(t), t
    for t in ("Gdańsku", "Nowym Sączu", "Sobótce"):
        assert names_a_place(t), t


# -- a weekday ("czy w sobotę będzie padać", 2026-12-27) ----------------------
_SUNDAY = date(2026, 12, 27)


@pytest.mark.parametrize(("text", "n"), [
    ("poniedziałek", 1), ("poniedzialek", 1), ("wtorek", 2), ("środa", 3), ("środę", 3), ("srode", 3),
    ("czwartek", 4), ("piątek", 5), ("piatek", 5), ("sobota", 6), ("Sobotę", 6), ("sobote", 6),
    ("monday", 1), ("Tuesday", 2), ("wednesday", 3), ("thursday", 4), ("Friday", 5), ("saturday", 6),
    # today's own name is today, never the day a week from now
    ("niedziela", 0), ("niedzielę", 0), ("niedziele", 0), ("Sunday", 0),
    # a whole question; "jutro" is the nearer word for the day
    ("jaka pogoda w piątek w Gdańsku", 5), ("weather in London on Friday", 5),
    ("jaka pogoda jutro, bo w sobotę wyjazd", 1), ("pojutrze", 2), ("w Sobótce", 0),
])
def test_days_ahead_to_a_weekday(text, n):
    assert days_ahead(text, _SUNDAY) == n


def test_days_ahead_to_a_weekday_counts_from_the_given_day():
    assert [days_ahead("w sobotę", date(2026, 12, 21 + i)) for i in range(7)] == [5, 4, 3, 2, 1, 0, 6]


def test_the_first_weekday_named_is_the_asked_one():
    assert named_weekday("w sobotę i w niedzielę") == 5
    assert named_weekday("on Sunday or on Monday") == 6
    assert named_weekday("jutro") is None and named_weekday("dziś") is None


def test_rain_asks_for_as_many_days_as_the_weekday_needs():
    urls: list[str] = []

    def transport(url):
        urls.append(url)
        return {"current": {}, "daily": {"precipitation_probability_max": [1, 2, 3, 4, 5, 6, None]}}

    c = WeatherClient(transport=transport)
    assert c.rain(ahead=5).asked_max == 6 and "forecast_days=6" in urls[-1]
    assert c.rain(ahead=6).asked_max is None and "forecast_days=7" in urls[-1]


def test_a_weekday_with_more_words_is_not_a_city():
    assert not names_a_place("sobotę i")
    assert names_a_place("Sobótce")
