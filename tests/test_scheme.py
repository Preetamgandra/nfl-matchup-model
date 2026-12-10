"""Tiny hand-made tables for scheme.py (no downloads)."""

import polars as pl
import pytest

from nflmodel import scheme

A = "A"  # the player we check (WR1 every game)
B = "B"  # a teammate (WR2), only there to be targeted on other plays


def play(game, play_id, coverage, receiver, yards=0, td=0, sack=0, season=2025, week=None):
    return {
        "game_id": game, "play_id": float(play_id), "season": season,
        "week": week if week is not None else int(game[1:]), "season_type": "REG",
        "play_type": "pass", "two_point_attempt": 0.0, "posteam": "OFF", "defteam": "DEF",
        "sack": float(sack), "receiver_player_id": receiver, "yards_gained": float(yards),
        "pass_touchdown": float(td), "coverage": coverage,
    }


def build(rows):
    pbp = pl.DataFrame(rows)
    part = pbp.select("game_id", "play_id", "coverage")
    plays = scheme.pass_plays(pbp.drop("coverage"), part)
    games = pbp["game_id"].unique().to_list()
    weekly = pl.DataFrame({
        "game_id": games * 2,
        "player_id": [A] * len(games) + [B] * len(games),
        "role": ["WR1"] * len(games) + ["WR2"] * len(games),
    })
    return plays, scheme.coverage_targets(plays, weekly)


def rows_for_player_a():
    rows = []
    # COVER_3: A targeted in 4 games (10 yds each) -> VALID.
    for g in range(1, 5):
        rows.append(play(f"g{g}", 1, "COVER_3", A, yards=10))
    # COVER_1: A targeted in 3 games -> FILLED – 3 games.
    for g in range(1, 4):
        rows.append(play(f"g{g}", 2, "COVER_1", A, yards=20, td=1))
    # COVER_2 in 4 games, but A is never the target (0 targets) -> 0 games for A.
    for g in range(1, 5):
        rows.append(play(f"g{g}", 3, "COVER_2", B, yards=5))
    # A sack vs COVER_4 has no receiver: not a target for anyone.
    rows.append(play("g1", 4, "COVER_4", None, yards=-7, sack=1))
    # COMBO target: out of player splits, still in the defense mix.
    rows.append(play("g1", 5, "COMBO", A, yards=50))
    # League WR1 reference also comes from a teammate role: B is WR2, so only A builds WR1.
    return rows


def splits_for_a(k=30):
    _, targets = build(rows_for_player_a())
    league = scheme.league_by_role(targets)
    table = scheme.player_coverage_splits(targets, league, A, "WR1", k=k)
    return {row["coverage"]: row for row in table.iter_rows(named=True)}, table


def test_four_games_is_valid():
    splits, _ = splits_for_a()
    assert splits["COVER_3"]["games"] == 4
    assert splits["COVER_3"]["status"] == "VALID"
    assert splits["COVER_3"]["valid"]


def test_three_games_is_filled_with_league_value():
    splits, _ = splits_for_a()
    row = splits["COVER_1"]
    assert row["games"] == 3
    assert not row["valid"]  # so it can never enter a scheme edge
    assert row["status"] == "FILLED – 3 games"
    assert row["shown_ypt"] == row["league_ypt"]
    assert row["shown_td_rate"] == row["league_td_rate"]


def test_zero_target_game_does_not_count():
    splits, _ = splits_for_a()
    # A faced COVER_2 in 4 games but was never targeted vs it.
    assert splits.get("COVER_2") is None or splits["COVER_2"]["games"] == 0


def test_rare_labels_and_sacks_not_in_splits():
    _, table = splits_for_a()
    assert "COMBO" not in table["coverage"].to_list()
    assert "COVER_4" not in table["coverage"].to_list()  # only a sack


