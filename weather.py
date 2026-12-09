"""Live Open-Meteo weather for the user's default location."""
from __future__ import annotations

import json
import re
import time
import urllib.parse
import urllib.request

_CACHE = {"expires": 0.0, "text": "", "source": ""}
WEATHER_WORDS = re.compile(
    r"погод|дощ|сніг|вітер|вітр|температур|спек|холодн|мороз|опад|гроз|"
    r"одягн|на вулиц|прогноз|weather|rain|snow|wind", re.I
)
WEATHER_CODES = {
    0: "ясно", 1: "переважно ясно", 2: "мінлива хмарність", 3: "хмарно",
    45: "туман", 48: "туман", 51: "легка мряка", 53: "мряка", 55: "сильна мряка",
    61: "легкий дощ", 63: "дощ", 65: "сильний дощ", 66: "крижаний дощ", 67: "крижаний дощ",
    71: "легкий сніг", 73: "сніг", 75: "сильний сніг", 77: "сніжна крупа",
    80: "злива", 81: "злива", 82: "сильна злива", 85: "снігопад", 86: "сильний снігопад",
    95: "гроза", 96: "гроза з градом", 99: "гроза з градом",
}


def _get(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=15) as response:
        return json.load(response)


def _location() -> tuple[str, float, float]:
    query = urllib.parse.urlencode({"name": "Хотянівка", "count": 5, "language": "uk", "format": "json", "countryCode": "UA"})
    results = _get("https://geocoding-api.open-meteo.com/v1/search?" + query).get("results") or []
    if not results:
        raise RuntimeError("location not found")
    place = next((item for item in results if "Київ" in str(item.get("admin1", ""))), results[0])
    return place["name"], float(place["latitude"]), float(place["longitude"])


def weather_context(query: str) -> tuple[str, str] | None:
    if not WEATHER_WORDS.search(query):
        return None
    if _CACHE["expires"] > time.monotonic():
        return _CACHE["text"], _CACHE["source"]
    name, latitude, longitude = _location()
    params = urllib.parse.urlencode({
        "latitude": latitude, "longitude": longitude, "timezone": "Europe/Kyiv",
        "current": "temperature_2m,relative_humidity_2m,apparent_temperature,precipitation,weather_code,wind_speed_10m,wind_gusts_10m",
        "hourly": "temperature_2m,apparent_temperature,precipitation_probability,weather_code,wind_speed_10m",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,wind_speed_10m_max",
        "forecast_days": 3,
    })
    url = "https://api.open-meteo.com/v1/forecast?" + params
    result = _get(url)
    current = result["current"]
    units = result["current_units"]
    hourly_times = result["hourly"]["time"]
    start = max((index for index, value in enumerate(hourly_times) if value <= current["time"]), default=0)
    hourly = {key: value[start:start + 24] for key, value in result["hourly"].items()}
    lines = [
        f"Прогноз Open-Meteo для {name}, координати населеного пункту; оновлено {current['time']} Europe/Kyiv.",
        f"Зараз: {WEATHER_CODES.get(current['weather_code'], 'умови за кодом ' + str(current['weather_code']))}, "
        f"{current['temperature_2m']}{units['temperature_2m']}, відчувається {current['apparent_temperature']}{units['apparent_temperature']}, "
        f"вітер {current['wind_speed_10m']}{units['wind_speed_10m']}, пориви {current['wind_gusts_10m']}{units['wind_gusts_10m']}, "
        f"вологість {current['relative_humidity_2m']}%.",
        "Найближчі 24 години: " + json.dumps(hourly, ensure_ascii=False),
        "Прогноз на 3 доби: " + json.dumps(result["daily"], ensure_ascii=False),
        "Це прогноз, не гарантія; враховуй оновлення перед виходом.",
    ]
    source = "https://open-meteo.com/"
    _CACHE.update(expires=time.monotonic() + 900, text="\n".join(lines), source=source)
    return _CACHE["text"], source
