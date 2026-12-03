"""Line up each offensive role-holder against the opposing defense.

For a week-W game everything uses weeks 1..W-1 only (no leakage).
Edges are % vs. the league average allowed to that role:
- player_vs_league  = (player_avg  - league_avg) / league_avg
- defense_vs_league = (def_allowed - league_avg) / league_avg  (positive = soft defense)

Injuries: this module projects from games only. report.py passes
injury-adjusted holders (see injuries.py) via the `holders` arguments.

Run `uv run python -m nflmodel.matchups 2026_13_KC_LA` to print one game.
"""

import sys

import polars as pl

from nflmodel import defense, primetime

# Projected role-holders are picked from the team's most recent games only,
# so a player who got hurt weeks ago isn't still listed as the starter.
RECENT_GAMES = 4

# Which stats to show for each role: real stats first, fantasy pts last.
SKILL_STATS = ["receptions", "receiving_yards", "targets", "total_tds", "fantasy_points"]
RB_STATS = ["rushing_yards", "carries", "receptions", "receiving_yards", "targets",
            "total_tds", "fantasy_points"]
QB_STATS = ["passing_yards", "passing_tds", "rushing_yards", "attempts", "fantasy_points"]
ROLE_STATS = {
    "QB1": QB_STATS,
    "RB1": RB_STATS,
    "RB2": RB_STATS,
    "WR1": SKILL_STATS,
    "WR2": SKILL_STATS,
    "WR3": SKILL_STATS,
    "TE1": SKILL_STATS,
}


def projected_role_holders(role_stats, team, through_week, exclude_ids=()):
    """Pick one player per role for `team` using weeks <= through_week.

    Only the team's last RECENT_GAMES games count (all games if that window
    has nobody for a role). RB1/WR1/TE1/QB1: most of those games in that role.
    Tie -> most recent game in the role, then player_id. Lower roles (RB2, WR2, WR3) skip players already
    picked and count games in that role OR a higher one at the same position.
    Without this, one player can be both RB1 and RB2 (e.g. 6 games as RB1 and
    4 as RB2), and a teammate with 5 RB1 + 2 RB2 games would be dropped.

    `exclude_ids`: players who can't play (injured/inactive). They are removed
    before picking, so everyone behind them moves up one spot.
    """
    all_games = role_stats.filter(pl.col("team") == team, pl.col("week") <= through_week)
    # The recent window is the team's last games, decided before removing anyone.
    recent_weeks = all_games["week"].unique().sort(descending=True).head(RECENT_GAMES)
    if exclude_ids:
        all_games = all_games.filter(~pl.col("player_id").is_in(list(exclude_ids)))
        all_games = move_up_roles(all_games)
    recent_games = all_games.filter(pl.col("week").is_in(recent_weeks.to_list()))

    picked_ids = []
    rows = []
    for role in ROLE_STATS:
        position = role[:-1]  # "RB2" -> "RB"
        level = int(role[-1])  # "RB2" -> 2
        same_or_higher = [f"{position}{n}" for n in range(1, level + 1)]
        is_candidate = pl.col("role").is_in(same_or_higher) & ~pl.col("player_id").is_in(picked_ids)
        candidates = recent_games.filter(is_candidate)
        if candidates.height == 0:
            candidates = all_games.filter(is_candidate)  # fallback: whole season
        if candidates.height == 0:
            continue
        counts = candidates.sort("week").group_by("player_id").agg(
            pl.len().alias("recent_role_games"),
            pl.col("week").max().alias("last_week"),
            pl.col("player_name").last(),
        )
        best = counts.sort(
            ["recent_role_games", "last_week", "player_id"], descending=[True, True, False]
        ).row(0, named=True)
        best["role"] = role
        picked_ids.append(best["player_id"])
        rows.append(best)
    return pl.DataFrame(rows)


def move_up_roles(games):
    """Close the gaps left by removed players, per game and position.

    If a game had WR1 = x (removed), WR2 = y, WR3 = z, it becomes WR1 = y,
    WR2 = z. So a WR2 counts as a WR1 candidate in the games his WR1 is out.
    """
    position = pl.col("role").str.slice(0, 2)  # "WR2" -> "WR" (roles are 2 letters + digit)
    level = pl.col("role").str.slice(2).cast(pl.Int64)
    new_level = level.rank("ordinal").over(["game_id", position]).cast(pl.String)
    return games.with_columns((position + new_level).alias("role"))


