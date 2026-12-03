"""Tests for nflmodel.projection + nflmodel.backtest. Toy data first, then real cache."""

import numpy as np
import polars as pl
import pytest
from polars.testing import assert_frame_equal

from nflmodel import backtest, defense, matchups, projection, report
from test_defense import toy_roles, toy_stats
from test_report import fake_get

EMPTY_INJURIES = pl.DataFrame(schema={"season": pl.Int32, "week": pl.Int32, "team": pl.String,
                                      "gsis_id": pl.String})
EMPTY_ROSTERS = pl.DataFrame(schema={"season": pl.Int32, "week": pl.Int32, "team": pl.String,
                                     "gsis_id": pl.String, "status": pl.String})

# Weeks 1-5: KC vs DEN and BUF vs NE every week. One WR1 per team.
# KC's WR1 scores 10, 20, 30, 40, 50; everyone else scores 8 every week.
TEAMS = [("KC", "DEN"), ("BUF", "NE")]


def toy_history(kc_points=(10, 20, 30, 40, 50), weeks=5, wind=(5, 5, 5, 5, 5)):
    stat_rows, role_rows, games = [], [], []
    for week in range(1, weeks + 1):
        for home, away in TEAMS:
            game_id = f"2026_{week:02d}_{away}_{home}"
            games.append({"season": 2026, "week": week, "game_id": game_id,
                          "gameday": f"2026-09-{week + 10:02d}", "gametime": "13:00",
                          "weekday": "Sunday", "location": "Home", "home_team": home,
                          "away_team": away, "roof": "outdoors", "temp": 60.0,
                          "wind": float(wind[week - 1])})
            for team, opp in [(home, away), (away, home)]:
                player = f"{team.lower()}_wr"
                points = kc_points[week - 1] if team == "KC" else 8
                stat_rows.append((game_id, week, team, opp, player, {"fantasy_points": points}))
                role_rows.append((game_id, week, team, opp, "WR1", player))
    clean = toy_stats(stat_rows)
    role_stats = defense.role_game_stats(toy_roles(role_rows), clean)
    return {
        "log": projection.player_game_log(clean, role_stats),
        "role_stats": role_stats,
        "schedules": pl.DataFrame(games).with_columns(pl.col("season", "week").cast(pl.Int32)),
        "injuries": EMPTY_INJURIES,
        "rosters": EMPTY_ROSTERS,
    }


def targets(rows):
    """rows: (week, team, opponent, role, player_id)."""
    return pl.DataFrame(
        [{"season": 2026, "week": w, "game_id": f"2026_{w:02d}_{away}_{home}", "team": t,
          "opponent": o, "role": r, "player_id": p}
         for w, t, o, r, p in rows
         for home, away in TEAMS if t in (home, away)]
    )


def features_for(history, rows):
    return projection.build_features(targets(rows), history["log"], history["role_stats"],
                                     history["schedules"])


# ---------- features ----------

def test_player_avg_recent_avg_and_games_use_earlier_weeks_only():
    history = toy_history()
    row = features_for(history, [(5, "KC", "DEN", "WR1", "kc_wr")]).row(0, named=True)
    assert row["player_avg"] == pytest.approx(25.0)  # weeks 1-4: 10,20,30,40
    assert row["games_played"] == 4
    assert row["recent_avg"] == pytest.approx(25.0)  # last 4 team games = weeks 1-4
    assert row["has_history"]

    form = projection.player_form(history["log"], 2026, 6)  # weeks 1-5
    kc = form.filter(pl.col("player_id") == "kc_wr").row(0, named=True)
    assert kc["player_avg"] == pytest.approx(30.0)
    assert kc["recent_avg"] == pytest.approx(35.0)  # weeks 2-5 only


def test_defense_allowed_and_league_avg_as_of_last_week():
    history = toy_history()
    row = features_for(history, [(3, "DEN", "KC", "WR1", "den_wr")]).row(0, named=True)
    # KC's defense allowed 8 to WR1s in weeks 1-2; league WR1 avg = (10+20+8*6)/8 = 9.75
    assert row["def_allowed"] == pytest.approx(8.0)
    assert row["def_games"] == 2
    assert row["league_avg"] == pytest.approx(9.75)
    assert row["def_diff"] == pytest.approx(-1.75)


