"""Projection of every real stat for a role-holder in one game.

Each role gets one projection per stat in its list (matchups.ROLE_STATS), e.g. a WR1 gets
receptions, rec yds, targets and TDs; a QB1 gets pass yds, pass TDs, rush yds, attempts.

Two ways to project a stat (compared in backtest.py, with the in-role avg as a third):
- season_avg: his season-to-date per-game avg with this team (the fallback).
- in_role:  his per-game avg of the stat in games he held this role or a higher one at the
            same position (RB2 counts RB1 games), padded with his own season avg up to
            IN_ROLE_MIN_GAMES games. A formula input only: as a projection it lost to the
            season avg in the backtest.
- formula:  ordinary least squares, fit separately for each (role, stat), trained only on
            games before the week being predicted (walk-forward). Training rows are the
            PRE-GAME projected holders (injury-adjusted, as the report picks them) with what
            they actually did (0 if they didn't play). Not the actual week-W role-holders:
            those roles come from that week's targets/snaps, so the label would leak the result.
STAT_METHOD says which way each (role, stat) is projected: the formula only where it beat
the plain averages in the backtest.

Features for a week-W game (season S), all from weeks 1..W-1 of season S unless noted:
- role_avg      the in-role avg above
- player_avg    season-to-date avg with this team (same games as the report's Avg)
- recent_avg    avg in the team's last RECENT_GAMES games he played in
- games_played  games behind player_avg
- def_diff      defense allowed to his role minus league avg to that role
- funnel        (tested, NOT in the formula: it didn't improve the backtest)
                (defense allowed / league avg) for his role, divided by the same ratio
                averaged over all roles that have this stat, minus 1. +0.3 = this defense gives
                his role 30% more (relative to league) than it gives its other roles.
- total_line    Vegas over/under; team_spread = his team's expected margin (+ = favored).
                Both from nflverse schedules (pre-game numbers, no leakage).
- wind_mph, temp_f  game weather. Dome / closed roof -> wind 0, temp 70 (neutral).
                Missing values get the same fill. Past games use recorded weather; a live
                report uses the forecast, so backtests of weather effects are slightly optimistic.
- is_home, is_primetime
A player with no games this season gets the league avg for his role (has_history = False).
"""

import nflreadpy
import numpy as np
import polars as pl

from nflmodel import defense, ingest, injuries, matchups, primetime, roles

IN_ROLE_MIN_GAMES = 3  # fewer in-role games than this -> pad with his season avg
PRIOR_SEASONS = 3  # earlier REG seasons in the training data (2026 -> 2023-2026)
RECENT_GAMES = matchups.RECENT_GAMES
MIN_TRAIN_ROWS = 100  # fewer training rows for a (role, stat) -> no formula, use the avg
NEUTRAL_TEMP_F = 70
NEUTRAL_WIND_MPH = 0
ROLES = list(matchups.ROLE_STATS)  # QB1, RB1, RB2, WR1, WR2, WR3, TE1
STATS = defense.STAT_COLUMNS
# One row per (role, stat) that gets a projection.
ROLE_STAT_PAIRS = pl.DataFrame(
    [{"role": role, "stat": stat} for role, stats in matchups.ROLE_STATS.items() for stat in stats]
)

FORMULA_FEATURES = ["role_avg", "player_avg", "recent_avg", "games_played", "def_diff",
                    "total_line", "team_spread", "wind_mph", "temp_f", "is_home", "is_primetime"]
VEGAS_FEATURES = ["total_line", "team_spread"]
# The formula, plus versions with the defense funnel added / the Vegas lines removed, to
# test what each adds (backtest.py). The funnel did not help, so it is not in the formula.
FORMULA_VARIANTS = {
    "formula": FORMULA_FEATURES,
    "with_funnel": FORMULA_FEATURES + ["funnel"],
    "no_vegas": [f for f in FORMULA_FEATURES if f not in VEGAS_FEATURES],
}

