"""One matchup report per game: data first (`Report`), then text (`render_text`).

    uv run python -m nflmodel.report --game "BUF@KC"            # current week
    uv run python -m nflmodel.report --game "BUF@KC" --week 13
    uv run python -m nflmodel.report --game-id 2026_08_BUF_KC

Leakage rule: a week-W report only uses weeks 1..W-1 of the game's season
(matchups, defense ranks, primetime splits, projections, grades, defense last 5). Weather for a past game is that
game's recorded weather, which is the game's own condition, not a stat.

The Streamlit app renders the same `Report` (see app/streamlit_app.py).
"""

import argparse
import sys
from dataclasses import dataclass, field
from datetime import datetime

import nflreadpy
import polars as pl
import requests

from nflmodel import (backtest, defense, grades, ingest, injuries, matchups, primetime, projection,
                      scheme, weather)

# Note thresholds.
EDGE_PCT = 0.15  # defense allows >= +15% / <= -15% of the role's main stat vs league avg
PRIMETIME_DIFF_PCT = 0.20  # primetime vs normal main stat differs by >= 20%
MAX_EDGE_NOTES = 3  # per direction (favorable / unfavorable)
MAX_PRIMETIME_NOTES = 3  # biggest |diff| first
NO_NOTES = ("No role matchup is 15% or more off the league average on its main stat "
            "(QB pass yds, RB rush yds, WR/TE rec yds).")
IN_ROLE_SHARE = 0.5  # fewer than half his games in this role -> say "covers all roles"

POSITION_GROUPS = {"QB": ["QB1"], "RB": ["RB1", "RB2"], "WR": ["WR1", "WR2", "WR3"], "TE": ["TE1"]}

# The stats the app leads with, per position.
KEY_STATS = {
    "QB": ["passing_yards", "passing_tds", "rushing_yards"],
    "RB": ["rushing_yards", "carries", "receptions", "receiving_yards"],
    "WR": ["receptions", "receiving_yards", "targets"],
    "TE": ["receptions", "receiving_yards", "targets"],
}
# The one stat notes, primetime splits and grades are about, per position.
MAIN_STAT = grades.MAIN_STAT
main_stat_expr = grades.main_stat_expr  # "WR2" row -> receiving_yards


def role_group(role):
    """"WR2" -> "WR", "QB1" -> "QB" (a plain position like "TE" stays as is)."""
    return role.rstrip("0123456789")



STAT_LABELS = {
    "attempts": "pass att",
    "passing_yards": "pass yds (gross)",
    "passing_tds": "pass TDs",
    "carries": "carries",
    "rushing_yards": "rush yds",
    "targets": "targets",
    "receptions": "receptions",
    "receiving_yards": "rec yds",
    "total_tds": "rush+rec TDs",
    "rush_yards": "rush yds",
    "pass_yards": "pass yds (gross)",
    "points": "points",
}

SMALL = defense.SMALL_SAMPLE_GAMES


@dataclass
class Report:
    header: dict  # title, kickoff, slot, is_primetime, weather note/flags + numbers
    through_week: int  # stats use weeks 1..through_week of the game's season
    message: str | None = None  # e.g. week-1 "no prior games" (tables are then empty)
    team_table: pl.DataFrame = field(default_factory=pl.DataFrame)
    # "QB"/"RB"/"WR"/"TE" -> long table, both teams, one row per (holder, stat). With
    # projections: projection, method ("formula"/"season_avg"), in_role_games, typical_miss.
    positions: dict = field(default_factory=dict)
    splits: pl.DataFrame = field(default_factory=pl.DataFrame)  # primetime splits for projected holders
    # team -> {"rows": Injuries-section rows, "message": data warning or None}.
    # Empty when no injury data was passed in.
    injuries: dict = field(default_factory=dict)
    notes: list = field(default_factory=list)
    footnotes: list = field(default_factory=list)
    # Final games only: each projected holder's actual stats vs his pre-game avg/projection.
    results: pl.DataFrame = field(default_factory=pl.DataFrame)
    # Scheme (coverage) section: scheme.game_scheme output, or {} when not built.
    scheme: dict = field(default_factory=dict)
    # Both teams' holders, graded A+..F on their main yds stat among all holders that
    # week (grades.grade_week), best expected output first. Empty without projections.
    grades: pl.DataFrame = field(default_factory=pl.DataFrame)
    # defense team -> {"offense": the team it faces in this game,
    #                  "games": defense.last_games_by_role rows (last 5 games played),
    #                  "summary": defense.last_games_summary rows (avg vs league per role/stat)}
    defense_last5: dict = field(default_factory=dict)


# ---------- game lookup ----------

def parse_matchup(text):
    """"BUF@KC" -> ("BUF", "KC")."""
    parts = text.upper().replace(" ", "").split("@")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise ValueError(f'Game must look like "AWAY@HOME" (e.g. "BUF@KC"), got "{text}"')
    return parts[0], parts[1]


def resolve_game_id(schedules, game, week):
    """game_id for AWAY@HOME in `week` of the season in `schedules`. Clear error if missing."""
    away, home = parse_matchup(game)
    found = schedules.filter(
        pl.col("week") == week, pl.col("away_team") == away, pl.col("home_team") == home
    )
    if found.height == 0:
        week_games = schedules.filter(pl.col("week") == week)
        listing = ", ".join(f"{a}@{h}" for a, h in zip(week_games["away_team"], week_games["home_team"]))
        season = schedules["season"].max()
        raise ValueError(f"No {away}@{home} game in {season} week {week}. "
                         f"Games that week: {listing or 'none'}")
    return found["game_id"][0]


def kickoff_text(game):
    """"Sun Dec 6, 8:20 PM ET". nflverse gameday/gametime are already Eastern."""
    kickoff = datetime.strptime(f"{game['gameday']} {game['gametime']}", "%Y-%m-%d %H:%M")
    return kickoff.strftime("%a %b %-d, %-I:%M %p ET")


def game_label(game):
    """Short label for pickers: "HOU @ PIT — Sun 8:20 PM ET"."""
    kickoff = datetime.strptime(f"{game['gameday']} {game['gametime']}", "%Y-%m-%d %H:%M")
    return f"{game['away_team']} @ {game['home_team']} — {kickoff.strftime('%a %-I:%M %p')} ET"


