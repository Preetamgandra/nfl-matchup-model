"""Assign weekly roles (RB1/RB2, WR1/WR2/WR3, TE1) per team per game.

Rules (see AGENTS.md):
- Eligible: RB/WR/TE (snap_counts position) with offense_snaps > 0. FB is not an RB.
- RBs are ranked by offense_pct; WRs and TEs by targets (0 if no targets).
- Ties -> depth chart rank (latest snapshot strictly before kickoff),
  then offense_pct, then pfr_player_id so the result is always the same.
- Regular season only.

Run `uv run python -m nflmodel.roles` to build and cache both tables.
"""

from pathlib import Path

import nflreadpy
import polars as pl

from nflmodel import ingest

PROCESSED_DIR = Path(__file__).resolve().parents[2] / "data" / "processed"

# How many role slots each position gets.
ROLE_SLOTS = {"RB": 2, "WR": 3, "TE": 1}

# Highest role first. Used to break ties in the season role.
ROLE_ORDER = ["RB1", "RB2", "WR1", "WR2", "WR3", "TE1"]

# Sort keys used for ranking, in order. True = descending.
RANK_KEYS = [
    ("primary_metric", True),
    ("depth_rank", False),
    ("offense_pct", True),
    ("pfr_player_id", False),
]


def kickoff_utc(schedules):
    """Return game_id + kickoff time in UTC. gameday/gametime are US Eastern."""
    local_text = pl.concat_str([pl.col("gameday"), pl.col("gametime")], separator=" ")
    kickoff = (
        local_text.str.to_datetime("%Y-%m-%d %H:%M")
        .dt.replace_time_zone("America/New_York")
        .dt.convert_time_zone("UTC")
    )
    return schedules.select("game_id", kickoff.alias("kickoff_utc"))


def pregame_depth_ranks(depth_charts, games):
    """Depth chart rank per (game_id, team, gsis_id, position).

    `games` has game_id, team, kickoff_utc. For each team-game we use the latest
    snapshot strictly before kickoff, so no later (future) chart leaks in.
    """
    charts = depth_charts.filter(
        pl.col("pos_abb").is_in(list(ROLE_SLOTS)),
        pl.col("gsis_id").is_not_null(),
    ).with_columns(
        pl.col("dt")
        .str.to_datetime("%Y-%m-%dT%H:%M:%SZ")
        .dt.replace_time_zone("UTC")
        .alias("snapshot_utc")
    )

    # Pick the snapshot time for each team-game.
    snapshots = charts.select("team", "snapshot_utc").unique().sort("snapshot_utc")
    games_with_snapshot = games.sort("kickoff_utc").join_asof(
        snapshots,
        left_on="kickoff_utc",
        right_on="snapshot_utc",
        by="team",
        strategy="backward",
        allow_exact_matches=False,  # strictly before kickoff
        check_sortedness=False,  # sorted above; polars cannot verify with `by`
    )

    ranks = games_with_snapshot.join(charts, on=["team", "snapshot_utc"], how="inner")
    # A player can appear twice in one snapshot; keep his best rank.
    return ranks.group_by("game_id", "team", "gsis_id", pl.col("pos_abb").alias("position")).agg(
        pl.col("pos_rank").min().alias("depth_rank")
    )


def weekly_depth_ranks(depth_charts, games):
    """Depth rank from the pre-2025 nflverse format (one chart per week,
    `club_code`, `depth_team` = "1"/"2"/"3", no `dt` timestamp).

    `games` has game_id, team, week. The week-W chart is the one published for
    that week's game. Same output columns as pregame_depth_ranks.
    """
    charts = depth_charts.filter(
        pl.col("game_type") == "REG",
        pl.col("formation") == "Offense",
        pl.col("position").is_in(list(ROLE_SLOTS)),
        pl.col("gsis_id").is_not_null(),
    ).select(
        "week", pl.col("club_code").alias("team"), "gsis_id", "position",
        pl.col("depth_team").cast(pl.Int64).alias("depth_rank"),
    )
    ranks = games.join(charts, on=["team", "week"], how="inner")
    return ranks.group_by("game_id", "team", "gsis_id", "position").agg(
        pl.col("depth_rank").min()
    )


