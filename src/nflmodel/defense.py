"""What each defense allows to each opposing role (RB1, RB2, WR1, WR2, WR3, TE1, QB1),
plus team-level rush/pass yards and points.

Rules (see AGENTS.md):
- Uses WEEKLY roles: the player who held the role in that game.
- A role-holder with no player_stats row had zero stats; he still counts as a game.
- Averages are per game played (bye weeks are simply absent).
- Every average takes `through_week` (inclusive) so later weeks never leak in.
- Rank 1 = toughest defense = allows the fewest. Ties share the lower rank ("min").
"""

import polars as pl
import polars.selectors as cs

from nflmodel import ingest, roles

# Per-game stats we average for every role. total_tds = rushing + receiving TDs.
STAT_COLUMNS = [
    "targets", "receptions", "receiving_yards", "carries",
    "rushing_yards", "total_tds", "attempts", "passing_yards", "passing_tds",
]

# Team-level stats per team-game.
# passing_yards in nflverse player_stats is GROSS (sack yards are not
# subtracted; they live in sack_yards_lost). So team pass_yards here is gross,
# a bit higher than the "net passing yards" in an NFL box score. Checked on 2026
# data: team passing_yards == team receiving_yards in all 358 team-games.
TEAM_STAT_COLUMNS = ["rush_yards", "pass_yards", "points"]

SMALL_SAMPLE_GAMES = 3
LAST_GAMES = 5  # defense "last 5 games played" table


# ---------- cleaning ----------

def clean_player_stats(player_stats):
    """REG season, no null player_id (team penalty rows), total_tds added.

    nflverse's own points columns are dropped: this project uses real stats only.
    """
    df = player_stats.filter(
        pl.col("season_type") == "REG", pl.col("player_id").is_not_null()
    )
    df = df.drop(cs.starts_with("fantasy"))
    total_tds = pl.col("rushing_tds").fill_null(0) + pl.col("receiving_tds").fill_null(0)
    return df.with_columns(total_tds.alias("total_tds"))


def last_completed_week(schedules):
    """Latest REG week whose games all have a final score."""
    reg = schedules.filter(pl.col("game_type") == "REG")
    unfinished = reg.filter(pl.col("home_score").is_null())["week"]
    if unfinished.len() == 0:
        return reg["week"].max()
    return unfinished.min() - 1


# ---------- per team-game stats for each role ----------

def role_game_stats(weekly_roles, clean_stats):
    """One row per team-game per role with that role-holder's stats.

    A role-holder with no stats row gets zeros (he held the role, produced nothing).
    """
    keep = ["season", "week", "game_id", "team", "opponent", "role", "player_id", "player_name"]
    stats = clean_stats.select(["game_id", "player_id"] + STAT_COLUMNS)
    joined = weekly_roles.select(keep).join(stats, on=["game_id", "player_id"], how="left")
    return joined.with_columns(pl.col(STAT_COLUMNS).fill_null(0))


def qb1_game_stats(clean_stats):
    """QB1 per team-game = most pass attempts. Ties -> more dropbacks
    (attempts + sacks), then player_id so the result never changes.
    Same columns as role_game_stats, role = "QB1"."""
    passers = clean_stats.filter(pl.col("attempts") > 0).with_columns(
        (pl.col("attempts") + pl.col("sacks_suffered").fill_null(0)).alias("dropbacks")
    )
    passers = passers.sort(
        ["game_id", "team", "attempts", "dropbacks", "player_id"],
        descending=[False, False, True, True, False],
    )
    qb1 = passers.group_by("game_id", "team", maintain_order=True).first()
    return qb1.select(
        "season", "week", "game_id", "team", pl.col("opponent_team").alias("opponent"),
        pl.lit("QB1").alias("role"), "player_id",
        pl.col("player_display_name").alias("player_name"), *STAT_COLUMNS,
    )


def all_role_game_stats(weekly_roles, clean_stats):
    """Skill roles + QB1 stacked into one table."""
    skill = role_game_stats(weekly_roles, clean_stats)
    qb = qb1_game_stats(clean_stats).cast(skill.schema)
    return pl.concat([skill, qb])


# ---------- averages + ranks ----------

def add_ranks(df, stat_columns, group=None, descending=False):
    """Add <stat>_rank per stat (within `group` if given). descending=False -> 1 = lowest."""
    ranks = []
    for stat in stat_columns:
        rank = pl.col(stat).rank(method="min", descending=descending)
        if group is not None:
            rank = rank.over(group)
        ranks.append(rank.cast(pl.Int64).alias(f"{stat}_rank"))
    return df.with_columns(ranks)


def allowed_by_role(role_stats, through_week):
    """Per defense + role: games, per-game avg allowed of each stat, league rank.

    Rank 1 = allows the fewest (toughest).
    """
    games = role_stats.filter(pl.col("week") <= through_week)
    allowed = games.group_by(pl.col("opponent").alias("defense"), "role").agg(
        pl.len().alias("games"),
        pl.col(STAT_COLUMNS).mean(),
    )
    allowed = add_ranks(allowed, STAT_COLUMNS, group="role")
    allowed = allowed.with_columns((pl.col("games") < SMALL_SAMPLE_GAMES).alias("small_sample"))
    return allowed.sort("role", "defense")


def league_avg_by_role(role_stats, through_week):
    """League per-game average for each role = sum over team-games / team-games."""
    games = role_stats.filter(pl.col("week") <= through_week)
    return games.group_by("role").agg(
        pl.len().alias("team_games"),
        pl.col(STAT_COLUMNS).mean(),
    ).sort("role")


