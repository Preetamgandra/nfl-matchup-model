"""Tests for nflmodel.tds (weekly TD board). Toy data where the answer is obvious."""

import polars as pl
import pytest

from nflmodel import defense, tds
from test_defense import toy_roles, toy_stats
from test_injuries import toy_injuries

NO_ROSTER = pl.DataFrame()


def toy_league():
    """Weeks 1-4: KC vs BUF, LV vs DEN. Week 5: KC @ DEN.
    KC: rb_a (RB1) scores every week, rb_b (RB2) weeks 1-2, wr_a (WR1) week 1.
    LV vs DEN: RB1 lv_rb scores weeks 1-2, WR1 lv_wr scores week 1 (2 TDs)."""
    role_rows, stat_rows = [], []
    for week in range(1, 5):
        kc, lv = f"kc{week}", f"lv{week}"
        role_rows += [(kc, week, "KC", "BUF", "RB1", "rb_a"), (kc, week, "KC", "BUF", "RB2", "rb_b"),
                      (kc, week, "KC", "BUF", "WR1", "wr_a"), (lv, week, "LV", "DEN", "RB1", "lv_rb"),
                      (lv, week, "LV", "DEN", "WR1", "lv_wr"), (lv, week, "DEN", "LV", "RB1", "den_rb")]
        stat_rows += [(kc, week, "KC", "BUF", "rb_a", {"total_tds": 1}),
                      (kc, week, "KC", "BUF", "rb_b", {"total_tds": 1 if week <= 2 else 0}),
                      (kc, week, "KC", "BUF", "wr_a", {"total_tds": 1 if week == 1 else 0}),
                      (lv, week, "LV", "DEN", "lv_rb", {"total_tds": 1 if week <= 2 else 0}),
                      (lv, week, "LV", "DEN", "lv_wr", {"total_tds": 2 if week == 1 else 0}),
                      (lv, week, "DEN", "LV", "den_rb", {})]
    return toy_roles(role_rows), toy_stats(stat_rows)


SCHEDULE = pl.DataFrame({"week": [5], "game_id": ["g5"], "away_team": ["KC"], "home_team": ["DEN"]})


def board(roles, stats, injury_rows=()):
    role_stats = defense.role_game_stats(roles, stats)
    injury_data = {"injuries": toy_injuries(list(injury_rows)), "rosters": NO_ROSTER}
    return tds.td_board(SCHEDULE, stats, role_stats, 5, injury_data)


def test_td_rate_counts_games_with_a_td():
    # wr_c: TD games 1 and 3 (2 TDs in game 3), no stats row in game 4 (held WR1 -> zero game).
    roles = toy_roles([(f"g{w}", w, "KC", "BUF", "WR1", "wr_c") for w in range(1, 5)])
    stats = toy_stats([("g1", 1, "KC", "BUF", "wr_c", {"total_tds": 1}),
                       ("g2", 2, "KC", "BUF", "wr_c", {}),
                       ("g3", 3, "KC", "BUF", "wr_c", {"total_tds": 2})])
    rates = tds.player_td_rates(stats, defense.role_game_stats(roles, stats), 4).row(0, named=True)
    assert (rates["games"], rates["td_games"], rates["total_tds"]) == (4, 2, 3)
    assert rates["td_rate"] == pytest.approx(0.5)


def test_top_role_uses_td_rate_then_tds_per_game():
    table = pl.DataFrame({
        "defense": ["DEN", "DEN", "DEN", "KC", "KC"],
        "role": ["RB1", "WR1", "TE1", "RB1", "WR2"],
        "td_rate": [0.5, 0.5, 0.25, 0.25, 0.75],
        "tds_per_game": [0.5, 0.75, 1.0, 0.25, 0.75],
    })
    best = dict(tds.top_role_per_defense(table).select("defense", "role").iter_rows())
    assert best == {"DEN": "WR1", "KC": "WR2"}  # DEN: RB1/WR1 tie at 50%, WR1 more TDs/game


def test_board_picks_den_top_role_and_league_avg():
    result = board(*toy_league())
    den = result["defenses"].filter(pl.col("defense") == "DEN").row(0, named=True)
    # vs DEN: RB1 scored in 2 of 4 (50%), WR1 in 1 of 4 (25%, but 2 TDs) -> RB1.
    assert (den["role"], den["td_games"], den["games"]) == ("RB1", 2, 4)
    assert den["td_rate"] == pytest.approx(0.5)
    # League RB1: rb_a 4/4, lv_rb 2/4, den_rb 0/4 -> 6/12.
    assert den["league_td_rate"] == pytest.approx(0.5)
    assert den["player"] == "rb_a" and den["player_td_rate"] == pytest.approx(1.0)


def test_out_holder_removed_next_man_up_gets_signal():
    out = [(5, "KC", "rb_a", "RB", "Out", "DNP"), (5, "KC", "wr_a", "WR", "Questionable", "Limited")]
    scorers = board(*toy_league(), injury_rows=out)["scorers"]
    rows = {r["player"]: r for r in scorers.iter_rows(named=True)}
    assert "rb_a" not in rows
    assert rows["rb_b"]["role"] == "RB1" and rows["rb_b"]["signal"]  # DEN's top role is RB1
    assert rows["wr_a"]["status"] == "Q" and not rows["wr_a"]["signal"]
    assert scorers["player"].to_list()[0] == "rb_b"  # 50% > wr_a 25% > den_rb 0%


def test_scorer_ties_and_small_sample():
    result = board(*toy_league())
    order = result["scorers"]["player"].to_list()
    assert order[:4] == ["rb_a", "rb_b", "wr_a", "den_rb"]
    assert not result["scorers"]["small_sample"].any()
    roles, stats = toy_league()
    two_games = board(roles.filter(pl.col("week") <= 2), stats.filter(pl.col("week") <= 2))
    assert two_games["scorers"]["small_sample"].all()
    assert two_games["defenses"]["small_sample"].all()


def test_week_w_uses_only_earlier_weeks():
    roles, stats = toy_league()
    before = board(roles, stats)
    # Week 5 and 6 results (big TD games) must not change the week-5 board.
    later_roles = toy_roles([("g5", 5, "KC", "DEN", "WR1", "wr_a"), ("g5", 5, "KC", "DEN", "RB1", "rb_b"),
                             ("g6", 6, "LV", "DEN", "TE1", "lv_te")])
    later_stats = toy_stats([("g5", 5, "KC", "DEN", "wr_a", {"total_tds": 3}),
                             ("g5", 5, "KC", "DEN", "rb_b", {"total_tds": 1}),
                             ("g6", 6, "LV", "DEN", "lv_te", {"total_tds": 2})])
    after = board(pl.concat([roles, later_roles]), pl.concat([stats, later_stats]))
    for key in ["scorers", "defenses", "defense_roles"]:
        assert after[key].equals(before[key]), key