# Which (role, stat) uses the formula. Everything else uses his season avg (user's choice
# 2026-12-10: in the backtest the season avg beat the in-role avg for all of those stats).
# Picked from `uv run python -m nflmodel.backtest` (2026-12-10): the formula is used only
# where its MAE beat BOTH the season avg and the in-role avg, 2025 + 2026 weeks 3+, the
# report's injury-adjusted holders, 0 if he didn't play (~780-800 player-games per role).
# MAE season avg / in-role avg / formula:
#   QB1 pass yds 71.43 / 70.96 / 67.58   pass TDs 1.01 / 1.01 / 0.92
#       rush yds 12.15 / 12.20 / 11.87   attempts 9.03 / 8.93 / 8.46
#   RB1 rush yds 29.33 / 29.96 / 28.39   carries 4.84 / 4.83 / 4.64   rec 1.49 / 1.52 / 1.45
#       rec yds 15.08 / 15.57 / 14.94    targets 1.73 / 1.77 / 1.69   TDs 0.65 / 0.67 / 0.64
#   RB2 carries 3.34 / 3.42 / 3.32  rec 1.05 / 1.09 / 1.02  targets 1.24 / 1.29 / 1.19
#   WR1 rec 2.01 / 2.22 / 1.98  rec yds 31.66 / 34.97 / 31.40  targets 2.80 / 3.08 / 2.73
#   WR2 rec 1.72 / 1.83 / 1.68  rec yds 25.95 / 27.67 / 25.87  targets 2.43 / 2.64 / 2.40
#   WR3 rec 1.36 / 1.42 / 1.35  targets 1.90 / 2.03 / 1.86
#   TE1 rec 1.78 / 1.85 / 1.73  rec yds 21.45 / 22.22 / 21.09  targets 2.16 / 2.23 / 2.07
# Formula lost (season avg used): RB2 rush yds 17.48 / 17.98 / 17.69, RB2 rec yds
# 9.16 / 9.62 / 9.17, WR3 rec yds 19.82 / 20.98 / 20.15, and TDs for RB2, WR1-3, TE1
# (e.g. WR1 0.47 / 0.49 / 0.49). Note the in-role avg is the worst of the three there.
# Per season the edge is thin: in 2026 alone the formula is only ABOUT EQUAL to the season
# avg (within ~1.5%, sometimes slightly worse) for 7 of the 24: RB1 rush yds 29.29 vs
# 29.38, RB1 rec yds 15.28 vs 15.49, RB1 TDs 0.65 vs 0.65, WR2 rec 1.68 vs 1.68, WR2 targets
# 2.39 vs 2.40, WR3 rec 1.37 vs 1.37, WR3 targets 1.95 vs 1.96. Clear wins: QB1 stats.
FORMULA = "formula"
STAT_METHOD = {
    ("QB1", "passing_yards"): FORMULA, ("QB1", "passing_tds"): FORMULA,
    ("QB1", "rushing_yards"): FORMULA, ("QB1", "attempts"): FORMULA,
    ("RB1", "rushing_yards"): FORMULA, ("RB1", "carries"): FORMULA,
    ("RB1", "receptions"): FORMULA, ("RB1", "receiving_yards"): FORMULA,
    ("RB1", "targets"): FORMULA, ("RB1", "total_tds"): FORMULA,
    ("RB2", "carries"): FORMULA, ("RB2", "receptions"): FORMULA, ("RB2", "targets"): FORMULA,
    ("WR1", "receptions"): FORMULA, ("WR1", "receiving_yards"): FORMULA, ("WR1", "targets"): FORMULA,
    ("WR2", "receptions"): FORMULA, ("WR2", "receiving_yards"): FORMULA, ("WR2", "targets"): FORMULA,
    ("WR3", "receptions"): FORMULA, ("WR3", "targets"): FORMULA,
    ("TE1", "receptions"): FORMULA, ("TE1", "receiving_yards"): FORMULA, ("TE1", "targets"): FORMULA,
}
METHOD_LABEL = {"formula": "formula", "season_avg": "season avg"}

