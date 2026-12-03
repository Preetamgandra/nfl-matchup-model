"""Injury / inactive check for projected role-holders.

Inputs for a week-W game (both published before that game, so no leakage):
- nflverse injury report for week W (`ingest.load_injuries`): report_status
  Out / Doubtful / Questionable (null = no game designation) + practice status.
- rosters_weekly for week W: `status` ACT = active roster (INA = game-day
  inactive is ignored: it only exists after the fact). Anything else
  (RES = reserve lists like IR/PUP/suspended, DEV = practice squad, CUT, ...)
  or not on the team's roster that week -> can't play.

Rules:
- OUT (report Out, or not on the active roster) -> removed; the next player in line moves up.
- DOUBTFUL -> removed too (rarely plays), but still listed in the Injuries section.
- QUESTIONABLE -> kept as the projected holder ("Q"), plus a backup projection
  with him excluded ("if he sits"). No play probabilities are made up.
- No designation -> normal.
Game-day inactives (~90 min before kickoff) are NOT in this data.
"""

import polars as pl

from nflmodel import matchups

OUT = "OUT"
DOUBTFUL = "DOUBTFUL"
QUESTIONABLE = "QUESTIONABLE"
REMOVED = [OUT, DOUBTFUL]

REPORT_STATUS = {"Out": OUT, "Doubtful": DOUBTFUL, "Questionable": QUESTIONABLE}
PRACTICE_SHORT = {
    "Did Not Participate In Practice": "DNP",
    "Limited Participation in Practice": "Limited",
    "Full Participation in Practice": "Full",
}
ROSTER_LABELS = {
    "RES": "reserve list (IR/PUP/NFI/suspended)",
    "DEV": "practice squad",
    "CUT": "released",
    "TRD": "traded",
    "RET": "retired",
}
ACTIVE_ROSTER_STATUSES = ["ACT", "INA"]
SKILL_POSITIONS = ["QB", "RB", "FB", "WR", "TE"]


def team_week(df, team, week):
    """Rows of `df` for one team and week (empty if df is None)."""
    if df is None or df.height == 0:
        return pl.DataFrame()
    return df.filter(pl.col("team") == team, pl.col("week") == week)


def latest_roster(rosters, team, week):
    """The team's roster for `week`, or its most recent earlier week if
    week `week` isn't published yet (e.g. a report for next week).

    Returns (roster rows, week used). Week used is None if there is no roster.
    """
    if rosters is None or rosters.height == 0:
        return pl.DataFrame(), None
    team_rows = rosters.filter(pl.col("team") == team, pl.col("week") <= week)
    if team_rows.height == 0:
        return pl.DataFrame(), None
    used_week = team_rows["week"].max()
    return team_rows.filter(pl.col("week") == used_week), used_week


def _injury_info(row, status, reason):
    return {
        "player_id": row["gsis_id"],
        "player_name": row["full_name"],
        "position": row["position"],
        "status": status,
        "injury": row["report_primary_injury"] or row["practice_primary_injury"],
        "practice": PRACTICE_SHORT.get(row["practice_status"], row["practice_status"]),
        "reason": reason,
        "on_report": True,
    }


def player_statuses(team_injuries, team_roster, players, team):
    """dict player_id -> info for players who are OUT / DOUBTFUL / QUESTIONABLE.

    `players`: dict player_id -> name of the team's candidates (anyone with a
    role game). Designated skill players from the injury report are included
    even if they are not candidates. The roster check is skipped when
    `team_roster` is empty (no roster for that week yet).
    """
    statuses = {}
    for row in team_injuries.iter_rows(named=True):
        status = REPORT_STATUS.get(row["report_status"])
        is_relevant = row["gsis_id"] in players or row["position"] in SKILL_POSITIONS
        if status is not None and is_relevant:
            statuses[row["gsis_id"]] = _injury_info(row, status, f"injury report: {row['report_status']}")

    if team_roster.height == 0:
        return statuses
    roster_status = dict(zip(team_roster["gsis_id"], team_roster["status"]))
    for player_id, name in players.items():
        status = roster_status.get(player_id)
        # INA = game-day inactive. Only past weeks have it (set ~90 min before
        # kickoff); using it would make backtests know more than a live report.
        if status in ACTIVE_ROSTER_STATUSES:
            continue
        if status is None:
            reason = f"not on the {team} roster this week"
        else:
            reason = f"roster: {ROSTER_LABELS.get(status, status)}"
        info = statuses.get(player_id) or {
            "player_id": player_id, "player_name": name, "position": None,
            "injury": None, "practice": None, "on_report": False,
        }
        if player_id in statuses:
            reason = f"{info['reason']}; {reason}"
        statuses[player_id] = {**info, "status": OUT, "reason": reason}
    return statuses


def add_status_column(holders, statuses):
    """Add `status` = "Q" for questionable holders (None otherwise)."""
    if holders.height == 0:  # team with no games yet
        return holders
    marks = []
    for player_id in holders["player_id"]:
        info = statuses.get(player_id)
        is_q = info is not None and info["status"] == QUESTIONABLE
        marks.append("Q" if is_q else None)
    return holders.with_columns(pl.Series("status", marks, dtype=pl.String))