def build_header(game, weather_info):
    """`game` = flag_primetime schedules row (dict)."""
    if game["is_primetime"]:
        slot = f"{game['slot']} (primetime)"
    else:
        slot = "regular slot"
    return {
        "title": f"{game['away_team']} @ {game['home_team']} — {game['season']} Week {game['week']}",
        "game_id": game["game_id"],
        "kickoff": kickoff_text(game),
        "slot": slot,
        "is_primetime": game["is_primetime"],
        "slot_code": game["slot"],  # "TNF" / "SNF" / "MNF" / "Other primetime" / None
        "weather_note": weather_info["note"],
        "weather_flags": weather_info["flags"],
        # Raw numbers for the dashboard chip (None = unknown / indoors).
        "temp_f": weather_info.get("temp_f"),
        "wind_mph": weather_info.get("wind_mph"),
        "precip_pct": weather_info.get("precip_pct"),
        "roof": weather_info.get("roof"),
        "weather_source": weather_info.get("source"),
        # Final score (None until the game is over).
        "away_score": game.get("away_score"),
        "home_score": game.get("home_score"),
    }


def score_text(header):
    """"Final: KC 17 – LA 10 (KC won)", "... (tie)", or None before the game ends."""
    away_score, home_score = header["away_score"], header["home_score"]
    if away_score is None or home_score is None:
        return None
    away, home = header["game_id"].split("_")[2:4]
    if away_score > home_score:
        result = f"{away} won"
    elif home_score > away_score:
        result = f"{home} won"
    else:
        result = "tie"
    return f"Final: {away} {away_score} – {home} {home_score} ({result})"


# ---------- tables (raw numbers) ----------

def team_table(matchup, team_games, through_week):
    """TEAM rows + the offense's own league rank (1 = most)."""
    offense = defense.team_offense(team_games, through_week)
    off_ranks = offense.unpivot(
        index="team", on=[f"{s}_rank" for s in defense.TEAM_STAT_COLUMNS],
        variable_name="stat", value_name="off_rank",
    ).with_columns(pl.col("stat").str.strip_suffix("_rank"))
    rows = matchup.filter(pl.col("role") == "TEAM")
    return rows.join(off_ranks, on=["team", "stat"], how="left").select(
        "team", "opponent", "stat", "player_avg", "off_rank", "player_games",
        "def_allowed", "def_rank", "def_games", "league_avg",
        "player_vs_league", "defense_vs_league", "small_sample",
    )


def position_tables(matchup):
    """Split the long matchup table into QB / RB / WR / TE tables (both teams)."""
    tables = {}
    for group, group_roles in POSITION_GROUPS.items():
        tables[group] = matchup.filter(pl.col("role").is_in(group_roles))
    return tables


def holder_splits(holders_by_team, splits):
    """Primetime split row for each projected role-holder of both teams."""
    holders = []
    for team, picked in holders_by_team.items():
        if picked.height:
            holders.append(picked.select(pl.lit(team).alias("team"), "role", "player_id", "player_name"))
    if not holders:
        return pl.DataFrame()
    joined = pl.concat(holders).join(splits, on="player_id", how="left")
    joined = joined.with_columns(main_stat_expr().alias("stat"))
    # prime / normal / diff of each player's main stat (rec yds for a WR, ...).
    picked = []
    for part in ["prime", "normal", "diff"]:
        value = pl.lit(None, dtype=pl.Float64)
        for stat in set(MAIN_STAT.values()):
            value = pl.when(pl.col("stat") == stat).then(pl.col(f"{stat}_{part}")).otherwise(value)
        picked.append(value.alias(part))
    return joined.with_columns(picked).select(
        "team", "role", "player_id", "player_name", "games_prime", "games_normal",
        "small_sample", "stat", "prime", "normal", "diff")


# ---------- notes ----------

def _fmt(value, decimals=1):
    if value is None:
        return "n/a"
    return f"{value:.{decimals}f}"


def _pct(value):
    if value is None:
        return "n/a"
    return f"{value * 100:+.0f}%"


def matchup_notes(matchup):
    """Favorable/unfavorable role matchups on each role's main stat (QB pass yds,
    RB rush yds, WR/TE rec yds): defense_vs_league >= +/-15%."""
    main = matchup.filter(
        pl.col("stat") == main_stat_expr(), pl.col("defense_vs_league").is_not_null(),
    )
    favorable = main.filter(pl.col("defense_vs_league") >= EDGE_PCT).sort(
        "defense_vs_league", descending=True).head(MAX_EDGE_NOTES)
    unfavorable = main.filter(pl.col("defense_vs_league") <= -EDGE_PCT).sort(
        "defense_vs_league").head(MAX_EDGE_NOTES)

    notes = []
    for label, rows in [("Favorable", favorable), ("Unfavorable", unfavorable)]:
        for row in rows.iter_rows(named=True):
            q_mark = " (Q)" if row.get("status") == "Q" else ""
            stat = STAT_LABELS[row["stat"]]
            text = (
                f"{label}: {row['team']} {row['role']} {row['player']}{q_mark} "
                f"({_fmt(row['player_avg'])} {stat}/game) vs {row['opponent']}, "
                f"which allows {_fmt(row['def_allowed'])} {stat} to {row['role']}s "
                f"({_pct(row['defense_vs_league'])} vs league avg {_fmt(row['league_avg'])}; "
                f"rank {row['def_rank']}, 1 = fewest allowed)."
            )
            # A soft defense doesn't make a weak player a good start (and vice versa).
            own = row["player_vs_league"]
            if label == "Favorable" and own is not None and own <= -EDGE_PCT:
                text += f" His own avg is {_pct(own)} vs the league avg for {row['role']}s."
            if label == "Unfavorable" and own is not None and own >= EDGE_PCT:
                text += f" His own avg is {_pct(own)} vs the league avg for {row['role']}s."
            in_role = row["games_in_role"]
            if in_role is not None and in_role < IN_ROLE_SHARE * row["player_games"]:
                text += (f" His average covers all {row['player_games']} games in any role; "
                         f"only {in_role} as {row['role']}.")
            if row["small_sample"]:
                text += " (small sample*)"
            notes.append(text)
    return notes


def weather_notes(weather_info):
    if not weather_info["flags"]:
        return []
    return ["Weather flags: " + ", ".join(weather_info["flags"]) + "."]


