"""Tests for nflmodel.grades: percentile bands on hand-made weeks."""

import polars as pl
import pytest

from nflmodel import grades


def holders(role, projections, avgs=None):
    avgs = avgs or [50.0] * len(projections)
    return pl.DataFrame({"game_id": [f"g{i}" for i in range(len(projections))],
                         "role": [role] * len(projections),
                         "player_id": [f"{role}_{i}" for i in range(len(projections))],
                         "projection": projections, "player_avg": avgs})


def test_band_edges_for_20_holders():
    # 20 WR1s projected 20, 19, ..., 1: ranks 1..20.
    graded = grades.grade_week(holders("WR1", [float(20 - i) for i in range(20)]))
    letters = graded["expected_grade"].to_list()
    # Top 5% = 1 holder (A+), next 10% = 2 (A), 20% = 4 (B), 30% = 6 (C), 20% = 4 (D), 15% = 3 (F).
    assert letters == ["A+"] + ["A"] * 2 + ["B"] * 4 + ["C"] * 6 + ["D"] * 4 + ["F"] * 3
    assert graded["expected_pct"][0] == pytest.approx(95.0)
    assert graded["expected_pct"][19] == pytest.approx(0.0)


def test_expected_is_within_role_and_normal_is_across_all():
    week = pl.concat([
        holders("QB1", [300.0, 200.0], avgs=[300.0, 100.0]),  # ratios 1.0, 2.0
        holders("RB1", [80.0, 40.0], avgs=[40.0, 80.0]),      # ratios 2.0, 0.5
    ])
    graded = grades.grade_week(week)
    by_id = {row["player_id"]: row for row in graded.iter_rows(named=True)}
    # Expected: best in each role gets the top percentile of its role (2 per role -> 50).
    assert by_id["QB1_0"]["expected_pct"] == by_id["RB1_0"]["expected_pct"] == pytest.approx(50.0)
    # Beats normal: ratios 2.0 (x2, tied -> both rank 1), 1.0, 0.5 across all 4 holders.
    assert by_id["QB1_1"]["normal_ratio"] == pytest.approx(2.0)
    assert by_id["QB1_1"]["normal_pct"] == by_id["RB1_0"]["normal_pct"] == pytest.approx(75.0)
    assert by_id["QB1_0"]["normal_pct"] == pytest.approx(25.0)
    assert by_id["RB1_1"]["normal_pct"] == pytest.approx(0.0)
    assert by_id["RB1_1"]["normal_grade"] == "F"


def test_zero_season_avg_gets_no_normal_grade():
    graded = grades.grade_week(holders("WR3", [10.0, 5.0], avgs=[0.0, 5.0]))
    first = graded.row(0, named=True)
    assert first["normal_ratio"] is None and first["normal_grade"] is None
    # The other holder is ranked alone: best of 1 = percentile 0 (fine for real weeks,
    # where every pool has ~30 holders per role).
    assert graded["normal_pct"][1] == pytest.approx(0.0)


def test_main_stat_rows_and_game_grades():
    week = pl.DataFrame({
        "game_id": ["g1", "g1", "g1", "g2"], "role": ["QB1", "QB1", "WR1", "TE1"],
        "stat": ["passing_yards", "passing_tds", "receiving_yards", "receiving_yards"],
        "projection": [250.0, 2.0, 70.0, 40.0], "player_avg": [240.0, 1.8, 65.0, 40.0],
    })
    main = grades.main_stat_rows(week)
    assert main["stat"].to_list() == ["passing_yards", "receiving_yards", "receiving_yards"]
    graded = grades.grade_week(main)
    game = grades.game_grades(graded, "g1")
    # g2 left out. One holder per role -> both expected_pct 0, so beats-normal breaks the tie:
    # WR1 70/65 = 1.08 ahead of QB1 250/240 = 1.04.
    assert game["role"].to_list() == ["WR1", "QB1"]


def test_season_avg_rows_get_no_normal_grade_and_leave_the_pool():
    week = holders("WR1", [60.0, 50.0, 40.0], avgs=[50.0, 50.0, 50.0]).with_columns(
        pl.Series("method", ["formula", "season_avg", "formula"]),
        pl.Series("in_role_games", [5, 5, 2]), pl.Series("games_played", [5.0, 5.0, 5.0]))
    graded = grades.grade_week(week)
    rows = {row["player_id"]: row for row in graded.iter_rows(named=True)}
    season_avg = rows["WR1_1"]
    assert season_avg["normal_grade"] is None and season_avg["normal_pct"] is None
    assert season_avg["normal_note"] == grades.NO_FORMULA_NOTE
    assert season_avg["expected_grade"] is not None  # still ranked on expected output
    # Pool = 2 formula rows: ratios 1.2 and 0.8 -> percentiles 50 and 0.
    assert rows["WR1_0"]["normal_pct"] == pytest.approx(50.0)
    assert rows["WR1_2"]["normal_pct"] == pytest.approx(0.0)
    # Small sample: < 3 games in role (or overall).
    assert [rows[k]["small_sample"] for k in ["WR1_0", "WR1_1", "WR1_2"]] == [False, False, True]
