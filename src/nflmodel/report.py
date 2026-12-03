"""One matchup report per game: data first (`Report`), then text (`render_text`).

    uv run python -m nflmodel.report --game "BUF@KC"            # current week
    uv run python -m nflmodel.report --game "BUF@KC" --week 13 --scoring half
    uv run python -m nflmodel.report --game-id 2026_08_BUF_KC

Leakage rule: a week-W report only uses weeks 1..W-1 of the game's season
(matchups, defense ranks, primetime splits). Weather for a past game is that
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

from nflmodel import backtest, defense, ingest, injuries, matchups, primetime, projection, weather

SCORING = {"ppr": defense.PPR, "half": defense.HALF_PPR, "standard": defense.STANDARD}
SCORING_LABEL = {"ppr": "PPR", "half": "Half-PPR", "standard": "Standard"}

# Note thresholds.
EDGE_PCT = 0.15  # defense allows >= +15% / <= -15% of the role's main stat vs league avg
PRIMETIME_DIFF_PCT = 0.20  # primetime vs normal main stat differs by >= 20%
MAX_EDGE_NOTES = 3  # per direction (favorable / unfavorable)
MAX_PRIMETIME_NOTES = 3  # biggest |diff| first
NO_NOTES = ("No role matchup is 15% or more off the league average on its main stat "
            "(QB pass yds, RB rush yds, WR/TE rec yds).")
IN_ROLE_SHARE = 0.5  # fewer than half his games in this role -> say "covers all roles"

POSITION_GROUPS = {"QB": ["QB1"], "RB": ["RB1", "RB2"], "WR": ["WR1", "WR2", "WR3"], "TE": ["TE1"]}

# Real stats lead everywhere; fantasy pts is shown, but after these.
KEY_STATS = {
    "QB": ["passing_yards", "passing_tds", "rushing_yards"],
    "RB": ["rushing_yards", "carries", "receptions", "receiving_yards"],
    "WR": ["receptions", "receiving_yards", "targets"],
    "TE": ["receptions", "receiving_yards", "targets"],
}
# The one stat notes and primetime splits are about, per position.
MAIN_STAT = {"QB": "passing_yards", "RB": "rushing_yards", "WR": "receiving_yards",
             "TE": "receiving_yards"}


def role_group(role):
    """"WR2" -> "WR", "QB1" -> "QB" (a plain position like "TE" stays as is)."""
    return role.rstrip("0123456789")


def main_stat_expr():
    """Polars expr: the MAIN_STAT of each row's `role` (null for TEAM etc.)."""
    return pl.col("role").str.replace(r"\d+$", "").replace_strict(MAIN_STAT, default=None)

