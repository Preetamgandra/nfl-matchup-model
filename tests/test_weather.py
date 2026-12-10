"""Tests for nflmodel.weather. No network: Open-Meteo calls are faked."""

from datetime import datetime, timedelta, timezone

import polars as pl
import pytest

from nflmodel import ingest, weather

UTC = timezone.utc


class FakeResponse:
    def __init__(self, data):
        self.data = data

    def raise_for_status(self):
        pass

    def json(self):
        return self.data


def fake_get(data, calls=None):
    """A stand-in for requests.get that returns `data` and records params."""
    def get(url, params=None, timeout=None):
        if calls is not None:
            calls.append(params)
        return FakeResponse(data)
    return get


def no_network(*args, **kwargs):
    raise AssertionError("should not call the API")


# Hours 17:00-23:00 UTC on 2026-12-06. The values outside 18-21 are extreme so
# a wrong window shows up in the summary.
CANNED = {
    "hourly": {
        "time": [f"2026-12-06T{h}:00" for h in range(17, 24)],
        "temperature_2m": [-10, 40, 35, 31, 38, -20, -30],
        "wind_speed_10m": [90, 5, 12, 9, 7, 80, 70],
        "precipitation_probability": [100, 10, 60, 20, 0, 100, 100],
    }
}


# ---------- flags at the exact thresholds ----------

def test_flags_thresholds():
    assert weather.weather_flags(wind_mph=15) == ["windy (>= 15 mph)"]
    assert weather.weather_flags(wind_mph=14.9) == []
    assert weather.weather_flags(temp_f=32) == ["freezing (<= 32F)"]
    assert weather.weather_flags(temp_f=32.1) == []
    assert weather.weather_flags(precip_pct=50) == ["precip likely (>= 50%)"]
    assert weather.weather_flags(precip_pct=49) == []
    assert weather.weather_flags() == []  # unknowns never flag
    assert len(weather.weather_flags(32, 15, 50)) == 3


# ---------- completed games (schedules) ----------

def test_historical_dome_and_closed_are_indoors():
    for roof in ["dome", "closed"]:
        result = weather.historical_weather({"roof": roof, "temp": None, "wind": None})
        assert result["note"] == weather.INDOOR_NOTE
        assert result["flags"] == []


def test_historical_outdoor_note_says_precip_not_recorded():
    result = weather.historical_weather({"roof": "outdoors", "temp": 28, "wind": 17})
    assert result["source"] == "schedule"
    assert result["precip_pct"] is None
    assert "precip not recorded" in result["note"]
    assert "28F" in result["note"] and "wind 17 mph" in result["note"]
    assert result["flags"] == ["windy (>= 15 mph)", "freezing (<= 32F)"]


def test_historical_missing_numbers_are_not_invented():
    result = weather.historical_weather({"roof": "outdoors", "temp": None, "wind": None})
    assert "temp not recorded" in result["note"]
    assert result["flags"] == []


def test_historical_null_roof_uses_stadium_type():
    game = {"roof": None, "stadium_roof_type": "dome", "temp": None, "wind": None}
    assert weather.historical_weather(game)["note"] == weather.INDOOR_NOTE


# ---------- forecast parsing + window ----------

def test_summarize_forecast_uses_kickoff_hour_to_plus_3():
    kickoff = datetime(2026, 12, 6, 18, 25, tzinfo=UTC)  # window 18:00-21:00
    temp, wind, precip = weather.summarize_forecast(CANNED, kickoff)
    assert temp == 31
    assert wind == 12
    assert precip == 60


def test_summarize_forecast_handles_missing_values():
    data = {"hourly": {"time": ["2026-12-06T18:00"], "temperature_2m": [None],
                       "wind_speed_10m": [None], "precipitation_probability": [None]}}
    kickoff = datetime(2026, 12, 6, 18, 0, tzinfo=UTC)
    assert weather.summarize_forecast(data, kickoff) == (None, None, None)


def test_fetch_forecast_params():
    calls = []
    kickoff = datetime(2026, 12, 7, 1, 15, tzinfo=UTC)  # 8:15 PM ET Sunday
    weather.fetch_forecast(40.0, -75.0, kickoff, get=fake_get(CANNED, calls))
    params = calls[0]
    assert params["temperature_unit"] == "fahrenheit"
    assert params["wind_speed_unit"] == "mph"
    assert params["start_hour"] == "2026-12-07T01:00"
    assert params["end_hour"] == "2026-12-07T04:00"
    assert "precipitation_probability" in params["hourly"]


def test_forecast_horizon():
    kickoff = datetime(2026, 12, 20, 18, 0, tzinfo=UTC)
    # Window ends Dec 20; Dec 5 + 15 days = Dec 20 -> still inside 16 days.
    assert weather.forecast_available(kickoff, datetime(2026, 12, 5, 12, tzinfo=UTC))
    assert not weather.forecast_available(kickoff, datetime(2026, 12, 4, 12, tzinfo=UTC))


def outdoor_game(**overrides):
    game = {"roof": "outdoors", "stadium_roof_type": "outdoors", "lat": 42.09,
            "lon": -71.26, "location": "Home"}
    game.update(overrides)
    return game


def test_forecast_beyond_16_days_says_not_available():
    kickoff = datetime(2026, 12, 6, 18, 0, tzinfo=UTC)
    now = kickoff - timedelta(days=20)
    result = weather.forecast_weather(outdoor_game(), kickoff, now, get=no_network)
    assert result["note"].startswith("Forecast not available yet")
    assert result["temp_f"] is None