def test_shrink_toward_league():
    # League WR1 vs COVER_3 here = A's own 10 yds/target, so shrink it against a
    # different league value: add a second WR1 (C, other team) with 2 yds/target.
    rows = rows_for_player_a() + [play("g9", 1, "COVER_3", "C", yards=2)]
    pbp_targets = build(rows)[1]
    pbp_targets = pbp_targets.with_columns(
        pl.when(pl.col("player_id") == "C").then(pl.lit("WR1")).otherwise(pl.col("role"))
        .alias("role"))
    league = scheme.league_by_role(pbp_targets)
    table = scheme.player_coverage_splits(pbp_targets, league, A, "WR1", k=30)
    row = table.filter(pl.col("coverage") == "COVER_3").row(0, named=True)
    league_ypt = (40 + 2) / 5
    assert row["league_ypt"] == pytest.approx(league_ypt)
    assert row["shown_ypt"] == pytest.approx((4 * 10 + 30 * league_ypt) / (4 + 30))


def test_coverage_mix_keeps_rare_labels():
    plays, _ = build(rows_for_player_a())
    mix = scheme.coverage_mix(plays, "DEF", 2025)
    shares = dict(zip(mix["coverage"], mix["share"]))
    assert shares["COMBO"] == pytest.approx(1 / 13)
    assert shares["COVER_4"] == pytest.approx(1 / 13)  # sack plays count in the mix
    assert sum(shares.values()) == pytest.approx(1.0)
    # Week range: games g1-g2 only (weeks 1-2): COVER_3, COVER_1, COVER_2 2 each + sack + COMBO.
    early = scheme.coverage_mix(plays, "DEF", 2025, first_week=1, last_week=2)
    assert early["plays"].sum() == 8


def test_labels():
    splits_table = splits_for_a()[1]
    assert scheme.player_label(splits_table, rookie_year=2020, current_season=2026) is None

    _, targets = build(rows_for_player_a())
    league = scheme.league_by_role(targets)
    nobody = scheme.player_coverage_splits(targets, league, "NEW", "WR1")
    assert nobody["targets"].sum() == 0
    assert (nobody["status"] == "FILLED – 0 games").all()
    assert scheme.player_label(nobody, rookie_year=2026, current_season=2026) == "ROOKIE"
    # A veteran with no 2023-2025 targets is LIMITED DATA, not ROOKIE.
    assert scheme.player_label(nobody, rookie_year=2022, current_season=2026) == "LIMITED DATA"

    # Few games vs everything -> LIMITED DATA.
    few = scheme.player_coverage_splits(targets, league, A, "WR1", min_games=5)
    assert scheme.player_label(few, rookie_year=2020, current_season=2026) == "LIMITED DATA"


# ---------- scheme edge ----------

def test_edge_uses_valid_coverages_only():
    splits, table = splits_for_a()
    # A: COVER_3 VALID, COVER_1 FILLED (3 games). Defense mix also has COMBO.
    mix = pl.DataFrame({"coverage": ["COVER_3", "COVER_1", "COMBO"], "share": [0.5, 0.3, 0.2]})
    edge = scheme.scheme_edge(table, mix)
    assert edge["mix_covered"] == pytest.approx(0.5)  # COVER_1 (FILLED) and COMBO left out
    c3 = splits["COVER_3"]
    assert edge["player_ypt"] == pytest.approx(c3["shown_ypt"])
    assert edge["edge"] == pytest.approx(c3["shown_ypt"] / c3["league_ypt"] - 1)


