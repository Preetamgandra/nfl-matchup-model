"""Player splits vs defensive coverage types (Phase 7).

Coverage labels come from nflverse participation (2023-2025 only), joined to
play-by-play on game_id + play_id. See docs/scheme_data_notes.md.

Rules (AGENTS.md + .claude/agents/scheme-analyst.md + PLAN "Phase 7 decisions"):
- A target = REG-season pass play (no sack, not a 2-pt try) with a receiver.
- A "game vs a coverage" counts only if the player had >= 1 target vs it in that game.
- VALID coverage = >= MIN_GAMES such games (2023-2025 combined). Under that it is
  FILLED: we show the league avg for his role instead (display only, never in an edge).
- VALID splits are shrunk toward the league avg: (n*player + k*league) / (n + k), n = targets.
- League avg per role per coverage is computed per season (the mix shifts a lot by season).
- COMBO, BLOWN, COVER_9 are left out of player splits but kept in a defense's mix.

RB rushing vs box (FTN n_defense_box, 2023 through week W-1): same game / VALID / FILLED /
shrink rules with carries instead of targets; see the "rushing vs defenders in the box" section.

Run `uv run python -m nflmodel.scheme <player_id> <role>` to print one player's table.
"""

import sys

import nflreadpy
import polars as pl

from nflmodel import coaches, ingest, roles

PAST_SEASONS = [2023, 2024, 2025]
MIN_GAMES = 4
MAX_PLAYERS_ON_FIELD = 11  # FTN n_blitzers above this = bad value, treated as missing
SCHEME_ROLES = ["RB1", "RB2", "WR1", "WR2", "WR3", "TE1"]  # no QBs in the scheme edge
SHRINK_K = 30
EXCLUDED_FROM_SPLITS = ["COMBO", "BLOWN", "COVER_9"]

# Rushing vs defenders in the box (FTN n_defense_box). See docs/scheme_data_notes.md.
RUSH_ROLES = ["RB1", "RB2"]
LIGHT_BOX_MAX = 6    # <= 6 = Light
STACKED_BOX_MIN = 8  # >= 8 = Stacked, 7 = Normal
BOX_BUCKETS = ["Light", "Normal", "Stacked"]
MIN_DEFENSE_GAMES = 4  # own current-season games needed before a box mix uses them

PBP_COLUMNS = [
    "game_id", "play_id", "season", "week", "season_type", "play_type", "two_point_attempt",
    "posteam", "defteam", "sack", "receiver_player_id", "yards_gained", "pass_touchdown",
]


# ---------- loading ----------

def load_pass_plays(season):
    """REG-season pass plays (incl. sacks) of one season with their coverage label."""
    pbp = ingest.load_cached("pbp", nflreadpy.load_pbp, season).select(PBP_COLUMNS)
    part = ingest.load_cached("participation", nflreadpy.load_participation, season)
    part = part.select(
        pl.col("nflverse_game_id").alias("game_id"), "play_id",
        pl.col("defense_coverage_type").alias("coverage"),
    )
    return pass_plays(pbp, part)


def pass_plays(pbp, participation):
    """Join coverage onto pbp pass plays. `participation` has game_id, play_id, coverage."""
    plays = pbp.filter(
        pl.col("season_type") == "REG",
        pl.col("play_type") == "pass",
        pl.col("two_point_attempt") == 0,
    )
    return plays.join(participation, on=["game_id", "play_id"], how="left").select(
        "season", "week", "game_id", "play_id", "posteam", "defteam", "coverage",
        (pl.col("sack") == 0).alias("is_dropback_pass"),
        pl.col("receiver_player_id").alias("player_id"),
        pl.col("yards_gained").alias("yards"),
        pl.col("pass_touchdown").alias("td"),
    )


def load_past_plays(seasons=PAST_SEASONS):
    """Pass plays (with coverage) of every season in `seasons`."""
    return pl.concat([load_pass_plays(season) for season in seasons])


def load_past_targets(seasons=PAST_SEASONS, plays=None):
    """All targets in `seasons` with coverage + the receiver's weekly role (null = no role)."""
    if plays is None:
        plays = load_past_plays(seasons)
    weekly = pl.concat([
        roles.build_weekly_roles(season).select("game_id", "player_id", "role")
        for season in seasons
    ])
    return coverage_targets(plays, weekly)