TARGET_COLUMNS = ["season", "week", "game_id", "team", "opponent", "role", "player_id",
                  "player_name"]
SCHEDULE_COLUMNS = ["season", "week", "game_id", "gameday", "gametime", "weekday", "location",
                    "home_team", "away_team", "roof", "temp", "wind", "spread_line",
                    "total_line"]
# Past seasons' pre-game holders never change, so they are cached here. Bump the
# version (or delete the files) after changing role or injury rules.
HOLDER_CACHE = roles.PROCESSED_DIR / "holders_{season}_v1.parquet"


# ---------- loading ----------

def load_history(season, prior_seasons=PRIOR_SEASONS):
    """Seasons season-prior_seasons .. season, stacked into one dict:
    log, role_stats, schedules (REG), injuries, rosters.

    Each loader call is cached in data/raw, so this downloads once per season.
    """
    tables = {"log": [], "role_stats": [], "schedules": [], "injuries": [], "rosters": []}
    for year in range(season - prior_seasons, season + 1):
        schedules, clean, role_stats, _ = defense.load_inputs(year)
        tables["log"].append(player_game_log(clean, role_stats))
        tables["role_stats"].append(role_stats)
        reg = schedules.filter(pl.col("game_type") == "REG")
        tables["schedules"].append(reg.select(SCHEDULE_COLUMNS))
        tables["injuries"].append(ingest.load_injuries(year))
        tables["rosters"].append(ingest.load_rosters_weekly(year))
    # Columns differ a little between seasons (e.g. injuries); missing ones become null.
    return {name: pl.concat(parts, how="diagonal_relaxed") for name, parts in tables.items()}


def load_model(season):
    """History + training rows for `season` (slow part of a report: ~10 s).
    The app can cache this once per season and pass it to report.build_report."""
    history = load_history(season)
    return {"history": history, "training": training_rows(history)}


def player_game_log(clean_stats, role_stats):
    """One row per player per game he played for a team, with every STATS column.

    Same games as matchups.player_games: his player_stats rows, plus role games
    with no stats row (zeros).
    """
    keys = ["season", "week", "game_id", "team", "player_id"]
    stats = clean_stats.select(keys + STATS)
    role_games = role_stats.select(keys + STATS).unique(["game_id", "player_id"])
    missing = role_games.join(stats, on=["game_id", "player_id"], how="anti")
    return pl.concat([stats, missing.cast(stats.schema)])


# ---------- features (all as of week - 1), one row per (holder, stat) ----------

def player_form(log, season, week):
    """Per (team, player_id, stat): player_avg, games_played, recent_avg from weeks < week."""
    past = log.filter(pl.col("season") == season, pl.col("week") < week)
    season_avg = past.group_by("team", "player_id").agg(
        pl.len().alias("games_played"), pl.col(STATS).mean())
    season_avg = season_avg.unpivot(index=["team", "player_id", "games_played"], on=STATS,
                                    variable_name="stat", value_name="player_avg")
    # The team's last RECENT_GAMES game weeks (every team game has log rows).
    team_weeks = past.select("team", "week").unique()
    recent_weeks = team_weeks.filter(
        pl.col("week").rank("ordinal", descending=True).over("team") <= RECENT_GAMES
    )
    recent = past.join(recent_weeks, on=["team", "week"]).group_by("team", "player_id").agg(
        pl.col(STATS).mean())
    recent = recent.unpivot(index=["team", "player_id"], on=STATS,
                            variable_name="stat", value_name="recent_avg")
    return season_avg.join(recent, on=["team", "player_id", "stat"], how="left")


