"""Tests for nflmodel.ingest. Data tests use the cache in data/raw/
(they download once on first run)."""

import os
import time

import nflreadpy
import polars as pl
import pytest

from nflmodel import ingest


# ---------- cache helper (no network) ----------

def test_load_cached_downloads_once_then_reads_cache(tmp_path):
    calls = []

    def fake_loader(season):
        calls.append(season)
        return pl.DataFrame({"season": [season], "x": [1]})

    first = ingest.load_cached("fake", fake_loader, 2020, raw_dir=tmp_path)
    second = ingest.load_cached("fake", fake_loader, 2020, raw_dir=tmp_path)

    assert calls == [2020]  # second call came from the parquet cache
    assert (tmp_path / "fake_2020.parquet").exists()
    assert first.equals(second)

    ingest.load_cached("fake", fake_loader, 2020, refresh=True, raw_dir=tmp_path)
    assert calls == [2020, 2020]


def test_check_opponents_flags_wrong_opponent():
    schedules = pl.DataFrame(
        {"game_id": ["g1"], "home_team": ["KC"], "away_team": ["BUF"]}
    )
    stats = pl.DataFrame(
        {
            "game_id": ["g1", "g1", "g1"],
            "team": ["KC", "BUF", "KC"],
            "opp": ["BUF", "KC", "LV"],  # last row is wrong
        }
    )
    bad = ingest.check_opponents(stats, schedules, "opp")
    assert bad["opp"].to_list() == ["LV"]


def test_check_opponents_flags_null_opponent():
    schedules = pl.DataFrame(
        {"game_id": ["g1"], "home_team": ["KC"], "away_team": ["BUF"]}
    )
    stats = pl.DataFrame({"game_id": ["g1"], "team": ["KC"], "opp": [None]})
    assert ingest.check_opponents(stats, schedules, "opp").height == 1


def test_current_season_cache_refreshes_when_old(tmp_path):
    calls = []

    def fake_loader(season):
        calls.append(season)
        return pl.DataFrame({"x": [1]})

    season = nflreadpy.get_current_season()
    ingest.load_cached("fake", fake_loader, season, raw_dir=tmp_path)
    ingest.load_cached("fake", fake_loader, season, raw_dir=tmp_path)
    assert len(calls) == 1  # fresh file is reused

    # Pretend the file was written two days ago
    path = tmp_path / f"fake_{season}.parquet"
    two_days_ago = time.time() - 48 * 3600
    os.utime(path, (two_days_ago, two_days_ago))
    ingest.load_cached("fake", fake_loader, season, raw_dir=tmp_path)
    assert len(calls) == 2


# ---------- real cached data ----------

@pytest.fixture(scope="module")
def data():
    return {name: loader() for name, loader in ingest.LOADERS.items()}


@pytest.mark.parametrize("name", list(ingest.LOADERS))
def test_dataset_has_rows(data, name):
    assert data[name].height > 0


def assert_unique(df, key):
    dupes = df.filter(pl.struct(key).is_duplicated())
    assert dupes.height == 0, f"duplicate {key} rows:\n{dupes.select(key)}"


def test_schedules_unique_game_id(data):
    assert_unique(data["schedules"], ["game_id"])


def test_player_stats_unique_player_game(data):
    stats = data["player_stats"]
    # nflverse adds one null-player_id row per week for unattributed team
    # penalties/safeties. Make sure those rows carry no player stats.
    no_id = stats.filter(pl.col("player_id").is_null())
    for column in ["passing_yards", "rushing_yards", "receiving_yards", "rushing_tds",
                   "receiving_tds"]:
        assert no_id[column].fill_null(0).sum() == 0
    assert_unique(stats.filter(pl.col("player_id").is_not_null()), ["player_id", "game_id"])


def test_snap_counts_unique_player_game(data):
    assert_unique(data["snap_counts"], ["pfr_player_id", "game_id"])


def test_rosters_weekly_unique_player_week_team(data):
    # A handful of practice-squad/cut players have no gsis_id; skip them.
    rosters = data["rosters_weekly"].filter(pl.col("gsis_id").is_not_null())
    assert_unique(rosters, ["gsis_id", "week", "team"])


def test_depth_charts_one_player_per_slot(data):
    # Depth charts are timestamped snapshots (`dt`), not weekly. Players can
    # legitimately appear in several slots, but each slot rank holds one player.
    assert_unique(data["depth_charts"], ["dt", "team", "pos_abb", "pos_rank"])


def test_player_stats_opponent_matches_schedule(data):
    bad = ingest.check_opponents(data["player_stats"], data["schedules"], "opponent_team")
    assert bad.height == 0


def test_snap_counts_opponent_matches_schedule(data):
    bad = ingest.check_opponents(data["snap_counts"], data["schedules"], "opponent")
    assert bad.height == 0


def test_team_abbreviations_are_nflverse_current(data):
    # The 32 abbreviations used by the schedule (e.g. LA, LV, LAC, WAS).
    sched = data["schedules"]
    valid = set(sched["home_team"]) | set(sched["away_team"])
    assert len(valid) == 32
    assert {"LA", "LV", "LAC", "WAS"} <= valid
    assert not valid & {"LAR", "OAK", "SD", "STL", "WSH", "JAC"}
    for name, col in [
        ("player_stats", "team"),
        ("player_stats", "opponent_team"),
        ("snap_counts", "team"),
        ("snap_counts", "opponent"),
        ("depth_charts", "team"),
        ("rosters_weekly", "team"),
    ]:
        assert data[name][col].null_count() == 0, f"{name}.{col} has nulls"
        extra = set(data[name][col]) - valid
        assert not extra, f"{name}.{col} has non-standard teams: {extra}"


def test_every_team_game_has_an_rb_snap_row(data):
    # Guards the HB -> RB rename: without it CIN has no RBs.
    snaps = data["snap_counts"]
    all_team_games = snaps.select("game_id", "team").unique()
    rb_team_games = snaps.filter(pl.col("position") == "RB").select("game_id", "team").unique()
    missing = all_team_games.join(rb_team_games, on=["game_id", "team"], how="anti")
    assert missing.height == 0, f"team-games with no RB:\n{missing}"


def test_season_teams_drops_old_abbreviations():
    teams = pl.DataFrame({"team_abbr": ["KC", "OAK", "LV", "STL"], "team_color": ["a", "b", "c", "d"]})
    schedules = pl.DataFrame({"home_team": ["KC"], "away_team": ["LV"]})
    assert ingest.season_teams(teams, schedules)["team_abbr"].to_list() == ["KC", "LV"]


def test_load_teams_has_32_current_teams_with_colors(data):
    teams = data["teams"]
    assert teams.height == 32
    assert teams["team_abbr"].n_unique() == 32
    for column in ["team_color", "team_color2", "team_logo_espn"]:
        assert teams[column].null_count() == 0, column