# Hand-checked pfr -> gsis ids the roster and name matching can't find
# (e.g. snap_counts says "Nathan Carter", player_stats says "Nate Carter").
MANUAL_ID_FIXES = {
    "CartNa00": "00-0040547",  # Nate Carter, KC RB
}


def eligible_players(snap_counts, player_stats, rosters_weekly):
    """One row per (game_id, player) who played offense at RB/WR/TE.

    snap_counts uses PFR ids; we add the gsis `player_id` from rosters_weekly
    (pfr_id -> gsis_id). If that fails, we match the exact name on the same
    team that week (roster first, then player_stats). Anyone still unmatched
    is kept with a null player_id. Missing targets mean 0 targets.
    """
    snaps = snap_counts.filter(
        pl.col("game_type") == "REG",
        pl.col("position").is_in(list(ROLE_SLOTS)),
        pl.col("offense_snaps") > 0,
    ).select(
        "season", "week", "game_id", "team", "opponent", "pfr_player_id",
        pl.col("player").alias("player_name"), "position", "offense_snaps", "offense_pct",
    )

    id_map = (
        rosters_weekly.filter(pl.col("pfr_id").is_not_null(), pl.col("gsis_id").is_not_null())
        .select(pl.col("pfr_id").alias("pfr_player_id"), pl.col("gsis_id").alias("player_id"))
        .unique()
    )
    snaps = snaps.join(id_map, on="pfr_player_id", how="left")
    manual_ids = pl.col("pfr_player_id").replace_strict(MANUAL_ID_FIXES, default=None)
    snaps = snaps.with_columns(pl.coalesce("player_id", manual_ids).alias("player_id"))

    roster_names = rosters_weekly.select(
        "week", "team", pl.col("full_name").alias("player_name"), "gsis_id"
    )
    snaps = _fill_ids_by_name(snaps, roster_names, ["week", "team"])

    stats = player_stats.filter(
        pl.col("season_type") == "REG", pl.col("player_id").is_not_null()
    ).select("game_id", "team", "player_id", "player_display_name", "targets", "target_share")

    stats_names = stats.select(
        "game_id", "team", pl.col("player_display_name").alias("player_name"),
        pl.col("player_id").alias("gsis_id"),
    )
    snaps = _fill_ids_by_name(snaps, stats_names, ["game_id", "team"])

    joined = snaps.join(
        stats.drop("player_display_name"), on=["game_id", "team", "player_id"], how="left"
    )
    return joined.with_columns(
        pl.col("targets").fill_null(0),
        pl.col("target_share").fill_null(0.0),
    )


def _fill_ids_by_name(snaps, names, keys):
    """Fill null player_id by exact name match within `keys` (e.g. week + team).

    `names` has keys + player_name + gsis_id. Names that appear twice in one
    group are skipped so we never guess between two players.
    """
    names = names.filter(pl.col("gsis_id").is_not_null()).unique()
    names = names.filter(pl.col("player_name").is_unique().over(keys))
    snaps = snaps.join(names, on=keys + ["player_name"], how="left")
    snaps = snaps.with_columns(pl.coalesce("player_id", "gsis_id").alias("player_id"))
    return snaps.drop("gsis_id")


def rank_roles(players):
    """Rank eligible players and keep the role-holders.

    `players` needs: game_id, team, position, offense_pct, targets,
    depth_rank (may be null), pfr_player_id. Adds `role` and `tiebreak`
    (which key separated this player from the next one at his position;
    null when the primary metric alone decided it).
    """
    primary = (
        pl.when(pl.col("position") == "RB")
        .then(pl.col("offense_pct"))
        .otherwise(pl.col("targets").cast(pl.Float64))
    )
    df = players.with_columns(primary.alias("primary_metric"))

    sort_columns = ["game_id", "team", "position"] + [key for key, _ in RANK_KEYS]
    descending = [False, False, False] + [desc for _, desc in RANK_KEYS]
    df = df.sort(sort_columns, descending=descending, nulls_last=True)

    group = ["game_id", "team", "position"]
    df = df.with_columns(pl.int_range(1, pl.len() + 1).over(group).alias("rank"))

    # Which key decided this player vs. the next one down?
    # We build the label from the last tiebreak key back to the first, so the
    # earliest key that differs from the next player's value wins. Example:
    # same targets, different depth_rank -> "depth_rank".
    tiebreak = pl.lit(None, dtype=pl.String)
    for key, _ in reversed(RANK_KEYS[1:]):
        next_value = pl.col(key).shift(-1).over(group)
        tiebreak = pl.when(pl.col(key).eq_missing(next_value)).then(tiebreak).otherwise(pl.lit(key))
    same_primary = pl.col("primary_metric") == pl.col("primary_metric").shift(-1).over(group)
    df = df.with_columns(
        pl.when(same_primary).then(tiebreak).otherwise(None).alias("tiebreak")
    )

    slots = pl.col("position").replace_strict(ROLE_SLOTS, return_dtype=pl.Int64)
    df = df.filter(pl.col("rank") <= slots)
    df = df.with_columns(
        pl.concat_str([pl.col("position"), pl.col("rank").cast(pl.String)]).alias("role")
    )
    return df.drop("primary_metric", "rank")


