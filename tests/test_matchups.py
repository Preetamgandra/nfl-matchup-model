"""Tests for nflmodel.matchups. Toy data first, then one real-data check."""

import polars as pl
import pytest

from nflmodel import defense, matchups
from test_defense import toy_roles, toy_stats


# ---------- edge math + sample size ----------

def test_pct_vs_league():
    assert matchups.pct_vs_league(12, 10) == pytest.approx(0.2)
    assert matchups.pct_vs_league(8, 10) == pytest.approx(-0.2)
    assert matchups.pct_vs_league(5, 0) is None
    assert matchups.pct_vs_league(None, 10) is None


def test_matchup_row_edges_and_small_sample():
    row = matchups.matchup_row("KC", "DEN", "RB1", "x", 2, "fantasy_points",
                               player_avg=15, league_avg=10, def_games=5,
                               def_allowed=8, def_rank=3)
    assert row["player_vs_league"] == pytest.approx(0.5)
    assert row["defense_vs_league"] == pytest.approx(-0.2)  # tough defense
    assert row["small_sample"]  # player has only 2 games
    row = matchups.matchup_row("KC", "DEN", "RB1", "x", 3, "fantasy_points", 15, 10, 3, 8, 3)
    assert not row["small_sample"]


# ---------- projected role-holder ----------

def test_projected_holder_most_games_then_most_recent():
    weekly = toy_roles([
        ("g1", 1, "KC", "DEN", "RB1", "a"),
        ("g2", 2, "KC", "DEN", "RB1", "b"),
        ("g3", 3, "KC", "DEN", "RB1", "a"),
        ("g4", 4, "KC", "DEN", "RB1", "b"),  # 2-2 tie, b more recent
        ("g5", 5, "KC", "DEN", "RB1", "a"),  # future week, must be ignored
    ])
    holders = matchups.projected_role_holders(weekly, "KC", through_week=4)
    assert holders.filter(pl.col("role") == "RB1")["player_id"][0] == "b"
    holders = matchups.projected_role_holders(weekly, "KC", through_week=5)
    assert holders.filter(pl.col("role") == "RB1")["player_id"][0] == "a"


def test_projected_holder_never_holds_two_roles(monkeypatch):
    monkeypatch.setattr(matchups, "RECENT_GAMES", 99)  # use the whole season here
    # a: 3x RB1 + 2x RB2, b: 2x RB1 + 1x RB2, c: 2x RB2
    weekly = toy_roles([
        ("g1", 1, "KC", "DEN", "RB1", "a"), ("g1", 1, "KC", "DEN", "RB2", "b"),
        ("g2", 2, "KC", "DEN", "RB1", "a"), ("g2", 2, "KC", "DEN", "RB2", "c"),
        ("g3", 3, "KC", "DEN", "RB1", "a"), ("g3", 3, "KC", "DEN", "RB2", "c"),
        ("g4", 4, "KC", "DEN", "RB1", "b"), ("g4", 4, "KC", "DEN", "RB2", "a"),
        ("g5", 5, "KC", "DEN", "RB1", "b"), ("g5", 5, "KC", "DEN", "RB2", "a"),
    ])
    holders = matchups.projected_role_holders(weekly, "KC", through_week=5)
    picks = dict(zip(holders["role"], holders["player_id"]))
    assert picks["RB1"] == "a"
    assert picks["RB2"] == "b"  # 3 games at RB1-or-RB2 beats c's 2


def test_projected_holder_skips_player_missing_recent_games():
    # a was QB1 for 5 weeks, then got hurt; b has started the last 4.
    rows = [(f"g{w}", w, "KC", "DEN", "QB1", "a") for w in range(1, 6)]
    rows += [(f"g{w}", w, "KC", "DEN", "QB1", "b") for w in range(6, 10)]
    holders = matchups.projected_role_holders(toy_roles(rows), "KC", through_week=9)
    assert holders.filter(pl.col("role") == "QB1")["player_id"][0] == "b"


def test_projected_holder_recent_tie_goes_to_latest_starter():
    # HOU-style committee: 2-2 split over the last 4 games, b started last.
    rows = [(f"g{w}", w, "KC", "DEN", "RB1", "a") for w in [1, 2, 3, 4, 5, 6]]
    rows += [(f"g{w}", w, "KC", "DEN", "RB1", "b") for w in [7, 8]]
    holders = matchups.projected_role_holders(toy_roles(rows), "KC", through_week=8)
    assert holders.filter(pl.col("role") == "RB1")["player_id"][0] == "b"


# ---------- full toy matchup ----------

def test_build_matchup_uses_only_past_weeks():
    # KC RB1 "a" in weeks 1-2 vs other teams; week 3 is the game itself (must not leak).
    stats = toy_stats([
        ("g1", 1, "KC", "BUF", "a", {"fantasy_points": 10}),
        ("g2", 2, "KC", "NE", "a", {"fantasy_points": 20}),
        ("g3", 3, "KC", "DEN", "a", {"fantasy_points": 99}),
        ("g1b", 1, "MIA", "DEN", "m", {"fantasy_points": 30}),
        ("g2b", 2, "NYJ", "DEN", "n", {"fantasy_points": 0}),
    ])
    weekly = toy_roles([
        ("g1", 1, "KC", "BUF", "RB1", "a"),
        ("g2", 2, "KC", "NE", "RB1", "a"),
        ("g3", 3, "KC", "DEN", "RB1", "a"),
        ("g1b", 1, "MIA", "DEN", "RB1", "m"),
        ("g2b", 2, "NYJ", "DEN", "RB1", "n"),
    ])
    role_stats = defense.role_game_stats(weekly, stats)
    team_games = pl.DataFrame(schema={"game_id": pl.String, "week": pl.Int64, "team": pl.String,
                                      "opponent": pl.String, "rush_yards": pl.Float64,
                                      "pass_yards": pl.Float64, "points": pl.Float64})
    table = matchups.build_matchup(role_stats, stats, team_games, "KC", "DEN", through_week=2)
    row = table.filter(pl.col("team") == "KC", pl.col("stat") == "fantasy_points").row(0, named=True)
    assert row["player_avg"] == pytest.approx(15.0)  # (10 + 20) / 2, week 3's 99 excluded
    assert row["league_avg"] == pytest.approx(15.0)  # (10 + 20 + 30 + 0) / 4
    assert row["def_allowed"] == pytest.approx(15.0)  # DEN: (30 + 0) / 2
    assert row["player_vs_league"] == pytest.approx(0.0)
    assert row["small_sample"]  # only 2 games


# ---------- real data ----------

def test_real_week13_matchup():
    table = matchups.matchup_for_game("2026_13_HOU_PIT")
    assert set(table["team"]) == {"HOU", "PIT"}
    for team in ["HOU", "PIT"]:
        side = table.filter(pl.col("team") == team)
        assert set(side["role"]) == {"TEAM", "QB1", "RB1", "RB2", "WR1", "WR2", "WR3", "TE1"}
        # one player per role, no player in two roles
        players = side.filter(pl.col("role") != "TEAM").select("role", "player").unique()
        assert players.height == 7
        assert players["player"].n_unique() == 7
    assert table["def_rank"].min() >= 1
    assert table["def_rank"].max() <= 32