def player_games(clean_stats, role_stats, team, player_id, through_week):
    """Every game the player played for `team` through `through_week` (any role).

    Games come from player_stats, plus role games with no stats row (zeros).
    """
    columns = ["game_id"] + defense.STAT_COLUMNS
    stats = clean_stats.filter(
        pl.col("team") == team, pl.col("player_id") == player_id, pl.col("week") <= through_week
    ).select(columns)
    role_games = role_stats.filter(
        pl.col("team") == team, pl.col("player_id") == player_id, pl.col("week") <= through_week
    ).select(columns).unique("game_id")
    missing = role_games.join(stats, on="game_id", how="anti")
    return pl.concat([stats, missing.cast(stats.schema)])


def player_game_log(clean_stats, role_stats, flagged_games, player_id, through_week):
    """Every game `player_id` played through `through_week`, for ANY team
    (traded players keep both teams' games). Newest first.

    Same games as player_games: his player_stats rows, plus role games with no
    stats row (zeros). Columns: season, week, game_id, team, opponent, is_home,
    player_name, position, role (null if he held no tracked role), is_primetime,
    slot, and every defense.STAT_COLUMNS stat (fantasy_points in the scoring
    `clean_stats` was built with).
    `flagged_games` = primetime.flag_primetime(schedules).
    """
    keys = ["season", "week", "game_id", "team", "opponent", "player_name", "position"]
    stats = clean_stats.filter(
        pl.col("player_id") == player_id, pl.col("week") <= through_week
    ).select(
        "season", "week", "game_id", "team", pl.col("opponent_team").alias("opponent"),
        pl.col("player_display_name").alias("player_name"), "position", *defense.STAT_COLUMNS,
    )
    held = role_stats.filter(pl.col("player_id") == player_id, pl.col("week") <= through_week)
    role_only = held.with_columns(pl.lit(None, dtype=pl.String).alias("position")).select(
        keys + defense.STAT_COLUMNS).unique("game_id")
    missing = role_only.join(stats, on="game_id", how="anti")
    games = pl.concat([stats, missing.cast(stats.schema)])

    # One role per game (a player holds at most one; sort keeps it deterministic).
    game_roles = held.sort("role").unique("game_id", keep="first").select("game_id", "role")
    slots = flagged_games.select("game_id", "home_team", "is_primetime", "slot")
    games = games.join(game_roles, on="game_id", how="left").join(slots, on="game_id", how="left")
    games = games.with_columns((pl.col("team") == pl.col("home_team")).alias("is_home"))
    order = keys[:5] + ["is_home", "player_name", "position", "role", "is_primetime", "slot"]
    return games.select(order + defense.STAT_COLUMNS).sort("season", "week", descending=True)


def load_player_game_log(player_id, season=None, scoring=defense.PPR, through_week=None):
    """player_game_log from the cached data; through_week defaults to the last completed week."""
    schedules, clean, role_stats, _ = defense.load_inputs(season, scoring)
    if through_week is None:
        through_week = defense.last_completed_week(schedules)
    flagged = primetime.flag_primetime(schedules)
    return player_game_log(clean, role_stats, flagged, player_id, through_week)


def pct_vs_league(value, league_avg):
    """(value - league) / league. None if either is missing or league is 0."""
    if value is None or league_avg is None or league_avg == 0:
        return None
    return (value - league_avg) / league_avg


def matchup_row(team, opponent, role, player_name, games, stat, player_avg,
                league_avg, def_games, def_allowed, def_rank, games_in_role=None,
                player_id=None):
    return {
        "team": team,
        "opponent": opponent,
        "role": role,
        "player": player_name,
        "player_id": player_id,  # None for TEAM rows
        "stat": stat,
        "player_avg": player_avg,
        "player_games": games,
        # How many of player_games he actually held this role. player_avg
        # covers all his games, so a low count means it's not an in-role average.
        "games_in_role": games_in_role,
        "league_avg": league_avg,
        "def_allowed": def_allowed,
        "def_rank": def_rank,
        "def_games": def_games,
        "player_vs_league": pct_vs_league(player_avg, league_avg),
        "defense_vs_league": pct_vs_league(def_allowed, league_avg),
        "small_sample": games < defense.SMALL_SAMPLE_GAMES or def_games < defense.SMALL_SAMPLE_GAMES,
        "status": None,  # "Q" = questionable (set by role_rows from the holders table)
        "if_sits": None,  # name of the Q player this backup row replaces
    }


