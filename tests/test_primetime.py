"""Tests for nflmodel.primetime. Toy data first, then real-schedule checks."""

import polars as pl
import pytest

from nflmodel import defense, ingest, primetime


def toy_schedule(rows):
    """rows = (game_id, gameday, weekday, gametime, location)."""
    return pl.DataFrame(
        rows, schema=["game_id", "gameday", "weekday", "gametime", "location"], orient="row"
    )


def flags_for(rows):
    flagged = primetime.flag_primetime(toy_schedule(rows))
    return dict(zip(flagged["game_id"], zip(flagged["is_primetime"], flagged["slot"])))


# ---------- primetime rule, one branch per case ----------

@pytest.mark.parametrize("row, expected", [
    (("sun_night", "2026-10-04", "Sunday", "20:20", "Home"), (True, "SNF")),
    (("sun_1pm", "2026-10-04", "Sunday", "13:00", "Home"), (False, None)),
    (("sun_late", "2026-10-04", "Sunday", "16:25", "Home"), (False, None)),
    (("mon_715", "2025-09-29", "Monday", "19:15", "Home"), (True, "MNF")),  # doubleheader
    (("mon_night", "2025-09-29", "Monday", "20:15", "Home"), (True, "MNF")),
    (("thu_night", "2026-10-01", "Thursday", "20:15", "Home"), (True, "TNF")),
    (("thu_day", "2024-11-21", "Thursday", "13:00", "Home"), (True, "TNF")),  # any Thursday, not a holiday
    (("thanks_day", "2026-11-26", "Thursday", "12:30", "Home"), (False, None)),
    (("thanks_late", "2026-11-26", "Thursday", "16:30", "Home"), (False, None)),
    (("thanks_night", "2026-11-26", "Thursday", "20:20", "Home"), (True, "TNF")),
    (("xmas_thu_day", "2025-12-25", "Thursday", "13:00", "Home"), (False, None)),
    (("xmas_wed_day", "2024-12-25", "Wednesday", "16:30", "Home"), (False, None)),
    (("xmas_fri_night", "2026-12-25", "Friday", "20:15", "Home"), (True, "Other primetime")),
    (("intl_morning", "2026-10-11", "Sunday", "09:30", "Neutral"), (False, None)),
    (("intl_thu_day", "2026-10-08", "Thursday", "13:00", "Neutral"), (False, None)),
    (("intl_fri_night", "2024-09-06", "Friday", "20:15", "Neutral"), (True, "Other primetime")),
    (("wed_8pm", "2026-11-25", "Wednesday", "20:00", "Home"), (True, "Other primetime")),
    (("wed_day", "2026-11-25", "Wednesday", "16:30", "Home"), (False, None)),
    (("sat_night", "2025-12-20", "Saturday", "20:00", "Home"), (True, "Other primetime")),
    (("sat_day", "2025-12-20", "Saturday", "16:30", "Home"), (False, None)),
    (("black_friday", "2025-11-28", "Friday", "15:00", "Home"), (False, None)),
])
def test_primetime_rule(row, expected):
    assert flags_for([row])[row[0]] == expected


# ---------- splits ----------

def toy_stats(rows):
    """rows = (season, week, game_id, player_id, receiving_yards). Other stats = 0."""
    df = pl.DataFrame(
        rows, schema=["season", "week", "game_id", "player_id", "receiving_yards"], orient="row"
    )
    zeros = [pl.lit(0.0).alias(s) for s in defense.STAT_COLUMNS if s != "receiving_yards"]
    return df.with_columns(
        pl.col("receiving_yards").cast(pl.Float64),
        pl.col("player_id").alias("player_display_name"),
        pl.lit("WR").alias("position"),
        pl.lit("KC").alias("team"),
        *zeros,
    )


def toy_flagged(prime_ids, normal_ids):
    rows = [(g, True) for g in prime_ids] + [(g, False) for g in normal_ids]
    return pl.DataFrame(rows, schema=["game_id", "is_primetime"], orient="row")