def coverage_targets(plays, weekly_roles):
    """Targets with a split-eligible coverage label, plus the receiver's weekly role."""
    targets = plays.filter(
        pl.col("is_dropback_pass"),
        pl.col("player_id").is_not_null(),
        pl.col("coverage").is_not_null(),
        ~pl.col("coverage").is_in(EXCLUDED_FROM_SPLITS),
    )
    return targets.join(weekly_roles, on=["game_id", "player_id"], how="left")


# ---------- league + player splits ----------

def _split_stats():
    return [
        pl.len().alias("targets"),
        pl.col("yards").sum().alias("yards"),
        pl.col("td").sum().alias("tds"),
    ]


def league_by_role(targets, key="coverage"):
    """League yds/target and TD rate per season, role, `key` (role-holders only).
    `key` = "coverage" for targets, "box" for carries (then read "target" as "carry")."""
    league = targets.filter(pl.col("role").is_not_null()).group_by(
        "season", "role", key).agg(_split_stats())
    return league.with_columns(
        (pl.col("yards") / pl.col("targets")).alias("league_ypt"),
        (pl.col("tds") / pl.col("targets")).alias("league_td_rate"),
    ).select("season", "role", key, "league_ypt", "league_td_rate")


def league_reference(league, role, season_weights, key="coverage"):
    """League avg for `role` per coverage, mixing seasons by `season_weights`
    (dict season -> weight, e.g. the player's targets per season)."""
    weights = pl.DataFrame(
        {"season": list(season_weights), "weight": [float(w) for w in season_weights.values()]},
        schema={"season": league.schema["season"], "weight": pl.Float64},
    )
    rows = league.filter(pl.col("role") == role).join(weights, on="season")
    return rows.group_by(key).agg(
        ((pl.col("league_ypt") * pl.col("weight")).sum() / pl.col("weight").sum()).alias("league_ypt"),
        ((pl.col("league_td_rate") * pl.col("weight")).sum() / pl.col("weight").sum())
        .alias("league_td_rate"),
    )


def player_coverage_splits(targets, league, player_id, role, k=SHRINK_K, min_games=MIN_GAMES,
                           key="coverage"):
    """One row per coverage for one player, compared with the league avg for `role`.

    The league reference mixes seasons by the player's targets per season (so a
    player who only played 2025 is compared with 2025's league); a player with no
    targets (rookie) gets an equal mix of the seasons.
    Columns: coverage, games, targets, ypt, td_rate (raw), league_ypt, league_td_rate,
    valid, status ("VALID" / "FILLED – n games"), shown_ypt, shown_td_rate
    (shrunk if VALID, league avg if FILLED).
    """
    mine = targets.filter(pl.col("player_id") == player_id)
    per_season = mine.group_by("season").len()
    season_weights = dict(zip(per_season["season"], per_season["len"]))
    if not season_weights:
        season_weights = {season: 1 for season in league["season"].unique()}
    reference = league_reference(league, role, season_weights, key)

    # Every row here is a target, so each game in the group had >= 1 target vs that coverage.
    splits = mine.group_by(key).agg(
        pl.col("game_id").n_unique().alias("games"), *_split_stats())
    table = reference.join(splits, on=key, how="full", coalesce=True)
    table = table.with_columns(pl.col("games", "targets", "yards", "tds").fill_null(0))

    n = pl.col("targets")
    valid = pl.col("games") >= min_games
    ypt = pl.col("yards") / n
    td_rate = pl.col("tds") / n
    shrunk_ypt = (pl.col("yards") + k * pl.col("league_ypt")) / (n + k)
    shrunk_td = (pl.col("tds") + k * pl.col("league_td_rate")) / (n + k)
    status = pl.when(valid).then(pl.lit("VALID")).otherwise(
        pl.concat_str(pl.lit("FILLED – "), pl.col("games").cast(pl.String), pl.lit(" games")))
    table = table.with_columns(
        pl.when(n > 0).then(ypt).alias("ypt"),
        pl.when(n > 0).then(td_rate).alias("td_rate"),
        valid.alias("valid"),
        status.alias("status"),
        pl.when(valid).then(shrunk_ypt).otherwise(pl.col("league_ypt")).alias("shown_ypt"),
        pl.when(valid).then(shrunk_td).otherwise(pl.col("league_td_rate")).alias("shown_td_rate"),
    )
    return table.select(
        key, "games", "targets", "ypt", "td_rate", "league_ypt", "league_td_rate",
        "valid", "status", "shown_ypt", "shown_td_rate",
    ).sort("targets", key, descending=[True, False])


