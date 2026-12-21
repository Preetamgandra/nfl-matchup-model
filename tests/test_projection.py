"""Tests for nflmodel.projection + nflmodel.backtest. Toy data first, then real cache."""

import numpy as np
import polars as pl
import pytest
from polars.testing import assert_frame_equal

from nflmodel import backtest, defense, matchups, projection, report
from test_defense import toy_roles, toy_stats

EMPTY_INJURIES = pl.DataFrame(schema={"season": pl.Int32, "week": pl.Int32, "team": pl.String,
                                      "gsis_id": pl.String})
EMPTY_ROSTERS = pl.DataFrame(schema={"season": pl.Int32, "week": pl.Int32, "team": pl.String,
                                     "gsis_id": pl.String, "status": pl.String})

# Weeks 1-5: KC vs DEN and BUF vs NE every week. One WR1 per team.
# KC's WR1 has 10, 20, 30, 40, 50 rec yds; everyone else 8 every week.
TEAMS = [("KC", "DEN"), ("BUF", "NE")]


def toy_history(kc_yards=(10, 20, 30, 40, 50), weeks=5, wind=(5, 5, 5, 5, 5)):
    stat_rows, role_rows, games = [], [], []
    for week in range(1, weeks + 1):
        for home, away in TEAMS:
            game_id = f"2026_{week:02d}_{away}_{home}"
            games.append({"season": 2026, "week": week, "game_id": game_id,
                          "gameday": f"2026-09-{week + 10:02d}", "gametime": "13:00",
                          "weekday": "Sunday", "location": "Home", "home_team": home,
                          "away_team": away, "roof": "outdoors", "temp": 60.0,
                          "wind": float(wind[week - 1]), "spread_line": 3.0,
                          "total_line": 44.0})
            for team, opp in [(home, away), (away, home)]:
                player = f"{team.lower()}_wr"
                yards = kc_yards[week - 1] if team == "KC" else 8
                stat_rows.append((game_id, week, team, opp, player, {"receiving_yards": yards}))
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
          "opponent": o, "role": r, "player_id": p, "player_name": p}
         for w, t, o, r, p in rows
         for home, away in TEAMS if t in (home, away)]
    )


def features_for(history, rows, stat="receiving_yards"):
    features = projection.build_features(targets(rows), history["log"], history["role_stats"],
                                         history["schedules"])
    return features.filter(pl.col("stat") == stat)


# ---------- features ----------

def test_one_row_per_stat_in_the_role_list():
    history = toy_history()
    features = projection.build_features(targets([(5, "KC", "DEN", "WR1", "kc_wr")]),
                                         history["log"], history["role_stats"],
                                         history["schedules"])
    assert sorted(features["stat"]) == sorted(matchups.ROLE_STATS["WR1"])


def test_player_avg_recent_avg_and_games_use_earlier_weeks_only():
    history = toy_history()
    row = features_for(history, [(5, "KC", "DEN", "WR1", "kc_wr")]).row(0, named=True)
    assert row["player_avg"] == pytest.approx(25.0)  # weeks 1-4: 10,20,30,40
    assert row["games_played"] == 4
    assert row["recent_avg"] == pytest.approx(25.0)  # last 4 team games = weeks 1-4
    assert row["has_history"]

    form = projection.player_form(history["log"], 2026, 6)  # weeks 1-5
    kc = form.filter(pl.col("player_id") == "kc_wr", pl.col("stat") == "receiving_yards")
    kc = kc.row(0, named=True)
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


def test_funnel_compares_a_role_with_the_defenses_other_roles():
    allowed = pl.DataFrame({
        "opponent": ["DEN", "DEN", "DEN"], "role": ["WR1", "WR2", "QB1"],
        "def_games": [4, 4, 4], "stat": ["receiving_yards", "receiving_yards", "passing_yards"],
        "def_allowed": [90.0, 30.0, 250.0],
    })
    league = pl.DataFrame({"role": ["WR1", "WR2", "QB1"],
                           "stat": ["receiving_yards", "receiving_yards", "passing_yards"],
                           "league_avg": [60.0, 60.0, 200.0]})
    funnel = projection.add_funnel(allowed, league)
    values = dict(zip(funnel["role"], funnel["funnel"]))
    # Ratios 1.5 and 0.5, mean 1.0 -> WR1 +50%, WR2 -50%. Only role with pass yds -> 0.
    assert values["WR1"] == pytest.approx(0.5)
    assert values["WR2"] == pytest.approx(-0.5)
    assert values["QB1"] == pytest.approx(0.0)


