"""Weather note for a game.

- Completed games: nflverse schedules (roof, temp, wind). Schedules have no
  precipitation, so the note says "precip not recorded".
- Upcoming games: Open-Meteo forecast (free, no key) at the stadium's lat/lon,
  from the kickoff hour through 3 hours after. Summary = min temp, max wind,
  max precip chance. Open-Meteo only forecasts ~16 days ahead.

Flags (AGENTS.md): wind >= 15 mph, temp <= 32 F, precip >= 50%.
Dome / closed roof -> "indoors, no weather impact".

Stadium coordinates: src/nflmodel/stadiums.csv, keyed by schedules `stadium_id`
(nflverse has no stadium coordinates). Lat/lon from each stadium's Wikipedia
article (looked up Dec 2026). roof_type there is the stadium's physical roof
(dome / retractable / outdoors); the schedules `roof` column wins when it is set.
"""

from datetime import datetime, timedelta, timezone
from pathlib import Path

import polars as pl
import requests

from nflmodel import ingest, roles

STADIUMS_CSV = Path(__file__).with_name("stadiums.csv")
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
FORECAST_DAYS = 16  # Open-Meteo max horizon, counting today
GAME_HOURS = 3  # forecast window = kickoff hour .. kickoff hour + 3

WIND_MPH = 15
FREEZING_F = 32
PRECIP_PCT = 50

INDOOR_NOTE = "Indoors, no weather impact."


def load_stadiums():
    return pl.read_csv(STADIUMS_CSV)


# ---------- flags + note text ----------

def weather_flags(temp_f=None, wind_mph=None, precip_pct=None):
    """List of flags for the numbers given. None = unknown, never flagged."""
    flags = []
    if wind_mph is not None and wind_mph >= WIND_MPH:
        flags.append(f"windy (>= {WIND_MPH} mph)")
    if temp_f is not None and temp_f <= FREEZING_F:
        flags.append(f"freezing (<= {FREEZING_F}F)")
    if precip_pct is not None and precip_pct >= PRECIP_PCT:
        flags.append(f"precip likely (>= {PRECIP_PCT}%)")
    return flags


def _number_text(temp_f, wind_mph, precip_pct, precip_recorded):
    parts = []
    parts.append("temp not recorded" if temp_f is None else f"{temp_f:.0f}F")
    parts.append("wind not recorded" if wind_mph is None else f"wind {wind_mph:.0f} mph")
    if not precip_recorded:
        parts.append("precip not recorded")
    elif precip_pct is not None:
        parts.append(f"{precip_pct:.0f}% precip chance")
    return ", ".join(parts)


def _whole(value):
    return None if value is None else round(value)


def build_result(source, roof, temp_f=None, wind_mph=None, precip_pct=None,
                 precip_recorded=True, prefix=""):
    """Dict with numbers, flags and a one-line note.

    Numbers are rounded to whole units first, so the flags always agree with
    what the note shows (14.7 mph displays as 15 and is flagged windy).
    """
    temp_f = _whole(temp_f)
    wind_mph = _whole(wind_mph)
    precip_pct = _whole(precip_pct)
    flags = weather_flags(temp_f, wind_mph, precip_pct)
    note = prefix + _number_text(temp_f, wind_mph, precip_pct, precip_recorded) + "."
    if flags:
        note += " Flags: " + ", ".join(flags) + "."
    return {
        "source": source, "roof": roof, "temp_f": temp_f, "wind_mph": wind_mph,
        "precip_pct": precip_pct, "flags": flags, "note": note,
    }


def indoor_result(source, roof):
    return {
        "source": source, "roof": roof, "temp_f": None, "wind_mph": None,
        "precip_pct": None, "flags": [], "note": INDOOR_NOTE,
    }


def game_roof(schedule_roof, stadium_roof_type):
    """Schedules roof (dome/closed/open/outdoors) if set, else the stadium's roof type.

    Exception: nflverse marks some open-air international venues (MCG, Stade
    de France, Allianz Arena) as "dome". If our stadium table says the venue
    is outdoors, trust that instead.
    """
    if schedule_roof in ("dome", "closed") and stadium_roof_type == "outdoors":
        return "outdoors"
    if schedule_roof is not None:
        return schedule_roof
    return stadium_roof_type


# ---------- completed games ----------

def historical_weather(game):
    """`game` = one schedules row as a dict (plus `stadium_roof_type`)."""
    roof = game_roof(game["roof"], game.get("stadium_roof_type"))
    if roof in ("dome", "closed"):
        return indoor_result("schedule", roof)
    prefix = "Outdoors: "
    if roof == "open":
        prefix = "Roof open: "
    if roof == "retractable":  # schedule didn't record open/closed
        prefix = "Retractable roof (status not recorded): "
    return build_result("schedule", roof, game["temp"], game["wind"],
                        precip_recorded=False, prefix=prefix)


# ---------- upcoming games (Open-Meteo) ----------

def kickoff_hour(kickoff):
    return kickoff.replace(minute=0, second=0, microsecond=0)


def forecast_available(kickoff, now):
    """True if the whole game window falls inside Open-Meteo's 16-day horizon."""
    window_end = kickoff_hour(kickoff) + timedelta(hours=GAME_HOURS)
    last_day = now.date() + timedelta(days=FORECAST_DAYS - 1)
    return window_end.date() <= last_day