def test_no_player_history_falls_back_to_league_avg_for_role():
    history = toy_history()
    row = features_for(history, [(3, "KC", "DEN", "WR1", "new_guy")]).row(0, named=True)
    assert not row["has_history"]
    assert row["games_played"] == 0
    assert row["player_avg"] == pytest.approx(9.75)
    assert row["recent_avg"] == pytest.approx(9.75)
    assert projection.predict_baseline(pl.DataFrame([row]))[0] == pytest.approx(9.75)


def test_in_role_average_counts_higher_roles_and_pads_short_samples():
    history = toy_history()
    # Week 5: KC's WR had 4 WR1 games (10, 20, 30, 40). 4 > 3 games, so no padding
    # (this also guards against unsigned-integer wraparound in the padding math).
    row = features_for(history, [(5, "KC", "DEN", "WR1", "kc_wr")]).row(0, named=True)
    assert row["in_role_games"] == 4
    assert projection.predict_in_role(pl.DataFrame([row]))[0] == pytest.approx(25)
    # As WR2 his WR1 games count too (higher role, same position).
    row = features_for(history, [(5, "KC", "DEN", "WR2", "kc_wr")]).row(0, named=True)
    assert row["in_role_games"] == 4
    # Week 2: one game (10 pts) -> padded with 2 x his own season avg.
    row = features_for(history, [(2, "KC", "DEN", "WR1", "kc_wr")]).row(0, named=True)
    assert row["in_role_games"] == 1
    assert row["role_avg"] == pytest.approx((10 + 2 * row["player_avg"]) / 3)


def test_projection_starred_when_few_games_in_role():
    assert report._proj_text({"projection": 2.7, "in_role_games": 1}) == "2.7*"
    assert report._proj_text({"projection": 16.3, "in_role_games": 7}) == "16.3"
    assert report._proj_text({"projection": None, "in_role_games": 0}) == "n/a"  # no star


def test_week1_has_no_features():
    history = toy_history()
    row = features_for(history, [(1, "KC", "DEN", "WR1", "kc_wr")]).row(0, named=True)
    assert row["player_avg"] is None and row["league_avg"] is None


def test_dome_and_missing_weather_get_neutral_fill():
    schedules = pl.DataFrame({
        "game_id": ["dome", "closed", "outside", "not_recorded"],
        "roof": ["dome", "closed", "outdoors", "outdoors"],
        "temp": [20.0, 20.0, 25.0, None],
        "wind": [30.0, 30.0, 18.0, None],
    })
    temp, wind = projection.neutral_weather(pl.col("roof"), pl.col("temp"), pl.col("wind"))
    filled = schedules.select("game_id", temp, wind)
    assert filled["temp_f"].to_list() == [70, 70, 25, 70]
    assert filled["wind_mph"].to_list() == [0, 0, 18, 0]


def test_game_context_home_away_and_primetime():
    history = toy_history()
    context = projection.game_context(history["schedules"].filter(pl.col("week") == 1))
    kc = context.filter(pl.col("team") == "KC").row(0, named=True)
    den = context.filter(pl.col("team") == "DEN").row(0, named=True)
    assert (kc["is_home"], den["is_home"]) == (1.0, 0.0)
    assert kc["is_primetime"] == 0.0  # Sunday 1 PM
    assert kc["wind_mph"] == 5.0


def test_player_avg_matches_report_player_games_on_real_data():
    """The baseline must equal the Avg the report shows."""
    schedules, clean, role_stats, _ = defense.load_inputs(2026)
    log = projection.player_game_log(clean, role_stats)
    holders = matchups.projected_role_holders(role_stats, "HOU", 12)
    rows = [{"season": 2026, "week": 13, "game_id": "2026_13_HOU_PIT", "team": "HOU",
             "opponent": "PIT", "role": r["role"], "player_id": r["player_id"]}
            for r in holders.iter_rows(named=True)]
    feats = projection.build_features(pl.DataFrame(rows).with_columns(
        pl.col("season", "week").cast(pl.Int32)), log, role_stats, schedules)
    for row in feats.iter_rows(named=True):
        games = matchups.player_games(clean, role_stats, "HOU", row["player_id"], 12)
        assert row["player_avg"] == pytest.approx(games["fantasy_points"].mean())
        assert row["games_played"] == games.height


