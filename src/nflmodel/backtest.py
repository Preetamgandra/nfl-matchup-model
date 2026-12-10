"""Walk-forward backtest of the stat projections.

    uv run python -m nflmodel.backtest [--season 2026]

Seasons `season - 1` and `season`, weeks FIRST_WEEK to the last played week. For each week W:
- features use weeks 1..W-1 of that season only;
- each formula is fit on earlier seasons + weeks < W of this season (projection.before);
- rows are the holders the report would have shown (injury-adjusted with week W's injury
  report + roster), scored on what they actually did (0 if they didn't play; `played`).

Compared per (role, stat): season avg, in-role avg, the formula, the formula with the
defense funnel added, and the formula without the Vegas lines.

Results: data/processed/backtest_stats.parquet (one row per player-game-stat).
Caveat: past games use their recorded weather (a live report has a forecast), and
rosters are game-day rosters, so the backtest is slightly optimistic.
"""

import argparse

import nflreadpy
import polars as pl

from nflmodel import matchups, projection, roles

FIRST_WEEK = 3
BACKTEST_SEASONS = 2  # the given season and the one before it
PREDICTIONS = ["season_avg", "in_role"] + list(projection.FORMULA_VARIANTS)
RESULT_PATH = roles.PROCESSED_DIR / "backtest_stats.parquet"
KEY_COLUMNS = ["season", "week", "game_id", "team", "opponent", "role", "player_id",
               "player_name", "stat", "has_history", "played", "actual", "funnel"]


def backtest_week(training, season, week):
    """Every prediction for the week-`week` holders of `season`.

    `training` = projection.training_rows(history). Each formula only sees rows before
    (season, week).
    """
    earlier = projection.before(training, season, week)
    rows = training.filter(pl.col("season") == season, pl.col("week") == week)
    rows = rows.with_columns(pl.col("player_avg").alias("pred_season_avg"),
                             pl.col("role_avg").alias("pred_in_role"))
    for name, features in projection.FORMULA_VARIANTS.items():
        coefs = projection.fit_formula(earlier, features)
        rows = rows.with_columns(projection.predict_formula(rows, coefs).alias(f"pred_{name}"))
    rows = rows.with_columns(used_prediction().alias("pred_used"))
    return rows.select(KEY_COLUMNS + [f"pred_{p}" for p in PREDICTIONS] + ["pred_used"])


def run_backtest(season, first_week=FIRST_WEEK, seasons=BACKTEST_SEASONS, model=None):
    """All backtest rows for seasons season-seasons+1 .. season, weeks >= first_week."""
    if model is None:
        model = projection.load_model(season)
    training = model["training"]
    weeks = []
    for year in range(season - seasons + 1, season + 1):
        played = training.filter(pl.col("season") == year)["week"].unique().sort()
        for week in played:
            if week >= first_week:
                weeks.append(backtest_week(training, year, week))
    return pl.concat(weeks)


# ---------- summary ----------

def mae(df, prediction):
    return df.select((pl.col(prediction) - pl.col("actual")).abs().mean()).item()


def pair_table(results):
    """One row per (role, stat): n, MAE of every prediction, funnel correlation, and
    whether the formula beats both averages (compared at 2 decimals)."""
    rows = []
    for role, stats in matchups.ROLE_STATS.items():
        for stat in stats:
            part = results.filter(pl.col("role") == role, pl.col("stat") == stat)
            if part.height == 0:
                continue
            row = {"role": role, "stat": stat, "n": part.height}
            for name in PREDICTIONS:
                row[name] = mae(part, f"pred_{name}")
            # Does a funnel toward his role go with beating his in-role avg?
            row["funnel_corr"] = part.select(
                pl.corr("funnel", pl.col("actual") - pl.col("pred_in_role"))).item()
            best_avg = min(round(row["season_avg"], 2), round(row["in_role"], 2))
            row["formula_wins"] = round(row["formula"], 2) < best_avg
            rows.append(row)
    return pl.DataFrame(rows)


