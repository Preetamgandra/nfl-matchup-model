"""Walk-forward backtest of the projection approaches.

    uv run python -m nflmodel.backtest [--season 2026] [--scoring ppr]

For each week W from FIRST_WEEK to the last completed week:
- features use weeks 1..W-1 only; the regression is fit on earlier seasons +
  weeks < W of this season (projection.before); then week W is predicted.
- "model" rows: every player who actually held a role in week W. Caveat: those
  roles are assigned from week-W targets/snaps, so they are selected on the result;
  pick approaches on end_to_end.
- "end_to_end" rows: the holders the report would have shown (injury-adjusted
  with week W's injury report + roster), scored on what they actually did
  (0 if they didn't play; `played` = False).

Results: data/processed/backtest_<season>.parquet (one row per player-game-eval).
Caveat: past games use their recorded weather (a live report has a forecast),
and rosters are game-day rosters, so the backtest is slightly optimistic.
"""

import argparse

import polars as pl

from nflmodel import defense, ingest, projection, roles

FIRST_WEEK = 4  # players have up to 3 games of history
PREDICTION_COLUMNS = [f"pred_{a}" for a in projection.APPROACHES]
RESULT_PATH = roles.PROCESSED_DIR / "backtest_{season}_{scoring}.parquet"


def add_predictions(features, coefs):
    return features.with_columns(
        projection.predict(features, approach, coefs).alias(f"pred_{approach}")
        for approach in projection.APPROACHES
    )


def role_holder_rows(history, season, week):
    """Everyone who actually held a role in week `week`, with features as of week - 1.

    Caveat: week-W roles are assigned from week-W targets/snaps (WR1 = most
    targets that game), so this population is selected on the result.
    """
    targets = history["role_stats"].filter(pl.col("season") == season, pl.col("week") == week)
    targets = targets.select(projection.TARGET_COLUMNS + ["fantasy_points"])
    features = projection.build_features(targets, history["log"], history["role_stats"],
                                         history["schedules"])
    return features.with_columns(pl.lit(True).alias("played"))


def backtest_week(history, training, season, week):
    """Model + end-to-end prediction rows for one week.

    `training` = projection.training_rows(history): pre-game holders of every
    week. The regression only sees rows before (season, week).
    """
    coefs = projection.fit_regression(projection.before(training, season, week))
    model = add_predictions(role_holder_rows(history, season, week), coefs)
    e2e = training.filter(pl.col("season") == season, pl.col("week") == week)
    e2e = add_predictions(e2e, coefs)

    keep = (projection.TARGET_COLUMNS + ["has_history", "played", "fantasy_points"]
            + PREDICTION_COLUMNS)
    return pl.concat([
        model.select(keep).with_columns(pl.lit("model").alias("eval")),
        e2e.select(keep).with_columns(pl.lit("end_to_end").alias("eval")),
    ], how="vertical_relaxed")


def run_backtest(season, scoring=defense.PPR, first_week=FIRST_WEEK, last_week=None,
                 history=None):
    """All backtest rows for weeks first_week..last_week (default: last completed week)."""
    if history is None:
        history = projection.load_history(season, scoring)
    if last_week is None:
        last_week = defense.last_completed_week(ingest.load_schedules(season))
    training = projection.training_rows(history)
    weeks = []
    for week in range(first_week, last_week + 1):
        weeks.append(backtest_week(history, training, season, week))
    return pl.concat(weeks), training


# ---------- summary ----------

def metrics(df, prediction):
    """MAE, RMSE, correlation, bias (mean prediction - actual) of one prediction column."""
    error = pl.col(prediction) - pl.col("fantasy_points")
    return df.select(
        pl.len().alias("n"),
        error.abs().mean().alias("mae"),
        error.pow(2).mean().sqrt().alias("rmse"),
        pl.corr(prediction, "fantasy_points").alias("corr"),
        error.mean().alias("bias"),
    ).row(0, named=True)


