"""Tests for nflmodel.defense. Toy data first, then real-data checks on the cache."""

import polars as pl
import pytest

from nflmodel import defense, ingest, roles


def toy_stats(rows):
    """Toy clean player_stats. Each row: (game_id, week, team, opp, player_id, stats dict)."""
    records = []
    for game_id, week, team, opp, player_id, stats in rows:
        record = {"season": 2026, "week": week, "game_id": game_id, "team": team,
                  "opponent_team": opp, "player_id": player_id,
                  "player_display_name": player_id, "sacks_suffered": 0}
        for column in defense.STAT_COLUMNS:
            record[column] = float(stats.get(column, 0))
        records.append(record)
    return pl.DataFrame(records)


def toy_roles(rows):
    """Toy weekly roles. Each row: (game_id, week, team, opp, role, player_id)."""
    return pl.DataFrame(
        [{"season": 2026, "week": w, "game_id": g, "team": t, "opponent": o, "role": r,
          "player_id": p, "player_name": p} for g, w, t, o, r, p in rows]
    )


# ---------- allowed by role ----------

def make_league():
    """DEN faced KC's RB1 in weeks 1 and 3. The week-3 RB1 had no stats row (0 everything).
    BUF faced KC in week 2."""
    stats = toy_stats([
        ("g1", 1, "KC", "DEN", "rb_a", {"receiving_yards": 20, "rushing_yards": 100}),
        ("g2", 2, "KC", "BUF", "rb_a", {"receiving_yards": 10, "rushing_yards": 50}),
    ])
    weekly = toy_roles([
        ("g1", 1, "KC", "DEN", "RB1", "rb_a"),
        ("g2", 2, "KC", "BUF", "RB1", "rb_a"),
        ("g3", 3, "KC", "DEN", "RB1", "rb_b"),  # no stats row
    ])
    return defense.role_game_stats(weekly, stats)


def test_zero_stat_role_holder_counts_in_denominator():
    allowed = defense.allowed_by_role(make_league(), through_week=3)
    den = allowed.filter(pl.col("defense") == "DEN").row(0, named=True)
    assert den["games"] == 2
    assert den["receiving_yards"] == pytest.approx(10.0)  # (20 + 0) / 2
    assert den["rushing_yards"] == pytest.approx(50.0)


def test_rank_one_allows_fewest():
    allowed = defense.allowed_by_role(make_league(), through_week=3)
    ranks = dict(zip(allowed["defense"], allowed["receiving_yards_rank"]))
    # DEN allows 10/game, BUF 10/game -> tie, both rank 1 ("min")
    assert ranks == {"DEN": 1, "BUF": 1}
    allowed = defense.allowed_by_role(make_league(), through_week=2)
    ranks = dict(zip(allowed["defense"], allowed["receiving_yards_rank"]))
    assert ranks == {"BUF": 1, "DEN": 2}  # BUF 10 < DEN 20


def test_through_week_excludes_later_weeks():
    allowed = defense.allowed_by_role(make_league(), through_week=1)
    assert allowed["defense"].to_list() == ["DEN"]
    assert allowed["games"][0] == 1
    assert allowed["receiving_yards"][0] == pytest.approx(20.0)
    assert allowed["small_sample"][0]


def test_league_avg_is_per_team_game():
    league = defense.league_avg_by_role(make_league(), through_week=3)
    row = league.row(0, named=True)
    assert row["team_games"] == 3
    assert row["receiving_yards"] == pytest.approx(10.0)  # (20 + 10 + 0) / 3


def test_qb1_most_attempts_then_dropbacks():
    stats = toy_stats([
        ("g1", 1, "KC", "DEN", "qb_a", {"attempts": 30}),
        ("g1", 1, "KC", "DEN", "qb_b", {"attempts": 5}),
        ("g1", 1, "DEN", "KC", "qb_c", {"attempts": 20}),
        ("g1", 1, "DEN", "KC", "qb_d", {"attempts": 20}),
    ]).with_columns(
        pl.when(pl.col("player_id") == "qb_d").then(3).otherwise(0).alias("sacks_suffered")
    )
    qb1 = defense.qb1_game_stats(stats)
    picks = dict(zip(qb1["team"], qb1["player_id"]))
    assert picks == {"KC": "qb_a", "DEN": "qb_d"}
    assert set(qb1["role"]) == {"QB1"}


def test_last_completed_week():
    schedules = pl.DataFrame({
        "game_type": ["REG"] * 4, "week": [1, 2, 3, 3], "home_score": [10, 20, 30, None],
    })
    assert defense.last_completed_week(schedules) == 2


def test_team_game_stats_and_ranks():
    schedules = pl.DataFrame({
        "game_id": ["g1"], "game_type": ["REG"], "week": [1],
        "home_team": ["KC"], "away_team": ["DEN"], "home_score": [27], "away_score": [10],
    })
    stats = toy_stats([
        ("g1", 1, "KC", "DEN", "a", {"rushing_yards": 80, "passing_yards": 250}),
        ("g1", 1, "KC", "DEN", "b", {"rushing_yards": 20}),
        ("g1", 1, "DEN", "KC", "c", {"rushing_yards": 50, "passing_yards": 150}),
    ])
    team_games = defense.team_game_stats(stats, schedules)
    offense = defense.team_offense(team_games, 1)
    allowed = defense.team_allowed(team_games, 1)
    kc = offense.filter(pl.col("team") == "KC").row(0, named=True)
    assert (kc["rush_yards"], kc["pass_yards"], kc["points"]) == (100, 250, 27)
    assert kc["rush_yards_rank"] == 1  # offense rank 1 = most
    den_def = allowed.filter(pl.col("defense") == "DEN").row(0, named=True)
    assert den_def["rush_yards"] == 100
    assert den_def["rush_yards_rank"] == 2  # allowed rank 1 = fewest (KC allowed 50)


