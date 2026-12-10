"""Weekly TD board for one week's slate.

    uv run python -m nflmodel.tds --week 13            # current season
    uv run python -m nflmodel.tds --season 2026 --week 13

For week W everything uses weeks 1..W-1 (stats), plus the week-W injury report
and roster (published before the games), like the game report.

- scorers: projected role-holders (injury-aware) ranked by TD rate =
  % of his games this season with >= 1 rushing/receiving TD (total_tds).
- defenses: per defense playing in week W, the role (RB1..TE1) whose weekly
  holders scored a TD against it in the highest % of games.
- defense_roles: the full defense x role table behind `defenses`.
QBs are left out: total_tds is rushing + receiving, so a QB's passing TDs
would not count and his rate would mean something different.
"""

import argparse
import sys

import nflreadpy
import polars as pl

from nflmodel import defense, ingest, injuries, matchups

TD_ROLES = ["RB1", "RB2", "WR1", "WR2", "WR3", "TE1"]
TOP_SCORERS = 10
FOOTNOTE = ("QBs are left out: TDs here are rushing + receiving only, so a QB's passing TDs "
            "would not count. TD rate = % of his games this season with 1+ rushing/receiving TD. "
            "Game-day inactives are not in the data.")


def player_td_rates(clean_stats, role_stats, through_week):
    """Per player: games, td_games, td_rate, total_tds through `through_week`.

    Games = his player_stats rows (any team, any role) plus role games with no
    stats row (zeros), same as matchups.player_games.
    """
    keep = ["player_id", "game_id", "total_tds"]
    stats = clean_stats.filter(pl.col("week") <= through_week).select(keep)
    role_games = role_stats.filter(pl.col("week") <= through_week).select(keep)
    games = pl.concat([stats, role_games.cast(stats.schema)]).unique(["player_id", "game_id"])
    return games.group_by("player_id").agg(
        pl.len().alias("games"),
        (pl.col("total_tds") > 0).sum().alias("td_games"),
        (pl.col("total_tds") > 0).mean().alias("td_rate"),
        pl.col("total_tds").sum().alias("total_tds"),
    )


def defense_role_tds(role_stats, through_week):
    """Full defense x role table: games, td_games, td_rate, tds_per_game, plus
    the league average of both for that role and a small-sample flag."""
    games = role_stats.filter(pl.col("week") <= through_week, pl.col("role").is_in(TD_ROLES))
    scored = pl.col("total_tds") > 0
    allowed = games.group_by(pl.col("opponent").alias("defense"), "role").agg(
        pl.len().alias("games"),
        scored.sum().alias("td_games"),
        scored.mean().alias("td_rate"),
        pl.col("total_tds").mean().alias("tds_per_game"),
    )
    league = games.group_by("role").agg(
        scored.mean().alias("league_td_rate"),
        pl.col("total_tds").mean().alias("league_tds_per_game"),
    )
    allowed = allowed.join(league, on="role")
    allowed = allowed.with_columns(
        (pl.col("games") < defense.SMALL_SAMPLE_GAMES).alias("small_sample"))
    return allowed.sort("defense", "role")


def top_role_per_defense(defense_roles):
    """One row per defense: the role with the highest td_rate.
    Ties -> more TDs per game, then role order (RB1 before RB2 ...)."""
    order = pl.col("role").replace_strict(TD_ROLES, list(range(len(TD_ROLES))))
    ranked = defense_roles.sort(
        [pl.col("defense"), pl.col("td_rate"), pl.col("tds_per_game"), order],
        descending=[False, True, True, False],
    )
    return ranked.group_by("defense", maintain_order=True).first()


def week_holders(role_stats, games, week, injury_data):
    """Injury-aware projected holders for every team in `games` (week-W schedule rows).

    One row per team + role: team, opponent, game_id, role, player_id,
    player_name, status ("Q" or None). injury_data=None -> no injury check.
    """
    through_week = week - 1
    frames = []
    for game in games.iter_rows(named=True):
        pairs = [(game["away_team"], game["home_team"]), (game["home_team"], game["away_team"])]
        for team, opponent in pairs:
            if injury_data is None:
                holders = matchups.projected_role_holders(role_stats, team, through_week)
                holders = holders.with_columns(pl.lit(None, dtype=pl.String).alias("status"))
            else:
                holders = injuries.team_injury_view(role_stats, injury_data["injuries"],
                                                    injury_data["rosters"], team, week)["holders"]
            if holders.height == 0:
                continue
            frames.append(holders.select(
                pl.lit(team).alias("team"), pl.lit(opponent).alias("opponent"),
                pl.lit(game["game_id"]).alias("game_id"), "role", "player_id", "player_name",
                pl.col("status").cast(pl.String),
            ))
    if not frames:
        return pl.DataFrame(schema={"team": pl.String, "opponent": pl.String,
                                    "game_id": pl.String, "role": pl.String,
                                    "player_id": pl.String, "player_name": pl.String,
                                    "status": pl.String})
    return pl.concat(frames).filter(pl.col("role").is_in(TD_ROLES))


