"""Tests for nflmodel.roles. Toy-data tests first, then real-data checks
that use the cache in data/raw/."""

from datetime import datetime, timezone

import polars as pl
import pytest

from nflmodel import roles


def make_players(rows):
    """Toy eligible-player table. Each row: (team, pfr id, position, offense_pct, targets, depth_rank)."""
    return pl.DataFrame(
        {
            "game_id": ["g1"] * len(rows),
            "team": [r[0] for r in rows],
            "pfr_player_id": [r[1] for r in rows],
            "position": [r[2] for r in rows],
            "offense_pct": [r[3] for r in rows],
            "targets": [r[4] for r in rows],
            "depth_rank": [r[5] for r in rows],
        },
        schema_overrides={"depth_rank": pl.Int32},
    )


def role_of(ranked, pfr_id):
    return ranked.filter(pl.col("pfr_player_id") == pfr_id)["role"].to_list()


# ---------- ranking (toy data) ----------

def test_rb_by_snap_share_wr_te_by_targets():
    players = make_players([
        ("KC", "rb_a", "RB", 0.40, 5, 1),
        ("KC", "rb_b", "RB", 0.60, 1, 2),
        ("KC", "rb_c", "RB", 0.10, 9, 3),  # most targets but fewest snaps -> no role
        ("KC", "wr_a", "WR", 0.90, 4, 1),
        ("KC", "wr_b", "WR", 0.50, 8, 2),
        ("KC", "wr_c", "WR", 0.70, 0, 3),  # played, 0 targets, still eligible
        ("KC", "wr_d", "WR", 0.20, 2, 4),
        ("KC", "te_a", "TE", 0.95, 1, 1),
        ("KC", "te_b", "TE", 0.30, 3, 2),
    ])
    ranked = roles.rank_roles(players)

    assert role_of(ranked, "rb_b") == ["RB1"]
    assert role_of(ranked, "rb_a") == ["RB2"]
    assert role_of(ranked, "rb_c") == []
    assert role_of(ranked, "wr_b") == ["WR1"]
    assert role_of(ranked, "wr_a") == ["WR2"]
    assert role_of(ranked, "wr_d") == ["WR3"]
    assert role_of(ranked, "wr_c") == []
    assert role_of(ranked, "te_b") == ["TE1"]
    assert ranked["tiebreak"].null_count() == ranked.height  # no ties here


def test_tie_broken_by_depth_chart_then_offense_pct_then_id():
    players = make_players([
        # WR tie on targets: depth chart decides.
        ("KC", "wr_x", "WR", 0.90, 5, 3),
        ("KC", "wr_y", "WR", 0.50, 5, 1),
        # TE tie on targets and no depth rank: offense_pct decides.
        ("KC", "te_x", "TE", 0.40, 2, None),
        ("KC", "te_y", "TE", 0.80, 2, None),
        # RB tie on everything: pfr id decides.
        ("KC", "rb_b", "RB", 0.50, 0, 1),
        ("KC", "rb_a", "RB", 0.50, 0, 1),
    ])
    ranked = roles.rank_roles(players)

    assert role_of(ranked, "wr_y") == ["WR1"]
    assert role_of(ranked, "wr_x") == ["WR2"]
    assert role_of(ranked, "te_y") == ["TE1"]
    assert role_of(ranked, "rb_a") == ["RB1"]

    tiebreaks = dict(zip(ranked["pfr_player_id"], ranked["tiebreak"]))
    assert tiebreaks["wr_y"] == "depth_rank"
    assert tiebreaks["te_y"] == "offense_pct"
    assert tiebreaks["rb_a"] == "pfr_player_id"


def test_player_on_depth_chart_beats_player_not_on_it():
    players = make_players([
        ("KC", "wr_off_chart", "WR", 0.90, 4, None),
        ("KC", "wr_on_chart", "WR", 0.10, 4, 5),
    ])
    ranked = roles.rank_roles(players)
    assert role_of(ranked, "wr_on_chart") == ["WR1"]


def test_teams_ranked_separately():
    players = make_players([
        ("KC", "kc_wr", "WR", 0.5, 1, 1),
        ("BUF", "buf_wr", "WR", 0.5, 9, 1),
    ])
    ranked = roles.rank_roles(players)
    assert role_of(ranked, "kc_wr") == ["WR1"]
    assert role_of(ranked, "buf_wr") == ["WR1"]


# ---------- kickoff time + depth snapshot (toy data) ----------

def test_kickoff_converted_from_eastern_to_utc():
    schedules = pl.DataFrame({
        "game_id": ["sep", "dec"],
        "gameday": ["2026-09-13", "2026-12-06"],
        "gametime": ["13:00", "20:20"],
    })
    kickoffs = roles.kickoff_utc(schedules)["kickoff_utc"].to_list()
    assert kickoffs[0] == datetime(2026, 9, 13, 17, 0, tzinfo=timezone.utc)  # EDT = UTC-4
    assert kickoffs[1] == datetime(2026, 12, 7, 1, 20, tzinfo=timezone.utc)  # EST = UTC-5


def test_depth_chart_uses_latest_snapshot_strictly_before_kickoff():
    kickoff = datetime(2026, 9, 13, 17, 0, tzinfo=timezone.utc)
    games = pl.DataFrame({"game_id": ["g1"], "team": ["KC"], "kickoff_utc": [kickoff]})

    def snapshot(dt, rank):
        return {"dt": dt, "team": "KC", "gsis_id": "p1", "pos_abb": "WR", "pos_rank": rank}

    depth_charts = pl.DataFrame(
        [
            snapshot("2026-09-12T10:00:00Z", 3),  # older
            snapshot("2026-09-13T09:00:00Z", 2),  # latest before kickoff -> use this
            snapshot("2026-09-13T17:00:00Z", 1),  # exactly at kickoff -> not allowed
            snapshot("2026-09-14T09:00:00Z", 1),  # after the game -> never used
        ],
        schema_overrides={"pos_rank": pl.Int32},
    )
    ranks = roles.pregame_depth_ranks(depth_charts, games)
    assert ranks["depth_rank"].to_list() == [2]