def role_form(role_stats, season, week):
    """Per (team, player_id, role, stat): in_role_games, in_role_sum from weeks < week.

    "In role" = games where he held this role or a higher one at the same
    position (e.g. for WR2: his WR1 and WR2 games), like projected_role_holders.
    """
    past = role_stats.filter(pl.col("season") == season, pl.col("week") < week)
    past = past.with_columns(
        pl.col("role").str.slice(0, 2).alias("position"),
        pl.col("role").str.slice(2).cast(pl.Int64).alias("level"),
    )
    parts = []
    for role in ROLES:
        position, level = role[:2], int(role[2:])
        held = past.filter(pl.col("position") == position, pl.col("level") <= level)
        part = held.group_by("team", "player_id").agg(
            pl.len().alias("in_role_games"), pl.col(STATS).sum())
        part = part.unpivot(index=["team", "player_id", "in_role_games"], on=STATS,
                            variable_name="stat", value_name="in_role_sum")
        parts.append(part.with_columns(pl.lit(role).alias("role")))
    return pl.concat(parts)


def add_funnel(allowed, league):
    """funnel per (opponent, role, stat): the defense's allowed/league ratio for this role,
    divided by its mean ratio over the roles that have this stat (ROLE_STAT_PAIRS), minus 1.

    0 = this role is treated like the defense's other roles; a stat only one role has
    (QB pass yds) is always 0.
    """
    pairs = allowed.join(ROLE_STAT_PAIRS, on=["role", "stat"]).join(league, on=["role", "stat"])
    ratio = pl.when(pl.col("league_avg") > 0).then(pl.col("def_allowed") / pl.col("league_avg"))
    pairs = pairs.with_columns(ratio.alias("ratio"))
    mean_ratio = pl.col("ratio").mean().over("opponent", "stat")
    funnel = pl.when(mean_ratio > 0).then(pl.col("ratio") / mean_ratio - 1).otherwise(0.0)
    return pairs.select("opponent", "role", "stat", funnel.fill_null(0.0).alias("funnel"))


def defense_context(role_stats, season, week):
    """(allowed, league) as of week - 1, long by stat.

    allowed: per (opponent defense, role, stat): def_games, def_allowed, funnel.
    league:  per (role, stat): league_avg.
    """
    this_season = role_stats.filter(pl.col("season") == season)
    allowed = defense.allowed_by_role(this_season, week - 1).select(
        pl.col("defense").alias("opponent"), "role", pl.col("games").alias("def_games"), *STATS)
    allowed = allowed.unpivot(index=["opponent", "role", "def_games"], on=STATS,
                              variable_name="stat", value_name="def_allowed")
    league = defense.league_avg_by_role(this_season, week - 1).select("role", *STATS)
    league = league.unpivot(index="role", on=STATS, variable_name="stat", value_name="league_avg")
    allowed = allowed.join(add_funnel(allowed, league), on=["opponent", "role", "stat"],
                           how="left")
    return allowed, league


def neutral_weather(roof, temp_f, wind_mph):
    """Polars expressions for (temp_f, wind_mph): indoors or missing -> neutral."""
    indoors = roof.is_in(["dome", "closed"]).fill_null(False)
    temp = pl.when(indoors).then(NEUTRAL_TEMP_F).otherwise(temp_f.fill_null(NEUTRAL_TEMP_F))
    wind = pl.when(indoors).then(NEUTRAL_WIND_MPH).otherwise(wind_mph.fill_null(NEUTRAL_WIND_MPH))
    return temp.cast(pl.Float64).alias("temp_f"), wind.cast(pl.Float64).alias("wind_mph")


