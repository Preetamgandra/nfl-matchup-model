"""Tests for nflmodel.injuries. Toy data first, then one real-cache check."""

import polars as pl

from nflmodel import defense, ingest, injuries, matchups, report
from test_defense import toy_roles, toy_stats
from test_report import NO_WEATHER, toy_game

PRACTICE = {"DNP": "Did Not Participate In Practice",
            "Limited": "Limited Participation in Practice",
            "Full": "Full Participation in Practice"}


def toy_injuries(rows):
    """rows: (week, team, player_id, position, report_status or None, practice short name)."""
    schema = {"team": pl.String, "week": pl.Int64, "gsis_id": pl.String, "position": pl.String,
              "full_name": pl.String, "report_status": pl.String,
              "report_primary_injury": pl.String, "practice_primary_injury": pl.String,
              "practice_status": pl.String}
    return pl.DataFrame(
        [{"team": t, "week": w, "gsis_id": p, "position": pos, "full_name": p,
          "report_status": status, "report_primary_injury": "Hamstring" if status else None,
          "practice_primary_injury": "Hamstring", "practice_status": PRACTICE[practice]}
         for w, t, p, pos, status, practice in rows],
        schema=schema,
    )


def toy_rosters(week, team, statuses):
    """statuses: dict player_id -> roster status (ACT, RES, INA, ...)."""
    return pl.DataFrame({"team": [team] * len(statuses), "week": [week] * len(statuses),
                         "gsis_id": list(statuses), "status": list(statuses.values())})


def wr_weeks(players, weeks=range(1, 5)):
    """Same WR order every week: players[0] = WR1, players[1] = WR2, ..."""
    rows = []
    for week in weeks:
        for rank, player in enumerate(players, start=1):
            role = f"WR{rank}" if rank <= 3 else "WR4"
            rows.append((f"g{week}", week, "KC", "DEN", role, player))
    return toy_roles(rows)


def picks(holders):
    return dict(zip(holders["role"], holders["player_id"]))


NO_ROSTER = pl.DataFrame()
SPLITS = pl.DataFrame(schema={
    "player_id": pl.String, "games_prime": pl.Int64, "games_normal": pl.Int64,
    "small_sample": pl.Boolean,
    **{f"{stat}_{part}": pl.Float64 for stat in defense.STAT_COLUMNS
       for part in ["prime", "normal", "diff"]}})


# ---------- projected_role_holders(exclude_ids) ----------

def test_exclude_ids_cascades_roles():
    weekly = wr_weeks(["a", "b", "c", "d"])
    assert picks(matchups.projected_role_holders(weekly, "KC", 4)) == {
        "WR1": "a", "WR2": "b", "WR3": "c"}
    shifted = matchups.projected_role_holders(weekly, "KC", 4, exclude_ids=["a"])
    assert picks(shifted) == {"WR1": "b", "WR2": "c", "WR3": "d"}


def test_exclude_ids_keeps_recent_window():
    # a: WR1 weeks 1-6; b: WR1 weeks 7-10 (a was WR2 then); c: WR2 weeks 1-6 only.
    rows = [(f"g{w}", w, "KC", "DEN", "WR1", "a") for w in range(1, 7)]
    rows += [(f"g{w}", w, "KC", "DEN", "WR2", "c") for w in range(1, 7)]
    rows += [(f"g{w}", w, "KC", "DEN", "WR1", "b") for w in range(7, 11)]
    rows += [(f"g{w}", w, "KC", "DEN", "WR2", "a") for w in range(7, 11)]
    holders = matchups.projected_role_holders(toy_roles(rows), "KC", 10, exclude_ids=["b"])
    # The window is still weeks 7-10 (decided before excluding b), so a is WR1
    # and c (no recent games) does not jump ahead of anyone.
    assert picks(holders) == {"WR1": "a", "WR2": "c"}


# ---------- statuses ----------

def test_out_removed_and_roles_cascade():
    weekly = wr_weeks(["a", "b", "c", "d"])
    report_rows = toy_injuries([(5, "KC", "a", "WR", "Out", "DNP")])
    view = injuries.team_injury_view(weekly, report_rows, NO_ROSTER, "KC", 5)
    assert picks(view["holders"]) == {"WR1": "b", "WR2": "c", "WR3": "d"}
    assert view["rows"][0]["status"] == "OUT"
    assert view["rows"][0]["effect"] == "WR1 a OUT -> b projected WR1"
    assert view["backups"] == []


