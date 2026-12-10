"""Backtest: does the scheme edge add anything over the basic matchup edge?

    uv run python -m nflmodel.scheme_backtest [--season 2026] [--first-week 4]

Walk-forward over weeks W of the season: projected RB/WR/TE holders (from weeks
1..W-1, no injury check), their pre-game rec-yds avg and yds/target (weeks 1..W-1),
the basic matchup edge (defense's rec yds allowed to the role vs league avg, weeks
1..W-1) and the scheme edge (2023-2025 coverage, week-W play-caller). Outcomes are
what the player did in week W (only players with a stats row that week).
"""

import argparse

import polars as pl

from nflmodel import defense, ingest, matchups, scheme

ROLES = scheme.SCHEME_ROLES


def week_rows(game, role_stats, clean, data):
    """(receiving rows, rushing rows): one row per projected holder in one game."""
    through = game["week"] - 1
    holders = {team: matchups.projected_role_holders(role_stats, team, through)
               for team in [game["away_team"], game["home_team"]]}
    result = scheme.game_scheme(game, holders, data)
    return (receiving_rows(game, result["edges"], role_stats, clean, through),
            rush_rows(game, result["rush_edges"], role_stats, clean, through))


def rush_rows(game, edges, role_stats, clean, through):
    """RB1/RB2 rush edge + basic rush-yds matchup edge + what he did in week W."""
    allowed = defense.allowed_by_role(role_stats, through).select(
        "defense", "role", pl.col("rushing_yards").alias("def_allowed"))
    league = defense.league_avg_by_role(role_stats, through).select(
        "role", pl.col("rushing_yards").alias("league_avg"))
    before = clean.filter(pl.col("week") <= through).group_by("player_id").agg(
        pl.col("rushing_yards").fill_null(0).mean().alias("player_avg"),
        pl.when(pl.col("carries").sum() > 0)
        .then(pl.col("rushing_yards").sum() / pl.col("carries").sum()).alias("player_ypc_2026"),
    )
    actual = clean.filter(pl.col("game_id") == game["game_id"]).select(
        "player_id", pl.col("rushing_yards").fill_null(0).alias("actual_yds"),
        pl.col("carries").fill_null(0).alias("actual_carries"))
    rows = edges.join(allowed, left_on=["opponent", "role"], right_on=["defense", "role"],
                      how="left").join(league, on="role", how="left")
    rows = rows.join(before, on="player_id", how="left").join(actual, on="player_id", how="inner")
    return rows.with_columns(
        pl.lit(game["week"]).alias("week"),
        (pl.col("def_allowed") / pl.col("league_avg") - 1).alias("matchup_edge"),
    )


def evaluate_rush(rows):
    """Rush edge vs basic matchup edge: correlation with rush yds minus his 2026 avg and
    with yds/carry minus his 2026 yds/carry, + MAE of avg x (1 + edge)."""
    rows = rows.filter(pl.col("player_avg").is_not_null(), pl.col("matchup_edge").is_not_null())
    both = rows.filter(pl.col("edge").is_not_null()).with_columns(
        (pl.col("actual_yds") - pl.col("player_avg")).alias("yds_vs_avg"),
        pl.when(pl.col("actual_carries") > 0)
        .then(pl.col("actual_yds") / pl.col("actual_carries") - pl.col("player_ypc_2026"))
        .alias("ypc_vs_avg"),
    )
    out = {"rows": rows.height, "with_rush_edge": both.height}
    corr = {}
    for outcome in ["yds_vs_avg", "ypc_vs_avg"]:
        sample = both.drop_nulls([outcome]).filter(pl.col(outcome).is_finite())
        for edge in ["matchup_edge", "edge"]:
            corr[(outcome, edge, "pearson")] = sample.select(pl.corr(edge, outcome)).item()
            corr[(outcome, edge, "spearman")] = sample.select(
                pl.corr(edge, outcome, method="spearman")).item()
        corr[(outcome, "n", "")] = sample.height
    out["corr"] = corr
    mae = {}
    for name, factor in [("player avg", pl.lit(0.0)), ("avg x (1 + matchup edge)", pl.col("matchup_edge")),
                         ("avg x (1 + rush edge)", pl.col("edge"))]:
        pred = both.select(pl.col("player_avg") * (1 + factor)).to_series()
        mae[name] = (pred - both["actual_yds"]).abs().mean()
    out["mae"] = mae
    return out