def player_label(splits, rookie_year=None, current_season=None, count="targets"):
    """"ROOKIE", "LIMITED DATA", or None (has >= 1 VALID coverage).

    ROOKIE = no 2023-2025 targets and rookie_year is this season. A veteran with no
    2023-2025 targets is LIMITED DATA (he is not valid vs any coverage).
    """
    if splits["valid"].any():
        return None
    if current_season is None:
        current_season = nflreadpy.get_current_season()
    if splits[count].sum() == 0 and rookie_year == current_season:
        return "ROOKIE"
    return "LIMITED DATA"


# ---------- defense coverage mix ----------

def coverage_mix(plays, team, season, first_week=None, last_week=None, key="coverage"):
    """Share of `team`'s defensive pass plays (incl. sacks) by coverage label.

    Keeps every label (COMBO/BLOWN/COVER_9 too), so "% of mix covered" stays honest.
    Plays with no label are dropped. Optional week range is inclusive.
    """
    rows = plays.filter(
        pl.col("defteam") == team, pl.col("season") == season, pl.col(key).is_not_null())
    if first_week is not None:
        rows = rows.filter(pl.col("week") >= first_week)
    if last_week is not None:
        rows = rows.filter(pl.col("week") <= last_week)
    mix = rows.group_by(key).agg(pl.len().alias("plays"))
    return mix.with_columns((pl.col("plays") / pl.col("plays").sum()).alias("share")).sort(
        "share", descending=True)



def pooled_mix(plays, history, key="coverage"):
    """Coverage (or box) mix pooled over every (team, season, week range) row of `history`."""
    parts = [
        coverage_mix(plays, row["team"], row["season"], row["first_week"], row["last_week"], key)
        for row in history.iter_rows(named=True)
    ]
    parts = [part for part in parts if part.height]
    if not parts:
        return pl.DataFrame(schema={key: pl.String, "plays": pl.UInt32, "share": pl.Float64})
    mix = pl.concat(parts).group_by(key).agg(pl.col("plays").sum())
    return mix.with_columns((pl.col("plays") / pl.col("plays").sum()).alias("share")).sort(
        "share", descending=True)


# ---------- current-season pass rush (2026) ----------

def pass_rush_rates(pbp, ftn, team, through_week):
    """Blitz % (FTN) and "sacks + QB hits" % (pbp) on `team`'s defensive REG dropbacks,
    weeks 1..through_week of the season in `pbp`/`ftn` (both are one season).

    FTN rows with n_blitzers > 11 are bad values: those plays leave the blitz rate.
    """
    dropbacks = pbp.filter(
        pl.col("season_type") == "REG", pl.col("defteam") == team,
        pl.col("week") <= through_week, pl.col("qb_dropback") == 1,
        pl.col("two_point_attempt") == 0,  # same as the player splits
    ).select("game_id", "play_id", "sack", "qb_hit")
    charted = ftn.filter(
        pl.col("week") <= through_week, pl.col("n_blitzers") <= MAX_PLAYERS_ON_FIELD,
    ).select(
        pl.col("nflverse_game_id").alias("game_id"),
        pl.col("nflverse_play_id").cast(pl.Float64).alias("play_id"),
        "n_blitzers",
    )
    blitz = dropbacks.join(charted, on=["game_id", "play_id"], how="inner")
    rates = {"dropbacks": dropbacks.height, "blitz_pct": None, "sacks_hits_pct": None}
    if dropbacks.height:
        hit = (pl.col("sack") == 1) | (pl.col("qb_hit") == 1)
        rates["sacks_hits_pct"] = dropbacks.filter(hit).height / dropbacks.height
    if blitz.height:
        rates["blitz_pct"] = blitz.filter(pl.col("n_blitzers") > 0).height / blitz.height
    return rates