def primetime_notes(splits):
    """Big primetime splits of each holder's main stat (>= 3 games each side,
    |diff| >= 20%). `splits` = holder_splits output."""
    if splits.height == 0:
        return []
    big = splits.filter(
        pl.col("games_prime") >= SMALL, pl.col("games_normal") >= SMALL,
        pl.col("diff").abs() >= PRIMETIME_DIFF_PCT,
    ).sort(pl.col("diff").abs(), descending=True).head(MAX_PRIMETIME_NOTES)
    notes = []
    for row in big.iter_rows(named=True):
        notes.append(
            f"Primetime split: {row['team']} {row['role']} {row['player_name']} averages "
            f"{_fmt(row['prime'])} {STAT_LABELS[row['stat']]} in primetime "
            f"({row['games_prime']} games) vs {_fmt(row['normal'])} otherwise "
            f"({row['games_normal']} games), {_pct(row['diff'])}."
        )
    return notes


def build_notes(matchup, splits, weather_info, is_primetime):
    notes = matchup_notes(matchup)
    notes += weather_notes(weather_info)
    if is_primetime:  # splits only matter for this game if it is primetime
        notes += primetime_notes(splits)
    return notes


def injury_footnote(injury_data, week):
    if injury_data is None:
        return "Injuries are not checked: projected role-holders come from recent games only."
    downloaded = injury_data.get("downloaded")
    when = downloaded.strftime("%a %b %-d %Y, %-I:%M %p") if downloaded else "unknown"
    return (f"Injuries: nflverse injury report (load_injuries) + weekly roster status for "
            f"week {week} only; downloaded {when} local time (the feed has no timestamp of its "
            "own). Practice = the latest practice entry that week only. Out/IR/Doubtful are "
            "removed from projections; Questionable stay, with 'if he sits' backups. "
            "Game-day inactives (~90 min before kickoff) are NOT included.")


def projection_footnote(miss_weeks=None):
    """'Proj' footnote: what the projection is + where the typical miss comes from.
    `miss_weeks` = (season, first week, last week) of the backtest rows used, or None."""
    formula_stats = sorted({STAT_LABELS[stat] for _, stat in projection.formula_pairs()})
    text = ("Proj = projection per stat, not a promise. Most stats use a formula (least squares, "
            "one per role and stat: his season, recent and in-role avg, games, defense allowed "
            "vs league avg, Vegas total + spread, wind, temp, home, primetime), trained on "
            "earlier seasons + earlier weeks only. In the 2025-26 backtest it clearly beat "
            "his season avg for QB stats; for most other stats it was only about equal "
            "(within a few %). Stats where it did worse use his season avg. "
            f"Formula stats: {', '.join(formula_stats)} (not all roles; Method column). "
            f"Proj* = fewer than {SMALL} games in this role. "
            f"🌧 = rain adjustment: outdoors with a forecast precip chance >= "
            f"{projection.RAIN_MIN_PCT}%, WR/TE rec yds -8% and TDs -20%, RB catches/targets "
            "-13 to -14% and rec yds -10%, QB pass TDs -8% (measured on 2024-26 rain-forecast "
            "games; no RB rushing boost, the data didn't support one).")
    if miss_weeks is None:
        return (text + " No backtest saved before this week, so no typical miss "
                "(run `uv run python -m nflmodel.backtest`).")
    season, first, last = miss_weeks
    return (text + f" ± = typical miss (backtest mean absolute error, {season} weeks "
            f"{first}-{last}, incl. projected players who didn't play).")


def build_footnotes(through_week, season, injury_line=None):
    return [
        f"Season-to-date: {season} weeks 1-{through_week} only.",
        f"Marked * = small sample: fewer than {SMALL} games "
        "(player, defense, or either primetime side).",
        "Rank = defense's place among all defenses by amount allowed; 1 = fewest allowed. "
        "For yards/TDs that is the toughest; for volume stats "
        "(pass att, carries, targets) it just means fewest allowed (often game script).",
        "Offense rank: 1 = most per game.",
        "Player avg covers all his games in any role; 'In role' = games he held this role.",
        "Pass yards are gross (sack yards not subtracted). Points allowed include D/ST TDs "
        "scored against that offense.",
        injury_line or injury_footnote(None, None),
        f"Primetime splits use the last {primetime.SEASONS_FOR_SPLITS} REG seasons, cut at "
        f"week {through_week} of {season}.",
    ]


# ---------- results (final games) ----------

def game_results(main_rows, clean, game_id):
    """Actual stats in `game_id` for every projected holder (no 'if he sits' rows), next to
    his pre-game avg and projection.

    `actual` is null when he has no stats row for the game (didn't play / no stats).
    `diff` = actual - pre-game avg; `diff_pct` = diff / avg (null for TDs and 0 avgs);
    `proj_miss` = actual - projection.
    """
    actual = clean.filter(pl.col("game_id") == game_id).select(
        "player_id", *defense.STAT_COLUMNS).unpivot(
        index="player_id", variable_name="stat", value_name="actual")
    actual = actual.with_columns(pl.col("actual").cast(pl.Float64))
    rows = main_rows.filter(pl.col("role") != "TEAM")
    if "projection" not in rows.columns:
        rows = rows.with_columns(pl.lit(None, dtype=pl.Float64).alias("projection"))
    out = rows.select("team", "role", "player", "player_id", "stat", "player_avg", "projection")
    out = out.join(actual, on=["player_id", "stat"], how="left", maintain_order="left")
    return out.with_columns(
        (pl.col("actual") - pl.col("player_avg")).alias("diff"),
        # TDs: % is noise (0 TDs vs 0.5 avg = -100%), so only the plain diff.
        pl.when((pl.col("player_avg") > 0) & ~pl.col("stat").is_in(["passing_tds", "total_tds"]))
        .then((pl.col("actual") - pl.col("player_avg")) / pl.col("player_avg"))
        .otherwise(None).alias("diff_pct"),
        (pl.col("actual") - pl.col("projection")).alias("proj_miss"),
    )


def results_summary(results):
    """'Main-stat projections missed by: pass yds 41.0 (2), rec yds 18.2 (8) on average
    (1 with no stats ...).' None when there are no projections."""
    main = results.filter(pl.col("stat") == main_stat_expr(), pl.col("projection").is_not_null())
    if main.height == 0:
        return None
    scored = main.filter(pl.col("proj_miss").is_not_null())
    if scored.height == 0:
        return "No projected player has stats yet."
    parts = []
    for stat in ["passing_yards", "rushing_yards", "receiving_yards"]:
        misses = scored.filter(pl.col("stat") == stat)["proj_miss"].abs()
        if misses.len():
            parts.append(f"{STAT_LABELS[stat]} {misses.mean():.1f} ({misses.len()} players)")
    text = "Main-stat projections missed by, on average: " + ", ".join(parts)
    no_stats = main.filter(pl.col("actual").is_null()).height
    if no_stats:
        text += f"; {no_stats} with no stats for this game: didn't play or no touches"
    return text + "."