def test_no_player_history_falls_back_to_league_avg_for_role():
    history = toy_history()
    row = features_for(history, [(3, "KC", "DEN", "WR1", "new_guy")]).row(0, named=True)
    assert not row["has_history"]
    assert row["games_played"] == 0
    assert row["player_avg"] == pytest.approx(9.75)
    assert row["recent_avg"] == pytest.approx(9.75)
    assert row["role_avg"] == pytest.approx(9.75)


def test_in_role_average_counts_higher_roles_and_pads_short_samples():
    history = toy_history()
    # Week 5: KC's WR had 4 WR1 games (10, 20, 30, 40). 4 > 3 games, so no padding
    # (this also guards against unsigned-integer wraparound in the padding math).
    row = features_for(history, [(5, "KC", "DEN", "WR1", "kc_wr")]).row(0, named=True)
    assert row["in_role_games"] == 4
    assert row["role_avg"] == pytest.approx(25)
    # As WR2 his WR1 games count too (higher role, same position).
    row = features_for(history, [(5, "KC", "DEN", "WR2", "kc_wr")]).row(0, named=True)
    assert row["in_role_games"] == 4
    # Week 2: one game (10 yds) -> padded with 2 x his own season avg.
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


def test_apply_weather_per_game_with_indoor_and_missing_neutral():
    features = pl.DataFrame({"game_id": ["cold", "dome", "no_numbers", "not_given"],
                             "temp_f": [60.0] * 4, "wind_mph": [5.0] * 4})
    weather_by_game = {
        "cold": {"roof": "outdoors", "temp_f": 20.0, "wind_mph": 18.0},
        "dome": {"roof": "dome", "temp_f": None, "wind_mph": None},
        "no_numbers": {"roof": "outdoors", "temp_f": None, "wind_mph": None},
    }
    out = projection.apply_weather(features, weather_by_game)
    assert out["temp_f"].to_list() == [20.0, 70.0, 70.0, 60.0]  # not_given keeps schedule
    assert out["wind_mph"].to_list() == [18.0, 0.0, 0.0, 5.0]
    assert out.columns == features.columns


def test_game_context_home_away_primetime_and_vegas_lines():
    history = toy_history()
    week1 = history["schedules"].filter(pl.col("week") == 1)
    # A second game with no lines yet: spread 0, total = mean of the known totals.
    no_line = week1.head(1).with_columns(pl.lit("g_new").alias("game_id"),
                                         pl.lit(None, dtype=pl.Float64).alias("spread_line"),
                                         pl.lit(None, dtype=pl.Float64).alias("total_line"))
    context = projection.game_context(pl.concat([week1, no_line]))
    kc = context.filter(pl.col("team") == "KC", pl.col("game_id") != "g_new").row(0, named=True)
    den = context.filter(pl.col("team") == "DEN", pl.col("game_id") != "g_new").row(0, named=True)
    assert (kc["is_home"], den["is_home"]) == (1.0, 0.0)
    assert kc["is_primetime"] == 0.0  # Sunday 1 PM
    assert kc["wind_mph"] == 5.0
    # spread_line 3.0 = home team (KC) favored by 3 -> KC +3, DEN -3.
    assert (kc["team_spread"], den["team_spread"]) == (3.0, -3.0)
    assert kc["total_line"] == 44.0
    new = context.filter(pl.col("game_id") == "g_new", pl.col("team") == "KC").row(0, named=True)
    assert (new["team_spread"], new["total_line"]) == (0.0, 44.0)