def test_doubtful_removed_but_listed():
    weekly = wr_weeks(["a", "b", "c", "d"])
    report_rows = toy_injuries([(5, "KC", "b", "WR", "Doubtful", "DNP")])
    view = injuries.team_injury_view(weekly, report_rows, NO_ROSTER, "KC", 5)
    assert picks(view["holders"]) == {"WR1": "a", "WR2": "c", "WR3": "d"}
    assert [(r["player"], r["status"]) for r in view["rows"]] == [("b", "DOUBTFUL")]
    assert "DOUBTFUL -> c projected WR2" in view["rows"][0]["effect"]


def test_questionable_kept_with_backup():
    weekly = wr_weeks(["a", "b", "c", "d"])
    report_rows = toy_injuries([(5, "KC", "a", "WR", "Questionable", "Limited")])
    view = injuries.team_injury_view(weekly, report_rows, NO_ROSTER, "KC", 5)
    assert picks(view["holders"]) == {"WR1": "a", "WR2": "b", "WR3": "c"}
    assert view["holders"].filter(pl.col("player_id") == "a")["status"][0] == "Q"

    assert len(view["backups"]) == 1
    name, backup = view["backups"][0]
    assert name == "a"
    assert picks(backup) == {"WR1": "b", "WR2": "c", "WR3": "d"}  # same as excluding a
    assert "latest practice: Limited" in view["notes"][0]
    assert "If he sits: b WR1, c WR2, d WR3" in view["notes"][0]


def test_roster_reserve_is_out_and_ina_is_ignored():
    weekly = wr_weeks(["a", "b", "c", "d"])
    roster = toy_rosters(5, "KC", {"a": "RES", "b": "INA", "c": "ACT", "d": "ACT"})
    view = injuries.team_injury_view(weekly, toy_injuries([]), roster, "KC", 5)
    # a on IR -> out. b's INA (game-day inactive) is after-the-fact info -> ignored.
    assert picks(view["holders"]) == {"WR1": "b", "WR2": "c", "WR3": "d"}
    assert "reserve list" in view["rows"][0]["reason"]


def test_missing_week_roster_falls_back_to_latest_earlier_week():
    # Report for week 6 before the week-6 roster exists: a went on IR in week 5,
    # so he must not come back as WR1. A week-7 roster must never be used.
    weekly = wr_weeks(["a", "b", "c", "d"])
    roster = pl.concat([
        toy_rosters(4, "KC", {"a": "ACT", "b": "ACT", "c": "ACT", "d": "ACT"}),
        toy_rosters(5, "KC", {"a": "RES", "b": "ACT", "c": "ACT", "d": "ACT"}),
        toy_rosters(7, "KC", {"a": "ACT", "b": "CUT", "c": "ACT", "d": "ACT"}),
    ])
    view = injuries.team_injury_view(weekly, toy_injuries([]), roster, "KC", 6)
    assert picks(view["holders"]) == {"WR1": "b", "WR2": "c", "WR3": "d"}
    assert "uses the week 5 roster" in view["message"]


def test_not_on_roster_is_out_but_old_players_not_listed():
    # a was WR1 weeks 1-4, then traded; old-timer z had one WR4 game in week 1.
    weekly = wr_weeks(["a", "b", "c", "d"])
    weekly = pl.concat([weekly, toy_roles([("g1", 1, "KC", "DEN", "WR4", "z")])])
    roster = toy_rosters(5, "KC", {"b": "ACT", "c": "ACT", "d": "ACT"})
    view = injuries.team_injury_view(weekly, toy_injuries([]), roster, "KC", 5)
    assert picks(view["holders"])["WR1"] == "b"
    assert [r["player"] for r in view["rows"]] == ["a"]  # z changed nothing -> not listed
    assert "not on the KC roster" in view["rows"][0]["reason"]


def test_out_with_no_replacement_says_so():
    weekly = toy_roles([(f"g{w}", w, "KC", "DEN", "TE1", "t") for w in range(1, 5)])
    report_rows = toy_injuries([(5, "KC", "t", "TE", "Out", "DNP")])
    view = injuries.team_injury_view(weekly, report_rows, NO_ROSTER, "KC", 5)
    assert view["holders"].height == 0
    assert view["rows"][0]["effect"] == "TE1 t OUT -> no other TE1 candidate in data"