# ---------- builder ----------

def add_projections(matchup, game, holders, backups, weather_by_game, model, coefs, miss=None):
    """Projections for this game's holders, incl. 'if he sits' backups.
    `weather_by_game` {game_id: weather dict} must hold this game's weather.

    Returns (matchup with projection, method, in_role_games, typical_miss added;
    the long projection rows of the main holders, for grading).
    `miss` = backtest.typical_miss rows (role, stat, typical_miss) or None.
    """
    main = projection.game_targets(game, holders)
    targets = [main]
    for team, team_backups in backups.items():
        for _, backup_holders in team_backups:
            targets.append(projection.game_targets(game, {team: backup_holders}))
    targets = pl.concat(targets).unique(["team", "role", "player_id"])
    columns = ["team", "role", "player_id", "stat", "projection", "method", "in_role_games",
               "rain_factor"]
    if targets.height == 0:
        return matchup.with_columns(pl.lit(None, dtype=pl.Float64).alias("projection"),
                                    pl.lit(None, dtype=pl.String).alias("method"),
                                    pl.lit(None, dtype=pl.Float64).alias("rain_factor"),
                                    pl.lit(None, dtype=pl.Int64).alias("in_role_games"),
                                    ), pl.DataFrame()
    projected = projection.project_targets(targets, model, coefs, weather_by_game)
    if miss is not None:
        projected = projected.join(miss.select("role", "stat", "typical_miss"),
                                   on=["role", "stat"], how="left")
        columns.append("typical_miss")
    matchup = matchup.join(projected.select(columns), on=["team", "role", "player_id", "stat"],
                           how="left", maintain_order="left")
    main_rows = projected.join(main.select("team", "role", "player_id"),
                               on=["team", "role", "player_id"])
    return matchup, main_rows


def week_grades(game, model, coefs, weather_by_game):
    """Grade every projected holder of the game's week; return (this game's rows ranked,
    number of holders graded).

    Every game is projected with its own weather from `weather_by_game` (forecast before
    kickoff, recorded after; missing -> schedule weather / neutral), the same way this
    game's own table is, so a game's projections are identical inside and outside the pool.
    """
    week = projection.week_projections(model, game["season"], game["week"], coefs,
                                       weather_by_game)
    if week.height == 0:
        return pl.DataFrame(), 0
    graded = grades.grade_week(grades.main_stat_rows(week))
    return grades.game_grades(graded, game["game_id"]), graded.height


def grades_footnote(pool_size, week, neutral_games=()):
    text = (f"Grades: projected main yds (QB pass, RB rush, WR/TE rec) of all {pool_size} "
            f"projected holders in week {week}, every game. Expected = his projection ranked "
            "within his role. Beats normal = projection / his season avg, ranked across the "
            "holders whose main stat uses the formula; n/a when it uses his season avg (no "
            "formula for this stat: the ratio would always be 1). Percentile bands: A+ top "
            "5%, A next 10%, B next 20%, C middle 30%, D next 20%, F bottom 15%. Every game "
            "uses its own weather (forecast before kickoff, recorded after; indoors neutral). "
            f"* = fewer than {SMALL} games in this role or overall.")
    if neutral_games:
        text += (" No weather numbers (not recorded, forecast not out yet, or fetch failed), so neutral "
                 f"70F / 0 mph was used for: {', '.join(neutral_games)}.")
    return text


def defense_last5(role_stats, teams, through_week):
    """{defense: {"offense", "games", "summary"}} for both defenses of a game."""
    league = defense.league_avg_by_role(role_stats, through_week)
    away, home = teams
    out = {}
    for defense_team, offense in [(home, away), (away, home)]:
        games = defense.last_games_by_role(role_stats, defense_team, through_week)
        out[defense_team] = {"offense": offense, "games": games,
                             "summary": defense.last_games_summary(games, league)}
    return out


def miss_for_week(results, game):
    """(typical_miss rows, (season, first week, last week)) from the saved backtest,
    weeks before the game's week only. (None, None) if there are none."""
    if results is None:
        return None, None
    miss = backtest.typical_miss(results, game["season"], game["week"])
    if miss.height == 0:
        return None, None
    return miss, (game["season"], miss["first_week"].min(), miss["last_week"].max())


def build_report_data(game, clean, role_stats, team_games, splits, weather_info,
                      injury_data=None, projection_data=None, scheme_data=None):
    """Pure builder: every input already loaded. `game` = flag_primetime schedules row.

    Matchup tables are cut at the game's week - 1 here; `splits` must already be
    cut (build_report passes through_week to primetime.load_splits).
    `injury_data`: {"injuries": df, "rosters": df, "downloaded": datetime} or
    None (= no injury check). Only rows for the game's own week are used.
    `projection_data`: {"model": projection.load_model(), "backtest": saved backtest
    results or None, optional "week_weather": weather.week_weather() output}, or None
    (= no projections, no grades). Without week_weather, other games in the grading pool
    use schedule weather.
    `scheme_data`: scheme.load_scheme_data(season) or None (= no scheme section).
    """
    through_week = game["week"] - 1
    header = build_header(game, weather_info)
    report = Report(header=header, through_week=through_week)
    has_games = role_stats.filter(pl.col("week") <= through_week).height > 0
    if through_week < 1 or not has_games:
        report.message = (f"No prior games this season (week {game['week']} of "
                          f"{game['season']}), so there are no season-to-date stats yet.")
        return report

    teams = [game["away_team"], game["home_team"]]
    holders = {}
    backups = {}
    injury_notes = []
    for team in teams:
        if injury_data is None:
            holders[team] = matchups.projected_role_holders(role_stats, team, through_week)
            continue
        view = injuries.team_injury_view(role_stats, injury_data["injuries"],
                                         injury_data["rosters"], team, game["week"])
        holders[team] = view["holders"]
        backups[team] = view["backups"]
        injury_notes += view["notes"]
        report.injuries[team] = {"rows": view["rows"], "message": view["message"]}

    matchup = matchups.build_matchup(role_stats, clean, team_games, teams[0], teams[1],
                                     through_week, holders, backups)
    miss_weeks = None
    pool_size = None
    if projection_data is not None:
        model = projection_data["model"]
        coefs = projection.fit_for_week(model, game["season"], game["week"])
        miss, miss_weeks = miss_for_week(projection_data["backtest"], game)
        week_weather, neutral_games = projection_data.get("week_weather", ({}, []))
        # This game always uses the weather shown in its header.
        weather_by_game = {**week_weather, game["game_id"]: weather_info}
        matchup, game_rows = add_projections(matchup, game, holders, backups, weather_by_game,
                                             model, coefs, miss)
        if game_rows.height:
            report.grades, pool_size = week_grades(game, model, coefs, weather_by_game)
    report.team_table = team_table(matchup, team_games, through_week)
    report.positions = position_tables(matchup)
    report.splits = holder_splits(holders, splits)
    report.defense_last5 = defense_last5(role_stats, teams, through_week)
    if scheme_data is not None:
        report.scheme = scheme.game_scheme(game, holders, scheme_data)
    # "if he sits" rows are alternatives, not extra matchups: keep them out of edge notes.
    main_rows = matchup.filter(pl.col("if_sits").is_null())
    if game.get("home_score") is not None:
        report.results = game_results(main_rows, clean, game["game_id"])
    report.notes = injury_notes + build_notes(main_rows, report.splits, weather_info,
                                              game["is_primetime"])
    # For a game weeks ahead, only weeks already played have data.
    data_week = role_stats.filter(pl.col("week") <= through_week)["week"].max()
    injury_line = injury_footnote(injury_data, game["week"])
    report.footnotes = build_footnotes(data_week, game["season"], injury_line)
    if projection_data is not None:
        report.footnotes.append(projection_footnote(miss_weeks))
        if pool_size:
            report.footnotes.append(grades_footnote(pool_size, game["week"], neutral_games))
    return report