def changed_roles(before, after):
    """Rows of `after` whose role is held by a different player than in `before`."""
    if after.height == 0 or before.height == 0:
        return after
    old = before.select("role", pl.col("player_id").alias("old_id"),
                        pl.col("player_name").alias("old_name"))
    joined = after.join(old, on="role", how="left", maintain_order="left")
    return joined.filter(pl.col("old_id").is_null() | (pl.col("old_id") != pl.col("player_id")))


def report_message(team_injuries, team_roster, team, week, roster_week=None):
    """Say clearly when the data can't confirm who is healthy (None = report looks complete)."""
    messages = []
    if team_injuries.height == 0:
        messages.append(f"No nflverse injury report for {team} week {week} yet: "
                        "players are NOT confirmed healthy.")
    elif team_injuries["report_status"].is_null().all():
        messages.append(f"{team} week {week} report has practice entries but no game "
                        "designations (Out/Doubtful/Questionable). Either the final report "
                        "isn't out yet (usually 1-2 days before kickoff) or it listed none.")
    if team_roster.height == 0:
        messages.append(f"No {team} roster found: IR/reserve check skipped.")
    elif roster_week is not None and roster_week < week:
        messages.append(f"No {team} week {week} roster yet: IR/reserve check uses "
                        f"the week {roster_week} roster.")
    return " ".join(messages) or None


def team_injury_view(role_stats, injuries, rosters, team, week):
    """Injury-adjusted projection for one team in a week-`week` game.

    Returns a dict:
    - holders: projected holders with OUT/DOUBTFUL removed, `status` "Q" marked
    - backups: list of (Q player name, changed holders if he sits)
    - rows: Injuries-section rows (player, status, injury, practice, effect)
    - message: data-availability warning or None
    - notes: one report note per questionable starter

    Not flagged: players who missed the last game with no designation. Telling
    "missed" from "played, no stats" needs snap counts; skipped for now.
    """
    through_week = week - 1
    team_games = role_stats.filter(pl.col("team") == team, pl.col("week") <= through_week)
    players = dict(zip(team_games["player_id"], team_games["player_name"]))
    positions = dict(zip(team_games["player_id"], team_games["role"].str.slice(0, 2)))
    team_injuries = team_week(injuries, team, week)
    team_roster, roster_week = latest_roster(rosters, team, week)
    statuses = player_statuses(team_injuries, team_roster, players, team)

    removed = [pid for pid, info in statuses.items() if info["status"] in REMOVED]
    base = matchups.projected_role_holders(role_stats, team, through_week)
    holders = matchups.projected_role_holders(role_stats, team, through_week, exclude_ids=removed)
    holders = add_status_column(holders, statuses)

    effects = {}  # player_id -> text for the Injuries table
    new_holder = {}
    if holders.height:
        new_holder = dict(zip(holders["role"], holders["player_name"]))
    for row in base.iter_rows(named=True):
        if row["player_id"] in removed:
            status = statuses[row["player_id"]]["status"]
            if row["role"] in new_holder:
                after = f"{new_holder[row['role']]} projected {row['role']}"
            else:
                after = f"no other {row['role']} candidate in data"
            effects[row["player_id"]] = f"{row['role']} {row['player_name']} {status} -> {after}"

    backups = []
    notes = []
    for holder in holders.iter_rows(named=True):
        if holder["status"] != "Q":
            continue
        info = statuses[holder["player_id"]]
        if_sits = matchups.projected_role_holders(
            role_stats, team, through_week, exclude_ids=removed + [holder["player_id"]])
        changed = changed_roles(holders, if_sits)
        if changed.height:
            changed = add_status_column(changed, statuses).select(holders.columns)
        backups.append((holder["player_name"], changed))
        moves = ", ".join(f"{r['player_name']} {r['role']}" for r in changed.iter_rows(named=True))
        moves = moves or "no replacement in data"
        effects[holder["player_id"]] = (f"projected {holder['role']} (Q, may play); "
                                        f"if he sits: {moves}")
        notes.append(f"Questionable: {team} {holder['role']} {holder['player_name']} "
                     f"({info['injury'] or 'injury n/a'}; latest practice: "
                     f"{info['practice'] or 'n/a'}) may play. If he sits: {moves} "
                     "(see 'if he sits' rows).")

    rows = []
    for player_id, info in statuses.items():
        # Off-roster players (cut, traded, IR from weeks ago) only matter if
        # they would otherwise have been projected.
        if not info["on_report"] and player_id not in effects:
            continue
        rows.append({
            "team": team,
            "player": info["player_name"],
            "position": info["position"] or positions.get(player_id),
            "status": info["status"],
            "injury": info["injury"],
            "practice": info["practice"],
            "reason": info["reason"],
            "effect": effects.get(player_id, ""),
        })
    # Projected starters first, then by status.
    order = {OUT: 0, DOUBTFUL: 1, QUESTIONABLE: 2}
    rows.sort(key=lambda r: (r["effect"] == "", order[r["status"]], r["player"] or ""))

    return {
        "holders": holders,
        "backups": backups,
        "rows": rows,
        "message": report_message(team_injuries, team_roster, team, week, roster_week),
        "notes": notes,
    }