# Forecasts already fetched in this process: key -> (fetched at, json). A report grades
# every game of the week, so without this each report would re-fetch ~16 forecasts.
FORECAST_CACHE = {}
FORECAST_CACHE_MINUTES = 60


def fetch_forecast(lat, lon, kickoff, get=requests.get):
    """Raw Open-Meteo JSON for the game window (all times UTC). Cached for
    FORECAST_CACHE_MINUTES per (getter, place, window)."""
    start = kickoff_hour(kickoff)
    end = start + timedelta(hours=GAME_HOURS)
    key = (get, lat, lon, start)
    cached = FORECAST_CACHE.get(key)
    if cached and datetime.now(timezone.utc) - cached[0] < timedelta(minutes=FORECAST_CACHE_MINUTES):
        return cached[1]
    params = {
        "latitude": lat,
        "longitude": lon,
        "hourly": "temperature_2m,wind_speed_10m,precipitation_probability",
        "temperature_unit": "fahrenheit",
        "wind_speed_unit": "mph",
        "timezone": "GMT",
        "start_hour": start.strftime("%Y-%m-%dT%H:%M"),
        "end_hour": end.strftime("%Y-%m-%dT%H:%M"),
    }
    response = get(FORECAST_URL, params=params, timeout=30)
    response.raise_for_status()
    data = response.json()
    FORECAST_CACHE[key] = (datetime.now(timezone.utc), data)
    return data


def summarize_forecast(forecast_json, kickoff):
    """Min temp, max wind, max precip chance over kickoff hour .. +3 hours.

    Returns (temp_f, wind_mph, precip_pct); None where there is no data.
    """
    hourly = forecast_json["hourly"]
    start = kickoff_hour(kickoff).replace(tzinfo=None)
    end = start + timedelta(hours=GAME_HOURS)

    temps, winds, precips = [], [], []
    for i, time_text in enumerate(hourly["time"]):
        hour = datetime.fromisoformat(time_text)
        if start <= hour <= end:
            temps.append(hourly["temperature_2m"][i])
            winds.append(hourly["wind_speed_10m"][i])
            precips.append(hourly["precipitation_probability"][i])

    def safe(function, values):
        values = [v for v in values if v is not None]
        return function(values) if values else None

    return safe(min, temps), safe(max, winds), safe(max, precips)


def forecast_weather(game, kickoff, now, get=requests.get):
    """`game` = schedules row dict + stadium lat/lon/roof type. `kickoff` is UTC."""
    roof = game_roof(game["roof"], game.get("stadium_roof_type"))
    if roof in ("dome", "closed"):
        return indoor_result("forecast", roof)
    if not forecast_available(kickoff, now):
        return {
            "source": "forecast", "roof": roof, "temp_f": None, "wind_mph": None,
            "precip_pct": None, "flags": [],
            "note": "Forecast not available yet (Open-Meteo covers ~16 days ahead).",
        }

    data = fetch_forecast(game["lat"], game["lon"], kickoff, get)
    temp_f, wind_mph, precip_pct = summarize_forecast(data, kickoff)
    prefix = "Forecast: "
    if roof in ("open", "retractable"):
        prefix = "Retractable roof (may be closed). Forecast: "
    if game.get("location") == "Neutral":
        prefix = "Neutral site, check venue. " + prefix
    return build_result("forecast", roof, temp_f, wind_mph, precip_pct, prefix=prefix)


# ---------- wrapper ----------

def weather_for_game(game_id, schedules=None, now=None, get=requests.get):
    """Weather dict for one game: schedules data if it's final, else a forecast."""
    if schedules is None:
        schedules = ingest.load_schedules(int(game_id[:4]))
    if now is None:
        now = datetime.now(timezone.utc)

    game_table = schedules.filter(pl.col("game_id") == game_id)
    if game_table.height == 0:
        raise ValueError(f"game_id {game_id} not in schedules")
    stadiums = load_stadiums().select("stadium_id", "lat", "lon", pl.col("roof_type").alias("stadium_roof_type"))
    game = game_table.join(stadiums, on="stadium_id", how="left").row(0, named=True)

    if game["home_score"] is not None:
        return historical_weather(game)
    kickoff = roles.kickoff_utc(game_table)["kickoff_utc"][0]
    return forecast_weather(game, kickoff, now, get)


def week_weather(schedules, week, now=None, get=requests.get, weather_for=None):
    """Weather for every REG game of `week`: {game_id: weather dict}, plus the game_ids
    whose numbers are missing (outdoors with no forecast yet, or the fetch failed).
    Those get neutral weather in projections. `weather_for` defaults to weather_for_game
    (looked up at call time so tests can patch it)."""
    weather_for = weather_for or weather_for_game
    games = schedules.filter(pl.col("game_type") == "REG", pl.col("week") == week)
    by_game, missing = {}, []
    for game_id in games["game_id"]:
        try:
            info = weather_for(game_id, schedules=schedules, now=now, get=get)
        except requests.RequestException:
            info = {"source": "forecast", "roof": None, "temp_f": None, "wind_mph": None,
                    "precip_pct": None, "flags": [], "note": "Forecast fetch failed."}
        by_game[game_id] = info
        indoors = info["roof"] in ("dome", "closed")
        if not indoors and (info["temp_f"] is None or info["wind_mph"] is None):
            missing.append(game_id)
    return by_game, missing


if __name__ == "__main__":
    import sys

    print(weather_for_game(sys.argv[1]))