def receiving_rows(game, edges, role_stats, clean, through):
    """RB/WR/TE scheme edge + basic rec-yds matchup edge + what he did in week W."""
    allowed = defense.allowed_by_role(role_stats, through).select(
        "defense", "role", pl.col("receiving_yards").alias("def_allowed"))
    league = defense.league_avg_by_role(role_stats, through).select(
        "role", pl.col("receiving_yards").alias("league_avg"))
    before = clean.filter(pl.col("week") <= through).group_by("player_id").agg(
        pl.col("receiving_yards").mean().alias("player_avg"),
        (pl.col("receiving_yards").sum() / pl.col("targets").sum()).alias("player_ypt"),
        pl.len().alias("player_games"),
    )
    actual = clean.filter(pl.col("game_id") == game["game_id"]).select(
        "player_id", pl.col("receiving_yards").alias("actual_yds"),
        pl.col("targets").alias("actual_targets"))
    rows = edges.join(allowed, left_on=["opponent", "role"], right_on=["defense", "role"],
                      how="left").join(league, on="role", how="left")
    rows = rows.join(before, on="player_id", how="left").join(actual, on="player_id", how="inner")
    return rows.with_columns(
        pl.lit(game["week"]).alias("week"),
        (pl.col("def_allowed") / pl.col("league_avg") - 1).alias("matchup_edge"),
    )


def run(season, first_week=4, last_week=None):
    schedules, clean, role_stats, _ = defense.load_inputs(season)
    if last_week is None:
        last_week = defense.last_completed_week(schedules)
    data = scheme.load_scheme_data(season)
    games = schedules.filter(
        pl.col("game_type") == "REG", pl.col("week").is_between(first_week, last_week),
        pl.col("home_score").is_not_null())
    frames = [week_rows(game, role_stats, clean, data) for game in games.iter_rows(named=True)]
    receiving = pl.concat([frame[0] for frame in frames], how="vertical_relaxed")
    rushing = pl.concat([frame[1] for frame in frames], how="vertical_relaxed")
    return receiving, rushing


def evaluate(rows):
    """Correlations of each edge with the outcomes + MAE of avg * (1 + edge) projections."""
    rows = rows.filter(pl.col("player_avg").is_not_null(), pl.col("matchup_edge").is_not_null())
    both = rows.filter(pl.col("edge").is_not_null())  # players with a scheme edge
    both = both.with_columns(
        (pl.col("actual_yds") - pl.col("player_avg")).alias("yds_vs_avg"),
        pl.when(pl.col("actual_targets") > 0)
        .then(pl.col("actual_yds") / pl.col("actual_targets") - pl.col("player_ypt"))
        .alias("ypt_vs_avg"),
    )
    out = {"rows": rows.height, "with_scheme_edge": both.height,
           "no_edge_labels": rows.filter(pl.col("edge").is_null())["label"].value_counts()}
    corr = {}
    for outcome in ["yds_vs_avg", "ypt_vs_avg"]:
        sample = both.drop_nulls([outcome, "player_ypt"])
        for edge in ["matchup_edge", "edge"]:
            corr[(outcome, edge, "pearson")] = sample.select(pl.corr(edge, outcome)).item()
            corr[(outcome, edge, "spearman")] = sample.select(
                pl.corr(edge, outcome, method="spearman")).item()
        corr[(outcome, "n", "")] = sample.height
    out["corr"] = corr
    actual = both["actual_yds"]
    mae = {}
    for name, factor in [("player avg", pl.lit(0.0)), ("avg x (1 + matchup edge)", pl.col("matchup_edge")),
                         ("avg x (1 + scheme edge)", pl.col("edge")),
                         ("avg x (1 + both)", pl.col("matchup_edge") + pl.col("edge"))]:
        pred = both.select(pl.col("player_avg") * (1 + factor)).to_series()
        mae[name] = (pred - actual).abs().mean()
    out["mae"] = mae
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(description="Scheme edge vs matchup edge backtest.")
    parser.add_argument("--season", type=int, default=None)
    parser.add_argument("--first-week", type=int, default=4)
    args = parser.parse_args(argv)
    season = args.season or ingest.nflreadpy.get_current_season()
    receiving, rushing = run(season, args.first_week)
    result = evaluate(receiving)
    print(f"rows: {result['rows']}, with scheme edge: {result['with_scheme_edge']}")
    print(result["no_edge_labels"])
    for key, value in result["corr"].items():
        print(key, value if isinstance(value, int) else f"{value:+.3f}")
    for name, value in result["mae"].items():
        print(f"MAE rec yds, {name}: {value:.2f}")
    rush = evaluate_rush(rushing)
    print(f"\nRB rushing rows: {rush['rows']}, with rush edge: {rush['with_rush_edge']}")
    for key, value in rush["corr"].items():
        print(key, value if isinstance(value, int) else f"{value:+.3f}")
    for name, value in rush["mae"].items():
        print(f"MAE rush yds, {name}: {value:.2f}")


if __name__ == "__main__":
    main()