def test_player_avg_matches_report_player_games_on_real_data():
    """The season avg feature must equal the Avg the report shows, for every stat."""
    schedules, clean, role_stats, _ = defense.load_inputs(2026)
    log = projection.player_game_log(clean, role_stats)
    holders = matchups.projected_role_holders(role_stats, "HOU", 12)
    rows = [{"season": 2026, "week": 13, "game_id": "2026_13_HOU_PIT", "team": "HOU",
             "opponent": "PIT", "role": r["role"], "player_id": r["player_id"],
             "player_name": r["player_name"]}
            for r in holders.iter_rows(named=True)]
    feats = projection.build_features(pl.DataFrame(rows).with_columns(
        pl.col("season", "week").cast(pl.Int32)), log, role_stats, schedules)
    for row in feats.iter_rows(named=True):
        games = matchups.player_games(clean, role_stats, "HOU", row["player_id"], 12)
        assert row["player_avg"] == pytest.approx(games[row["stat"]].mean())
        assert row["games_played"] == games.height


# ---------- the formula ----------

def test_formula_recovers_known_coefficients_per_role_and_stat():
    rng = np.random.default_rng(0)
    n = 200
    frames = []
    truths = {("WR1", "receiving_yards"): 1.0, ("QB1", "passing_yards"): 5.0}
    for (role, stat), scale in truths.items():
        data = {name: rng.normal(size=n) for name in projection.FORMULA_FEATURES}
        frame = pl.DataFrame(data)
        actual = scale * (2.0 + sum(frame[name] * i for i, name in
                                    enumerate(projection.FORMULA_FEATURES)))
        frames.append(frame.with_columns(
            actual.alias("actual"), pl.lit(2026).alias("season"), pl.lit(5).alias("week"),
            pl.lit("g").alias("game_id"), pl.lit("KC").alias("team"), pl.lit(role).alias("role"),
            pl.lit(stat).alias("stat"), pl.lit(1.0).alias("league_avg")))
    train = pl.concat(frames)
    coefs = projection.fit_formula(train)
    for (role, stat), scale in truths.items():
        assert coefs[(role, stat)]["intercept"] == pytest.approx(2.0 * scale)
        for i, name in enumerate(projection.FORMULA_FEATURES):
            assert coefs[(role, stat)][name] == pytest.approx(i * scale, abs=1e-8)
    predicted = projection.predict_formula(train, coefs)
    assert predicted.to_list() == pytest.approx(train["actual"].clip(lower_bound=0).to_list())
    # Too few rows -> no formula for that (role, stat); only fit the pairs asked for.
    assert projection.fit_formula(train, min_rows=n + 1) == {}
    only_qb = projection.fit_formula(train, pairs={("QB1", "passing_yards")})
    assert list(only_qb) == [("QB1", "passing_yards")]


def test_add_projection_uses_formula_only_where_chosen():
    features = pl.DataFrame({"role": ["WR1", "WR1", "TE1"],
                             "stat": ["receiving_yards", "total_tds", "receiving_yards"],
                             "player_avg": [60.0, 0.5, 40.0], "x": [1.0, 1.0, 1.0]})
    coefs = {("WR1", "receiving_yards"): {"intercept": 70.0, "x": 0.0},
             ("WR1", "total_tds"): {"intercept": 0.9, "x": 0.0}}
    methods = {("WR1", "receiving_yards"): "formula", ("TE1", "receiving_yards"): "formula"}
    out = projection.add_projection(features, coefs, methods)
    # WR1 rec yds: formula. WR1 TDs: formula not chosen -> season avg.
    # TE1 rec yds: chosen but no coefficients -> season avg.
    assert out["projection"].to_list() == [70.0, 0.5, 40.0]
    assert out["method"].to_list() == ["formula", "season_avg", "season_avg"]


def test_stat_method_only_names_real_role_stats():
    for (role, stat), method in projection.STAT_METHOD.items():
        assert stat in matchups.ROLE_STATS[role]
        assert method == "formula"


def test_walk_forward_split():
    rows = pl.DataFrame({"season": [2025, 2025, 2026, 2026, 2026],
                         "week": [17, 18, 3, 4, 5]})
    kept = projection.before(rows, 2026, 4)
    assert kept.rows() == [(2025, 17), (2025, 18), (2026, 3)]


# ---------- backtest ----------