# ---------- real data (cache in data/raw/) ----------

@pytest.fixture(scope="module")
def real():
    schedules, clean, role_stats, team_games = defense.load_inputs()
    through_week = defense.last_completed_week(schedules)
    return {
        "schedules": schedules, "clean": clean, "role_stats": role_stats,
        "team_games": team_games, "through_week": through_week,
        "allowed": defense.allowed_by_role(role_stats, through_week),
    }


def test_real_every_defense_has_every_role(real):
    allowed = real["allowed"]
    for role in roles.ROLE_ORDER + ["QB1"]:
        assert allowed.filter(pl.col("role") == role).height == 32
    assert allowed.height == 32 * 7


def test_real_games_per_defense_match_schedule(real):
    sched = real["schedules"].filter(
        pl.col("game_type") == "REG", pl.col("week") <= real["through_week"],
        pl.col("home_score").is_not_null(),
    )
    teams = pl.concat([sched["home_team"], sched["away_team"]]).alias("defense")
    expected = teams.value_counts(name="expected")
    joined = real["allowed"].join(expected, on="defense")
    assert joined.height == real["allowed"].height
    assert (joined["games"] == joined["expected"]).all()


def test_real_ranks_span_1_to_32(real):
    for (role,), group in real["allowed"].group_by("role"):
        stat = "passing_yards" if role == "QB1" else "receiving_yards"  # QBs have ~0 rec yds
        ranks = group[f"{stat}_rank"]
        assert ranks.min() == 1
        assert ranks.max() <= 32
        assert ranks.max() >= 30  # only ties can pull the max below 32


def test_real_team_totals_reconcile(real):
    tw = real["through_week"]
    team_games = real["team_games"]
    offense = defense.team_offense(team_games, tw)
    allowed = defense.team_allowed(team_games, tw)
    for stat in ["rush_yards", "pass_yards", "points"]:
        gained = (offense[stat] * offense["games"]).sum()
        given_up = (allowed[stat] * allowed["games"]).sum()
        assert gained == pytest.approx(given_up)
    # And rush yards equal the raw player_stats total.
    raw_total = real["clean"].filter(pl.col("week") <= tw)["rushing_yards"].fill_null(0).sum()
    assert (allowed["rush_yards"] * allowed["games"]).sum() == pytest.approx(raw_total)


# ---------- last 5 games played ----------

def last5_league():
    """DEN's defense faces WR1s in weeks 1, 2, 4, 5, 6, 7 (bye week 3).
    WR1 rec yds = 10 x week. BUF's WR1 vs NE every week: 50 yds."""
    rows, roles_rows = [], []
    for week in [1, 2, 4, 5, 6, 7]:
        rows.append((f"d{week}", week, "KC", "DEN", f"wr_{week}", {"receiving_yards": 10 * week}))
        roles_rows.append((f"d{week}", week, "KC", "DEN", "WR1", f"wr_{week}"))
    for week in range(1, 8):
        rows.append((f"n{week}", week, "BUF", "NE", "buf_wr", {"receiving_yards": 50}))
        roles_rows.append((f"n{week}", week, "BUF", "NE", "WR1", "buf_wr"))
    return defense.role_game_stats(toy_roles(roles_rows), toy_stats(rows))


def test_last_games_skip_byes_and_later_weeks():
    role_stats = last5_league()
    games = defense.last_games_by_role(role_stats, "DEN", through_week=6)
    # Last 5 games played through week 6: 6, 5, 4, 2, 1 (week 3 bye, week 7 not yet).
    assert games["week"].to_list() == [6, 5, 4, 2, 1]
    assert games["player_name"].to_list() == ["wr_6", "wr_5", "wr_4", "wr_2", "wr_1"]
    assert set(games["offense"]) == {"KC"}


def test_last_games_summary_vs_league():
    role_stats = last5_league()
    games = defense.last_games_by_role(role_stats, "DEN", through_week=7)  # weeks 7,6,5,4,2
    league = defense.league_avg_by_role(role_stats, 7)
    row = defense.last_games_summary(games, league).filter(
        pl.col("stat") == "receiving_yards").row(0, named=True)
    assert row["games"] == 5
    assert row["avg"] == pytest.approx(48.0)  # (70 + 60 + 50 + 40 + 20) / 5
    # League WR1 avg = (DEN faced: 10+20+40+50+60+70 = 250, BUF: 7 x 50 = 350) / 13
    assert row["league_avg"] == pytest.approx(600 / 13)
    assert row["vs_league"] == pytest.approx(48.0 / (600 / 13) - 1)
    assert not row["small_sample"]
    two = defense.last_games_by_role(role_stats, "DEN", through_week=2)
    assert defense.last_games_summary(two, league)["small_sample"].all()  # 2 games