def td_board(schedules, clean_stats, role_stats, week, injury_data=None, top=TOP_SCORERS):
    """Pure builder (inputs already loaded). Returns dict of DataFrames:
    scorers (top `top`), defenses (all defenses playing, best TD role first),
    defense_roles (full table, only defenses playing this week).
    """
    through_week = week - 1
    games = schedules.filter(pl.col("week") == week)
    holders = week_holders(role_stats, games, week, injury_data)
    rates = player_td_rates(clean_stats, role_stats, through_week)
    holders = holders.join(rates, on="player_id", how="left")

    playing = holders["opponent"].unique().to_list()
    defense_roles = defense_role_tds(role_stats, through_week).filter(
        pl.col("defense").is_in(playing))
    best = top_role_per_defense(defense_roles)

    # Defense table: who holds that role against this defense this week.
    facing = holders.select(
        pl.col("opponent").alias("defense"), "role", pl.col("team").alias("offense"),
        "game_id", pl.col("player_name").alias("player"), "player_id", pl.col("status").alias("player_status"),
        pl.col("td_rate").alias("player_td_rate"), pl.col("games").alias("player_games"),
    )
    defenses = best.join(facing, on=["defense", "role"], how="left").sort(
        ["td_rate", "tds_per_game", "defense"], descending=[True, True, False])

    # Signal: his role is the one his opponent's defense gives up TDs to most.
    signal = best.select(pl.col("defense").alias("opponent"), "role",
                         pl.lit(True).alias("signal"))
    scorers = holders.join(signal, on=["opponent", "role"], how="left").with_columns(
        pl.col("signal").fill_null(False),
        (pl.col("games") < defense.SMALL_SAMPLE_GAMES).alias("small_sample"),
    )
    scorers = scorers.sort(
        ["td_rate", "total_tds", "games", "player_name"],
        descending=[True, True, True, False], nulls_last=True,
    ).head(top).select(
        pl.col("player_name").alias("player"), "player_id", "team", "role", "status",
        "opponent", "game_id", "games", "td_games", "td_rate", "total_tds", "signal",
        "small_sample",
    )
    return {"scorers": scorers, "defenses": defenses, "defense_roles": defense_roles,
            "footnote": FOOTNOTE}


def week_td_board(season, week, scoring=defense.PPR, top=TOP_SCORERS):
    """Load the season's cached data once and build the week-`week` TD board.
    `scoring` only matters for the shared loader; TDs don't depend on it."""
    schedules, clean, role_stats, _ = defense.load_inputs(season, scoring)
    injury_data = {"injuries": ingest.load_injuries(season),
                   "rosters": ingest.load_rosters_weekly(season)}
    return td_board(schedules, clean, role_stats, week, injury_data, top)


def _pct(value):
    return "" if value is None else f"{value:.0%}"


def main(argv=None):
    parser = argparse.ArgumentParser(description="Weekly TD board.")
    parser.add_argument("--season", type=int, default=None)
    parser.add_argument("--week", type=int, default=None)
    args = parser.parse_args(argv)
    season = args.season or nflreadpy.get_current_season()
    week = args.week or nflreadpy.get_current_week()
    board = week_td_board(season, week)

    pl.Config.set_tbl_rows(40)
    pl.Config.set_tbl_cols(20)
    pl.Config.set_tbl_width_chars(200)
    print(f"Top TD scorers, {season} week {week} (stats through week {week - 1})")
    print(board["scorers"].with_columns(
        pl.col("td_rate").map_elements(_pct, return_dtype=pl.String)).drop("player_id"))
    print("\nWhere defenses give up TDs (top 10)")
    print(board["defenses"].head(10).with_columns(
        pl.col("td_rate", "league_td_rate", "player_td_rate").map_elements(
            _pct, return_dtype=pl.String),
        pl.col("tds_per_game", "league_tds_per_game").round(2)).drop("player_id"))
    print(f"\n{board['footnote']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