def test_actuals_zero_when_he_did_not_play():
    log = pl.DataFrame({"game_id": ["g"], "player_id": ["a"],
                        **{stat: [0.0] for stat in projection.STATS}})
    log = log.with_columns(pl.lit(12.0).alias("receiving_yards"))
    picked = pl.DataFrame({"game_id": ["g", "g"], "player_id": ["a", "hurt"],
                           "stat": ["receiving_yards", "receiving_yards"]})
    result = projection.add_actuals(picked, log).sort("player_id")
    assert result["actual"].to_list() == [12.0, 0.0]
    assert result["played"].to_list() == [True, False]


def toy_results():
    """Two WR1 rec-yds rows (weeks 4, 5) where the formula is best, two TD rows where it isn't."""
    base = {"season": [2026] * 4, "week": [4, 5, 4, 5], "role": ["WR1"] * 4,
            "stat": ["receiving_yards", "receiving_yards", "total_tds", "total_tds"],
            "actual": [50.0, 70.0, 1.0, 0.0], "funnel": [0.1, -0.1, 0.1, -0.1]}
    preds = {"pred_season_avg": [40.0, 80.0, 0.5, 0.5], "pred_in_role": [44.0, 80.0, 0.5, 0.5],
             "pred_formula": [50.0, 68.0, 0.9, 0.4], "pred_with_funnel": [50.0, 68.0, 0.9, 0.4],
             "pred_no_vegas": [45.0, 75.0, 0.9, 0.4], "pred_used": [50.0, 68.0, 0.5, 0.5]}
    return pl.DataFrame(base | preds)


def test_pair_table_and_chosen_methods():
    table = backtest.pair_table(toy_results())
    yards = table.filter(pl.col("stat") == "receiving_yards").row(0, named=True)
    assert yards["season_avg"] == pytest.approx(10.0)
    assert yards["in_role"] == pytest.approx(8.0)
    assert yards["formula"] == pytest.approx(1.0)
    assert yards["formula_wins"]
    tds = table.filter(pl.col("stat") == "total_tds").row(0, named=True)
    assert tds["formula"] == pytest.approx(0.25) and tds["in_role"] == pytest.approx(0.5)
    assert backtest.chosen_methods(table) == {("WR1", "receiving_yards"): "formula",
                                                 ("WR1", "total_tds"): "formula"}
    lines = backtest.variant_summary(table)
    assert "defense funnel" in lines[0] and "tied 2 of 2" in lines[0]
    assert "Vegas" in lines[1] and "helped 1" in lines[1]


def test_typical_miss_uses_only_earlier_weeks():
    miss = backtest.typical_miss(toy_results(), 2026, 5)  # week 4 only
    yards = miss.filter(pl.col("stat") == "receiving_yards").row(0, named=True)
    assert yards["typical_miss"] == pytest.approx(0.0)  # 50 vs 50
    assert (yards["first_week"], yards["last_week"]) == (4, 4)
    assert backtest.typical_miss(toy_results(), 2026, 4).height == 0


def test_typical_miss_ignores_a_stale_saved_pred_used():
    # WR1 rec yds uses the formula, WR1 TDs the season avg (current STAT_METHOD).
    stale = toy_results().with_columns(pl.lit(999.0).alias("pred_used"))  # old fallback values
    miss = backtest.typical_miss(stale, 2026, 6)
    by_stat = dict(zip(miss["stat"], miss["typical_miss"]))
    assert by_stat["receiving_yards"] == pytest.approx((0 + 2) / 2)  # formula 50, 68
    assert by_stat["total_tds"] == pytest.approx((0.5 + 0.5) / 2)    # season avg 0.5, 0.5


def test_toy_backtest_week_predictions():
    history = toy_history()
    training = projection.training_rows(history)
    rows = backtest.backtest_week(training, 2026, 5)
    kc = rows.filter(pl.col("team") == "KC", pl.col("stat") == "receiving_yards").row(0, named=True)
    assert kc["pred_season_avg"] == pytest.approx(25.0)
    assert kc["pred_used"] == pytest.approx(25.0)  # too few rows for a formula -> in-role avg
    assert kc["actual"] == 50.0 and kc["played"]
    assert rows.filter(pl.col("stat") == "receiving_yards").height == 4  # 4 WR1s in week 5