def test_splits_math_counts_and_small_sample():
    stats = toy_stats([
        (2026, 1, "p1", "a", 10), (2026, 2, "p2", "a", 20),  # prime avg 15
        (2026, 3, "n1", "a", 5), (2026, 4, "n2", "a", 15), (2026, 5, "n3", "a", 10),  # normal avg 10
        (2026, 1, "p1", "b", 12), (2026, 2, "p2", "b", 12), (2026, 6, "p3", "b", 12),
        (2026, 3, "n1", "b", 0), (2026, 4, "n2", "b", 0), (2026, 5, "n3", "b", 0),
    ])
    flagged = toy_flagged(["p1", "p2", "p3"], ["n1", "n2", "n3"])
    splits = primetime.player_splits(stats, flagged)
    a = splits.filter(pl.col("player_id") == "a").row(0, named=True)
    assert (a["games_prime"], a["games_normal"]) == (2, 3)
    assert a["receiving_yards_prime"] == pytest.approx(15)
    assert a["receiving_yards_normal"] == pytest.approx(10)
    assert a["receiving_yards_diff"] == pytest.approx(0.5)
    assert a["small_sample"]  # only 2 primetime games

    b = splits.filter(pl.col("player_id") == "b").row(0, named=True)
    assert (b["games_prime"], b["games_normal"]) == (3, 3)
    assert not b["small_sample"]
    assert b["receiving_yards_diff"] is None  # normal avg is 0 -> no % diff


def test_splits_player_with_no_primetime_games():
    stats = toy_stats([(2026, w, f"n{w}", "c", 8) for w in range(1, 5)])
    splits = primetime.player_splits(stats, toy_flagged([], [f"n{w}" for w in range(1, 5)]))
    c = splits.row(0, named=True)
    assert (c["games_prime"], c["games_normal"]) == (0, 4)
    assert c["receiving_yards_prime"] is None
    assert c["small_sample"]


def test_season_to_date_blocks_future_weeks():
    stats = toy_stats([
        (2025, 17, "old", "a", 30),  # earlier season: kept in full
        (2026, 2, "now", "a", 10),
        (2026, 3, "future", "a", 99),  # after through_week: must be dropped
    ])
    kept = primetime.season_to_date(stats, season=2026, through_week=2)
    assert sorted(kept["game_id"]) == ["now", "old"]

    splits = primetime.player_splits(kept, toy_flagged(["future", "now"], ["old"]))
    a = splits.row(0, named=True)
    assert a["games_prime"] == 1
    assert a["receiving_yards_prime"] == pytest.approx(10)


def test_splits_for_players():
    splits = pl.DataFrame({"player_id": ["a", "b", "c"]})
    assert primetime.splits_for_players(splits, ["c", "a", "zzz"])["player_id"].sort().to_list() == ["a", "c"]


# ---------- real schedule ----------

def test_real_slot_counts_look_sane():
    games = primetime.primetime_games().filter(pl.col("game_type") == "REG")
    counts = games.group_by("week").agg(
        (pl.col("slot") == "TNF").sum().alias("tnf"),
        (pl.col("slot") == "MNF").sum().alias("mnf"),
        (pl.col("slot") == "SNF").sum().alias("snf"),
    )
    for row in counts.filter(pl.col("week").is_between(2, 17)).iter_rows(named=True):
        assert 1 <= row["tnf"] <= 2, row  # Christmas Thursday could add one
        assert 1 <= row["mnf"] <= 2, row  # Monday doubleheaders
        assert row["snf"] <= 1, row
    # Primetime is a small share of all games.
    assert games["is_primetime"].mean() < 0.25


def test_real_wednesday_8pm_and_thanksgiving():
    games = primetime.flag_primetime(ingest.load_schedules(2026))
    slot = dict(zip(games["game_id"], games["slot"]))
    assert slot["2026_12_GB_LA"] == "Other primetime"  # Wednesday 8:00 PM ET
    thanksgiving_day = games.filter(
        pl.col("gameday") == "2026-11-26", pl.col("gametime") < "20:00"
    )
    assert thanksgiving_day.height == 2
    assert not thanksgiving_day["is_primetime"].any()