# ---------- defense profile + scheme edge ----------

def defense_profile(team, season, week, plays, segments, coach_table, pbp, ftn):
    """Expected coverage mix of `team`'s defense in `season` week `week`.

    Caller = the week's play-caller (caller_weeks ranges, so a mid-season switch
    is followed). Mix = his 2023-2025 defenses pooled (any team, only the weeks he
    called). No history -> the team's previous-season mix, flagged.
    Blitz % / sacks + QB hits % = this team's current season, weeks before `week`.
    """
    caller = coaches.caller_for_week(segments, team, season, week)
    previous = coaches.main_caller(coach_table, team, season - 1)
    history = coaches.caller_history(segments, caller, PAST_SEASONS)
    mix = pooled_mix(plays, history)
    flags = []
    if caller != previous:
        flags.append("NEW DEF COACH")
    if mix.height:
        source = f"{caller}'s defenses: {coaches.history_text(history)}"
    else:
        flags.append("NEW COACH – NO HISTORY")
        mix = coverage_mix(plays, team, season - 1)
        source = (f"{team} {season - 1} team mix ({caller} has no "
                  f"{PAST_SEASONS[0]}-{PAST_SEASONS[-1]} play-calling history)")
    profile = {
        "team": team, "caller": caller, "previous_caller": previous, "flags": flags,
        "source": source, "mix": mix, "through_week": week - 1,
    }
    profile.update(pass_rush_rates(pbp, ftn, team, week - 1))
    return profile


def mix_weighted_edge(splits, mix, key, player_col, league_col):
    """(player, league, edge, mix_covered) weighted by the defense's mix over the
    player's VALID rows only (FILLED never used). None if no VALID row is in the mix."""
    valid = splits.filter(pl.col("valid")).select(key, player_col, league_col)
    used = mix.select(key, "share").join(valid, on=key, how="inner")
    covered = used["share"].sum()
    if used.height == 0 or covered == 0:
        return None
    player = (used["share"] * used[player_col]).sum() / covered
    league = (used["share"] * used[league_col]).sum() / covered
    return player, league, player / league - 1, covered


def scheme_edge(splits, mix):
    """Yds/target edge vs the role's league avg, both weighted by the defense's mix
    over the player's VALID coverages only (FILLED never used).

    Returns None if no VALID coverage is in the mix; else player_ypt, league_ypt,
    edge (player / league - 1) and mix_covered (share of the defense's mix used).
    """
    result = mix_weighted_edge(splits, mix, "coverage", "shown_ypt", "league_ypt")
    if result is None:
        return None
    player, league, edge, covered = result
    return {"player_ypt": player, "league_ypt": league, "edge": edge, "mix_covered": covered}


def holder_edges(holders, offense, defense, mix, targets, league, rookie_years, current_season):
    """(edge rows, {player_id: splits table}) for one offense's projected RB/WR/TE holders."""
    rows = []
    split_tables = {}
    if holders.height == 0:
        return rows, split_tables
    for holder in holders.filter(pl.col("role").is_in(SCHEME_ROLES)).iter_rows(named=True):
        splits = player_coverage_splits(targets, league, holder["player_id"], holder["role"])
        label = player_label(splits, rookie_years.get(holder["player_id"]), current_season)
        edge = None if label else scheme_edge(splits, mix)
        rows.append({
            "team": offense, "opponent": defense, "role": holder["role"],
            "player_id": holder["player_id"], "player": holder["player_name"], "label": label,
            "edge": edge["edge"] if edge else None,
            "player_ypt": edge["player_ypt"] if edge else None,
            "league_ypt": edge["league_ypt"] if edge else None,
            "mix_covered": edge["mix_covered"] if edge else None,
            "past_targets": int(splits["targets"].sum()),
        })
        split_tables[holder["player_id"]] = splits
    return rows, split_tables


# ---------- rushing vs defenders in the box ----------