def game_context(schedules):
    """Per (game_id, team): is_home, is_primetime, temp_f, wind_mph (neutral-filled),
    total_line and team_spread.

    nflverse spread_line = the home team's expected margin (checked: + when the home
    moneyline is the favorite, corr +0.50 with the final home margin in 2026), so the
    away team's spread is -spread_line. No line yet -> spread 0, total = the mean total.
    """
    games = primetime.flag_primetime(schedules)
    temp, wind = neutral_weather(pl.col("roof"), pl.col("temp"), pl.col("wind"))
    games = games.with_columns(
        temp, wind,
        pl.col("total_line").fill_null(pl.col("total_line").mean()).cast(pl.Float64),
        pl.col("spread_line").fill_null(0.0).cast(pl.Float64),
    )
    sides = []
    for side, is_home, sign in [("home_team", 1.0, 1.0), ("away_team", 0.0, -1.0)]:
        sides.append(games.select(
            "game_id", pl.col(side).alias("team"), pl.lit(is_home).alias("is_home"),
            pl.col("is_primetime").cast(pl.Float64), "temp_f", "wind_mph", "total_line",
            (pl.col("spread_line") * sign).alias("team_spread"),
        ))
    return pl.concat(sides)


def build_features(targets, log, role_stats, schedules):
    """One row per (target, stat in his role's list) with every feature, using weeks
    < each row's week. Rows in a week with no earlier games (week 1) keep null features.
    """
    targets = targets.join(ROLE_STAT_PAIRS, on="role")
    parts = []
    for season, week in targets.select("season", "week").unique().sort("season", "week").rows():
        rows = targets.filter(pl.col("season") == season, pl.col("week") == week)
        allowed, league = defense_context(role_stats, season, week)
        rows = rows.join(player_form(log, season, week), on=["team", "player_id", "stat"],
                         how="left")
        rows = rows.join(role_form(role_stats, season, week),
                         on=["team", "player_id", "role", "stat"], how="left")
        rows = rows.join(allowed, on=["opponent", "role", "stat"], how="left")
        rows = rows.join(league, on=["role", "stat"], how="left")
        parts.append(rows)
    features = pl.concat(parts, how="diagonal_relaxed")
    features = features.join(game_context(schedules), on=["game_id", "team"], how="left")

    # No history -> league avg for his role. No defense games yet -> league avg.
    features = features.with_columns(
        pl.col("player_avg").is_not_null().alias("has_history"),
        pl.col("player_avg").fill_null(pl.col("league_avg")),
        pl.col("games_played").fill_null(0).cast(pl.Float64),
        pl.col("def_games").fill_null(0),
        pl.col("def_allowed").fill_null(pl.col("league_avg")),
        pl.col("funnel").fill_null(0.0),
    )
    # In-role avg, padded with his own season avg up to IN_ROLE_MIN_GAMES games:
    # 1 game at 80 yds as WR1, season avg 30 -> (80 + 2 x 30) / 3 = 46.7.
    in_games = pl.col("in_role_games").fill_null(0).cast(pl.Int64)  # len() is unsigned
    in_sum = pl.col("in_role_sum").fill_null(0.0)
    padding = (IN_ROLE_MIN_GAMES - in_games).clip(lower_bound=0)
    features = features.with_columns(
        ((in_sum + padding * pl.col("player_avg")) / (in_games + padding)).alias("role_avg"),
        in_games.alias("in_role_games"),
    )
    return features.with_columns(
        pl.col("recent_avg").fill_null(pl.col("player_avg")),
        (pl.col("def_allowed") - pl.col("league_avg")).alias("def_diff"),
    )


# ---------- the formula ----------

def fit_formula(train, features=FORMULA_FEATURES, pairs=None, min_rows=MIN_TRAIN_ROWS):
    """Least-squares coefficients per (role, stat), target = `actual`.

    Returns {(role, stat): {"intercept": b0, feature: b, ...}}. Rows without features
    (week 1) are skipped; a (role, stat) with < min_rows rows gets no formula.
    `pairs`: only fit these (role, stat) keys (default: all).
    """
    usable = train.filter(pl.col("league_avg").is_not_null())
    usable = usable.sort("season", "week", "game_id", "team", "role", "stat")  # same order every run
    coefs = {}
    for (role, stat), part in usable.group_by("role", "stat", maintain_order=True):
        if pairs is not None and (role, stat) not in pairs:
            continue
        if part.height < min_rows:
            continue
        x = np.column_stack([np.ones(part.height), part.select(features).to_numpy()])
        y = part["actual"].to_numpy()
        solution, *_ = np.linalg.lstsq(x, y, rcond=None)
        coefs[(role, stat)] = dict(zip(["intercept"] + features, solution.tolist()))
    return coefs