def test_edge_weights_by_mix():
    table = pl.DataFrame({
        "coverage": ["COVER_1", "COVER_3", "COVER_2"],
        "valid": [True, True, False],
        "shown_ypt": [10.0, 6.0, 99.0],  # FILLED value must never matter
        "league_ypt": [8.0, 8.0, 7.0],
    })
    mix = pl.DataFrame({"coverage": ["COVER_1", "COVER_3", "COVER_2", "BLOWN"],
                        "share": [0.3, 0.1, 0.5, 0.1]})
    edge = scheme.scheme_edge(table, mix)
    assert edge["mix_covered"] == pytest.approx(0.4)
    assert edge["player_ypt"] == pytest.approx((0.3 * 10 + 0.1 * 6) / 0.4)  # 9.0
    assert edge["league_ypt"] == pytest.approx(8.0)
    assert edge["edge"] == pytest.approx(9.0 / 8.0 - 1)
    # Nothing VALID in the mix -> no edge.
    assert scheme.scheme_edge(table.with_columns(pl.lit(False).alias("valid")), mix) is None


def test_holder_edges_labels_get_no_edge():
    _, targets = build(rows_for_player_a())
    league = scheme.league_by_role(targets)
    holders = pl.DataFrame({"player_id": [A, "NEW"], "player_name": ["A", "Rookie"],
                            "role": ["WR1", "WR2"]})
    mix = pl.DataFrame({"coverage": ["COVER_3", "COVER_1"], "share": [0.6, 0.4]})
    rows, split_tables = scheme.holder_edges(holders, "OFF", "DEF", mix, targets, league,
                                             {"NEW": 2026}, 2026)
    by_player = {row["player_id"]: row for row in rows}
    assert by_player[A]["label"] is None
    assert by_player[A]["mix_covered"] == pytest.approx(0.6)
    assert by_player["NEW"]["label"] == "ROOKIE"
    assert by_player["NEW"]["edge"] is None
    assert set(split_tables) == {A, "NEW"}


# ---------- play-callers ----------

from nflmodel import coaches  # noqa: E402


def coach_tables():
    coach_table = pl.DataFrame({
        "team": ["DEF", "DEF", "OLD"],
        "season": [2025, 2026, 2024],
        "def_play_caller": ["Alpha", "Gamma", "Gamma"],
    })
    # 2026: Beta called weeks 1-4, Gamma from week 5 (current caller).
    caller_weeks = pl.DataFrame({
        "team": ["DEF", "DEF"], "season": [2026, 2026],
        "first_week": [1, 5], "last_week": [4, 22], "caller": ["Beta", "Gamma"],
    })
    return coach_table, coaches.caller_segments(coach_table, caller_weeks)


def test_caller_by_week_mid_season_switch():
    coach_table, segments = coach_tables()
    assert coaches.caller_for_week(segments, "DEF", 2026, 4) == "Beta"
    assert coaches.caller_for_week(segments, "DEF", 2026, 5) == "Gamma"
    assert coaches.caller_for_week(segments, "DEF", 2025, 10) == "Alpha"  # no switch: whole season
    assert coaches.main_caller(coach_table, "DEF", 2025) == "Alpha"
    history = coaches.caller_history(segments, "Gamma", [2023, 2024, 2025])
    assert coaches.history_text(history) == "OLD 2024"


def current_season_tables():
    """2026 pbp + FTN for DEF: week 1 = 2 dropbacks (1 sack, 1 blitz), week 2 = 2 dropbacks
    (2 QB hits, 2 blitzes), plus one bad FTN value (n_blitzers 52) in week 1."""
    # Play 9 is a two-point try with a sack: it must not count.
    pbp = pl.DataFrame({
        "game_id": ["w1", "w1", "w1", "w2", "w2", "w1"],
        "play_id": [1.0, 2.0, 3.0, 1.0, 2.0, 9.0],
        "season_type": ["REG"] * 6, "defteam": ["DEF"] * 6, "week": [1, 1, 1, 2, 2, 1],
        "qb_dropback": [1.0] * 6,
        "two_point_attempt": [0.0, 0.0, 0.0, 0.0, 0.0, 1.0],
        "sack": [1.0, 0.0, 0.0, 0.0, 0.0, 1.0], "qb_hit": [0.0, 0.0, 0.0, 1.0, 1.0, 0.0],
    })
    ftn = pl.DataFrame({
        "nflverse_game_id": ["w1", "w1", "w1", "w2", "w2"],
        "nflverse_play_id": pl.Series([1, 2, 3, 1, 2], dtype=pl.Int32),
        "week": [1, 1, 1, 2, 2], "n_blitzers": [0, 1, 52, 2, 3],
    })
    return pbp, ftn