def build_report(game_id, now=None, get=None, model=None):
    """Load cached data for the game's season and build its Report.

    `model` = projection.load_model(season) if already loaded (the slow part, ~10 s;
    the app can cache it once per season), else it is loaded here.
    """
    if get is None:
        get = requests.get  # looked up at call time so tests can patch it
    season = int(game_id[:4])
    schedules, clean, role_stats, team_games = defense.load_inputs(season)
    game_table = schedules.filter(pl.col("game_id") == game_id)
    if game_table.height == 0:
        raise ValueError(f"game_id {game_id} not in the {season} schedule")
    game = primetime.flag_primetime(game_table).row(0, named=True)

    through_week = game["week"] - 1
    splits = primetime.load_splits(season=season, through_week=through_week)
    weather_info = weather.weather_for_game(game_id, schedules=schedules, now=now, get=get)
    injury_data = {
        "injuries": ingest.load_injuries(season),
        "rosters": ingest.load_rosters_weekly(season),
        "downloaded": ingest.cached_at("injuries", season),
    }
    projection_data = {
        "model": model or projection.load_model(season),
        "backtest": backtest.load_results(),
        "week_weather": weather.week_weather(schedules, game["week"], now=now, get=get),
    }
    scheme_data = None
    if season > scheme.PAST_SEASONS[-1]:  # coverage history must end before this season
        scheme_data = scheme.load_scheme_data(season)
    return build_report_data(game, clean, role_stats, team_games, splits, weather_info,
                             injury_data, projection_data, scheme_data)


# ---------- display tables (strings; shared by text + Streamlit) ----------

def _games(count, in_role=None, role=None):
    text = str(count)
    if in_role is not None:
        text += f" ({in_role} as {role})"
    if count < SMALL:
        text += "*"
    return text


def stat_label(stat):
    return STAT_LABELS.get(stat, stat)


def format_team_table(table):
    rows = []
    for row in table.iter_rows(named=True):
        rows.append({
            "Offense": row["team"],
            "Stat": stat_label(row["stat"]),
            "Off avg": _fmt(row["player_avg"]),
            "Off rank": str(row["off_rank"]),
            "Off G": _games(row["player_games"]),
            "Opp allows": _fmt(row["def_allowed"]),
            "Opp rank": str(row["def_rank"]),
            "Opp G": _games(row["def_games"]),
            "Lg avg": _fmt(row["league_avg"]),
            "Off vs lg": _pct(row["player_vs_league"]),
            "Opp vs lg": _pct(row["defense_vs_league"]),
        })
    return pl.DataFrame(rows)


def _proj_text(row):
    """Projection to 1 decimal; "*" when he has < 3 games in this role (or higher),
    e.g. a backup moving up: his average is mostly from backup games."""
    text = _fmt(row.get("projection"))
    in_role = row.get("in_role_games")
    if row.get("projection") is not None and in_role is not None and in_role < SMALL:
        text += "*"
    return text


def _miss_text(row):
    miss = row.get("typical_miss")
    return "" if miss is None else f"±{miss:.1f}"


def rain_text(row):
    """'🌧 -8%' when the rain adjustment scaled this projection, else ''."""
    factor = row.get("rain_factor")
    if factor is None:
        return ""
    return f"🌧 {round((factor - 1) * 100):+d}%".replace("-", "−")


def format_role_table(table):
    """Role / player / games shown on the first stat row of each player only."""
    rows = []
    last_key = None
    for row in table.iter_rows(named=True):
        if_sits = row.get("if_sits")
        key = (row["team"], row["role"], if_sits)
        first = key != last_key
        last_key = key
        role = row["role"]
        if if_sits:
            role = f"{role} if {if_sits} sits"
        player = row["player"]
        if row.get("status") == "Q":
            player += " (Q)"
        rows.append({
            "Team": row["team"] if first else "",
            "Role": role if first else "",
            "Player": player if first else "",
            "G (in role)": _games(row["player_games"], row["games_in_role"], row["role"]) if first else "",
            "Stat": stat_label(row["stat"]),
            "Avg": _fmt(row["player_avg"]),
            "Proj": _proj_text(row),
            "±": _miss_text(row),
            "Method": " ".join(filter(None, [projection.METHOD_LABEL.get(row.get("method"), ""),
                                             rain_text(row)])),
            "Opp allows": _fmt(row["def_allowed"]) + ("*" if row["def_games"] < SMALL else ""),
            "Opp rank": "" if row["def_rank"] is None else str(row["def_rank"]),
            "Lg avg": _fmt(row["league_avg"]),
            "Plyr vs lg": _pct(row["player_vs_league"]),
            "Opp vs lg": _pct(row["defense_vs_league"]),
        })
    return pl.DataFrame(rows)


def format_injury_table(rows):
    """Injuries-section rows (from Report.injuries[team]["rows"]) for display."""
    shown = []
    for row in rows:
        shown.append({
            "Team": row["team"],
            "Player": row["player"],
            "Pos": row["position"] or "",
            "Status": row["status"],
            "Injury": row["injury"] or "",
            "Practice (latest)": row["practice"] or "",
            "Source": row["reason"],
            "Projection change": row["effect"],
        })
    return pl.DataFrame(shown)