# ---------- last games played (one defense) ----------

def last_games_by_role(role_stats, defense_team, through_week, games=LAST_GAMES):
    """Who held each role against `defense_team` in its last `games` games played
    (weeks <= through_week; a bye has no rows, so it is skipped), and his stat line.

    One row per (game, role), newest game first. Uses weekly roles only.
    """
    faced = role_stats.filter(pl.col("opponent") == defense_team, pl.col("week") <= through_week)
    weeks = faced["week"].unique().sort(descending=True).head(games).to_list()
    rows = faced.filter(pl.col("week").is_in(weeks))
    return rows.select(
        pl.lit(defense_team).alias("defense"), "week", pl.col("team").alias("offense"),
        "role", "player_id", "player_name", *STAT_COLUMNS,
    ).sort(["week", "role"], descending=[True, False])


def last_games_summary(last_games, league):
    """Per (role, stat): games, avg over those games, league avg, % vs league, small_sample
    (fewer than SMALL_SAMPLE_GAMES games held).

    `league` = league_avg_by_role output for the same through_week (full season to date).
    """
    avgs = last_games.group_by("role").agg(pl.len().alias("games"), pl.col(STAT_COLUMNS).mean())
    long = avgs.unpivot(index=["role", "games"], on=STAT_COLUMNS,
                        variable_name="stat", value_name="avg")
    league_long = league.unpivot(index="role", on=STAT_COLUMNS,
                                 variable_name="stat", value_name="league_avg")
    joined = long.join(league_long, on=["role", "stat"], how="left")
    vs_league = pl.when(pl.col("league_avg") != 0).then(
        pl.col("avg") / pl.col("league_avg") - 1).otherwise(None)
    small = pl.col("games") < SMALL_SAMPLE_GAMES
    return joined.with_columns(vs_league.alias("vs_league"), small.alias("small_sample")).sort(
        "role", "stat")


# ---------- team level ----------

def team_game_stats(clean_stats, schedules):
    """One row per team per completed REG game: rush_yards, pass_yards (gross), points."""
    games = schedules.filter(pl.col("game_type") == "REG", pl.col("home_score").is_not_null())
    home = games.select(
        "game_id", "week", pl.col("home_team").alias("team"),
        pl.col("away_team").alias("opponent"), pl.col("home_score").alias("points"),
    )
    away = games.select(
        "game_id", "week", pl.col("away_team").alias("team"),
        pl.col("home_team").alias("opponent"), pl.col("away_score").alias("points"),
    )
    team_games = pl.concat([home, away])

    yards = clean_stats.group_by("game_id", "team").agg(
        pl.col("rushing_yards").fill_null(0).sum().alias("rush_yards"),
        pl.col("passing_yards").fill_null(0).sum().alias("pass_yards"),
    )
    joined = team_games.join(yards, on=["game_id", "team"], how="left")
    return joined.with_columns(pl.col(TEAM_STAT_COLUMNS).fill_null(0).cast(pl.Float64))


def team_offense(team_games, through_week):
    """Per team: games, per-game rush/pass yards and points gained. Rank 1 = most."""
    games = team_games.filter(pl.col("week") <= through_week)
    offense = games.group_by("team").agg(pl.len().alias("games"), pl.col(TEAM_STAT_COLUMNS).mean())
    offense = add_ranks(offense, TEAM_STAT_COLUMNS, descending=True)
    return offense.sort("team")


def team_allowed(team_games, through_week):
    """Per defense: games, per-game rush/pass yards and points allowed. Rank 1 = fewest."""
    games = team_games.filter(pl.col("week") <= through_week)
    allowed = games.group_by(pl.col("opponent").alias("defense")).agg(
        pl.len().alias("games"), pl.col(TEAM_STAT_COLUMNS).mean()
    )
    allowed = add_ranks(allowed, TEAM_STAT_COLUMNS)
    return allowed.sort("defense")


def league_team_avg(team_games, through_week):
    """League per-team-game average of rush/pass yards and points (one-row table)."""
    games = team_games.filter(pl.col("week") <= through_week)
    return games.select(pl.len().alias("team_games"), pl.col(TEAM_STAT_COLUMNS).mean())


# ---------- wrappers that use the cached data ----------

def load_inputs(season=None):
    """Return (schedules, clean player stats, role game stats, team game stats)."""
    schedules = ingest.load_schedules(season)
    clean = clean_player_stats(ingest.load_player_stats(season))
    role_stats = all_role_game_stats(roles.build_weekly_roles(season), clean)
    team_games = team_game_stats(clean, schedules)
    return schedules, clean, role_stats, team_games


def defense_report(season=None, through_week=None):
    """Allowed-by-role table for every defense through `through_week`
    (default = last completed week)."""
    schedules, _, role_stats, _ = load_inputs(season)
    if through_week is None:
        through_week = last_completed_week(schedules)
    return allowed_by_role(role_stats, through_week)


if __name__ == "__main__":
    table = defense_report()
    cols = ["defense", "games", "rushing_yards", "rushing_yards_rank",
            "receiving_yards", "receiving_yards_rank"]
    for role in ["RB1", "WR1"]:
        print(role)
        print(table.filter(pl.col("role") == role).sort("rushing_yards_rank" if role == "RB1" else "receiving_yards_rank").select(cols))
