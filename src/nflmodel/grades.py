"""Letter grades (A+ to F) for a week's projected role-holders.

Graded on each role's MAIN yards stat (QB pass yds, RB rush yds, WR/TE rec yds), using
percentile bands among all projected holders of that week (every game):
  A+ top 5%, A next 10%, B next 20%, C middle 30%, D next 20%, F bottom 15%.

Two grades per holder:
- expected output: his projected main yds, ranked within his role (QB1s vs QB1s, ...).
- beats his normal: projected main yds / his season avg main yds, ranked across all holders
  whose main stat uses the formula (a season-avg projection is his avg by definition: n/a).

Percentile = share of holders ranked below him: (n - rank) / n x 100, rank 1 = best, ties
share the better rank. Top 5% = rank / n <= 0.05 = percentile >= 95 -> A+ (1 of 20, 1 of 32).
"""

import polars as pl

MAIN_STAT = {"QB": "passing_yards", "RB": "rushing_yards", "WR": "receiving_yards",
             "TE": "receiving_yards"}
# (grade, lowest percentile that still gets it), best first.
BANDS = [("A+", 95), ("A", 85), ("B", 65), ("C", 35), ("D", 15), ("F", 0)]


def main_stat_expr():
    """Polars expr: the MAIN_STAT of each row's `role` ("WR2" -> receiving_yards)."""
    return pl.col("role").str.replace(r"\d+$", "").replace_strict(MAIN_STAT, default=None)


def percentile(value, over=None):
    """Polars expr: (n - rank) / n x 100, rank 1 = highest value. Null values get null."""
    rank = value.rank(method="min", descending=True)
    count = value.count()
    if over is not None:
        rank = rank.over(over)
        count = count.over(over)
    # Multiply before dividing so 19 of 20 is exactly 95.0 (band edges use >=).
    return (count.cast(pl.Float64) - rank) * 100 / count


def grade_expr(pct):
    """Polars expr: letter grade for a percentile expr (null stays null)."""
    grade = pl.lit(None, dtype=pl.String)
    for letter, floor in reversed(BANDS):  # best band last, so it wins
        grade = pl.when(pct >= floor).then(pl.lit(letter)).otherwise(grade)
    return grade


def main_stat_rows(projections):
    """Week projections (projection.week_projections, one row per holder per stat) ->
    one row per holder with his main stat's `projection` and season avg `player_avg`."""
    return projections.filter(pl.col("stat") == main_stat_expr())


SMALL_SAMPLE_GAMES = 3
NO_FORMULA_NOTE = "no formula for this stat"


def grade_week(holders):
    """`holders`: one row per projected holder of the week with role, projection (main
    yds), player_avg (his season avg main yds), and optionally method, in_role_games,
    games_played.

    Adds expected_pct / expected_grade (within role), normal_ratio (projection /
    player_avg; null if his avg is 0), normal_pct / normal_grade (all holders),
    normal_note, small_sample.

    Rows projected with his season avg (method "season_avg") have ratio 1.0 by
    construction, so they get no beats-normal grade (normal_note says why) and stay out
    of that percentile pool. small_sample = fewer than 3 games in this role or overall.
    """
    if "method" not in holders.columns:
        holders = holders.with_columns(pl.lit("formula").alias("method"))
    no_formula = pl.col("method") == "season_avg"
    ratio = pl.when(pl.col("player_avg") > 0).then(pl.col("projection") / pl.col("player_avg"))
    graded = holders.with_columns(
        percentile(pl.col("projection"), over="role").alias("expected_pct"),
        ratio.alias("normal_ratio"),
        pl.when(no_formula).then(None).otherwise(ratio).alias("ratio_for_pool"),
        pl.when(no_formula).then(pl.lit(NO_FORMULA_NOTE)).otherwise(None).alias("normal_note"),
    )
    graded = graded.with_columns(percentile(pl.col("ratio_for_pool")).alias("normal_pct"))
    small = pl.lit(False)
    for column in ["in_role_games", "games_played"]:
        if column in graded.columns:
            small = small | (pl.col(column).fill_null(0) < SMALL_SAMPLE_GAMES)
    return graded.drop("ratio_for_pool").with_columns(
        grade_expr(pl.col("expected_pct")).alias("expected_grade"),
        grade_expr(pl.col("normal_pct")).alias("normal_grade"),
        small.alias("small_sample"),
    )


def game_grades(graded_week, game_id):
    """Both teams' holders in one game, best expected output first."""
    game = graded_week.filter(pl.col("game_id") == game_id)
    return game.sort(["expected_pct", "normal_pct"], descending=True, nulls_last=True)