def box_bucket(box):
    """Polars expr: n_defense_box -> "Light" / "Normal" / "Stacked"."""
    return (pl.when(box <= LIGHT_BOX_MAX).then(pl.lit("Light"))
            .when(box >= STACKED_BOX_MIN).then(pl.lit("Stacked"))
            .otherwise(pl.lit("Normal")))


def rush_plays(pbp, ftn):
    """REG designed runs with a box count (FTN). Scrambles (dropbacks), QB sneaks,
    2-pt tries and box values outside 1-11 (0 = not charted) are left out."""
    runs = pbp.filter(
        pl.col("season_type") == "REG", pl.col("play_type") == "run",
        pl.col("two_point_attempt") == 0, pl.col("qb_scramble") == 0,
    )
    box = ftn.select(
        pl.col("nflverse_game_id").alias("game_id"),
        pl.col("nflverse_play_id").cast(pl.Float64).alias("play_id"),
        "n_defense_box", "is_qb_sneak",
    )
    rows = runs.join(box, on=["game_id", "play_id"], how="inner").filter(
        pl.col("n_defense_box").is_between(1, MAX_PLAYERS_ON_FIELD),
        ~pl.col("is_qb_sneak").fill_null(False),
    )
    return rows.select(
        "season", "week", "game_id", "play_id", "posteam", "defteam",
        pl.col("rusher_player_id").alias("player_id"),
        box_bucket(pl.col("n_defense_box")).alias("box"),
        pl.col("yards_gained").alias("yards"),
        pl.col("rush_touchdown").alias("td"),
    )


def load_rush_plays(season):
    pbp = ingest.load_cached("pbp", nflreadpy.load_pbp, season)
    ftn = ingest.load_cached("ftn_charting", nflreadpy.load_ftn_charting, season)
    return rush_plays(pbp, ftn)


def plays_before(plays, season, week):
    """Rows of earlier seasons + `season` weeks < `week` (no leakage of week W or later)."""
    return plays.filter(
        (pl.col("season") < season) | ((pl.col("season") == season) & (pl.col("week") < week)))


def rush_carries(plays, weekly_roles):
    """Carries with the rusher's weekly role (null = no ranked role that game)."""
    return plays.filter(pl.col("player_id").is_not_null()).join(
        weekly_roles, on=["game_id", "player_id"], how="left")


RUSH_RENAME = {"targets": "carries", "ypt": "ypc", "league_ypt": "league_ypc",
               "shown_ypt": "shown_ypc"}


def rush_league_by_role(carries):
    """League yds/carry per season and box with RB1 + RB2 pooled (RB2 alone is too thin:
    e.g. ~250 Stacked carries a season, which inverted Stacked vs Normal). Returned once
    per rush role so lookups by "RB1"/"RB2" keep working."""
    pooled = league_by_role(
        carries.with_columns(pl.when(pl.col("role").is_in(RUSH_ROLES)).then(pl.lit("RB"))
                             .otherwise(pl.col("role")).alias("role")), key="box")
    pooled = pooled.filter(pl.col("role") == "RB")
    return pl.concat([pooled.with_columns(pl.lit(role).alias("role")) for role in RUSH_ROLES])


def week_ranges_text(weeks):
    """[1, 2, 3, 5, 6] -> "1-3, 5-6" (so a skipped week isn't hidden by min-max)."""
    weeks = sorted(set(weeks))
    parts = []
    start = prev = weeks[0]
    for week in weeks[1:] + [None]:
        if week is not None and week == prev + 1:
            prev = week
            continue
        parts.append(f"{start}" if start == prev else f"{start}-{prev}")
        if week is not None:
            start = prev = week
    return ", ".join(parts)


def player_rush_splits(carries, league, player_id, role, k=SHRINK_K, min_games=MIN_GAMES):
    """One row per box bucket (Light/Normal/Stacked): games (with >= 1 carry vs it),
    carries, ypc, td_rate, league_ypc, valid, status, shown_ypc (shrunk with k carries
    if VALID, role league avg if FILLED). `league` = league_by_role(carries, key="box")."""
    table = player_coverage_splits(carries, league, player_id, role, k, min_games, key="box")
    order = pl.col("box").replace_strict(BOX_BUCKETS, list(range(len(BOX_BUCKETS))))
    return table.rename(RUSH_RENAME).sort(order)


