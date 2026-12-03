"""Pull nflverse data with nflreadpy and cache it to data/raw/ as parquet.

Run `uv run python -m nflmodel.ingest` to download all datasets for the
current season and print row counts.

Opponent columns (already provided by nflverse, no need to rebuild them):
- player_stats: `opponent_team`
- snap_counts:  `opponent`
`check_opponents()` verifies either one against the schedule.
"""

import time
from datetime import datetime
from pathlib import Path

import nflreadpy
import polars as pl

# data/raw/ at the project root (src/nflmodel/ingest.py -> up 3 levels)
RAW_DIR = Path(__file__).resolve().parents[2] / "data" / "raw"

# The current season gets new games every week, so its cache goes stale.
MAX_CACHE_AGE_HOURS = 12


def load_cached(name, load_function, season, refresh=False, raw_dir=RAW_DIR):
    """Return a dataset from data/raw/<name>_<season>.parquet.

    Downloads with `load_function(season)` if the file is missing,
    `refresh=True`, or it's the current season and the file is older than
    MAX_CACHE_AGE_HOURS. Past seasons never change, so their cache is kept.
    """
    path = Path(raw_dir) / f"{name}_{season}.parquet"
    if path.exists() and not refresh and not _is_stale(path, season):
        return pl.read_parquet(path)

    df = load_function(season)
    path.parent.mkdir(parents=True, exist_ok=True)
    df.write_parquet(path)
    return df


def _is_stale(path, season):
    if season != nflreadpy.get_current_season():
        return False
    age_hours = (time.time() - path.stat().st_mtime) / 3600
    return age_hours > MAX_CACHE_AGE_HOURS


def _season_or_current(season):
    if season is None:
        return nflreadpy.get_current_season()
    return season


def load_schedules(season=None, refresh=False):
    season = _season_or_current(season)
    return load_cached("schedules", nflreadpy.load_schedules, season, refresh)


def load_player_stats(season=None, refresh=False):
    """Weekly player stats. Includes game_id, team and opponent_team.

    Note: nflverse includes one row per week with a null player_id that holds
    unattributed team penalties/safeties (no fantasy stats).
    """
    season = _season_or_current(season)
    return load_cached("player_stats", nflreadpy.load_player_stats, season, refresh)


def load_snap_counts(season=None, refresh=False):
    """Snap counts keyed by pfr_player_id + game_id. Includes `opponent`.

    Some teams (e.g. CIN) label their RBs "HB"; we rename HB -> RB so every
    team's running backs share one position. FB is left as FB.
    """
    season = _season_or_current(season)
    df = load_cached("snap_counts", nflreadpy.load_snap_counts, season, refresh)
    return df.with_columns(pl.col("position").replace("HB", "RB"))


def load_depth_charts(season=None, refresh=False):
    """Depth chart snapshots. Has a timestamp `dt` instead of a week column."""
    season = _season_or_current(season)
    return load_cached("depth_charts", nflreadpy.load_depth_charts, season, refresh)


def load_rosters_weekly(season=None, refresh=False):
    season = _season_or_current(season)
    return load_cached("rosters_weekly", nflreadpy.load_rosters_weekly, season, refresh)


def load_injuries(season=None, refresh=False):
    """Weekly injury reports: one row per player per week (gsis_id, team, week,
    report_status Out/Doubtful/Questionable or null, practice_status, injuries).

    The feed updates during the week as teams file reports; the current-season
    cache is refreshed after MAX_CACHE_AGE_HOURS like the other datasets.
    Practice: only the latest entry of the week is kept (not Wed/Thu/Fri).
    """
    season = _season_or_current(season)
    return load_cached("injuries", nflreadpy.load_injuries, season, refresh)


def load_teams(season=None, refresh=False):
    """Team names, colors and logos (nflverse teams_colors_logos), one row per
    team that plays in `season`'s schedule.

    Columns include team_abbr, team_name, team_color, team_color2, team_logo_espn,
    team_wordmark. The source also has old abbreviations (OAK, SD, STL, LAR);
    those are dropped so it joins cleanly on schedule abbreviations.
    """
    season = _season_or_current(season)
    teams = load_cached("teams", lambda _season: nflreadpy.load_teams(), season, refresh)
    return season_teams(teams, load_schedules(season))


def season_teams(teams, schedules):
    """Rows of `teams` whose team_abbr appears as home or away team in `schedules`."""
    abbrs = pl.concat([schedules["home_team"], schedules["away_team"]]).unique()
    return teams.filter(pl.col("team_abbr").is_in(abbrs.to_list())).sort("team_abbr")


def cached_at(name, season, raw_dir=RAW_DIR):
    """When data/raw/<name>_<season>.parquet was downloaded (None if missing)."""
    path = Path(raw_dir) / f"{name}_{season}.parquet"
    if not path.exists():
        return None
    return datetime.fromtimestamp(path.stat().st_mtime)


def check_opponents(df, schedules, opponent_col):
    """Return rows whose (game_id, team, opponent) doesn't match the schedule.

    An empty result means every opponent is correct.
    """
    home_view = schedules.select(
        "game_id",
        pl.col("home_team").alias("team"),
        pl.col("away_team").alias("expected_opponent"),
    )
    away_view = schedules.select(
        "game_id",
        pl.col("away_team").alias("team"),
        pl.col("home_team").alias("expected_opponent"),
    )
    expected = pl.concat([home_view, away_view])

    joined = df.join(expected, on=["game_id", "team"], how="left")
    # Null on either side counts as a mismatch (a plain != would drop it).
    mismatch = (
        (pl.col(opponent_col) != pl.col("expected_opponent"))
        | pl.col(opponent_col).is_null()
        | pl.col("expected_opponent").is_null()
    )
    return joined.filter(mismatch)


LOADERS = {
    "schedules": load_schedules,
    "player_stats": load_player_stats,
    "snap_counts": load_snap_counts,
    "depth_charts": load_depth_charts,
    "rosters_weekly": load_rosters_weekly,
    "injuries": load_injuries,
    "teams": load_teams,
}


def main():
    season = nflreadpy.get_current_season()
    print(f"Season {season}")
    for name, loader in LOADERS.items():
        df = loader(season, refresh=True)
        print(f"{name:15s} {df.height:>8,d} rows")


if __name__ == "__main__":
    main()