def test_pass_rush_rates_and_no_leakage():
    pbp, ftn = current_season_tables()
    week1 = scheme.pass_rush_rates(pbp, ftn, "DEF", through_week=1)
    assert week1["dropbacks"] == 3
    assert week1["sacks_hits_pct"] == pytest.approx(1 / 3)
    assert week1["blitz_pct"] == pytest.approx(1 / 2)  # the 52-blitzer play is dropped
    # A week-2 report (through week 1) must give the same numbers as week 1 alone.
    _, segments = coach_tables()
    plays, _ = build(rows_for_player_a())  # DEF 2025 plays
    profile = scheme.defense_profile("DEF", 2026, 2, plays, segments, coach_tables()[0], pbp, ftn)
    assert profile["through_week"] == 1
    assert profile["blitz_pct"] == week1["blitz_pct"]
    assert profile["sacks_hits_pct"] == week1["sacks_hits_pct"]
    later = scheme.defense_profile("DEF", 2026, 3, plays, segments, coach_tables()[0], pbp, ftn)
    assert later["blitz_pct"] == pytest.approx(3 / 4)


def test_profile_no_history_falls_back_to_team_previous_season():
    coach_table, segments = coach_tables()
    pbp, ftn = current_season_tables()
    plays, _ = build(rows_for_player_a())  # only DEF 2025 plays exist; Beta has no history
    profile = scheme.defense_profile("DEF", 2026, 3, plays, segments, coach_table, pbp, ftn)
    assert profile["caller"] == "Beta"
    assert profile["flags"] == ["NEW DEF COACH", "NEW COACH – NO HISTORY"]
    expected = scheme.coverage_mix(plays, "DEF", 2025)
    assert profile["mix"].sort("coverage").equals(expected.sort("coverage"))
    assert "DEF 2025 team mix" in profile["source"]


def test_profile_uses_callers_past_team_weeks_only():
    coach_table, segments = coach_tables()
    pbp, ftn = current_season_tables()
    # Gamma called OLD in 2024: two COVER_6 plays there; DEF 2025 plays must not count.
    old = [play("o1", 1, "COVER_6", "X", season=2024), play("o1", 2, "COVER_6", "X", season=2024)]
    old = [{**row, "defteam": "OLD"} for row in old]
    plays, _ = build(rows_for_player_a() + old)
    profile = scheme.defense_profile("DEF", 2026, 6, plays, segments, coach_table, pbp, ftn)
    assert profile["caller"] == "Gamma"
    assert profile["flags"] == ["NEW DEF COACH"]  # Alpha called 2025
    assert profile["mix"]["coverage"].to_list() == ["COVER_6"]
    assert profile["source"] == "Gamma's defenses: OLD 2024"


def test_scheme_backtest_evaluate():
    from nflmodel import scheme_backtest

    rows = pl.DataFrame({
        "player_avg": [50.0, 50.0, 50.0, 40.0],
        "player_ypt": [8.0, 8.0, 8.0, 7.0],
        "matchup_edge": [0.2, -0.2, 0.0, 0.1],
        "edge": [0.1, -0.1, 0.0, None],  # last one = no scheme edge (label)
        "label": [None, None, None, "ROOKIE"],
        "actual_yds": [60.0, 40.0, 50.0, 10.0],
        "actual_targets": [6, 5, 0, 2],
    })
    result = scheme_backtest.evaluate(rows)
    assert result["rows"] == 4 and result["with_scheme_edge"] == 3
    assert result["corr"][("yds_vs_avg", "edge", "pearson")] == pytest.approx(1.0)
    assert result["corr"][("ypt_vs_avg", "n", "")] == 2  # 0-target game has no yds/target
    assert result["mae"]["player avg"] == pytest.approx(20 / 3)
    assert result["mae"]["avg x (1 + scheme edge)"] == pytest.approx(10 / 3)  # 55, 45, 50 vs 60, 40, 50