def leakage_check(history, changed, week):
    """Predictions for `week` must be identical; only the actual stats may differ."""
    pred_columns = [f"pred_{p}" for p in backtest.PREDICTIONS] + ["pred_used"]
    keys = ["game_id", "team", "role", "player_id", "stat"]
    rows = []
    for data in [history, changed]:
        training = projection.training_rows(data)
        rows.append(backtest.backtest_week(training, 2026, week).sort(keys))
    # Tolerance 1e-9 only absorbs float summation order (polars group_by on
    # differently-filtered frames); any real leak moves predictions by far more.
    assert_frame_equal(rows[0].select(keys + pred_columns), rows[1].select(keys + pred_columns),
                       check_exact=False, rel_tol=0, abs_tol=1e-9)
    return rows


def test_toy_changing_week_w_and_later_does_not_change_week_w_predictions():
    history = toy_history()
    changed = toy_history(kc_yards=(10, 20, 30, 999, 999), wind=(5, 5, 5, 5, 40))  # week 5 wind
    rows = leakage_check(history, changed, week=4)
    assert rows[0]["actual"].to_list() != rows[1]["actual"].to_list()


def test_real_changing_week_w_and_later_does_not_change_week_w_predictions():
    """2026 only (prior_seasons=0, keeps it fast). Week 8 and later: stats scrambled,
    weeks 9+ removed, week-9+ injuries/rosters removed, week-9+ weather changed.
    Week 8's own injury report, game weather and Vegas lines are pre-game inputs
    (a live report has them), so they stay."""
    week = 8
    history = projection.load_history(2026, prior_seasons=0)
    scramble = [pl.when(pl.col("week") >= week).then(pl.col(stat) * 3 + 5).otherwise(pl.col(stat))
                for stat in projection.STATS]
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
    assert rows[0].select("team", "role").unique().height > 150  # every team not on bye
    assert rows[0]["pred_formula"].null_count() < rows[0].height  # the formula was fit
    assert rows[0]["actual"].sum() != rows[1]["actual"].sum()


# ---------- report ----------

def test_report_footnote_with_and_without_backtest():
    assert "No backtest saved" in report.projection_footnote(None)
    note = report.projection_footnote((2026, 3, 5))
    assert "2026 weeks 3-5" in note and "pass yds (gross)" in note


def test_rain_games_needs_outdoors_and_50_pct_chance():
    weather_by_game = {
        "wet": {"roof": "outdoors", "precip_pct": 50},
        "dry": {"roof": "outdoors", "precip_pct": 49},
        "dome": {"roof": "dome", "precip_pct": 90},
        "unknown": {"roof": "outdoors", "precip_pct": None},
    }
    assert projection.rain_games(weather_by_game) == ["wet"]
    assert projection.rain_games(None) == []


def test_apply_rain_scales_only_listed_stats_in_rain_games():
    projected = pl.DataFrame({
        "game_id": ["wet", "wet", "wet", "wet", "dry"],
        "role": ["WR1", "WR1", "RB1", "QB1", "WR1"],
        "stat": ["receiving_yards", "receptions", "rushing_yards", "passing_tds",
                 "receiving_yards"],
        "projection": [100.0, 5.0, 60.0, 2.0, 100.0],
    })
    weather_by_game = {"wet": {"roof": "outdoors", "precip_pct": 80},
                       "dry": {"roof": "outdoors", "precip_pct": 10}}
    out = projection.apply_rain(projected, weather_by_game)
    # WR rec yds x0.92, QB pass TDs x0.92; WR receptions + RB rushing untouched; dry game untouched.
    assert out["projection"].to_list() == pytest.approx([92.0, 5.0, 60.0, 1.84, 100.0])
    assert out["rain_factor"].to_list() == [0.92, None, None, 0.92, None]


def test_rain_never_boosts_or_touches_rb_rushing():
    for (role, stat), factor in projection.RAIN_FACTORS.items():
        assert factor < 1
        assert stat not in ("rushing_yards", "carries")