def predict_formula(features, coefs):
    """Formula projection per row (null where its (role, stat) has no coefficients).
    Clipped at 0: a projected count or yardage below 0 makes no sense."""
    prediction = pl.lit(None, dtype=pl.Float64)
    for (role, stat), values in coefs.items():
        value = pl.lit(values["intercept"])
        for name, coef in values.items():
            if name != "intercept":
                value = value + pl.col(name) * coef
        is_pair = (pl.col("role") == role) & (pl.col("stat") == stat)
        prediction = pl.when(is_pair).then(value).otherwise(prediction)
    # with_columns (not select) so an all-literal expr (no coefs) still gets one value per row.
    return features.with_columns(prediction.clip(lower_bound=0).alias("p"))["p"]


def method_expr(methods=None):
    """Polars expr: "formula" or "season_avg" for each row's (role, stat)."""
    methods = STAT_METHOD if methods is None else methods
    choice = pl.lit("season_avg")
    for (role, stat), method in methods.items():
        is_pair = (pl.col("role") == role) & (pl.col("stat") == stat)
        choice = pl.when(is_pair).then(pl.lit(method)).otherwise(choice)
    return choice


def add_projection(features, coefs, methods=None):
    """Add pred_formula, method and `projection` (formula where chosen and available,
    else his season avg)."""
    features = features.with_columns(predict_formula(features, coefs).alias("pred_formula"),
                                     method_expr(methods).alias("method"))
    use_formula = (pl.col("method") == "formula") & pl.col("pred_formula").is_not_null()
    return features.with_columns(
        pl.when(use_formula).then(pl.col("pred_formula")).otherwise(pl.col("player_avg"))
        .alias("projection"),
        pl.when(use_formula).then(pl.lit("formula")).otherwise(pl.lit("season_avg")).alias("method"),
    )


def formula_pairs(methods=None):
    """The (role, stat) keys that use the formula."""
    methods = STAT_METHOD if methods is None else methods
    return {pair for pair, method in methods.items() if method == "formula"}


# ---------- holders + training rows ----------

def game_targets(game, holders_by_team):
    """TARGET_COLUMNS rows for a game's holders. holders_by_team: team -> holders df."""
    teams = {game["away_team"]: game["home_team"], game["home_team"]: game["away_team"]}
    rows = []
    for team, holders in holders_by_team.items():
        for holder in holders.iter_rows(named=True):
            rows.append({"season": game["season"], "week": game["week"], "game_id": game["game_id"],
                         "team": team, "opponent": teams[team], "role": holder["role"],
                         "player_id": holder["player_id"], "player_name": holder["player_name"]})
    return pl.DataFrame(rows, schema={"season": pl.Int32, "week": pl.Int32, "game_id": pl.String,
                                      "team": pl.String, "opponent": pl.String,
                                      "role": pl.String, "player_id": pl.String,
                                      "player_name": pl.String})


def empty_targets():
    return game_targets({"season": 0, "week": 0, "game_id": "", "away_team": "",
                         "home_team": ""}, {})