def test_scheme_data_refuses_past_seasons():
    # 2023-2025 coverage would include the game's own season (leakage).
    with pytest.raises(ValueError):
        scheme.load_scheme_data(2025)


# ---------- rushing vs box ----------

R = "R"  # the RB we check (RB1 every game)


def run_play(game, play_id, box, rusher, yards=0, td=0, season=2025, week=None,
             defteam="DEF", scramble=0, sneak=False):
    """(pbp row, ftn row) for one run play."""
    week = week if week is not None else int(game[1:])
    pbp = {"game_id": game, "play_id": float(play_id), "season": season, "week": week,
           "season_type": "REG", "play_type": "run", "two_point_attempt": 0.0,
           "qb_scramble": float(scramble), "posteam": "OFF", "defteam": defteam,
           "rusher_player_id": rusher, "yards_gained": float(yards), "rush_touchdown": float(td)}
    ftn = {"nflverse_game_id": game, "nflverse_play_id": play_id, "n_defense_box": box,
           "is_qb_sneak": sneak}
    return pbp, ftn


def build_rush(pairs):
    pbp = pl.DataFrame([pair[0] for pair in pairs])
    ftn = pl.DataFrame([pair[1] for pair in pairs]).with_columns(
        pl.col("nflverse_play_id").cast(pl.Int32), pl.col("n_defense_box").cast(pl.Int32))
    plays = scheme.rush_plays(pbp, ftn)
    games = plays["game_id"].unique().to_list()
    weekly = pl.DataFrame({"game_id": games * 2, "player_id": [R] * len(games) + ["Q"] * len(games),
                           "role": ["RB1"] * len(games) + ["RB2"] * len(games)})
    return plays, scheme.rush_carries(plays, weekly)


def rush_rows_for_r():
    rows = []
    for g in range(1, 5):  # Light (6 in box): R carries in 4 games -> VALID
        rows.append(run_play(f"g{g}", 1, 6, R, yards=5))
    for g in range(1, 4):  # Stacked (8): 3 games -> FILLED
        rows.append(run_play(f"g{g}", 2, 8, R, yards=1, td=1))
    for g in range(1, 5):  # Normal (7) in 4 games, but only Q carries -> 0 games for R
        rows.append(run_play(f"g{g}", 3, 7, "Q", yards=4))
    rows.append(run_play("g1", 4, 7, R, yards=30, scramble=1))  # scramble: not a carry
    rows.append(run_play("g1", 5, 9, R, yards=1, sneak=True))   # QB sneak: out
    rows.append(run_play("g1", 6, 0, R, yards=9))               # box 0 = not charted: out
    return rows


def rush_splits_for_r():
    _, carries = build_rush(rush_rows_for_r())
    league = scheme.league_by_role(carries, key="box")
    table = scheme.player_rush_splits(carries, league, R, "RB1")
    return {row["box"]: row for row in table.iter_rows(named=True)}, table


def test_box_buckets():
    out = pl.DataFrame({"n": [1, 6, 7, 8, 11]}).select(scheme.box_bucket(pl.col("n")))
    assert out.to_series().to_list() == ["Light", "Light", "Normal", "Stacked", "Stacked"]