STAT_LABELS = {
    "fantasy_points": "fantasy pts",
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
    scoring: str  # "ppr" / "half" / "standard"
    through_week: int  # stats use weeks 1..through_week of the game's season
    message: str | None = None  # e.g. week-1 "no prior games" (tables are then empty)
    team_table: pl.DataFrame = field(default_factory=pl.DataFrame)
    positions: dict = field(default_factory=dict)  # "QB"/"RB"/"WR"/"TE" -> long table, both teams
    splits: pl.DataFrame = field(default_factory=pl.DataFrame)  # primetime splits for projected holders
    # team -> {"rows": Injuries-section rows, "message": data warning or None}.
    # Empty when no injury data was passed in.
    injuries: dict = field(default_factory=dict)
    notes: list = field(default_factory=list)
    footnotes: list = field(default_factory=list)
    # Backtest mean absolute error of Proj pts before this week (None = no backtest).
    typical_miss: float | None = None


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
    }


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
    fantasy = matchup.filter(
        pl.col("stat") == main_stat_expr(), pl.col("defense_vs_league").is_not_null(),
    )
    favorable = fantasy.filter(pl.col("defense_vs_league") >= EDGE_PCT).sort(
        "defense_vs_league", descending=True).head(MAX_EDGE_NOTES)
    unfavorable = fantasy.filter(pl.col("defense_vs_league") <= -EDGE_PCT).sort(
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


def projection_footnote(backtest_results, game, approach=projection.DEFAULT_APPROACH):
    """'Proj pts' footnote: what the projection is + its backtest typical miss,
    using only backtest weeks before this game's week."""
    text = f"Proj pts = projection, not a promise: {projection.APPROACH_TEXT[approach]}"
    miss = None
    if backtest_results is not None:
        miss = backtest.typical_miss(backtest_results, game["week"], approach)
    if miss is None:
        return (text + f" No backtest weeks before week {game['week']} saved "
                "(run `uv run python -m nflmodel.backtest`).")
    mae, first, last = miss
    return (text + f" Typical miss ±{mae:.1f} pts (backtest mean absolute error, "
            f"{game['season']} weeks {first}-{last}, incl. projected players who didn't play). "
            f"Proj pts* = fewer than {SMALL} games in this role: partly based on his other "
            "games, so less reliable.")


def build_footnotes(through_week, season, injury_line=None):
    return [
        f"Season-to-date: {season} weeks 1-{through_week} only.",
        f"Marked * = small sample: fewer than {SMALL} games "
        "(player, defense, or either primetime side).",
        "Rank = defense's place among all defenses by amount allowed; 1 = fewest allowed. "
        "For fantasy pts/yards/TDs that is the toughest; for volume stats "
        "(pass att, carries, targets) it just means fewest allowed (often game script).",
        "Offense rank: 1 = most per game.",
        "Player avg covers all his games in any role; 'In role' = games he held this role.",
        "Pass yards are gross (sack yards not subtracted). Points allowed include D/ST TDs "
        "scored against that offense.",
        injury_line or injury_footnote(None, None),
        f"Primetime splits use the last {primetime.SEASONS_FOR_SPLITS} REG seasons, cut at "
        f"week {through_week} of {season}.",
    ]


# ---------- builder ----------

def add_projections(matchup, game, holders, backups, weather_info, history):
    """Add `projection` (pts) to every role row, incl. 'if he sits' backups."""
    targets = [projection.game_targets(game, holders)]
    for team, team_backups in backups.items():
        for _, backup_holders in team_backups:
            targets.append(projection.game_targets(game, {team: backup_holders}))
    targets = pl.concat(targets).unique(["team", "role", "player_id"])
    if targets.height == 0:
        return matchup.with_columns(pl.lit(None, dtype=pl.Float64).alias("projection"))
    projected = projection.project_holders(targets, history, weather_info)
    projected = projected.select("team", "role", "player_id", "projection", "in_role_games")
    return matchup.join(projected, on=["team", "role", "player_id"], how="left",
                        maintain_order="left")


def build_report_data(game, clean, role_stats, team_games, splits, weather_info, scoring="ppr",
                      injury_data=None, projection_data=None):
    """Pure builder: every input already loaded. `game` = flag_primetime schedules row.

    Matchup tables are cut at the game's week - 1 here; `splits` must already be
    cut (build_report passes through_week to primetime.load_splits).
    `injury_data`: {"injuries": df, "rosters": df, "downloaded": datetime} or
    None (= no injury check). Only rows for the game's own week are used.
    `projection_data`: {"history": projection.load_history(), "backtest": saved
    backtest results or None}, or None (= no projections).
    """
    through_week = game["week"] - 1
    header = build_header(game, weather_info)
    report = Report(header=header, scoring=scoring, through_week=through_week)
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
    if projection_data is not None:
        matchup = add_projections(matchup, game, holders, backups, weather_info,
                                  projection_data["history"])
    report.team_table = team_table(matchup, team_games, through_week)
    report.positions = position_tables(matchup)
    report.splits = holder_splits(holders, splits)
    # "if he sits" rows are alternatives, not extra matchups: keep them out of edge notes.
    main_rows = matchup.filter(pl.col("if_sits").is_null())
    report.notes = injury_notes + build_notes(main_rows, report.splits, weather_info,
                                              game["is_primetime"])
    # For a game weeks ahead, only weeks already played have data.
    data_week = role_stats.filter(pl.col("week") <= through_week)["week"].max()
    injury_line = injury_footnote(injury_data, game["week"])
    report.footnotes = build_footnotes(data_week, game["season"], injury_line)
    if projection_data is not None:
        report.footnotes.append(projection_footnote(projection_data["backtest"], game))
        if projection_data["backtest"] is not None:
            miss = backtest.typical_miss(projection_data["backtest"], game["week"])
            report.typical_miss = miss[0] if miss else None
    return report


def build_report(game_id, scoring="ppr", now=None, get=None):
    """Load cached data for the game's season and build its Report."""
    if get is None:
        get = requests.get  # looked up at call time so tests can patch it
    season = int(game_id[:4])
    schedules, clean, role_stats, team_games = defense.load_inputs(season, SCORING[scoring])
    game_table = schedules.filter(pl.col("game_id") == game_id)
    if game_table.height == 0:
        raise ValueError(f"game_id {game_id} not in the {season} schedule")
    game = primetime.flag_primetime(game_table).row(0, named=True)

    through_week = game["week"] - 1
    splits = primetime.load_splits(season=season, through_week=through_week,
                                   scoring=SCORING[scoring])
    weather_info = weather.weather_for_game(game_id, schedules=schedules, now=now, get=get)
    injury_data = {
        "injuries": ingest.load_injuries(season),
        "rosters": ingest.load_rosters_weekly(season),
        "downloaded": ingest.cached_at("injuries", season),
    }
    projection_data = {
        "history": projection.load_history(season, SCORING[scoring]),
        "backtest": backtest.load_results(season, scoring),
    }
    return build_report_data(game, clean, role_stats, team_games, splits, weather_info, scoring,
                             injury_data, projection_data)


# ---------- display tables (strings; shared by text + Streamlit) ----------

def _games(count, in_role=None, role=None):
    text = str(count)
    if in_role is not None:
        text += f" ({in_role} as {role})"
    if count < SMALL:
        text += "*"
    return text


def stat_label(stat, scoring):
    if stat == "fantasy_points":
        return f"fantasy pts ({SCORING_LABEL[scoring]})"
    return STAT_LABELS.get(stat, stat)


def format_team_table(table, scoring):
    rows = []
    for row in table.iter_rows(named=True):
        rows.append({
            "Offense": row["team"],
            "Stat": stat_label(row["stat"], scoring),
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


def format_role_table(table, scoring):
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
            "Stat": stat_label(row["stat"], scoring),
            "Avg": _fmt(row["player_avg"]),
            "Proj pts": _proj_text(row) if row["stat"] == "fantasy_points" else "",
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


def format_splits_table(splits, scoring):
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
        f"- Scoring: {SCORING_LABEL[report.scoring]}",
    ]
    if report.message:
        lines += ["", report.message]
        return "\n".join(lines) + "\n"

    if report.injuries:
        lines += ["", "## Injuries", ""]
        messages, rows = injury_lines(report)
        lines += messages
        if rows:
            lines += ["", table_text(format_injury_table(rows))]

    lines += ["", "## Team offense vs opponent defense (per game)", "",
              table_text(format_team_table(report.team_table, report.scoring))]
    for group, table in report.positions.items():
        if table.height == 0:
            continue
        lines += ["", f"## {group}", "", table_text(format_role_table(table, report.scoring))]

    if header["is_primetime"]:
        title = f"## Primetime splits — this game is {header['slot']}"
    else:
        title = "## Primetime splits (reference only: this game is in a regular slot)"
    lines += ["", title, ""]
    if report.splits.height:
        lines.append(table_text(format_splits_table(report.splits, report.scoring)))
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
    parser.add_argument("--scoring", choices=list(SCORING), default="ppr")
    args = parser.parse_args(argv)

    try:
        if args.game_id:
            game_id = args.game_id
        elif args.game:
            week = args.week or nflreadpy.get_current_week()
            game_id = resolve_game_id(ingest.load_schedules(), args.game, week)
        else:
            parser.error("give --game AWAY@HOME (optionally --week N) or --game-id")
        report = build_report(game_id, args.scoring)
    except ValueError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    print(render_text(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