def chosen_methods(table):
    """{(role, stat): "formula"} for every pair the formula wins (paste into STAT_METHOD)."""
    wins = table.filter(pl.col("formula_wins"))
    return {(row["role"], row["stat"]): "formula" for row in wins.iter_rows(named=True)}


def used_prediction():
    """Polars expr: what the report shows, from the CURRENT STAT_METHOD: pred_formula where
    the formula is picked (and available), else pred_season_avg."""
    use_formula = (projection.method_expr() == "formula") & pl.col("pred_formula").is_not_null()
    return pl.when(use_formula).then(pl.col("pred_formula")).otherwise(pl.col("pred_season_avg"))


def typical_miss(results, season, before_week):
    """Per (role, stat): MAE of the projection the report shows on backtest weeks of
    `season` before `before_week`, plus that week range. Empty if none.

    The shown prediction is recomputed from the current STAT_METHOD (not the saved
    pred_used column), so a saved file from before a method change can't go stale.
    """
    rows = results.filter(pl.col("season") == season, pl.col("week") < before_week)
    return rows.group_by("role", "stat").agg(
        (used_prediction() - pl.col("actual")).abs().mean().alias("typical_miss"),
        pl.col("week").min().alias("first_week"),
        pl.col("week").max().alias("last_week"),
    )


def load_results():
    """Saved backtest rows, or None if the backtest wasn't run."""
    if not RESULT_PATH.exists():
        return None
    return pl.read_parquet(RESULT_PATH)


def print_table(title, table):
    print(f"\n{title}")
    with pl.Config(tbl_rows=-1, tbl_cols=-1, tbl_hide_column_data_types=True,
                   tbl_hide_dataframe_shape=True, float_precision=2, tbl_width_chars=220):
        print(table)


def variant_summary(table):
    """Lines saying what the funnel and the Vegas lines add to the formula."""
    lines = []
    comparisons = [("defense funnel", "formula", "with_funnel"),
                   ("Vegas total + spread", "no_vegas", "formula")]
    for label, without, with_it in comparisons:
        # Positive = the formula WITH the feature misses less.
        gain = table.select((pl.col(without) - pl.col(with_it)).alias("gain"))["gain"]
        helped = (gain.round(2) > 0).sum()
        hurt = (gain.round(2) < 0).sum()
        lines.append(f"  {label}: MAE {gain.mean():+.3f} better on average per (role, stat) "
                     f"with it; helped {helped}, hurt {hurt}, tied {gain.len() - helped - hurt} "
                     f"of {gain.len()}.")
    return lines


def main(argv=None):
    parser = argparse.ArgumentParser(description="Walk-forward backtest of stat projections.")
    parser.add_argument("--season", type=int, default=None)
    args = parser.parse_args(argv)
    season = args.season or nflreadpy.get_current_season()

    results = run_backtest(season)
    RESULT_PATH.parent.mkdir(parents=True, exist_ok=True)
    results.write_parquet(RESULT_PATH)

    dnp = results.filter(~pl.col("played")).select("game_id", "player_id").unique().height
    print(f"Backtest {season - BACKTEST_SEASONS + 1}-{season}, weeks {FIRST_WEEK}+: "
          f"{results.select('game_id', 'player_id', 'role').unique().height} projected "
          f"player-games ({dnp} didn't play, scored 0). Saved {RESULT_PATH}")
    table = pair_table(results)
    used = table.with_columns(projection.method_expr().alias("used"))
    print_table("MAE per (role, stat). season_avg / in_role = plain averages; formula = OLS; "
                "with_funnel / no_vegas = formula plus the funnel / minus the Vegas lines.\n"
                "funnel_corr = corr(funnel, actual - in-role avg).", used)
    print("\nWhat each feature group adds to the formula:")
    print("\n".join(variant_summary(table)))
    for year in range(season - BACKTEST_SEASONS + 1, season + 1):
        print_table(f"{year} only", pair_table(results.filter(pl.col("season") == year)).select(
            "role", "stat", "n", "season_avg", "in_role", "formula", "formula_wins"))
    print(f"\nFormula wins (STAT_METHOD): {chosen_methods(table)}")


if __name__ == "__main__":
    main()
