"""Fantasy points projection for a role-holder in one game.

Three approaches (compared in backtest.py):
- baseline:   the player's season-to-date fantasy pts per game.
- in_role:    his pts/game in games at this role or a higher one at the same
              position (RB2 counts RB1 games), padded with his own season avg up
              to IN_ROLE_MIN_GAMES games. Fixes backups moving up to
              starter, whose season avg is mostly backup games.
- matchup:    baseline x (defense allowed to his role / league avg to that role),
              shrunk toward 1 when the defense has played few games:
              weight = def_games / (def_games + SHRINK_GAMES).
- regression: ordinary least squares (numpy) on the features below, trained only on
              games before the week being predicted. Training rows are the
              PRE-GAME projected holders (injury-adjusted, as the report picks
              them) with what they actually scored (0 if they didn't play).
              Not the actual week-W role-holders: those roles are assigned from
              that week's targets/snaps, so the role label would leak the result.

Features for a week-W game (season S) only use weeks 1..W-1 of season S:
- player_avg    season-to-date pts/game with this team (same games as the report's Avg)
- recent_avg    pts/game in the team's last RECENT_GAMES games he played in
- games_played  games behind player_avg
- def_diff      defense allowed to his role minus league avg to that role (pts/game)
- is_home, is_primetime
- wind_mph, temp_f  game weather. Dome / closed roof -> wind 0, temp 70 (neutral).
                    Missing values (not recorded / no forecast yet) get the same fill.
                    Precipitation is not in nflverse schedules, so it can't be a feature.
- one intercept per role (QB1, RB1, ...)
A player with no games this season gets the league avg for his role as player_avg
(and recent_avg), flagged has_history = False.

Weather caveat: a past game's features use its recorded weather; a live report
uses the forecast. So backtests of weather effects are slightly optimistic.
"""

import numpy as np
import polars as pl

from nflmodel import defense, ingest, injuries, matchups, primetime

IN_ROLE_MIN_GAMES = 3  # fewer in-role games than this -> pad with his season avg
APPROACHES = ["baseline", "in_role", "matchup", "regression"]
# Chosen from the backtest (`uv run python -m nflmodel.backtest`), not assumed.
# At the time of writing (end-to-end MAE, PPR): the matchup adjustment was worse in
# 2025 and 2026; the regression (plain OLS) tied in 2026 and was slightly better in
# 2025; the in-role average was worse than the season average (MAE 5.91 vs 5.69
# in 2026, 5.95 vs 5.64 in 2025; it over-projects backups moving up). The user
# chose the in-role average anyway, so a backup moving up is judged on his games
# in that role.
DEFAULT_APPROACH = "in_role"

# One-line description of each approach for the report footnote.
APPROACH_TEXT = {
    "baseline": "his season-to-date fantasy pts per game (league avg for his role if he has "
                "no games yet). In the backtest, adjusting for the defense made it worse and "
                "a regression was only slightly better in one of two seasons, so the plain "
                "average is used.",
    "in_role": "his pts per game in games he held this role or a higher one at his position, "
               f"padded with his season avg up to {IN_ROLE_MIN_GAMES} games "
               "(so a backup moving up isn't judged on his backup games).",
    "matchup": "season avg x (what this defense allows to his role / league avg), "
               "shrunk toward the league avg for defenses with few games.",
    "regression": "linear regression on season + recent avg, games, defense allowed vs "
                  "league avg, home, primetime, wind and temp.",
}

PRIOR_SEASONS = 2  # earlier REG seasons added to the regression's training data
RECENT_GAMES = matchups.RECENT_GAMES
SHRINK_GAMES = 4  # matchup weight is 1/2 when the defense has played 4 games
NEUTRAL_TEMP_F = 70
NEUTRAL_WIND_MPH = 0
ROLES = list(matchups.ROLE_STATS)  # QB1, RB1, RB2, WR1, WR2, WR3, TE1
NUMERIC_FEATURES = ["player_avg", "recent_avg", "games_played", "def_diff",
                    "is_home", "is_primetime", "wind_mph", "temp_f"]
FEATURES = [f"role_{role}" for role in ROLES] + NUMERIC_FEATURES

TARGET_COLUMNS = ["season", "week", "game_id", "team", "opponent", "role", "player_id"]