def test_rush_splits_valid_filled_and_zero_carry_games():
    splits, table = rush_splits_for_r()
    assert table["box"].to_list() == ["Light", "Stacked"]  # bucket order; no RB1 Normal row
    assert splits["Light"]["games"] == 4 and splits["Light"]["status"] == "VALID"
    assert splits["Light"]["carries"] == 4  # scramble, sneak, box-0 run not counted
    assert splits["Stacked"]["games"] == 3 and splits["Stacked"]["status"] == "FILLED – 3 games"
    assert splits["Stacked"]["shown_ypc"] == splits["Stacked"]["league_ypc"]
    assert splits.get("Normal") is None or splits["Normal"]["games"] == 0  # 0 carries vs it


def test_rush_edge_excludes_filled():
    splits, table = rush_splits_for_r()
    mix = pl.DataFrame({"box": ["Light", "Normal", "Stacked"], "share": [0.5, 0.2, 0.3]})
    edge = scheme.rush_edge(table, mix)
    assert edge["mix_covered"] == pytest.approx(0.5)
    light = splits["Light"]
    assert edge["player_ypc"] == pytest.approx(light["shown_ypc"])
    assert edge["edge"] == pytest.approx(light["shown_ypc"] / light["league_ypc"] - 1)
    filled_only = table.filter(pl.col("box") == "Stacked")
    assert scheme.rush_edge(filled_only, mix) is None


def test_holder_rush_edges_rookie_and_rb_only():
    _, carries = build_rush(rush_rows_for_r())
    league = scheme.league_by_role(carries, key="box")
    holders = pl.DataFrame({"player_id": [R, "NEW", "W"], "player_name": ["R", "Rook", "Wr"],
                            "role": ["RB1", "RB2", "WR1"]})
    mix = pl.DataFrame({"box": ["Light", "Normal"], "share": [0.6, 0.4]})
    rows, tables = scheme.holder_rush_edges(holders, "OFF", "DEF", mix, carries, league,
                                            {"NEW": 2026}, 2026)
    by_player = {row["player_id"]: row for row in rows}
    assert set(by_player) == {R, "NEW"}  # WRs get no rush edge
    assert by_player[R]["mix_covered"] == pytest.approx(0.6)
    assert by_player["NEW"]["label"] == "ROOKIE" and by_player["NEW"]["edge"] is None


def season_2026_runs(last_week):
    """DEF 2026: one Light run per week 1..last_week, plus a Stacked run in week 5."""
    rows = [run_play(f"n{w}", 1, 6, "X", season=2026, week=w) for w in range(1, last_week + 1)]
    rows.append(run_play("n5", 2, 10, "X", season=2026, week=5))
    return rows


def test_carries_before_week_no_leakage():
    plays, _ = build_rush(season_2026_runs(6) + rush_rows_for_r())
    kept = scheme.plays_before(plays, 2026, 5)
    assert kept.filter(pl.col("season") == 2026)["week"].max() == 4
    assert kept.filter(pl.col("season") == 2025).height == 11  # past seasons all kept


def test_box_profile_own_games_then_caller_fallback():
    # No switch: Alpha calls DEF all of 2025 and 2026.
    coach_table = pl.DataFrame({"team": ["DEF", "DEF"], "season": [2025, 2026],
                                "def_play_caller": ["Alpha", "Alpha"]})
    no_switches = pl.DataFrame(schema={"team": pl.String, "season": pl.Int64, "first_week": pl.Int64,
                                       "last_week": pl.Int64, "caller": pl.String})
    segments = coaches.caller_segments(coach_table, no_switches)
    plays, _ = build_rush(season_2026_runs(6) + rush_rows_for_r())
    # Week 6 game: 5 own games (weeks 1-5) -> own mix; the week-6 play is not used.
    own = scheme.box_profile("DEF", 2026, 6, plays, segments, coach_table)
    assert own["box_games"] == 5
    shares = dict(zip(own["box_mix"]["box"], own["box_mix"]["share"]))
    assert shares == {"Light": pytest.approx(5 / 6), "Stacked": pytest.approx(1 / 6)}
    assert own["box_source"] == "DEF 2026 run plays under Alpha, weeks 1-5 (5 games)"
    # Week 5: exactly 4 own games (weeks 1-4) -> own mix (cutoff is >= 4).
    assert scheme.box_profile("DEF", 2026, 5, plays, segments, coach_table)["box_games"] == 4
    # Week 4: 3 own games -> Alpha's 2023-2025 defenses (DEF 2025: R's 7 + Q's 4 carries).
    early = scheme.box_profile("DEF", 2026, 4, plays, segments, coach_table)
    assert early["box_games"] == 3
    assert early["box_source"] == "Alpha's defenses: DEF 2025 (only 3 2026 games under him so far)"
    assert early["box_mix"]["plays"].sum() == 11