def test_qb_out_backup_takes_qb1():
    rows = [(f"g{w}", w, "KC", "DEN", "QB1", "starter") for w in range(1, 5)]
    rows += [(f"g{w}", w, "KC", "DEN", "QB1", "backup") for w in range(5, 6)]
    weekly = toy_roles(rows)
    report_rows = toy_injuries([(6, "KC", "starter", "QB", "Out", "DNP")])
    assert picks(matchups.projected_role_holders(weekly, "KC", 5))["QB1"] == "starter"
    view = injuries.team_injury_view(weekly, report_rows, NO_ROSTER, "KC", 6)
    assert picks(view["holders"])["QB1"] == "backup"


def test_no_injury_data_message():
    weekly = wr_weeks(["a", "b"])
    view = injuries.team_injury_view(weekly, toy_injuries([]), NO_ROSTER, "KC", 5)
    assert "No nflverse injury report for KC week 5" in view["message"]
    assert "NOT confirmed healthy" in view["message"]
    assert "IR/reserve check skipped" in view["message"]

    practice_only = toy_injuries([(5, "KC", "a", "WR", None, "Limited")])
    view = injuries.team_injury_view(weekly, practice_only, NO_ROSTER, "KC", 5)
    assert "no game designations" in view["message"]
    assert view["rows"] == []  # practice entry only -> not a designation


def test_uses_only_the_games_week_injury_report():
    weekly = wr_weeks(["a", "b", "c"], weeks=range(1, 3))
    report_rows = toy_injuries([
        (2, "KC", "b", "WR", "Out", "DNP"),   # last week: already back
        (3, "KC", "c", "WR", "Questionable", "Full"),
        (4, "KC", "a", "WR", "Out", "DNP"),   # next week: unknown at week 3
    ])
    view = injuries.team_injury_view(weekly, report_rows, NO_ROSTER, "KC", 3)
    assert picks(view["holders"]) == {"WR1": "a", "WR2": "b", "WR3": "c"}
    assert [r["player"] for r in view["rows"]] == ["c"]


# ---------- report ----------

def toy_report(injury_rows):
    stats = toy_stats(
        [(f"g{w}", w, "KC", "BUF", p, {"receiving_yards": pts, "receptions": 2})
         for w in [1, 2] for p, pts in [("a", 20), ("b", 10), ("c", 5), ("d", 2)]]
    )
    weekly = wr_weeks(["a", "b", "c", "d"], weeks=[1, 2])
    role_stats = defense.all_role_game_stats(weekly, stats)
    team_games = pl.DataFrame(schema={"game_id": pl.String, "week": pl.Int64, "team": pl.String,
                                      "opponent": pl.String, "rush_yards": pl.Float64,
                                      "pass_yards": pl.Float64, "points": pl.Float64})
    injury_data = {"injuries": toy_injuries(injury_rows), "rosters": NO_ROSTER, "downloaded": None}
    return report.build_report_data(toy_game(week=3), stats, role_stats, team_games,
                                    SPLITS, NO_WEATHER,
                                    injury_data=injury_data)


def test_render_shows_injuries_and_q_marker():
    data = toy_report([(3, "KC", "a", "WR", "Questionable", "Limited"),
                       (3, "KC", "d", "WR", "Out", "DNP")])
    text = report.render_text(data)
    assert "## Injuries" in text
    assert "| QUESTIONABLE |" in text and "| OUT " in text
    assert "a (Q)" in text
    assert "WR1 if a sits" in text
    assert "Questionable: KC WR1 a" in text
    assert "Game-day inactives" in text
    assert "Injuries are not checked" not in text
    # The "if he sits" rows are alternatives: they don't make extra edge notes.
    wr = data.positions["WR"]
    assert wr.filter(pl.col("if_sits") == "a")["player"].unique().sort().to_list() == ["b", "c"]
    assert wr.filter(pl.col("if_sits").is_null())["player"].unique().sort().to_list() == [
        "a", "b", "c"]


def test_render_says_when_no_report():
    text = report.render_text(toy_report([]))
    assert "No nflverse injury report for KC week 3" in text
    assert "No nflverse injury report for DEN week 3" in text


# ---------- real cache ----------

def test_real_load_injuries_has_expected_columns():
    df = ingest.load_injuries()
    for column in ["season", "week", "team", "gsis_id", "full_name", "position",
                   "report_status", "report_primary_injury", "practice_status"]:
        assert column in df.columns, column
    assert set(df["report_status"].drop_nulls()) <= set(injuries.REPORT_STATUS)
    assert set(df["practice_status"].drop_nulls()) <= set(injuries.PRACTICE_SHORT)
    assert df.group_by("season", "week", "team", "gsis_id").len()["len"].max() == 1