def test_forecast_outdoor_note_and_flags():
    kickoff = datetime(2026, 12, 6, 18, 25, tzinfo=UTC)
    now = kickoff - timedelta(days=3)
    result = weather.forecast_weather(outdoor_game(), kickoff, now, get=fake_get(CANNED))
    assert result["source"] == "forecast"
    assert (result["temp_f"], result["wind_mph"], result["precip_pct"]) == (31, 12, 60)
    assert result["flags"] == ["freezing (<= 32F)", "precip likely (>= 50%)"]
    assert result["note"].startswith("Forecast: 31F, wind 12 mph, 60% precip chance.")


def test_forecast_dome_skips_api():
    kickoff = datetime(2026, 12, 6, 18, 0, tzinfo=UTC)
    game = outdoor_game(roof=None, stadium_roof_type="dome")
    result = weather.forecast_weather(game, kickoff, kickoff - timedelta(days=1), get=no_network)
    assert result["note"] == weather.INDOOR_NOTE


def test_forecast_retractable_may_be_closed():
    kickoff = datetime(2026, 12, 6, 18, 25, tzinfo=UTC)
    game = outdoor_game(roof=None, stadium_roof_type="retractable")
    result = weather.forecast_weather(game, kickoff, kickoff - timedelta(days=1), get=fake_get(CANNED))
    assert "may be closed" in result["note"]
    assert result["temp_f"] == 31


# ---------- weather_for_game picks the source ----------

def toy_schedule():
    rows = [
        # game_id, gameday, gametime, roof, temp, wind, stadium_id, location, home_score
        ("done", "2026-11-29", "13:00", "outdoors", 20, 5, "BOS00", "Home", 24),
        ("next", "2026-12-06", "13:25", None, None, None, "BOS00", "Home", None),
    ]
    schema = ["game_id", "gameday", "gametime", "roof", "temp", "wind", "stadium_id",
              "location", "home_score"]
    return pl.DataFrame(rows, schema=schema, orient="row")


def test_weather_for_game_completed_uses_schedule():
    result = weather.weather_for_game("done", schedules=toy_schedule(), get=no_network)
    assert result["source"] == "schedule"
    assert result["temp_f"] == 20


def test_weather_for_game_upcoming_uses_forecast():
    calls = []
    now = datetime(2026, 12, 3, 12, tzinfo=UTC)
    result = weather.weather_for_game("next", schedules=toy_schedule(), now=now,
                                      get=fake_get(CANNED, calls))
    assert result["source"] == "forecast"
    # 13:25 ET in December = 18:25 UTC -> same window as CANNED test above.
    assert calls[0]["start_hour"] == "2026-12-06T18:00"
    assert calls[0]["latitude"] == pytest.approx(42.091)
    assert result["temp_f"] == 31


def test_weather_for_game_unknown_id():
    with pytest.raises(ValueError):
        weather.weather_for_game("nope", schedules=toy_schedule())


# ---------- real data: stadium table ----------

def test_every_scheduled_stadium_has_coordinates():
    stadiums = weather.load_stadiums()
    assert stadiums["stadium_id"].is_unique().all()
    assert stadiums["lat"].is_between(-90, 90).all()
    assert stadiums["lon"].is_between(-180, 180).all()
    assert set(stadiums["roof_type"]) <= {"dome", "retractable", "outdoors"}

    season = ingest.load_schedules()["season"].max()
    for year in [season - 2, season - 1, season]:
        ids = set(ingest.load_schedules(year)["stadium_id"].drop_nulls())
        missing = ids - set(stadiums["stadium_id"])
        assert not missing, f"{year}: no coordinates for {missing}"


def test_open_air_stadium_overrides_wrong_dome_label():
    # nflverse labels the MCG / Stade de France "dome"; they're open-air.
    assert weather.game_roof("dome", "outdoors") == "outdoors"
    assert weather.game_roof("closed", "outdoors") == "outdoors"
    assert weather.game_roof("dome", "dome") == "dome"
    assert weather.game_roof("closed", "retractable") == "closed"


def test_flags_match_rounded_display():
    # 14.7 mph shows as "15 mph", so it must be flagged; 32.4F shows as "32F".
    result = weather.build_result("forecast", "outdoors", temp_f=32.4, wind_mph=14.7, precip_pct=49.6)
    assert "wind 15 mph" in result["note"] and "32F" in result["note"]
    assert len(result["flags"]) == 3
    calm = weather.build_result("forecast", "outdoors", temp_f=32.6, wind_mph=14.4, precip_pct=49.4)
    assert calm["flags"] == []


# ---------- whole week + cache ----------

def test_fetch_forecast_is_cached_per_getter_and_window():
    calls = []
    get = fake_get(CANNED, calls)
    kickoff = datetime(2026, 12, 6, 18, 25, tzinfo=UTC)
    first = weather.fetch_forecast(41.0, -70.0, kickoff, get=get)
    second = weather.fetch_forecast(41.0, -70.0, kickoff, get=get)
    assert first == second and len(calls) == 1  # second call served from the cache


def test_week_weather_lists_games_without_numbers():
    schedule = toy_schedule().with_columns(pl.lit("REG").alias("game_type"),
                                           pl.lit(13).alias("week"))
    far_future = datetime(2026, 11, 1, 12, tzinfo=UTC)  # "next" is beyond the 16-day window
    by_game, missing = weather.week_weather(schedule, 13, now=far_future, get=no_network)
    assert by_game["done"]["temp_f"] == 20  # played: recorded weather
    assert by_game["next"]["temp_f"] is None
    assert missing == ["next"]

    def failing(*args, **kwargs):
        raise weather.requests.ConnectionError("offline")
    by_game, missing = weather.week_weather(schedule, 13, weather_for=failing)
    assert missing == ["done", "next"] and by_game["next"]["note"] == "Forecast fetch failed."