def injury_lines(report):
    """(message lines, injury rows) for the Injuries section (text + Streamlit)."""
    lines = []
    all_rows = []
    for team, info in report.injuries.items():
        if info["message"]:
            lines.append(f"- {info['message']}")
        elif not info["rows"]:
            lines.append(f"- {team}: no QB/RB/WR/TE listed Out, Doubtful or Questionable, "
                         "and every projected starter is on the active roster.")
        all_rows += info["rows"]
    return lines, all_rows


def format_splits_table(splits):
    rows = []
    for row in splits.iter_rows(named=True):
        prime_games = row["games_prime"] or 0
        normal_games = row["games_normal"] or 0
        rows.append({
            "Team": row["team"],
            "Role": row["role"],
            "Player": row["player_name"],
            "Stat": STAT_LABELS.get(row["stat"], ""),
            "Prime G": _games(prime_games),
            "Prime": _fmt(row["prime"]),
            "Normal G": _games(normal_games),
            "Normal": _fmt(row["normal"]),
            "Diff": _pct(row["diff"]),
        })
    return pl.DataFrame(rows)


def format_results_table(results):
    """Results rows as strings: actual vs pre-game avg and projection."""
    rows = []
    last = None
    for row in results.iter_rows(named=True):
        key = (row["team"], row["role"])
        first = key != last
        last = key
        actual = "no stats" if row["actual"] is None else _fmt(row["actual"])
        rows.append({
            "Team": row["team"] if first else "",
            "Role": row["role"] if first else "",
            "Player": row["player"] if first else "",
            "Stat": STAT_LABELS.get(row["stat"], row["stat"]),
            "Pre-game avg": _fmt(row["player_avg"]),
            "Proj": _fmt(row["projection"]) if row["projection"] is not None else "",
            "Actual": actual,
            "vs proj": "" if row["proj_miss"] is None else f"{row['proj_miss']:+.1f}",
            "vs avg": "" if row["actual"] is None else (
                _pct(row["diff_pct"]) if row["diff_pct"] is not None else f"{row['diff']:+.1f}"),
        })
    return pl.DataFrame(rows)


def _grade_text(grade, pct):
    return "n/a" if grade is None else f"{grade} ({pct:.0f})"


def format_grades_table(game_grades):
    """Report.grades as strings, already ranked (best expected output first)."""
    rows = []
    for rank, row in enumerate(game_grades.iter_rows(named=True), start=1):
        ratio = row["normal_ratio"]
        rows.append({
            "#": str(rank),
            "Team": row["team"],
            "Role": row["role"],
            "Player": row["player_name"] + ("*" if row.get("small_sample") else ""),
            "Stat": stat_label(row["stat"]),
            "Proj": _fmt(row["projection"]),
            "Season avg": _fmt(row["player_avg"]),
            "Proj vs avg": "n/a" if ratio is None else _pct(ratio - 1),
            "Expected (in role)": _grade_text(row["expected_grade"], row["expected_pct"]),
            "Beats his normal": (f"n/a ({row['normal_note']})" if row.get("normal_note")
                                 else _grade_text(row["normal_grade"], row["normal_pct"])),
        })
    return pl.DataFrame(rows)


def format_last5_table(info, group):
    """One defense's last-5 table for a position group: each role's 5 opposing
    holders, then that role's 5-game avg, league avg and % vs league."""
    games, summary = info["games"], info["summary"]
    group_roles = POSITION_GROUPS[group]
    stats = matchups.ROLE_STATS[group_roles[0]]  # same stat list within a group
    rows = []
    for role in group_roles:
        for row in games.filter(pl.col("role") == role).iter_rows(named=True):
            line = {"Role": role, "Wk": str(row["week"]), "Offense": row["offense"],
                    "Player": row["player_name"]}
            rows.append(line | {stat_label(stat): _fmt(row[stat]) for stat in stats})
        role_summary = summary.filter(pl.col("role") == role)
        if role_summary.height == 0:
            continue
        values = {r["stat"]: r for r in role_summary.iter_rows(named=True)}
        count = role_summary["games"][0]
        label = f"{count}-game avg" + ("*" if count < SMALL else "")  # count = games held
        for name, key in [(label, "avg"), ("League avg", "league_avg"), ("vs league", "vs_league")]:
            line = {"Role": role, "Wk": "", "Offense": "", "Player": name}
            if key == "vs_league":
                line |= {stat_label(stat): _pct(values[stat][key]) for stat in stats}
            else:
                line |= {stat_label(stat): _fmt(values[stat][key]) for stat in stats}
            rows.append(line)
    return pl.DataFrame(rows)


def last5_lines(report):
    """'Defense last 5 games' text section; [] when there is none."""
    lines = []
    for defense_team, info in report.defense_last5.items():
        if info["games"].height == 0:
            continue
        weeks = sorted(set(info["games"]["week"].to_list()))
        lines += ["", f"## {defense_team} defense: last {len(weeks)} games played "
                  f"(weeks {', '.join(map(str, weeks))}) — what {info['offense']} faces", ""]
        for group in POSITION_GROUPS:
            table = format_last5_table(info, group)
            if table.height:
                lines += [f"### vs {group}", "", table_text(table), ""]
    if lines:
        lines.append("- Each row = the player who held that role against this defense that "
                     "game (weekly roles). 'N-game avg' = the games in which someone held that "
                     "role (marked * when fewer than 3). League avg = that role, this season "
                     "to date.")
    return lines


def format_mix(mix, top=6):
    """"COVER_3 28%, COVER_2 23%, ..." (top labels only)."""
    return ", ".join(f"{row['coverage']} {row['share'] * 100:.0f}%"
                     for row in mix.head(top).iter_rows(named=True))


def mix_rows(mix, top=6):
    """[(coverage, share), ...] for the top labels by share, plus ("Other", rest) if any."""
    mix = mix.sort("share", descending=True)
    rows = [(row["coverage"], row["share"]) for row in mix.head(top).iter_rows(named=True)]
    if mix.height > top:
        rows.append(("Other", mix["share"].tail(mix.height - top).sum()))
    return rows


def unsplit_share(mix):
    """Share of a mix in labels left out of player splits (COMBO / BLOWN / COVER_9)."""
    return mix.filter(pl.col("coverage").is_in(scheme.EXCLUDED_FROM_SPLITS))["share"].sum()