# ---------- the three approaches ----------

def test_matchup_adjustment_math():
    features = pl.DataFrame({"player_avg": [10.0, 10.0, 10.0], "def_allowed": [12.0, 12.0, 8.0],
                             "league_avg": [10.0, 10.0, 10.0], "def_games": [4, 0, 4]})
    # +20% defense, 4 games, shrink 4 -> weight 0.5 -> +10%
    assert projection.predict_matchup(features).to_list() == pytest.approx([11.0, 10.0, 9.0])
    # no shrinking -> full +20%
    assert projection.predict_matchup(features, shrink_games=0).to_list() == pytest.approx(
        [12.0, 10.0, 8.0])


def test_regression_recovers_known_coefficients():
    rng = np.random.default_rng(0)
    n = 200
    data = {name: rng.normal(size=n) for name in projection.NUMERIC_FEATURES}
    roles = [projection.ROLES[i % len(projection.ROLES)] for i in range(n)]
    for role in projection.ROLES:
        data[f"role_{role}"] = [1.0 if r == role else 0.0 for r in roles]
    true = {name: float(i) for i, name in enumerate(projection.FEATURES)}
    frame = pl.DataFrame(data)
    points = sum(frame[name] * value for name, value in true.items())
    frame = frame.with_columns(
        points.alias("fantasy_points"), pl.lit(2026).alias("season"), pl.lit(5).alias("week"),
        pl.lit("g").alias("game_id"), pl.lit("KC").alias("team"), pl.Series("role", roles),
        pl.lit(1.0).alias("league_avg"),
    )
    coefs = projection.fit_regression(frame)
    for name in projection.FEATURES:
        assert coefs[name] == pytest.approx(true[name], abs=1e-8)
    assert projection.predict_regression(frame, coefs).to_list() == pytest.approx(
        frame["fantasy_points"].to_list())


def test_walk_forward_split():
    rows = pl.DataFrame({"season": [2025, 2025, 2026, 2026, 2026],
                         "week": [17, 18, 3, 4, 5]})
    kept = projection.before(rows, 2026, 4)
    assert kept.rows() == [(2025, 17), (2025, 18), (2026, 3)]


# ---------- backtest ----------

def test_actual_points_zero_when_he_did_not_play():
    log = pl.DataFrame({"game_id": ["g"], "player_id": ["a"], "fantasy_points": [12.0]})
    picked = pl.DataFrame({"game_id": ["g", "g"], "player_id": ["a", "hurt"]})
    result = projection.actual_points(picked, log).sort("player_id")
    assert result["fantasy_points"].to_list() == [12.0, 0.0]
    assert result["played"].to_list() == [True, False]


def test_metrics_and_best_approach():
    df = pl.DataFrame({"fantasy_points": [2.0, 2.0, 4.0], "pred": [1.0, 3.0, 4.0]})
    m = backtest.metrics(df, "pred")
    assert m["mae"] == pytest.approx(2 / 3)
    assert m["rmse"] == pytest.approx((2 / 3) ** 0.5)
    assert m["bias"] == pytest.approx(0.0)

    results = pl.DataFrame({"eval": ["end_to_end"] * 2, "week": [4, 5], "role": ["WR1"] * 2,
                            "fantasy_points": [10.0, 10.0], "pred_baseline": [12.0, 8.0],
                            "pred_in_role": [14.0, 13.0],
                            "pred_matchup": [12.0, 8.0], "pred_regression": [15.0, 12.0]})
    assert backtest.best_approach(results) == "baseline"  # tie with matchup -> simpler one
    assert backtest.typical_miss(results, 5, "baseline") == (pytest.approx(2.0), 4, 4)
    assert backtest.typical_miss(results, 4, "baseline") is None  # nothing before week 4


def test_toy_backtest_week_predictions():
    history = toy_history()
    training = projection.training_rows(history)
    rows = backtest.backtest_week(history, training, 2026, 5)
    kc = rows.filter(pl.col("eval") == "end_to_end", pl.col("team") == "KC").row(0, named=True)
    assert kc["pred_baseline"] == pytest.approx(25.0)
    assert kc["fantasy_points"] == 50.0 and kc["played"]
    assert set(rows["eval"]) == {"model", "end_to_end"}
    assert rows.filter(pl.col("eval") == "model").height == 4  # 4 WR1s in week 5


