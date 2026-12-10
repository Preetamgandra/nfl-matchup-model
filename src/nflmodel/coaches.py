"""Defensive play-callers by team, season and week (Phase 7).

- data/manual/coaches.csv (confirmed by Preet 2026-12-05): one row per team-season.
  `def_play_caller` = who called most games in 2023-2025; for 2026 = the current caller.
- data/manual/caller_weeks.csv: the mid-season switches written in coaches.csv `notes`,
  as week ranges (team, season, first_week, last_week, caller). Team-seasons listed there
  use these ranges; every other team-season uses `def_play_caller` for all weeks.
"""

from pathlib import Path

import polars as pl

MANUAL_DIR = Path(__file__).resolve().parents[2] / "data" / "manual"
LAST_WEEK = 22  # covers playoffs; REG filtering happens on the play data


def load_coaches(path=MANUAL_DIR / "coaches.csv"):
    return pl.read_csv(path)


def load_caller_weeks(path=MANUAL_DIR / "caller_weeks.csv"):
    return pl.read_csv(path).select("team", "season", "first_week", "last_week", "caller")


def caller_segments(coaches, caller_weeks):
    """One row per (team, season, week range) with the caller of those weeks."""
    switched = caller_weeks.select("team", "season").unique()
    whole = coaches.join(switched, on=["team", "season"], how="anti").select(
        "team", "season",
        pl.lit(1).alias("first_week"), pl.lit(LAST_WEEK).alias("last_week"),
        pl.col("def_play_caller").alias("caller"),
    )
    return pl.concat([whole, caller_weeks], how="vertical_relaxed").sort("team", "season", "first_week")


def caller_for_week(segments, team, season, week):
    """The play-caller of `team` in `season` week `week` (None if not in the file)."""
    rows = segments.filter(
        pl.col("team") == team, pl.col("season") == season,
        pl.col("first_week") <= week, pl.col("last_week") >= week,
    )
    return rows["caller"][0] if rows.height else None


def main_caller(coaches, team, season):
    """The season's main caller (coaches.csv `def_play_caller`)."""
    rows = coaches.filter(pl.col("team") == team, pl.col("season") == season)
    return rows["def_play_caller"][0] if rows.height else None


def caller_history(segments, caller, seasons):
    """Week ranges where `caller` called a defense in `seasons` (any team)."""
    return segments.filter(pl.col("caller") == caller, pl.col("season").is_in(seasons))


def history_text(history):
    """"PIT 2023, PIT 2024, HOU 2025 (wk 4-end)"."""
    parts = []
    for row in history.iter_rows(named=True):
        text = f"{row['team']} {row['season']}"
        if row["first_week"] != 1 or row["last_week"] != LAST_WEEK:
            last = "end" if row["last_week"] == LAST_WEEK else row["last_week"]
            text += f" (wk {row['first_week']}-{last})"
        parts.append(text)
    return ", ".join(parts)