# ---------- loading ----------

def load_history(season, scoring=defense.PPR, prior_seasons=PRIOR_SEASONS):
    """Seasons season-prior_seasons .. season, stacked into one dict:
    log, role_stats, schedules (REG), injuries, rosters.

    Each loader call is cached in data/raw, so this downloads once per season.
    """
    tables = {"log": [], "role_stats": [], "schedules": [], "injuries": [], "rosters": []}
    for year in range(season - prior_seasons, season + 1):
        schedules, clean, role_stats, _ = defense.load_inputs(year, scoring)
        tables["log"].append(player_game_log(clean, role_stats))
        tables["role_stats"].append(role_stats)
        reg = schedules.filter(pl.col("game_type") == "REG")
        tables["schedules"].append(reg.select(SCHEDULE_COLUMNS))
        tables["injuries"].append(ingest.load_injuries(year))
        tables["rosters"].append(ingest.load_rosters_weekly(year))
    # Columns differ a little between seasons (e.g. injuries); missing ones become null.
    return {name: pl.concat(parts, how="diagonal_relaxed") for name, parts in tables.items()}


SCHEDULE_COLUMNS = ["season", "week", "game_id", "gameday", "gametime", "weekday", "location",
                    "home_team", "away_team", "roof", "temp", "wind"]


def player_game_log(clean_stats, role_stats):
    """One row per player per game he played for a team: fantasy_points.

    Same games as matchups.player_games: his player_stats rows, plus role games
    with no stats row (zeros).
    """
    keys = ["season", "week", "game_id", "team", "player_id"]
    stats = clean_stats.select(keys + ["fantasy_points"])
    role_games = role_stats.select(keys + ["fantasy_points"]).unique(["game_id", "player_id"])
    missing = role_games.join(stats, on=["game_id", "player_id"], how="anti")
    return pl.concat([stats, missing.cast(stats.schema)])


# ---------- features (all as of week - 1) ----------

def player_form(log, season, week):
    """Per (team, player_id): player_avg, games_played, recent_avg from weeks < week."""
    past = log.filter(pl.col("season") == season, pl.col("week") < week)
    season_avg = past.group_by("team", "player_id").agg(
        pl.col("fantasy_points").mean().alias("player_avg"),
        pl.len().alias("games_played"),
    )
    # The team's last RECENT_GAMES game weeks (every team game has log rows).
    team_weeks = past.select("team", "week").unique()
    recent_weeks = team_weeks.filter(
        pl.col("week").rank("ordinal", descending=True).over("team") <= RECENT_GAMES
    )
    recent = past.join(recent_weeks, on=["team", "week"]).group_by("team", "player_id").agg(
        pl.col("fantasy_points").mean().alias("recent_avg")
    )
    return season_avg.join(recent, on=["team", "player_id"], how="left")