def leakage_check(history, changed, week):
    """Predictions for `week` must be identical; only the actual points may differ."""
    pred_columns = backtest.PREDICTION_COLUMNS
    keys = ["eval", "game_id", "team", "role", "player_id"]
    rows = []
    for data in [history, changed]:
        training = projection.training_rows(data)
        rows.append(backtest.backtest_week(data, training, 2026, week).sort(keys))
    # Tolerance 1e-9 only absorbs float summation order (polars group_by on
    # differently-filtered frames); any real leak moves predictions by far more.
    assert_frame_equal(rows[0].select(keys + pred_columns), rows[1].select(keys + pred_columns),
                       check_exact=False, rel_tol=0, abs_tol=1e-9)
    return rows


def test_toy_changing_week_w_and_later_does_not_change_week_w_predictions():
    history = toy_history()
    changed = toy_history(kc_points=(10, 20, 30, 999, 999), wind=(5, 5, 5, 5, 40))  # week 5 wind
    rows = leakage_check(history, changed, week=4)
    assert rows[0]["fantasy_points"].to_list() != rows[1]["fantasy_points"].to_list()


def test_real_changing_week_w_and_later_does_not_change_week_w_predictions():
    """2026 only (prior_seasons=0, keeps it fast). Week 8 and later: points scrambled,
    weeks 9+ removed, week-9+ injuries/rosters removed, week-9+ weather changed.
    Week 8's own injury report and game weather are pre-game inputs (a live
    report has them as the injury report and forecast), so they stay."""
    week = 8
    history = projection.load_history(2026, prior_seasons=0)
    scramble = pl.when(pl.col("week") >= week).then(pl.col("fantasy_points") * 3 + 5).otherwise(
        pl.col("fantasy_points"))
    changed = {
        "log": history["log"].filter(pl.col("week") <= week).with_columns(scramble),
        "role_stats": history["role_stats"].filter(pl.col("week") <= week).with_columns(scramble),
        "schedules": history["schedules"].with_columns(
            pl.when(pl.col("week") > week).then(99).otherwise(pl.col("wind")).alias("wind")),
        "injuries": history["injuries"].filter(pl.col("week") <= week),
        "rosters": history["rosters"].filter(pl.col("week") <= week),
    }
    # Only weeks <= 8 are needed; keep the full run short too.
    history = {**history, "log": history["log"].filter(pl.col("week") <= week)}
    history["role_stats"] = history["role_stats"].filter(pl.col("week") <= week)
    rows = leakage_check(history, changed, week)
    assert rows[0].height > 300  # both evals, all 32 teams
    assert rows[0]["fantasy_points"].sum() != rows[1]["fantasy_points"].sum()


# ---------- report ----------

def test_report_footnote_with_and_without_backtest():
    game = {"season": 2026, "week": 6}
    assert "No backtest weeks before week 6" in report.projection_footnote(None, game)
    results = pl.DataFrame({"eval": ["end_to_end"] * 3, "week": [4, 5, 6],
                            "fantasy_points": [10.0, 10.0, 0.0], "pred_baseline": [12.0, 13.0, 50.0]})
    note = report.projection_footnote(results, game, approach="baseline")
    assert "±2.5 pts" in note and "2026 weeks 4-5" in note  # week 6 itself is not used


def test_real_report_shows_projection_for_every_holder():
    data = report.build_report("2026_13_HOU_PIT", get=fake_get)
    fantasy = pl.concat(data.positions.values()).filter(pl.col("stat") == "fantasy_points")
    assert fantasy["projection"].null_count() == 0
    # Default approach is the in-role avg: a player who held this exact top role in
    # every game he played (e.g. QB1 11 of 11) is projected at his season avg.
    always_in_role = fantasy.filter(pl.col("role").str.ends_with("1"),
                                    pl.col("games_in_role") == pl.col("player_games"))
    assert always_in_role.height > 0
    assert always_in_role["projection"].to_list() == pytest.approx(
        always_in_role["player_avg"].to_list())
    text = report.render_text(data)
    assert "Proj pts" in text and "Proj pts = projection" in text
