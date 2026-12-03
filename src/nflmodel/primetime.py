"""Primetime flag per game + per-player primetime vs. normal-slot splits.

Primetime rule (AGENTS.md). `gametime` in nflverse schedules is US Eastern.
- Kickoff at or after 8:00 PM ET -> primetime (any day, incl. Wednesday/Friday/Saturday).
- Any Monday or Thursday game -> primetime (catches 7:00/7:15 PM Monday doubleheaders),
  EXCEPT holiday daytime games (Thanksgiving, Christmas Day) and neutral-site /
  international games: those only count through the 8 PM rule.
- Sunday night is covered by the 8 PM rule.

Slot label: TNF / SNF / MNF by weekday, "Other primetime" for Wed/Fri/Sat,
None when not primetime.

Splits use several REG seasons (primetime samples are tiny inside one season).
The current season is cut at `through_week` so later weeks never leak in.
"""

import polars as pl

from nflmodel import defense, ingest

PRIMETIME_HOUR = 20  # 8:00 PM ET
SEASONS_FOR_SPLITS = 3  # current season + previous 2
SLOT_BY_WEEKDAY = {"Thursday": "TNF", "Sunday": "SNF", "Monday": "MNF"}


def flag_primetime(schedules):
    """Add `is_primetime` (bool) and `slot` (str or null) to a schedules table."""
    day = pl.col("gameday").str.to_date("%Y-%m-%d")
    hour = pl.col("gametime").str.slice(0, 2).cast(pl.Int32)

    # 4th Thursday of November always falls on Nov 22-28.
    thanksgiving = (day.dt.month() == 11) & day.dt.day().is_between(22, 28) & (
        pl.col("weekday") == "Thursday"
    )
    christmas = (day.dt.month() == 12) & (day.dt.day() == 25)
    special = thanksgiving | christmas | (pl.col("location") == "Neutral")

    night = hour >= PRIMETIME_HOUR
    mon_or_thu = pl.col("weekday").is_in(["Monday", "Thursday"])
    is_primetime = night | (mon_or_thu & ~special)

    slot = (
        pl.when(~is_primetime).then(None)
        .otherwise(pl.col("weekday").replace_strict(SLOT_BY_WEEKDAY, default="Other primetime"))
    )
    return schedules.with_columns(is_primetime.alias("is_primetime"), slot.alias("slot"))


def season_to_date(df, season, through_week):
    """Keep earlier seasons in full, and `season` only through `through_week`."""
    earlier = pl.col("season") < season
    this_season = (pl.col("season") == season) & (pl.col("week") <= through_week)
    return df.filter(earlier | this_season)


def pct_diff(prime, normal):
    """(prime / normal) - 1 as a polars expression; null when normal is 0."""
    return pl.when(normal != 0).then(prime / normal - 1).otherwise(None)


def player_splits(clean_stats, flagged_games):
    """One row per player: per-game averages in primetime vs. normal games.

    `clean_stats` = defense.clean_player_stats output (any number of seasons).
    `flagged_games` = flag_primetime output (game_id, is_primetime).
    Columns: games_prime, games_normal, small_sample, and for every
    defense.STAT_COLUMNS stat: <stat>_prime, <stat>_normal, <stat>_diff.
    """
    games = flagged_games.select("game_id", "is_primetime")
    stats = clean_stats.join(games, on="game_id", how="inner")
    prime = pl.col("is_primetime")

    aggregations = [
        # Name/team from the player's latest game.
        pl.col("player_display_name").sort_by("season", "week").last().alias("player_name"),
        pl.col("position").sort_by("season", "week").last(),
        pl.col("team").sort_by("season", "week").last(),
        prime.sum().cast(pl.Int64).alias("games_prime"),
        (~prime).sum().cast(pl.Int64).alias("games_normal"),
    ]
    for stat in defense.STAT_COLUMNS:
        aggregations.append(pl.col(stat).filter(prime).mean().alias(f"{stat}_prime"))
        aggregations.append(pl.col(stat).filter(~prime).mean().alias(f"{stat}_normal"))
    splits = stats.group_by("player_id").agg(aggregations)

    small = (pl.col("games_prime") < defense.SMALL_SAMPLE_GAMES) | (
        pl.col("games_normal") < defense.SMALL_SAMPLE_GAMES
    )
    diffs = [
        pct_diff(pl.col(f"{stat}_prime"), pl.col(f"{stat}_normal")).alias(f"{stat}_diff")
        for stat in defense.STAT_COLUMNS
    ]
    return splits.with_columns(small.alias("small_sample"), *diffs).sort("player_id")


def splits_for_players(splits, player_ids):
    """Rows of `splits` for the given player_ids (e.g. a game's projected role-holders)."""
    return splits.filter(pl.col("player_id").is_in(list(player_ids)))


# ---------- wrappers that use the cached data ----------

def load_splits(season=None, through_week=None, seasons=SEASONS_FOR_SPLITS, scoring=defense.PPR):
    """Primetime splits over `seasons` REG seasons ending at `season`,
    cut at `through_week` of `season` (default = its last completed week)."""
    schedules = ingest.load_schedules(season)
    season = schedules["season"].max()
    if through_week is None:
        through_week = defense.last_completed_week(schedules)

    keep = ["season", "week", "game_id", "player_id", "player_display_name", "position", "team"]
    all_stats = []
    all_games = []
    for year in range(season - seasons + 1, season + 1):  # each loader call is cached
        clean = defense.clean_player_stats(ingest.load_player_stats(year), scoring)
        all_stats.append(clean.select(keep + defense.STAT_COLUMNS))
        games = ingest.load_schedules(year).filter(pl.col("game_type") == "REG")
        all_games.append(flag_primetime(games).select("game_id", "is_primetime"))

    stats = season_to_date(pl.concat(all_stats, how="vertical_relaxed"), season, through_week)
    return player_splits(stats, pl.concat(all_games))


def primetime_games(season=None):
    """Schedule of `season` with is_primetime + slot added."""
    return flag_primetime(ingest.load_schedules(season))


if __name__ == "__main__":
    games = primetime_games()
    print(games.filter(pl.col("game_type") == "REG").group_by("week", "slot").len().sort("week", "slot"))