def rush_edge(splits, mix):
    """Yds/carry edge vs the role's league avg, weighted by the defense's box mix over
    the player's VALID buckets only. None if no VALID bucket is in the mix."""
    result = mix_weighted_edge(splits, mix, "box", "shown_ypc", "league_ypc")
    if result is None:
        return None
    player, league, edge, covered = result
    return {"player_ypc": player, "league_ypc": league, "edge": edge, "mix_covered": covered}


def box_profile(team, season, week, plays, segments, coach_table):
    """Box mix of `team`'s defense vs runs for a `season` week-`week` game.

    Own plays = this season's weeks < `week` that the week's play-caller called (a
    mid-season switch drops the previous caller's weeks). >= MIN_DEFENSE_GAMES such games
    -> those plays. Else the caller's 2023-2025 defenses (same as coverage); no history ->
    the team's previous season. `plays` = rush_plays rows (any seasons).
    """
    caller = coaches.caller_for_week(segments, team, season, week)
    ranges = segments.filter(pl.col("team") == team, pl.col("season") == season,
                             pl.col("caller") == caller)
    in_his_weeks = pl.lit(False)
    for row in ranges.iter_rows(named=True):
        in_his_weeks = in_his_weeks | pl.col("week").is_between(row["first_week"], row["last_week"])
    own = plays.filter(pl.col("defteam") == team, pl.col("season") == season,
                       pl.col("week") < week, in_his_weeks)
    games = own["game_id"].n_unique()
    if games >= MIN_DEFENSE_GAMES:
        weeks = week_ranges_text(own["week"].to_list())
        return {"box_mix": coverage_mix(own, team, season, key="box"), "box_games": games,
                "box_source": f"{team} {season} run plays under {caller}, weeks {weeks} "
                              f"({games} games)"}
    history = coaches.caller_history(segments, caller, PAST_SEASONS)
    mix = pooled_mix(plays, history, key="box")
    note = f"only {games} {season} games under him so far"
    if mix.height:
        source = f"{caller}'s defenses: {coaches.history_text(history)} ({note})"
    else:
        mix = coverage_mix(plays, team, season - 1, key="box")
        source = (f"{team} {season - 1} team mix ({note}; {caller} has no "
                  f"{PAST_SEASONS[0]}-{PAST_SEASONS[-1]} play-calling history)")
    return {"box_mix": mix, "box_games": games, "box_source": source}


RUSH_EDGE_SCHEMA = {
    "team": pl.String, "opponent": pl.String, "role": pl.String, "player_id": pl.String,
    "player": pl.String, "label": pl.String, "edge": pl.Float64, "player_ypc": pl.Float64,
    "league_ypc": pl.Float64, "mix_covered": pl.Float64, "carries": pl.Int64,
}


def holder_rush_edges(holders, offense, defense, mix, carries, league, rookie_years,
                      current_season):
    """(rush edge rows, {player_id: rush splits}) for one offense's RB1/RB2 holders."""
    rows = []
    split_tables = {}
    if holders.height == 0:
        return rows, split_tables
    for holder in holders.filter(pl.col("role").is_in(RUSH_ROLES)).iter_rows(named=True):
        splits = player_rush_splits(carries, league, holder["player_id"], holder["role"])
        label = player_label(splits, rookie_years.get(holder["player_id"]), current_season,
                             count="carries")
        edge = None if label else rush_edge(splits, mix)
        rows.append({
            "team": offense, "opponent": defense, "role": holder["role"],
            "player_id": holder["player_id"], "player": holder["player_name"], "label": label,
            "edge": edge["edge"] if edge else None,
            "player_ypc": edge["player_ypc"] if edge else None,
            "league_ypc": edge["league_ypc"] if edge else None,
            "mix_covered": edge["mix_covered"] if edge else None,
            "carries": int(splits["carries"].sum()),
        })
        split_tables[holder["player_id"]] = splits
    return rows, split_tables