def season_roles(weekly_roles):
    """One row per (season, team, player): the role held most often.

    Ties in the count go to the higher role (RB1 beats RB2).
    Keyed on pfr_player_id because a few players have no gsis id.
    """
    player_keys = ["season", "team", "pfr_player_id"]
    counts = weekly_roles.group_by(player_keys + ["role"]).agg(
        pl.len().alias("games_in_role"),
        pl.col("player_id").first(),
        pl.col("player_name").first(),
        pl.col("position").first(),
    )
    counts = counts.with_columns(
        pl.col("role").replace_strict(ROLE_ORDER, list(range(len(ROLE_ORDER)))).alias("role_order"),
        pl.col("games_in_role").sum().over(player_keys).alias("games_with_any_role"),
    )
    counts = counts.sort(
        player_keys + ["games_in_role", "role_order"],
        descending=[False, False, False, True, False],
    )
    best = counts.group_by(player_keys, maintain_order=True).first()
    return best.rename({"role": "season_role"}).drop("role_order")


WEEKLY_COLUMNS = [
    "season", "week", "game_id", "team", "opponent", "player_id", "pfr_player_id",
    "player_name", "position", "role", "offense_pct", "offense_snaps", "targets",
    "target_share", "depth_rank", "tiebreak",
]


def build_weekly_roles(season=None):
    """Weekly roles for a season, saved to data/processed/roles_weekly_<season>.parquet.

    Always rebuilt from the raw cache (takes well under a second), so it can
    never fall behind the raw data when a new week arrives.
    """
    if season is None:
        season = nflreadpy.get_current_season()
    path = PROCESSED_DIR / f"roles_weekly_{season}.parquet"

    schedules = ingest.load_schedules(season)
    snaps = ingest.load_snap_counts(season)
    players = eligible_players(
        snaps, ingest.load_player_stats(season), ingest.load_rosters_weekly(season)
    )

    games = players.select("game_id", "team", "week").unique().join(
        kickoff_utc(schedules), on="game_id")
    depth_charts = ingest.load_depth_charts(season)
    if "dt" in depth_charts.columns:
        depth = pregame_depth_ranks(depth_charts, games)
    else:  # seasons before 2025 use the old weekly format
        depth = weekly_depth_ranks(depth_charts, games)
    players = players.join(depth, left_on=["game_id", "team", "player_id", "position"],
                           right_on=["game_id", "team", "gsis_id", "position"], how="left")

    weekly = rank_roles(players).select(WEEKLY_COLUMNS).sort("week", "game_id", "team", "role")
    path.parent.mkdir(parents=True, exist_ok=True)
    weekly.write_parquet(path)
    return weekly


def build_season_roles(season=None):
    """Season roles, saved to data/processed/roles_season_<season>.parquet."""
    if season is None:
        season = nflreadpy.get_current_season()
    path = PROCESSED_DIR / f"roles_season_{season}.parquet"

    seasonal = season_roles(build_weekly_roles(season)).sort("team", "season_role")
    path.parent.mkdir(parents=True, exist_ok=True)
    seasonal.write_parquet(path)
    return seasonal


if __name__ == "__main__":
    seasonal = build_season_roles()  # also rebuilds the weekly table
    weekly = pl.read_parquet(PROCESSED_DIR / f"roles_weekly_{seasonal['season'][0]}.parquet")
    print(f"weekly roles: {weekly.height} rows, season roles: {seasonal.height} rows")