def holder_targets(history, season, week):
    """Injury-adjusted projected holders for every week-`week` game, picked exactly
    like the report: role games through week - 1, week-`week` injury report + roster."""
    role_stats = history["role_stats"].filter(pl.col("season") == season)
    injury_report = history["injuries"].filter(pl.col("season") == season)
    rosters = history["rosters"].filter(pl.col("season") == season)
    games = history["schedules"].filter(pl.col("season") == season, pl.col("week") == week)
    parts = [empty_targets()]  # so a week with no games still returns the columns
    for game in games.iter_rows(named=True):
        by_team = {}
        for team in [game["away_team"], game["home_team"]]:
            view = injuries.team_injury_view(role_stats, injury_report, rosters, team, week)
            by_team[team] = view["holders"]
        parts.append(game_targets(game, by_team))
    return pl.concat(parts)


def season_holder_targets(history, season, first_week=2):
    """holder_targets for every played week >= first_week of `season`.

    Slow (~7 s per season), so past seasons are cached in data/processed: their
    games, injury reports and rosters no longer change. The current season is
    always rebuilt.
    """
    path = HOLDER_CACHE.parent / HOLDER_CACHE.name.format(season=season)
    is_past = season < nflreadpy.get_current_season()
    if is_past and path.exists():
        return pl.read_parquet(path).filter(pl.col("week") >= first_week)
    weeks = history["log"].filter(pl.col("season") == season)["week"].unique().sort()
    parts = [holder_targets(history, season, week) for week in weeks if week >= first_week]
    targets = pl.concat(parts)
    if is_past and first_week <= 2:
        path.parent.mkdir(parents=True, exist_ok=True)
        targets.write_parquet(path)
    return targets


def add_actuals(features, log):
    """Add each row's `actual` stat in that game, and `played`.

    Not in the game log (no stats row, no role game) -> 0, played False.
    """
    actual = log.unpivot(index=["game_id", "player_id"], on=STATS,
                         variable_name="stat", value_name="actual")
    actual = actual.with_columns(pl.col("actual").cast(pl.Float64), pl.lit(True).alias("played"))
    joined = features.join(actual, on=["game_id", "player_id", "stat"], how="left")
    return joined.with_columns(pl.col("actual").fill_null(0.0), pl.col("played").fill_null(False))


def training_rows(history, first_week=2):
    """Pre-game projected holders for every played week >= first_week of every
    season in `history`, one row per stat, with features and the actual stat.

    Each row only uses data from before its own week (plus that week's injury
    report), so slicing with before() gives a leak-free training set.
    """
    seasons = history["log"]["season"].unique().sort()
    targets = pl.concat([season_holder_targets(history, season, first_week) for season in seasons])
    features = build_features(targets, history["log"], history["role_stats"], history["schedules"])
    return add_actuals(features, history["log"])


def before(features, season, week):
    """Rows from earlier seasons, or this season before `week` (walk-forward split)."""
    earlier_season = pl.col("season") < season
    earlier_week = (pl.col("season") == season) & (pl.col("week") < week)
    return features.filter(earlier_season | earlier_week)


# ---------- report use ----------

def fit_for_week(model, season, week):
    """Formula coefficients for a week-`week` game: trained on everything before it."""
    return fit_formula(before(model["training"], season, week), pairs=formula_pairs())


def apply_weather(features, weather_by_game):
    """Replace temp_f / wind_mph with each game's weather dict (weather.weather_for_game:
    forecast before kickoff, recorded after). Indoors or no numbers -> neutral, like
    neutral_weather. Games not in `weather_by_game` keep their schedule weather."""
    if not weather_by_game:
        return features
    table = pl.DataFrame(
        [{"game_id": game_id, "w_roof": info["roof"], "w_temp": info["temp_f"],
          "w_wind": info["wind_mph"]} for game_id, info in weather_by_game.items()],
        schema={"game_id": pl.String, "w_roof": pl.String, "w_temp": pl.Float64,
                "w_wind": pl.Float64},
    ).with_columns(pl.lit(True).alias("w_given"))
    features = features.join(table, on="game_id", how="left")
    temp, wind = neutral_weather(pl.col("w_roof"), pl.col("w_temp"), pl.col("w_wind"))
    given = pl.col("w_given").fill_null(False)
    return features.with_columns(
        pl.when(given).then(temp).otherwise(pl.col("temp_f")).alias("temp_f"),
        pl.when(given).then(wind).otherwise(pl.col("wind_mph")).alias("wind_mph"),
    ).drop("w_roof", "w_temp", "w_wind", "w_given")