EDGE_SCHEMA = {
    "team": pl.String, "opponent": pl.String, "role": pl.String, "player_id": pl.String,
    "player": pl.String, "label": pl.String, "edge": pl.Float64, "player_ypt": pl.Float64,
    "league_ypt": pl.Float64, "mix_covered": pl.Float64, "past_targets": pl.Int64,
}


def game_scheme(game, holders_by_team, data):
    """Scheme section for one game. `data` = load_scheme_data(season).

    Returns {"defenses": {team: profile}, "edges": df, "splits": {player_id: df},
    "rush_edges": df, "rush_splits": {player_id: df}}. A profile also has box_mix,
    box_source, box_games. Only weeks before the game's week of the current season are
    used (pass rush, box mix, carries); coverage data is 2023-2025 only.
    """
    away, home = game["away_team"], game["home_team"]
    defenses = {}
    for team in [away, home]:
        defenses[team] = defense_profile(team, game["season"], game["week"], data["plays"],
                                         data["segments"], data["coaches"], data["pbp"],
                                         data["ftn"])
        defenses[team].update(box_profile(team, game["season"], game["week"],
                                          data["rush_plays"], data["segments"], data["coaches"]))
    carries = plays_before(data["carries"], game["season"], game["week"])
    rush_league = rush_league_by_role(carries)
    rows = []
    split_tables = {}
    rush_rows = []
    rush_tables = {}
    for offense, opponent in [(away, home), (home, away)]:
        holders = holders_by_team.get(offense, pl.DataFrame())
        team_rows, team_splits = holder_edges(
            holders, offense, opponent, defenses[opponent]["mix"], data["targets"],
            data["league"], data["rookie_years"], game["season"])
        rows += team_rows
        split_tables.update(team_splits)
        team_rows, team_splits = holder_rush_edges(
            holders, offense, opponent, defenses[opponent]["box_mix"], carries, rush_league,
            data["rookie_years"], game["season"])
        rush_rows += team_rows
        rush_tables.update(team_splits)
    return {"defenses": defenses, "edges": pl.DataFrame(rows, schema=EDGE_SCHEMA),
            "splits": split_tables,
            "rush_edges": pl.DataFrame(rush_rows, schema=RUSH_EDGE_SCHEMA),
            "rush_splits": rush_tables}


def load_scheme_data(season):
    """Everything game_scheme needs for a `season` game (season must be after 2025)."""
    # A 2025-or-earlier game would see its own season's coverage data (leakage).
    if season <= PAST_SEASONS[-1]:
        raise ValueError(f"scheme data is only for seasons after {PAST_SEASONS[-1]}")
    plays = load_past_plays()
    weekly = pl.concat([
        roles.build_weekly_roles(year).select("game_id", "player_id", "role")
        for year in PAST_SEASONS + [season]
    ])
    targets = coverage_targets(plays, weekly)
    # Box counts: FTN 2023-2025 + this season (game_scheme cuts this season at week W-1).
    rush = pl.concat([load_rush_plays(year) for year in PAST_SEASONS + [season]])
    rosters = ingest.load_rosters_weekly(season)
    rookies = rosters.select("gsis_id", "rookie_year").drop_nulls("gsis_id").unique("gsis_id")
    return {
        "plays": plays,
        "targets": targets,
        "league": league_by_role(targets),
        "segments": coaches.caller_segments(coaches.load_coaches(), coaches.load_caller_weeks()),
        "coaches": coaches.load_coaches(),
        "pbp": ingest.load_cached("pbp", nflreadpy.load_pbp, season),
        "ftn": ingest.load_cached("ftn_charting", nflreadpy.load_ftn_charting, season),
        "rush_plays": rush,
        "carries": rush_carries(rush, weekly),
        "rookie_years": dict(zip(rookies["gsis_id"], rookies["rookie_year"])),
    }

if __name__ == "__main__":
    player_id, role = sys.argv[1], sys.argv[2]
    all_targets = load_past_targets()
    table = player_coverage_splits(all_targets, league_by_role(all_targets), player_id, role)
    with pl.Config(tbl_rows=20, tbl_cols=20, float_precision=3):
        print(table)