def coverage_avg_row(splits, count="targets", ypt="ypt", league="league_ypt"):
    """Average row for a player's coverage table: G and Tgts = mean per coverage;
    Yds/tgt, TD rate and Role lg yds/tgt = per target (weighted by his targets), so a
    17-target coverage doesn't count as much as a 165-target one. For box splits pass
    count="carries", ypt="ypc", league="league_ypc" (keys follow the names passed)."""
    total = splits[count].sum()
    if not total:
        return None
    weighted = splits.select(
        (pl.col(ypt).fill_null(0) * pl.col(count)).sum().alias("yards"),
        (pl.col("td_rate").fill_null(0) * pl.col(count)).sum().alias("tds"),
        (pl.col(league) * pl.col(count)).sum().alias("league_yards"),
    ).row(0, named=True)
    return {"games": splits["games"].mean(), count: total / splits.height,
            ypt: weighted["yards"] / total, "td_rate": weighted["tds"] / total,
            league: weighted["league_yards"] / total}


def scheme_edge_avg_row(edges):
    """Average row for a scheme edge table: plain mean per player, over players with an
    edge only (ROOKIE / LIMITED DATA rows have none). None when no player has one."""
    with_edge = edges.filter(pl.col("edge").is_not_null())
    if not with_edge.height:
        return None
    means = with_edge.select(pl.col("edge", "player_ypt", "league_ypt", "mix_covered").mean())
    return {**means.row(0, named=True), "players": with_edge.height}


def rush_edge_avg_row(edges):
    """Average row for the RB rush edge table: plain mean per player, over players with
    an edge only. None when no player has one."""
    with_edge = edges.filter(pl.col("edge").is_not_null())
    if not with_edge.height:
        return None
    means = with_edge.select(pl.col("edge", "player_ypc", "league_ypc", "mix_covered").mean())
    return {**means.row(0, named=True), "players": with_edge.height}


def box_mix_rows(mix):
    """[(bucket, share), ...] in Light/Normal/Stacked order (0 for a missing bucket)."""
    shares = dict(zip(mix["box"], mix["share"]))
    return [(box, shares.get(box, 0)) for box in scheme.BOX_BUCKETS]


def format_box_mix(mix):
    """"Light 46%, Normal 47%, Stacked 7%" in bucket order."""
    return ", ".join(f"{box} {share * 100:.0f}%" for box, share in box_mix_rows(mix))


def defense_profile_lines(profile, opponent):
    """Text lines for one defense's scheme profile."""
    flags = f" [{', '.join(profile['flags'])}]" if profile["flags"] else ""
    lines = [
        f"- **{profile['team']} defense** (vs {opponent}): play-caller {profile['caller']}{flags}",
        f"  - Coverage mix (from {profile['source']}): {format_mix(profile['mix'])}",
    ]
    if profile["dropbacks"]:
        lines.append(f"  - This season, weeks 1-{profile['through_week']} "
                     f"({profile['dropbacks']} dropbacks): blitz {_pct_plain(profile['blitz_pct'])}, "
                     f"sacks + QB hits {_pct_plain(profile['sacks_hits_pct'])}")
    if profile.get("box_mix") is not None:
        lines.append(f"  - Box mix vs runs (from {profile['box_source']}): "
                     f"{format_box_mix(profile['box_mix'])}")
    return lines


def _pct_plain(value):
    return "n/a" if value is None else f"{value * 100:.0f}%"


def format_scheme_edges(edges):
    rows = []
    for row in edges.iter_rows(named=True):
        rows.append({
            "Team": row["team"],
            "Role": row["role"],
            "Player": row["player"],
            "Scheme edge (yds/tgt)": row["label"] or _pct(row["edge"]),
            "His yds/tgt vs mix": _fmt(row["player_ypt"]) if row["edge"] is not None else "",
            "Role lg vs mix": _fmt(row["league_ypt"]) if row["edge"] is not None else "",
            "Covers % of mix": _pct_plain(row["mix_covered"]) if row["edge"] is not None else "",
            "Tgts 23-25": str(row["past_targets"]),
        })
    return pl.DataFrame(rows)


def format_rush_edges(edges):
    rows = []
    for row in edges.iter_rows(named=True):
        has_edge = row["edge"] is not None
        rows.append({
            "Team": row["team"],
            "Role": row["role"],
            "Player": row["player"],
            "Rush edge (yds/carry)": row["label"] or _pct(row["edge"]),
            "His yds/carry vs mix": _fmt(row["player_ypc"]) if has_edge else "",
            "RB lg vs mix": _fmt(row["league_ypc"]) if has_edge else "",
            "Covers % of mix": _pct_plain(row["mix_covered"]) if has_edge else "",
            "Carries": str(row["carries"]),
        })
    return pl.DataFrame(rows)


def format_rush_splits(edges, split_tables):
    """One long table: every RB holder's box splits (VALID shrunk, FILLED = role avg)."""
    rows = []
    for edge in edges.iter_rows(named=True):
        first = True
        for row in split_tables[edge["player_id"]].iter_rows(named=True):
            rows.append({
                "Player": f"{edge['team']} {edge['role']} {edge['player']}" if first else "",
                "Box": row["box"],
                "G": str(row["games"]),
                "Carries": str(row["carries"]),
                "Yds/carry": _fmt(row["ypc"]),
                "TD rate": _pct_plain(row["td_rate"]),
                "Shown yds/carry": _fmt(row["shown_ypc"]),
                "Shown TD rate": _pct_plain(row["shown_td_rate"]),
                "Status": row["status"],
            })
            first = False
    return pl.DataFrame(rows)


def format_coverage_splits(edges, split_tables):
    """One long table: every holder's coverage splits (VALID shrunk, FILLED = role avg)."""
    rows = []
    for edge in edges.iter_rows(named=True):
        first = True
        for row in split_tables[edge["player_id"]].iter_rows(named=True):
            rows.append({
                "Player": f"{edge['team']} {edge['role']} {edge['player']}" if first else "",
                "Coverage": row["coverage"],
                "G": str(row["games"]),
                "Tgts": str(row["targets"]),
                "Yds/tgt": _fmt(row["ypt"]),
                "TD rate": _pct_plain(row["td_rate"]),
                "Shown yds/tgt": _fmt(row["shown_ypt"]),
                "Shown TD rate": _pct_plain(row["shown_td_rate"]),
                "Status": row["status"],
            })
            first = False
    return pl.DataFrame(rows)