def role_form(role_stats, season, week):
    """Per (team, player_id, role): in_role_games, in_role_points (sum) from weeks < week.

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
            pl.len().alias("in_role_games"),
            pl.col("fantasy_points").sum().alias("in_role_points"),
        )
        parts.append(part.with_columns(pl.lit(role).alias("role")))
    return pl.concat(parts)


def defense_context(role_stats, season, week):
    """Per (opponent defense, role): def_games, def_allowed; plus league_avg per role.

    Uses defense.allowed_by_role / league_avg_by_role cut at week - 1.
    """
    this_season = role_stats.filter(pl.col("season") == season)
    allowed = defense.allowed_by_role(this_season, week - 1).select(
        pl.col("defense").alias("opponent"), "role",
        pl.col("games").alias("def_games"), pl.col("fantasy_points").alias("def_allowed"),
    )
    league = defense.league_avg_by_role(this_season, week - 1).select(
        "role", pl.col("fantasy_points").alias("league_avg")
    )
    return allowed, league


def neutral_weather(roof, temp_f, wind_mph):
    """Polars expressions for (temp_f, wind_mph): indoors or missing -> neutral."""
    indoors = roof.is_in(["dome", "closed"]).fill_null(False)
    temp = pl.when(indoors).then(NEUTRAL_TEMP_F).otherwise(temp_f.fill_null(NEUTRAL_TEMP_F))
    wind = pl.when(indoors).then(NEUTRAL_WIND_MPH).otherwise(wind_mph.fill_null(NEUTRAL_WIND_MPH))
    return temp.cast(pl.Float64).alias("temp_f"), wind.cast(pl.Float64).alias("wind_mph")


def game_context(schedules):
    """Per (game_id, team): is_home, is_primetime, temp_f, wind_mph (neutral-filled)."""
    games = primetime.flag_primetime(schedules)
    temp, wind = neutral_weather(pl.col("roof"), pl.col("temp"), pl.col("wind"))
    games = games.with_columns(temp, wind)
    sides = []
    for side, is_home in [("home_team", 1.0), ("away_team", 0.0)]:
        sides.append(games.select(
            "game_id", pl.col(side).alias("team"), pl.lit(is_home).alias("is_home"),
            pl.col("is_primetime").cast(pl.Float64), "temp_f", "wind_mph",
        ))
    return pl.concat(sides)


def build_features(targets, log, role_stats, schedules):
    """Add every feature to `targets` (TARGET_COLUMNS), using weeks < each row's week.

    Rows in a week with no earlier games (week 1) keep null features.
    """
    parts = []
    for season, week in targets.select("season", "week").unique().sort("season", "week").rows():
        rows = targets.filter(pl.col("season") == season, pl.col("week") == week)
        allowed, league = defense_context(role_stats, season, week)
        rows = rows.join(player_form(log, season, week), on=["team", "player_id"], how="left")
        rows = rows.join(role_form(role_stats, season, week),
                         on=["team", "player_id", "role"], how="left")
        rows = rows.join(allowed, on=["opponent", "role"], how="left")
        rows = rows.join(league, on="role", how="left")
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
    )
    # In-role avg, padded with his own season avg up to IN_ROLE_MIN_GAMES games:
    # 1 game at 8 pts as QB1, season avg 2.7 -> (8 + 2 x 2.7) / 3 = 4.5.
    # (Padding with the league avg for the role over-projected more in the backtest.)
    in_games = pl.col("in_role_games").fill_null(0).cast(pl.Int64)  # len() is unsigned
    in_points = pl.col("in_role_points").fill_null(0.0)
    padding = (IN_ROLE_MIN_GAMES - in_games).clip(lower_bound=0)
    features = features.with_columns(
        ((in_points + padding * pl.col("player_avg")) / (in_games + padding)).alias("role_avg"),
        in_games.alias("in_role_games"),
    )
    features = features.with_columns(
        pl.col("recent_avg").fill_null(pl.col("player_avg")),
        (pl.col("def_allowed") - pl.col("league_avg")).alias("def_diff"),
        *[(pl.col("role") == role).cast(pl.Float64).alias(f"role_{role}") for role in ROLES],
    )
    return features


# ---------- the three approaches ----------

def predict_baseline(features):
    return features["player_avg"]


def predict_in_role(features):
    return features["role_avg"]


def predict_matchup(features, shrink_games=SHRINK_GAMES):
    """player_avg x (1 + weight x defense_vs_league). shrink_games=0 -> no shrinking."""
    defense_vs_league = (features["def_allowed"] / features["league_avg"] - 1).fill_nan(0)
    games = features["def_games"].cast(pl.Float64)
    weight = games / (games + shrink_games)
    weight = weight.fill_nan(0)  # 0 games and shrink 0 -> 0/0
    return features["player_avg"] * (1 + weight * defense_vs_league)


def fit_regression(train):
    """Least-squares coefficients {feature: value}, target = fantasy_points.

    Rows without features (week 1) are skipped.
    """
    usable = train.filter(pl.col("league_avg").is_not_null())
    usable = usable.sort("season", "week", "game_id", "team", "role")  # same order every run
    x = usable.select(FEATURES).to_numpy()
    y = usable["fantasy_points"].to_numpy()
    coefs, *_ = np.linalg.lstsq(x, y, rcond=None)
    return dict(zip(FEATURES, coefs.tolist()))


def predict_regression(features, coefs):
    prediction = pl.lit(0.0)
    for name, value in coefs.items():
        prediction = prediction + pl.col(name) * value
    return features.select(prediction.alias("p"))["p"]


def predict(features, approach, coefs=None):
    if approach == "baseline":
        return predict_baseline(features)
    if approach == "in_role":
        return predict_in_role(features)
    if approach == "matchup":
        return predict_matchup(features)
    if approach == "regression":
        return predict_regression(features, coefs)
    raise ValueError(f"unknown approach {approach}")


def holder_targets(history, season, week):
    """Injury-adjusted projected holders for every week-`week` game, picked exactly
    like the report: role games through week - 1, week-`week` injury report + roster."""
    role_stats = history["role_stats"].filter(pl.col("season") == season)
    injury_report = history["injuries"].filter(pl.col("season") == season)
    rosters = history["rosters"].filter(pl.col("season") == season)
    games = history["schedules"].filter(pl.col("season") == season, pl.col("week") == week)
    parts = []
    for game in games.iter_rows(named=True):
        by_team = {}
        for team in [game["away_team"], game["home_team"]]:
            view = injuries.team_injury_view(role_stats, injury_report, rosters, team, week)
            by_team[team] = view["holders"]
        parts.append(game_targets(game, by_team))
    return pl.concat(parts)


def actual_points(targets, log):
    """Add each target's actual fantasy_points in that game, and `played`.

    Not in the game log (no stats row, no role game) -> 0 points, played False.
    """
    actual = log.select("game_id", "player_id", "fantasy_points", pl.lit(True).alias("played"))
    joined = targets.join(actual, on=["game_id", "player_id"], how="left")
    return joined.with_columns(pl.col("fantasy_points").fill_null(0.0),
                               pl.col("played").fill_null(False))


def training_rows(history, first_week=2):
    """Pre-game projected holders for every played week >= first_week of every
    season in `history`, with features and actual fantasy_points.

    Each row only uses data from before its own week (plus that week's injury
    report), so slicing with before() gives a leak-free training set.
    """
    parts = []
    played = history["log"].select("season", "week").unique().sort("season", "week")
    for season, week in played.rows():
        if week >= first_week:
            parts.append(holder_targets(history, season, week))
    targets = pl.concat(parts)
    features = build_features(targets, history["log"], history["role_stats"], history["schedules"])
    return actual_points(features, history["log"])


def before(features, season, week):
    """Rows from earlier seasons, or this season before `week` (walk-forward split)."""
    earlier_season = pl.col("season") < season
    earlier_week = (pl.col("season") == season) & (pl.col("week") < week)
    return features.filter(earlier_season | earlier_week)


# ---------- report use ----------

def project_holders(targets, history, weather_info=None, approach=DEFAULT_APPROACH):
    """`targets` (TARGET_COLUMNS) for one game -> adds `projection` (pts).

    `history` = load_history() output. Only weeks before the game's week are used.
    `weather_info` (weather.weather_for_game) replaces the schedule weather,
    so upcoming games use the forecast.
    """
    features = build_features(targets, history["log"], history["role_stats"],
                              history["schedules"])
    if weather_info is not None:
        temp, wind = neutral_weather(pl.lit(weather_info["roof"]),
                                     pl.lit(weather_info["temp_f"], dtype=pl.Float64),
                                     pl.lit(weather_info["wind_mph"], dtype=pl.Float64))
        features = features.with_columns(temp, wind)
    coefs = None
    if approach == "regression":  # slow (~15 s): builds every earlier week's holders
        season, week = targets["season"][0], targets["week"][0]
        coefs = fit_regression(before(training_rows(history), season, week))
    return features.with_columns(predict(features, approach, coefs).alias("projection"))


def game_targets(game, holders_by_team):
    """TARGET_COLUMNS rows for a game's holders. holders_by_team: team -> holders df."""
    teams = {game["away_team"]: game["home_team"], game["home_team"]: game["away_team"]}
    rows = []
    for team, holders in holders_by_team.items():
        for holder in holders.iter_rows(named=True):
            rows.append({"season": game["season"], "week": game["week"], "game_id": game["game_id"],
                         "team": team, "opponent": teams[team], "role": holder["role"],
                         "player_id": holder["player_id"]})
    return pl.DataFrame(rows, schema={"season": pl.Int32, "week": pl.Int32, "game_id": pl.String,
                                      "team": pl.String, "opponent": pl.String,
                                      "role": pl.String, "player_id": pl.String})