def test_box_profile_mid_season_switch_uses_current_callers_weeks():
    coach_table, segments = coach_tables()  # DEF 2026: Beta wk 1-4, Gamma wk 5+
    old = [run_play("o1", 1, 8, "X", season=2024, defteam="OLD")]  # Gamma's 2024 defense
    plays, _ = build_rush(season_2026_runs(8) + rush_rows_for_r() + old)
    # Week 4 (Beta): 3 games, Beta has no history -> DEF 2025 team mix.
    beta = scheme.box_profile("DEF", 2026, 4, plays, segments, coach_table)
    assert "DEF 2025 team mix" in beta["box_source"]
    # Week 7 (Gamma): only weeks 5-6 are his -> 2 games -> his OLD 2024 history,
    # even though DEF has 6 games in 2026.
    gamma_early = scheme.box_profile("DEF", 2026, 7, plays, segments, coach_table)
    assert gamma_early["box_games"] == 2
    assert gamma_early["box_mix"]["box"].to_list() == ["Stacked"]
    assert gamma_early["box_source"] == ("Gamma's defenses: OLD 2024 "
                                         "(only 2 2026 games under him so far)")
    # Week 9 (Gamma): weeks 5-8 = 4 games -> own mix, Beta's weeks 1-4 left out.
    gamma = scheme.box_profile("DEF", 2026, 9, plays, segments, coach_table)
    assert gamma["box_games"] == 4
    shares = dict(zip(gamma["box_mix"]["box"], gamma["box_mix"]["share"]))
    assert shares == {"Light": pytest.approx(4 / 5), "Stacked": pytest.approx(1 / 5)}
    assert gamma["box_source"] == "DEF 2026 run plays under Gamma, weeks 5-8 (4 games)"


def test_scheme_backtest_evaluate_rush():
    from nflmodel import scheme_backtest

    rows = pl.DataFrame({
        "player_avg": [50.0, 50.0, 40.0], "player_ypc_2026": [4.0, 4.0, 4.0],
        "matchup_edge": [0.0, 0.0, 0.1], "edge": [0.2, -0.2, None],
        "actual_yds": [60.0, 40.0, 10.0], "actual_carries": [12, 0, 3],
    })
    result = scheme_backtest.evaluate_rush(rows)
    assert result["with_rush_edge"] == 2
    assert result["corr"][("ypc_vs_avg", "n", "")] == 1  # 0-carry game has no yds/carry
    assert result["mae"]["avg x (1 + rush edge)"] == pytest.approx(0.0)  # 60, 40


def test_rush_league_pools_rb1_and_rb2():
    carries = pl.DataFrame({"season": [2025] * 3, "role": ["RB1", "RB2", "WR1"],
                            "box": ["Light"] * 3, "yards": [6, 2, 50], "td": [0, 0, 0]})
    league = scheme.rush_league_by_role(carries)
    assert sorted(league["role"].to_list()) == ["RB1", "RB2"]  # WR carries don't count
    assert league["league_ypt"].to_list() == [4.0, 4.0]  # (6 + 2) / 2 for both roles


def test_week_ranges_text_shows_gaps():
    assert scheme.week_ranges_text([5, 6, 7, 9, 10]) == "5-7, 9-10"
    assert scheme.week_ranges_text([3]) == "3"