def scheme_footnotes():
    """The scheme caveat lines (shared by the CLI text and the app)."""
    return [
        f"Coverage data: nflverse participation {scheme.PAST_SEASONS[0]}-"
        f"{scheme.PAST_SEASONS[-1]} only (this season's is not released yet). Mix = the "
        "play-caller's past defenses (every pass play incl. sacks), not this season's.",
        f"Scheme edge = his yds/target vs the league avg for his role, both weighted by the "
        f"defense's mix over his VALID coverages only (>= {scheme.MIN_GAMES} games with a "
        f"target vs it; shrunk toward the league avg with k = {scheme.SHRINK_K} targets). "
        "'Covers % of mix' = how much of the mix that is. FILLED = role avg, shown only, "
        "never in the edge. ROOKIE / LIMITED DATA = no edge.",
        "Blitz % = FTN charting (n_blitzers > 0 on dropbacks). 'Sacks + QB hits' = pbp; "
        "it is not a full pressure rate (no hurries).",
        "His splits pool all his 2023-2025 targets (any role, any team), compared with the "
        "league avg for his current role. NEW DEF COACH = this week's caller differs from "
        "the team's main 2025 caller (so a returning caller can still be flagged).",
    ]


def rush_footnotes():
    """The RB rushing (box) caveat lines."""
    return [
        f"Box = FTN n_defense_box on designed runs (no scrambles / QB sneaks): Light <= "
        f"{scheme.LIGHT_BOX_MAX}, Normal {scheme.LIGHT_BOX_MAX + 1}, Stacked >= "
        f"{scheme.STACKED_BOX_MIN}. Stacked boxes are often short-yardage / goal line.",
        f"Box mix = the defense's own run plays this season under this week's play-caller "
        f"(weeks before this game) once he has >= {scheme.MIN_DEFENSE_GAMES} games; before "
        f"that, his "
        f"{scheme.PAST_SEASONS[0]}-{scheme.PAST_SEASONS[-1]} defenses; if he has none, the "
        "team's previous-season mix.",
        f"Rush edge = his yds/carry vs the league avg for RBs (RB1 + RB2 pooled), both weighted by the box "
        f"mix over his VALID buckets only (>= {scheme.MIN_GAMES} games with a carry vs it; "
        f"shrunk with k = {scheme.SHRINK_K} carries). Carries = {scheme.PAST_SEASONS[0]} "
        "through last week, any role / team.",
    ]


def scheme_lines(report):
    """'Scheme (coverage) matchups' text section; [] when the report has none."""
    if not report.scheme:
        return []
    defenses = report.scheme["defenses"]
    teams = list(defenses)
    lines = ["", "## Scheme (coverage) matchups", ""]
    for team in teams:
        opponent = [other for other in teams if other != team][0]
        lines += defense_profile_lines(defenses[team], opponent)
    rush = report.scheme.get("rush_edges")
    if rush is not None and rush.height:
        lines += ["", "### RB rushing vs box", "", table_text(format_rush_edges(rush)), "",
                  table_text(format_rush_splits(rush, report.scheme["rush_splits"])), ""]
        lines += [f"- {line}" for line in rush_footnotes()]
    edges = report.scheme["edges"]
    if edges.height:
        lines += ["", "### Receiving vs coverage", "", table_text(format_scheme_edges(edges)), "",
                  "### Coverage splits (2023-2025)", "",
                  table_text(format_coverage_splits(edges, report.scheme["splits"]))]
    lines += [""] + [f"- {line}" for line in scheme_footnotes()]
    return lines


# ---------- text ----------

def table_text(df):
    """Markdown table with every row/column shown."""
    with pl.Config(tbl_formatting="ASCII_MARKDOWN", tbl_hide_column_data_types=True,
                   tbl_hide_dataframe_shape=True, tbl_rows=-1, tbl_cols=-1,
                   tbl_width_chars=400, fmt_str_lengths=100):
        return str(df)


def render_text(report):
    """Markdown text for one Report."""
    header = report.header
    lines = [
        f"# {header['title']}",
        "",
        f"- Kickoff: {header['kickoff']} — {header['slot']}",
        f"- Weather: {header['weather_note']}",
    ]
    final = score_text(header)
    if final:
        lines.append(f"- {final}")
    if report.message:
        lines += ["", report.message]
        return "\n".join(lines) + "\n"
    if report.results.height:
        lines += ["", "## Results vs model", "", results_summary(report.results) or "",
                  "", table_text(format_results_table(report.results))]

    if report.injuries:
        lines += ["", "## Injuries", ""]
        messages, rows = injury_lines(report)
        lines += messages
        if rows:
            lines += ["", table_text(format_injury_table(rows))]

    lines += ["", "## Team offense vs opponent defense (per game)", "",
              table_text(format_team_table(report.team_table))]
    for group, table in report.positions.items():
        if table.height == 0:
            continue
        lines += ["", f"## {group}", "", table_text(format_role_table(table))]

    if report.grades.height:
        lines += ["", "## Grades (main yds stat, vs every projected holder this week)", "",
                  table_text(format_grades_table(report.grades))]
    lines += last5_lines(report)

    lines += scheme_lines(report)

    if header["is_primetime"]:
        title = f"## Primetime splits — this game is {header['slot']}"
    else:
        title = "## Primetime splits (reference only: this game is in a regular slot)"
    lines += ["", title, ""]
    if report.splits.height:
        lines.append(table_text(format_splits_table(report.splits)))
    else:
        lines.append("No split data.")

    lines += ["", "## Notes", ""]
    if report.notes:
        lines += [f"- {note}" for note in report.notes]
    else:
        lines.append(f"- {NO_NOTES}")
    lines += ["", "## Footnotes", ""]
    lines += [f"- {note}" for note in report.footnotes]
    return "\n".join(lines) + "\n"


# ---------- CLI ----------

def main(argv=None):
    parser = argparse.ArgumentParser(description="Build one NFL matchup report.")
    parser.add_argument("--game", help='"AWAY@HOME", e.g. "BUF@KC"')
    parser.add_argument("--week", type=int, help="week of the current season (default: current week)")
    parser.add_argument("--game-id", help="nflverse game_id, e.g. 2026_13_BUF_NE (any season)")
    args = parser.parse_args(argv)

    try:
        if args.game_id:
            game_id = args.game_id
        elif args.game:
            week = args.week or nflreadpy.get_current_week()
            game_id = resolve_game_id(ingest.load_schedules(), args.game, week)
        else:
            parser.error("give --game AWAY@HOME (optionally --week N) or --game-id")
        report = build_report(game_id)
    except ValueError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    print(render_text(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