# Rain: outdoor games with a forecast precip chance >= RAIN_MIN_PCT get these stats scaled.
# Measured 2026-12-20 (user asked for it): Open-Meteo archived forecasts for every outdoor
# REG game 2024-2026 (49 games forecast >= 50%), ratio of actual / projection in those
# games vs the other outdoor games. Kept only stats where applying factors learned on 2024
# lowered the miss in 2025-26 AND factors learned on 2025-26 lowered it in 2024 (or held
# flat one way). Dropped (no or wrong effect): RB rushing boost (rain rush yds -4%, carries
# +2% made it worse), QB pass yds/attempts, WR/TE receptions/targets. Past games have no
# archived chance in nflverse, so only live forecasts trigger it (not in the backtest).
RAIN_MIN_PCT = 50
PASS_CATCHERS = ["WR1", "WR2", "WR3", "TE1"]
RAIN_FACTORS = {
    **{(role, "receiving_yards"): 0.92 for role in PASS_CATCHERS},
    **{(role, "total_tds"): 0.80 for role in PASS_CATCHERS},
    **{(role, "receptions"): 0.86 for role in ["RB1", "RB2"]},
    **{(role, "targets"): 0.87 for role in ["RB1", "RB2"]},
    **{(role, "receiving_yards"): 0.90 for role in ["RB1", "RB2"]},
    ("QB1", "passing_tds"): 0.92,
}


def rain_games(weather_by_game):
    """Game ids whose weather says outdoors with precip chance >= RAIN_MIN_PCT."""
    wet = []
    for game_id, info in (weather_by_game or {}).items():
        indoors = info.get("roof") in ("dome", "closed")
        chance = info.get("precip_pct")
        if not indoors and chance is not None and chance >= RAIN_MIN_PCT:
            wet.append(game_id)
    return wet


def apply_rain(projected, weather_by_game):
    """Scale RAIN_FACTORS stats in rain games. Adds rain_factor (null = not adjusted)."""
    factor = pl.lit(None, dtype=pl.Float64)
    for (role, stat), value in RAIN_FACTORS.items():
        is_pair = (pl.col("role") == role) & (pl.col("stat") == stat)
        factor = pl.when(is_pair).then(pl.lit(value)).otherwise(factor)
    in_rain = pl.col("game_id").is_in(rain_games(weather_by_game))
    projected = projected.with_columns(
        pl.when(in_rain).then(factor).otherwise(None).alias("rain_factor"))
    return projected.with_columns(
        (pl.col("projection") * pl.col("rain_factor").fill_null(1.0)).alias("projection"))


def project_targets(targets, model, coefs, weather_by_game=None):
    """`targets` (TARGET_COLUMNS) -> one row per (target, stat) with `projection`.

    `weather_by_game` {game_id: weather.weather_for_game dict} replaces the schedule
    weather (so an upcoming game uses its forecast). Only weeks before each target's
    week are used.
    """
    history = model["history"]
    features = build_features(targets, history["log"], history["role_stats"],
                              history["schedules"])
    projected = add_projection(apply_weather(features, weather_by_game), coefs)
    return apply_rain(projected, weather_by_game)


def week_projections(model, season, week, coefs, weather_by_game=None):
    """Projections for every injury-adjusted holder in every week-`week` game.
    Pass every game's weather in `weather_by_game` so all games are on the same basis."""
    targets = holder_targets(model["history"], season, week)
    if targets.height == 0:
        return pl.DataFrame()
    return project_targets(targets, model, coefs, weather_by_game)