def role_rows(role_stats, clean_stats, team, opponent, through_week, holders=None, if_sits=None):
    """Matchup rows for every role on one offense vs. `opponent` defense.

    `holders` defaults to projected_role_holders(). An optional `status`
    column ("Q") is copied to the rows. `if_sits` labels backup rows.
    """
    allowed = defense.allowed_by_role(role_stats, through_week)
    league = defense.league_avg_by_role(role_stats, through_week)
    if holders is None:
        holders = projected_role_holders(role_stats, team, through_week)

    rows = []
    for holder in holders.iter_rows(named=True):
        role = holder["role"]
        if role not in ROLE_STATS:
            continue
        logs = player_games(clean_stats, role_stats, team, holder["player_id"], through_week)
        games_in_role = role_stats.filter(
            pl.col("team") == team, pl.col("player_id") == holder["player_id"],
            pl.col("role") == role, pl.col("week") <= through_week,
        ).height
        league_row = league.filter(pl.col("role") == role).row(0, named=True)
        def_table = allowed.filter(pl.col("role") == role, pl.col("defense") == opponent)
        def_row = def_table.row(0, named=True) if def_table.height else None

        for stat in ROLE_STATS[role]:
            row = matchup_row(
                team, opponent, role, holder["player_name"], logs.height, stat,
                logs[stat].mean(), league_row[stat],
                def_row["games"] if def_row else 0,
                def_row[stat] if def_row else None,
                def_row[f"{stat}_rank"] if def_row else None,
                games_in_role, holder["player_id"],
            )
            row["status"] = holder.get("status")
            row["if_sits"] = if_sits
            rows.append(row)
    return rows


def team_rows(team_games, team, opponent, through_week):
    """TEAM rows: rush/pass yards and points per game vs. opponent allowed."""
    offense = defense.team_offense(team_games, through_week).filter(pl.col("team") == team)
    allowed = defense.team_allowed(team_games, through_week).filter(pl.col("defense") == opponent)
    league = defense.league_team_avg(team_games, through_week).row(0, named=True)
    if offense.height == 0 or allowed.height == 0:
        return []
    off_row = offense.row(0, named=True)
    def_row = allowed.row(0, named=True)

    rows = []
    for stat in defense.TEAM_STAT_COLUMNS:
        rows.append(matchup_row(
            team, opponent, "TEAM", team, off_row["games"], stat, off_row[stat],
            league[stat], def_row["games"], def_row[stat], def_row[f"{stat}_rank"],
        ))
    return rows


def role_sort_key(role):
    order = ["TEAM"] + list(ROLE_STATS)
    return order.index(role)


def build_matchup(role_stats, clean_stats, team_games, away_team, home_team, through_week,
                  holders=None, backups=None):
    """Long table: one row per (offense, role, stat) for both sides of a game.

    Optional injury inputs (from injuries.team_injury_view), keyed by team:
    - holders[team]: projected holders to use instead of the default pick.
    - backups[team]: list of (questionable player's name, holders if he sits);
      their rows go after the team's normal rows with `if_sits` set.
    """
    holders = holders or {}
    backups = backups or {}
    rows = []
    for team, opponent in [(away_team, home_team), (home_team, away_team)]:
        side = team_rows(team_games, team, opponent, through_week)
        side += role_rows(role_stats, clean_stats, team, opponent, through_week, holders.get(team))
        side.sort(key=lambda row: role_sort_key(row["role"]))
        for name, backup_holders in backups.get(team, []):
            side += role_rows(role_stats, clean_stats, team, opponent, through_week,
                              backup_holders, if_sits=name)
        rows += side
    # Scan every row for types: status/if_sits are often None for the first 100.
    return pl.DataFrame(rows, infer_schema_length=None)


def matchup_for_game(game_id, season=None, scoring=defense.PPR):
    """Matchup table for one game, using only weeks before that game's week."""
    schedules, clean, role_stats, team_games = defense.load_inputs(season, scoring)
    game = schedules.filter(pl.col("game_id") == game_id)
    if game.height == 0:
        raise ValueError(f"game_id {game_id} not in the schedule")
    game = game.row(0, named=True)
    through_week = game["week"] - 1
    return build_matchup(role_stats, clean, team_games, game["away_team"], game["home_team"],
                         through_week)


if __name__ == "__main__":
    with pl.Config(tbl_rows=100, tbl_cols=20, tbl_width_chars=200, float_precision=2):
        print(matchup_for_game(sys.argv[1]))