def test_old_format_depth_chart_uses_that_weeks_offense_chart():
    """Pre-2025 charts: one per week, depth_team "1"/"2", club_code for team."""
    games = pl.DataFrame({"game_id": ["g5"], "team": ["KC"], "week": [5]})
    depth_charts = pl.DataFrame({
        "club_code": ["KC", "KC", "KC", "KC"],
        "week": [4, 5, 5, 5],
        "game_type": ["REG"] * 4,
        "formation": ["Offense", "Offense", "Special Teams", "Offense"],
        "position": ["WR", "WR", "WR", "WR"],
        "gsis_id": ["p1", "p1", "p1", "p2"],
        "depth_team": ["1", "2", "1", "1"],  # week 4 and the KR line must be ignored
    })
    ranks = roles.weekly_depth_ranks(depth_charts, games).sort("gsis_id")
    assert ranks["gsis_id"].to_list() == ["p1", "p2"]
    assert ranks["depth_rank"].to_list() == [2, 1]


# ---------- season roles (toy data) ----------

def make_weekly(rows):
    """Each row: (pfr id, role)."""
    return pl.DataFrame({
        "season": [2026] * len(rows),
        "team": ["KC"] * len(rows),
        "pfr_player_id": [r[0] for r in rows],
        "player_id": [r[0] + "_gsis" for r in rows],
        "player_name": [r[0] for r in rows],
        "position": [r[1][:2] for r in rows],
        "role": [r[1] for r in rows],
    })


def test_season_role_is_most_common_weekly_role():
    weekly = make_weekly([("a", "RB2"), ("a", "RB1"), ("a", "RB2")])
    result = roles.season_roles(weekly)
    assert result["season_role"].to_list() == ["RB2"]
    assert result["games_in_role"].to_list() == [2]
    assert result["games_with_any_role"].to_list() == [3]


def test_season_role_tie_goes_to_higher_role():
    weekly = make_weekly([("a", "RB2"), ("a", "RB1"), ("b", "WR3"), ("b", "WR2")])
    result = roles.season_roles(weekly).sort("pfr_player_id")
    assert result["season_role"].to_list() == ["RB1", "WR2"]


def test_season_role_is_per_team_for_traded_players():
    weekly = make_weekly([("a", "WR1"), ("a", "WR1"), ("a", "WR2")])
    weekly = weekly.with_columns(pl.Series("team", ["KC", "KC", "BUF"]))
    result = roles.season_roles(weekly).sort("team")
    assert result["team"].to_list() == ["BUF", "KC"]
    assert result["season_role"].to_list() == ["WR2", "WR1"]


# ---------- real data (cached season) ----------

@pytest.fixture(scope="module")
def weekly():
    return roles.build_weekly_roles()


def test_one_rb1_and_one_wr1_per_team_game(weekly, real_team_games):
    counts = weekly.group_by("game_id", "team").agg(
        (pl.col("role") == "RB1").sum().alias("rb1"),
        (pl.col("role") == "WR1").sum().alias("wr1"),
    )
    assert counts.height == real_team_games
    assert counts.filter((pl.col("rb1") != 1) | (pl.col("wr1") != 1)).height == 0


@pytest.fixture(scope="module")
def real_team_games():
    """Every team that played a completed REG game, from the schedule. Only weeks with
    snap counts: nflverse publishes them a day or so after player stats."""
    from nflmodel import ingest

    # Games, not weeks: on game days a week has some games with snaps and some without.
    snap_games = ingest.load_snap_counts()["game_id"].unique().to_list()
    played = ingest.load_schedules().filter(
        pl.col("game_type") == "REG", pl.col("home_score").is_not_null(),
        pl.col("game_id").is_in(snap_games),
    )
    return played.height * 2


def test_at_most_one_of_each_role_per_team_game(weekly):
    dupes = weekly.group_by("game_id", "team", "role").len().filter(pl.col("len") > 1)
    assert dupes.height == 0


def test_no_player_holds_two_roles_in_one_game(weekly):
    dupes = weekly.group_by("game_id", "pfr_player_id").len().filter(pl.col("len") > 1)
    assert dupes.height == 0
    mapped = weekly.filter(pl.col("player_id").is_not_null())
    assert mapped.group_by("game_id", "player_id").len()["len"].max() == 1


def test_every_team_game_has_all_six_roles(weekly):
    expected = sorted(["RB1", "RB2", "WR1", "WR2", "WR3", "TE1"])
    role_sets = weekly.group_by("game_id", "team").agg(pl.col("role").sort())
    wrong = role_sets.filter(pl.col("role") != expected)
    assert wrong.height == 0, wrong


def test_every_role_holder_has_a_gsis_id(weekly):
    # Phase 3 joins on player_id; a null here silently drops a role's stats.
    missing = weekly.filter(pl.col("player_id").is_null())
    assert missing.height == 0, missing.select("game_id", "team", "pfr_player_id", "player_name")


def test_weekly_has_join_columns_and_nflverse_teams(weekly):
    for column in ["game_id", "season", "week", "team", "opponent"]:
        assert weekly[column].null_count() == 0
    assert weekly["team"].n_unique() == 32
    assert "LA" in weekly["team"].to_list()
    assert not weekly["team"].is_in(["LAR", "OAK", "SD", "STL", "JAC"]).any()