def summary(results, group=None):
    """One row per approach (and per `group` value if given)."""
    groups = [(None, results)]
    if group is not None:
        groups = [(key[0], part) for key, part in results.group_by(group, maintain_order=True)]
    rows = []
    for key, part in groups:
        for approach in projection.APPROACHES:
            row = {"approach": approach, **metrics(part, f"pred_{approach}")}
            if group is not None:
                row = {group: key, **row}
            rows.append(row)
    table = pl.DataFrame(rows)
    if group is not None:
        table = table.sort(group, "approach")
    return table


def best_approach(results):
    """Approach with the lowest end-to-end MAE (what the report shows).
    Ties go to the simpler approach (APPROACHES order)."""
    table = summary(results.filter(pl.col("eval") == "end_to_end"))
    best = table.with_columns(pl.col("mae").round(2)).sort("mae", maintain_order=True).row(0, named=True)
    return best["approach"]


def typical_miss(results, before_week, approach=projection.DEFAULT_APPROACH):
    """(MAE, first week, last week) of `approach` on end-to-end rows before
    `before_week` (incl. projected players who didn't play).

    None if there are no backtest weeks before it. Used for the report footnote.
    """
    rows = results.filter(pl.col("eval") == "end_to_end", pl.col("week") < before_week)
    if rows.height == 0:
        return None
    mae = metrics(rows, f"pred_{approach}")["mae"]
    return mae, rows["week"].min(), rows["week"].max()


def load_results(season, scoring_name):
    """Saved backtest for `season` + scoring, or None if it wasn't run."""
    path = RESULT_PATH.parent / RESULT_PATH.name.format(season=season, scoring=scoring_name)
    if not path.exists():
        return None
    results = pl.read_parquet(path).filter(pl.col("scoring") == scoring_name)
    return results if results.height else None


def print_table(title, table):
    print(f"\n{title}")
    with pl.Config(tbl_rows=-1, tbl_hide_column_data_types=True, tbl_hide_dataframe_shape=True,
                   float_precision=2, tbl_width_chars=200):
        print(table)


def main(argv=None):
    from nflmodel import report  # scoring names live there

    parser = argparse.ArgumentParser(description="Walk-forward backtest of projections.")
    parser.add_argument("--season", type=int, default=None)
    parser.add_argument("--scoring", choices=list(report.SCORING), default="ppr")
    args = parser.parse_args(argv)
    season = args.season or ingest.load_schedules()["season"].max()

    results, training = run_backtest(season, report.SCORING[args.scoring])
    results = results.with_columns(pl.lit(args.scoring).alias("scoring"))
    path = RESULT_PATH.parent / RESULT_PATH.name.format(season=season, scoring=args.scoring)
    path.parent.mkdir(parents=True, exist_ok=True)
    results.write_parquet(path)

    model = results.filter(pl.col("eval") == "model")
    e2e = results.filter(pl.col("eval") == "end_to_end")
    weeks = f"weeks {results['week'].min()}-{results['week'].max()}"
    print(f"Backtest {season} {weeks}, {args.scoring}. Saved {path}")
    print_table(f"1. Model accuracy: players who held a role ({model.height} player-games, "
                f"{model.filter(~pl.col('has_history')).height} with no prior games this season).\n"
                "   Caveat: week-W roles come from week-W targets/snaps, so actual WR1s/RB1s "
                "beat their averages (negative bias).", summary(model))
    print_table("   by role", summary(model, "role"))
    dnp = e2e.filter(~pl.col("played")).height
    print_table(f"2. End-to-end: report's projected holders ({e2e.height}; {dnp} projected but "
                "didn't play, scored 0)", summary(e2e))
    print_table("   by role", summary(e2e, "role"))
    print_table("   only those who played", summary(e2e.filter(pl.col("played"))))
    print_table("   projected but didn't play (actual 0)", summary(e2e.filter(~pl.col("played"))))
    print(f"\nLowest end-to-end MAE: {best_approach(results)} "
          f"(report default: {projection.DEFAULT_APPROACH})")
    last_fit_week = results["week"].max() + 1
    coefs = projection.fit_regression(projection.before(training, season, last_fit_week))
    print(f"\nRegression coefficients (fit on everything before week {last_fit_week}):")
    for name, value in coefs.items():
        print(f"  {name:14s} {value:+.3f}")


if __name__ == "__main__":
    main()
