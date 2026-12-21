"""Tests for nflmodel.report. Toy data first, then real-cache checks (no network)."""

from datetime import datetime, timedelta

import polars as pl
import pytest

from nflmodel import defense, ingest, matchups, report, roles


class FakeResponse:
    def __init__(self, data):
        self.data = data

    def raise_for_status(self):
        pass

    def json(self):
        return self.data


def fake_get(url, params=None, timeout=None):
    """Open-Meteo stand-in: 40F, 5 mph wind, 10% precip for every hour asked."""
    start = datetime.fromisoformat(params["start_hour"])
    end = datetime.fromisoformat(params["end_hour"])
    times = []
    hour = start
    while hour <= end:
        times.append(hour.strftime("%Y-%m-%dT%H:%M"))
        hour += timedelta(hours=1)
    return FakeResponse({"hourly": {
        "time": times,
        "temperature_2m": [40.0] * len(times),
        "wind_speed_10m": [5.0] * len(times),
        "precipitation_probability": [10.0] * len(times),
    }})


NO_WEATHER = {"source": "test", "roof": "outdoors", "temp_f": 50.0, "wind_mph": 5.0,
              "precip_pct": None, "flags": [], "note": "Outdoors: 50F, wind 5 mph."}


def toy_game(week=3, is_primetime=False):
    return {"game_id": f"2026_{week:02d}_KC_DEN", "season": 2026, "week": week,
            "away_team": "KC", "home_team": "DEN", "gameday": "2026-09-20",
            "gametime": "20:20", "is_primetime": is_primetime,
            "slot": "SNF" if is_primetime else None}


# ---------- game lookup ----------

TOY_SCHEDULE = pl.DataFrame({
    "season": [2026, 2026, 2026],
    "week": [13, 13, 14],
    "game_id": ["2026_13_BUF_NE", "2026_13_HOU_PIT", "2026_14_NE_BUF"],
    "away_team": ["BUF", "HOU", "NE"],
    "home_team": ["NE", "PIT", "BUF"],
})


def test_resolve_game_id_away_at_home_and_week():
    assert report.resolve_game_id(TOY_SCHEDULE, "BUF@NE", 13) == "2026_13_BUF_NE"
    assert report.resolve_game_id(TOY_SCHEDULE, " ne @ buf ", 14) == "2026_14_NE_BUF"


def test_resolve_game_id_unknown_game_errors():
    with pytest.raises(ValueError, match="No NE@BUF game in 2026 week 13.*BUF@NE, HOU@PIT"):
        report.resolve_game_id(TOY_SCHEDULE, "NE@BUF", 13)  # home/away swapped
    with pytest.raises(ValueError, match="AWAY@HOME"):
        report.resolve_game_id(TOY_SCHEDULE, "BUF-NE", 13)


def test_cli_unknown_game_prints_error(capsys):
    assert report.main(["--game", "XXX@YYY", "--week", "13"]) == 1
    assert "No XXX@YYY game" in capsys.readouterr().err


def test_kickoff_text_and_label():
    game = toy_game()
    assert report.kickoff_text(game) == "Sun Sep 20, 8:20 PM ET"
    assert report.game_label(game) == "KC @ DEN — Sun 8:20 PM ET"


# ---------- week 1 ----------

def test_week1_shows_message_not_empty_tables():
    empty = pl.DataFrame(schema={"week": pl.Int64})
    data = report.build_report_data(toy_game(week=1), empty, empty, empty, empty, NO_WEATHER)
    assert "No prior games this season" in data.message
    text = report.render_text(data)
    assert "No prior games this season" in text
    assert "KC @ DEN" in text and "Weather:" in text
    assert "## QB" not in text


# ---------- notes ----------

def edge_row(role, def_allowed, player_games=6, games_in_role=6, def_games=6):
    stat = report.MAIN_STAT[report.role_group(role)]  # notes are about each role's main stat
    return matchups.matchup_row("KC", "DEN", role, f"p_{role}", player_games, stat,
                                player_avg=12, league_avg=10, def_games=def_games,
                                def_allowed=def_allowed, def_rank=5, games_in_role=games_in_role)


def test_matchup_notes_thresholds():
    table = pl.DataFrame([
        edge_row("RB1", 11.5),  # +15% -> favorable
        edge_row("RB2", 11.4),  # +14% -> no note
        edge_row("WR1", 8.5),   # -15% -> unfavorable
        edge_row("WR2", 8.6),   # -14% -> no note
    ])
    notes = report.matchup_notes(table)
    assert len(notes) == 2
    assert notes[0].startswith("Favorable: KC RB1 p_RB1")
    assert "+15% vs league avg 10.0" in notes[0]
    assert "(12.0 rush yds/game) vs DEN, which allows 11.5 rush yds to RB1s" in notes[0]
    assert "1 = fewest allowed" in notes[0]
    assert notes[1].startswith("Unfavorable: KC WR1 p_WR1")


def test_matchup_notes_ignore_non_main_stat_rows():
    targets = dict(edge_row("RB1", 20.0), stat="targets")
    assert report.matchup_notes(pl.DataFrame([targets])) == []


def test_matchup_note_says_avg_covers_all_roles():
    table = pl.DataFrame([edge_row("RB2", 13.0, player_games=10, games_in_role=4)])
    note = report.matchup_notes(table)[0]
    assert "covers all 10 games in any role; only 4 as RB2" in note
    table = pl.DataFrame([edge_row("RB2", 13.0, player_games=10, games_in_role=5)])
    assert "covers all" not in report.matchup_notes(table)[0]


def test_favorable_note_mentions_weak_player():
    weak = matchups.matchup_row("KC", "DEN", "WR3", "p", 10, "receiving_yards",
                                player_avg=4.0, league_avg=5.0, def_games=10,
                                def_allowed=7.0, def_rank=30, games_in_role=8)
    note = report.matchup_notes(pl.DataFrame([weak]))[0]
    assert note.startswith("Favorable") and "His own avg is -20% vs the league avg for WR3s" in note
    strong = dict(weak, player_avg=6.0, def_allowed=3.0, def_rank=2,
                  player_vs_league=0.2, defense_vs_league=-0.4)
    note = report.matchup_notes(pl.DataFrame([strong]))[0]
    assert note.startswith("Unfavorable") and "His own avg is +20%" in note


def toy_splits(rows):
    """rows: (player, games_prime, games_normal, prime rec yds, normal rec yds), in the
    holder_splits shape."""
    return pl.DataFrame([
        {"team": "KC", "role": "WR1", "player_id": name, "player_name": name,
         "games_prime": gp, "games_normal": gn, "small_sample": gp < 3 or gn < 3,
         "stat": "receiving_yards", "prime": p, "normal": n, "diff": p / n - 1}
        for name, gp, gn, p, n in rows
    ])


def test_primetime_notes_thresholds():
    splits = toy_splits([
        ("big", 3, 3, 12.5, 10.0),      # +25%, exactly 3 games each -> note
        ("small", 2, 10, 20.0, 10.0),   # +100% but only 2 primetime games -> no
        ("close", 5, 10, 11.9, 10.0),   # +19% -> no
        ("down", 4, 10, 7.0, 10.0),     # -30% -> note
    ])
    notes = report.primetime_notes(splits)
    assert len(notes) == 2
    assert "down" in notes[0]  # biggest |diff| first
    assert "big" in notes[1] and "(3 games)" in notes[1] and "+25%" in notes[1]
    assert "12.5 rec yds in primetime" in notes[1]


def test_holder_splits_picks_each_roles_main_stat():
    holders = {"KC": pl.DataFrame({"role": ["QB1", "WR1"], "player_id": ["q", "w"],
                                   "player_name": ["Q", "W"]})}
    splits = pl.DataFrame([
        {"player_id": pid, "games_prime": 3, "games_normal": 5, "small_sample": False,
         **{f"{stat}_{part}": value for stat in defense.STAT_COLUMNS
            for part, value in [("prime", base), ("normal", base / 2), ("diff", 1.0)]}}
        for pid, base in [("q", 300.0), ("w", 80.0)]
    ])
    # give each stat its own value so we can tell which one was picked
    splits = splits.with_columns(pl.col("passing_yards_prime") + 1, pl.col("receiving_yards_prime") + 2)
    out = report.holder_splits(holders, splits)
    assert out["stat"].to_list() == ["passing_yards", "receiving_yards"]
    assert out["prime"].to_list() == [301.0, 82.0]


def test_primetime_notes_only_for_primetime_games():
    splits = toy_splits([("big", 5, 5, 20.0, 10.0)])
    empty = pl.DataFrame([edge_row("RB1", 10.0)])
    assert report.build_notes(empty, splits, NO_WEATHER, False) == []
    assert len(report.build_notes(empty, splits, NO_WEATHER, True)) == 1


def test_weather_notes():
    assert report.weather_notes(NO_WEATHER) == []
    windy = {**NO_WEATHER, "flags": ["windy (>= 15 mph)"]}
    assert report.weather_notes(windy) == ["Weather flags: windy (>= 15 mph)."]


# ---------- small-sample markers ----------

def test_small_sample_markers():
    table = pl.DataFrame([
        edge_row("RB1", 12.0, player_games=2, games_in_role=2, def_games=6),
        edge_row("RB2", 12.0, player_games=6, games_in_role=6, def_games=2),
    ])
    shown = report.format_role_table(table)
    assert shown["G (in role)"].to_list() == ["2 (2 as RB1)*", "6 (6 as RB2)"]
    assert shown["Opp allows"].to_list() == ["12.0", "12.0*"]

    shown = report.format_splits_table(toy_splits([("a", 2, 10, 12.0, 10.0)]))
    assert shown["Prime G"][0] == "2*"
    assert shown["Normal G"][0] == "10"


# ---------- toy full report ----------

def test_toy_report_has_every_section():
    from test_defense import toy_roles, toy_stats

    stats = toy_stats([
        ("g1", 1, "KC", "BUF", "a", {"receiving_yards": 10, "receptions": 2}),
        ("g2", 2, "KC", "NE", "a", {"receiving_yards": 20, "receptions": 4}),
        ("g1", 1, "BUF", "KC", "q", {"receiving_yards": 15, "attempts": 30}),
    ])
    weekly = toy_roles([("g1", 1, "KC", "BUF", "WR1", "a"), ("g2", 2, "KC", "NE", "WR1", "a")])
    role_stats = defense.all_role_game_stats(weekly, stats)
    team_games = pl.DataFrame({
        "game_id": ["g1", "g1"], "week": [1, 1], "team": ["KC", "BUF"],
        "opponent": ["BUF", "KC"], "rush_yards": [100.0, 80.0],
        "pass_yards": [250.0, 200.0], "points": [24.0, 17.0],
    })
    splits = pl.DataFrame({
        "player_id": ["a"], "games_prime": [1], "games_normal": [1], "small_sample": [True],
        **{f"{stat}_{part}": [1.0] for stat in defense.STAT_COLUMNS
           for part in ["prime", "normal", "diff"]},
    })
    data = report.build_report_data(toy_game(week=3), stats, role_stats, team_games,
                                    splits, NO_WEATHER)
    text = report.render_text(data)
    for section in ["# KC @ DEN — 2026 Week 3", "Kickoff: Sun Sep 20, 8:20 PM ET — regular slot",
                    "Weather: Outdoors", "## Team offense", "## WR", "## Primetime splits",
                    "## Notes", "## Footnotes", "Injuries are not checked",  # no injury_data passed
                    "1 = fewest allowed", "Pass yards are gross", "D/ST",
                    "## KC defense: last 1 games played (weeks 1) — what DEN faces"]:
        assert section in text, section
    # DEN's defense has no games yet, so it has no last-5 section.
    assert data.defense_last5["DEN"]["games"].height == 0
    assert data.through_week == 2


# ---------- real cache (no network) ----------

def upcoming_game_id():
    """First unplayed outdoor REG game of the current season (skip if none). Outdoor, so the
    faked forecast shows up (an indoor game has no weather numbers)."""
    schedules = ingest.load_schedules()
    upcoming = schedules.filter(pl.col("game_type") == "REG", pl.col("home_score").is_null(),
                                pl.col("week") > 1, pl.col("roof").is_in(["outdoors", "open"]))
    if upcoming.height == 0:
        pytest.skip("no upcoming REG game")
    return upcoming.sort("gameday", "gametime")["game_id"][0]


def test_real_report_renders_all_positions():
    data = report.build_report(upcoming_game_id(), get=fake_get)
    text = report.render_text(data)
    for section in ["## Team offense", "## QB", "## RB", "## WR", "## TE", "## Primetime splits",
                    "## Grades", "defense: last 5 games played", "### vs RB", "## Notes",
                    "## Footnotes"]:
        assert section in text, section
    assert "Forecast: 40F, wind 5 mph, 10% precip chance." in text
    # RBs show both rushing and receiving work
    rb_stats = set(data.positions["RB"]["stat"])
    assert {"carries", "rushing_yards", "targets", "receptions", "receiving_yards"} <= rb_stats


def test_real_past_week_report_has_no_leakage(monkeypatch, tmp_path):
    """A week-8 report built from full data == one built from data cut at week 7."""
    season = 2026
    schedules = ingest.load_schedules(season)
    game_id = schedules.filter(pl.col("week") == 8, pl.col("game_type") == "REG")["game_id"][0]
    first_week8_day = schedules.filter(pl.col("week") == 8)["gameday"].min()

    monkeypatch.setattr(roles, "PROCESSED_DIR", tmp_path)  # don't overwrite the real cache
    monkeypatch.setattr(report.weather, "weather_for_game", lambda *args, **kwargs: NO_WEATHER)
    full_data = report.build_report(game_id)
    # The final score + Results section use the game's own result on purpose (post-game
    # review); everything else must match the cut data.
    assert full_data.results.height > 0
    full_data.results = pl.DataFrame()
    full_data.header["away_score"] = full_data.header["home_score"] = None
    full = report.render_text(full_data)

    original = {name: getattr(ingest, name) for name in
                ["load_schedules", "load_player_stats", "load_snap_counts",
                 "load_rosters_weekly", "load_depth_charts", "load_injuries"]}

    def cut_by_week(name, last_week=7):
        def loader(year=None, refresh=False):
            df = original[name](year)
            if year != season:
                return df
            return df.filter(pl.col("week") <= last_week)
        return loader

    def cut_schedules(year=None, refresh=False):
        df = original["load_schedules"](year)
        if year != season:
            return df
        future = pl.col("week") >= 8
        blank = [pl.when(future).then(None).otherwise(pl.col(c)).alias(c)
                 for c in ["home_score", "away_score", "result", "total"]]
        return df.with_columns(blank)

    def cut_depth(year=None, refresh=False):
        df = original["load_depth_charts"](year)
        if year != season:  # earlier seasons (projection training data) are complete
            return df
        return df.filter(pl.col("dt") < first_week8_day)

    monkeypatch.setattr(ingest, "load_schedules", cut_schedules)
    monkeypatch.setattr(ingest, "load_player_stats", cut_by_week("load_player_stats"))
    monkeypatch.setattr(ingest, "load_snap_counts", cut_by_week("load_snap_counts"))
    # The week-8 roster and injury report are published before week-8 games, so
    # they may be used; anything from week 9 on must not change the report.
    monkeypatch.setattr(ingest, "load_rosters_weekly", cut_by_week("load_rosters_weekly", 8))
    monkeypatch.setattr(ingest, "load_injuries", cut_by_week("load_injuries", 8))
    monkeypatch.setattr(ingest, "load_depth_charts", cut_depth)
    # Scheme section: this season's pbp (sacks + QB hits) and FTN (blitz) cut at week 7 too.
    original_cached = ingest.load_cached

    def cut_cached(name, load_function, year, *args, **kwargs):
        df = original_cached(name, load_function, year, *args, **kwargs)
        if year == season and name in ["pbp", "ftn_charting"]:
            return df.filter(pl.col("week") <= 7)
        return df
    monkeypatch.setattr(ingest, "load_cached", cut_cached)

    # sanity: the cut really removed later weeks
    assert ingest.load_player_stats(season)["week"].max() == 7
    truncated = report.render_text(report.build_report(game_id))

    assert "weeks 1-7 only" in full
    assert "## Scheme (coverage) matchups" in full and "weeks 1-7 (" in full
    assert truncated == full


def test_header_carries_weather_numbers_and_slot_code():
    header = report.build_header(toy_game(is_primetime=True), NO_WEATHER)
    assert header["temp_f"] == 50.0 and header["wind_mph"] == 5.0
    assert header["precip_pct"] is None and header["roof"] == "outdoors"
    assert header["weather_source"] == "test"
    assert header["slot_code"] == "SNF" and header["slot"] == "SNF (primetime)"


def test_real_report_projects_every_stat_with_typical_miss():
    data = report.build_report(upcoming_game_id(), get=fake_get)
    assert data.header["temp_f"] == 40 and data.header["wind_mph"] == 5
    assert data.header["precip_pct"] == 10
    rows = pl.concat(data.positions.values())
    main = rows.filter(pl.col("if_sits").is_null())
    assert main["projection"].null_count() == 0
    assert set(main["method"]) <= {"formula", "season_avg"}
    if report.backtest.load_results() is not None:
        assert main["typical_miss"].null_count() == 0 and (main["typical_miss"] > 0).all()
    # Grades: every main holder of both teams, ranked by expected output.
    assert data.grades.height == main.select("team", "role").unique().height
    assert data.grades["expected_pct"].to_list() == sorted(data.grades["expected_pct"], reverse=True)
    # The game's projections inside the week's grading pool equal its own table's.
    table_main = main.filter(pl.col("stat") == report.main_stat_expr()).select(
        "team", "role", pl.col("projection").alias("table_projection"))
    joined = data.grades.join(table_main, on=["team", "role"])
    assert joined.height == data.grades.height
    assert joined["projection"].to_list() == pytest.approx(joined["table_projection"].to_list())
    # Season-avg main stats carry no beats-normal grade; small-sample flag is present.
    no_formula = data.grades.filter(pl.col("method") == "season_avg")
    assert no_formula["normal_grade"].null_count() == no_formula.height
    assert "small_sample" in data.grades.columns


# ---------- results (final games) ----------

def test_score_text():
    header = {"game_id": "2026_13_KC_LA", "away_score": 17, "home_score": 10}
    assert report.score_text(header) == "Final: KC 17 – LA 10 (KC won)"
    assert report.score_text({**header, "home_score": 17}).endswith("(tie)")
    assert report.score_text({**header, "away_score": None, "home_score": None}) is None


def test_game_results_actual_vs_avg_and_projection():
    rows = pl.DataFrame([
        {**matchups.matchup_row("KC", "LA", "WR1", "A", 5, stat, player_avg=avg, league_avg=1,
                                def_games=5, def_allowed=1, def_rank=1, player_id="a"),
         "projection": proj}
        for stat, avg, proj in [("receiving_yards", 50.0, 60.0), ("receptions", 4.0, 5.0)]
    ] + [
        {**matchups.matchup_row("KC", "LA", "WR2", "B", 5, "receiving_yards", player_avg=30.0,
                                league_avg=1, def_games=5, def_allowed=1, def_rank=1,
                                player_id="b"), "projection": 30.0},
    ])
    clean = pl.DataFrame({"game_id": ["g", "other"], "player_id": ["a", "b"],
                          **{stat: [0.0, 5.0] for stat in defense.STAT_COLUMNS}})
    clean = clean.with_columns(pl.Series("receiving_yards", [75.0, 5.0]),
                               pl.Series("receptions", [6.0, 1.0]))
    out = report.game_results(rows, clean, "g")
    a_rows = out.filter(pl.col("player_id") == "a")
    yards = a_rows.filter(pl.col("stat") == "receiving_yards").row(0, named=True)
    assert yards["actual"] == 75.0 and yards["diff_pct"] == pytest.approx(0.5)
    assert yards["proj_miss"] == pytest.approx(15.0)  # every stat has a projection now
    catches = a_rows.filter(pl.col("stat") == "receptions").row(0, named=True)
    assert catches["proj_miss"] == pytest.approx(1.0)
    b_row = out.filter(pl.col("player_id") == "b").row(0, named=True)
    assert b_row["actual"] is None  # no stat line in game "g" (his row is another game)
    summary = report.results_summary(out)
    assert "rec yds 15.0 (1 players)" in summary and "1 with no stats" in summary


def test_real_final_game_has_results():
    data = report.build_report("2026_13_KC_LA", get=fake_get)
    assert data.header["away_score"] is not None
    assert data.results.height > 0
    assert data.results["actual"].is_not_null().any()


def test_scheme_section_text():
    profile = {"team": "DEN", "caller": "Coach X", "flags": ["NEW DEF COACH"],
               "source": "Coach X's defenses: DEN 2025", "through_week": 2, "dropbacks": 60,
               "blitz_pct": 0.25, "sacks_hits_pct": 0.1,
               "mix": pl.DataFrame({"coverage": ["COVER_3", "COVER_1"], "share": [0.6, 0.4]})}
    edges = pl.DataFrame({
        "team": ["KC", "KC"], "opponent": ["DEN", "DEN"], "role": ["WR1", "WR2"],
        "player_id": ["a", "b"], "player": ["A", "B"], "label": [None, "LIMITED DATA"],
        "edge": [0.1, None], "player_ypt": [8.8, None], "league_ypt": [8.0, None],
        "mix_covered": [0.6, None], "past_targets": [50, 3]})
    split = pl.DataFrame({"coverage": ["COVER_3"], "games": [5], "targets": [9], "ypt": [9.0],
                          "td_rate": [0.1], "shown_ypt": [8.2], "shown_td_rate": [0.05],
                          "status": ["VALID"]})
    data = report.Report(header={}, through_week=2)
    data.scheme = {"defenses": {"KC": {**profile, "team": "KC", "flags": []}, "DEN": profile},
                   "edges": edges, "splits": {"a": split, "b": split}}
    text = "\n".join(report.scheme_lines(data))
    for part in ["## Scheme (coverage) matchups", "DEN defense** (vs KC): play-caller Coach X "
                 "[NEW DEF COACH]", "COVER_3 60%, COVER_1 40%", "blitz 25%, sacks + QB hits 10%",
                 "+10%", "LIMITED DATA", "Covers % of mix"]:
        assert part in text, part
    assert report.scheme_lines(report.Report(header={}, through_week=2)) == []


def test_scheme_footnotes_shared_and_mix_helpers():
    footnotes = report.scheme_footnotes()
    assert len(footnotes) == 4 and "not a full pressure rate" in footnotes[2]
    mix = pl.DataFrame({"coverage": ["COVER_3", "COVER_1", "COMBO", "BLOWN"],
                        "share": [0.5, 0.3, 0.15, 0.05]})
    top = report.mix_rows(mix, top=2)
    assert [label for label, _ in top] == ["COVER_3", "COVER_1", "Other"]
    assert abs(top[2][1] - 0.2) < 1e-9
    assert report.mix_rows(mix) == list(zip(mix["coverage"], mix["share"]))
    assert abs(report.unsplit_share(mix) - 0.2) < 1e-9


def test_coverage_avg_row_weights_rates_by_targets():
    splits = pl.DataFrame({"coverage": ["COVER_1", "COVER_0"], "games": [10, 4],
                           "targets": [30, 10], "ypt": [10.0, 2.0], "td_rate": [0.1, 0.5],
                           "league_ypt": [8.0, 4.0]})
    avg = report.coverage_avg_row(splits)
    assert avg["games"] == 7 and avg["targets"] == 20
    assert avg["ypt"] == pytest.approx((300 + 20) / 40)       # not the plain mean (6.0)
    assert avg["td_rate"] == pytest.approx((3 + 5) / 40)
    assert avg["league_ypt"] == pytest.approx((240 + 40) / 40)
    assert report.coverage_avg_row(splits.with_columns(pl.lit(0).alias("targets"))) is None


def test_coverage_avg_row_box_columns_weight_by_carries():
    splits = pl.DataFrame({"box": ["Light", "Normal", "Stacked"], "games": [10, 8, 3],
                           "carries": [60, 30, 0], "ypc": [5.0, 4.0, None],
                           "td_rate": [0.05, 0.1, None], "league_ypc": [4.5, 4.0, 3.2]})
    avg = report.coverage_avg_row(splits, count="carries", ypt="ypc", league="league_ypc")
    assert avg["games"] == 7 and avg["carries"] == 30
    assert avg["ypc"] == pytest.approx((300 + 120) / 90)
    assert avg["td_rate"] == pytest.approx((3 + 3) / 90)
    assert avg["league_ypc"] == pytest.approx((270 + 120) / 90)  # 0-carry Stacked weighs 0
    mix = pl.DataFrame({"box": ["Normal", "Light"], "share": [0.6, 0.4]})
    assert report.box_mix_rows(mix) == [("Light", 0.4), ("Normal", 0.6), ("Stacked", 0)]


def test_scheme_edge_avg_row_skips_players_without_edge():
    edges = pl.DataFrame({"edge": [0.10, -0.02, None], "player_ypt": [9.0, 7.0, None],
                          "league_ypt": [8.0, 7.2, None], "mix_covered": [0.9, 0.8, None]})
    avg = report.scheme_edge_avg_row(edges)
    assert avg["players"] == 2
    assert avg["edge"] == pytest.approx(0.04) and avg["player_ypt"] == pytest.approx(8.0)
    assert avg["mix_covered"] == pytest.approx(0.85)
    assert report.scheme_edge_avg_row(edges.filter(pl.col("edge").is_null())) is None


def test_scheme_section_rush_before_receiving():
    profile = {"team": "DEN", "caller": "Coach X", "flags": [], "source": "s", "through_week": 5,
               "dropbacks": 0, "mix": pl.DataFrame({"coverage": ["COVER_3"], "share": [1.0]}),
               "box_mix": pl.DataFrame({"box": ["Normal", "Light"], "share": [0.6, 0.4]}),
               "box_source": "DEN 2026 run plays under Coach X, weeks 1-5 (5 games)"}
    rush = pl.DataFrame({
        "team": ["KC", "KC"], "opponent": ["DEN", "DEN"], "role": ["RB1", "RB2"],
        "player_id": ["r", "s"], "player": ["R", "S"], "label": [None, "ROOKIE"],
        "edge": [0.05, None], "player_ypc": [4.4, None], "league_ypc": [4.2, None],
        "mix_covered": [1.0, None], "carries": [300, 0]})
    split = pl.DataFrame({"box": ["Light"], "games": [5], "carries": [40], "ypc": [4.5],
                          "td_rate": [0.02], "shown_ypc": [4.4], "shown_td_rate": [0.02],
                          "status": ["VALID"]})
    edges = pl.DataFrame({
        "team": ["KC"], "opponent": ["DEN"], "role": ["RB1"], "player_id": ["r"], "player": ["R"],
        "label": ["LIMITED DATA"], "edge": [None], "player_ypt": [None], "league_ypt": [None],
        "mix_covered": [None], "past_targets": [3]}, schema_overrides={"edge": pl.Float64})
    cov = pl.DataFrame({"coverage": ["COVER_3"], "games": [1], "targets": [3], "ypt": [5.0],
                        "td_rate": [0.0], "shown_ypt": [6.0], "shown_td_rate": [0.03],
                        "status": ["FILLED – 1 games"]})
    data = report.Report(header={}, through_week=5)
    data.scheme = {"defenses": {"KC": {**profile, "team": "KC"}, "DEN": profile}, "edges": edges,
                   "splits": {"r": cov}, "rush_edges": rush, "rush_splits": {"r": split, "s": split}}
    text = "\n".join(report.scheme_lines(data))
    assert "Box mix vs runs (from DEN 2026 run plays under Coach X, weeks 1-5 (5 games)): Light 40%, Normal 60%, Stacked 0%" in text
    assert text.index("### RB rushing vs box") < text.index("### Receiving vs coverage")
    assert "+5%" in text and "ROOKIE" in text and "Rush edge (yds/carry)" in text
    avg = report.rush_edge_avg_row(rush)
    assert avg["players"] == 1 and abs(avg["edge"] - 0.05) < 1e-9
    assert report.rush_edge_avg_row(rush.filter(pl.col("edge").is_null())) is None


# ---------- grades + defense last 5 (display) ----------

def test_format_grades_table():
    graded = pl.DataFrame({
        "team": ["KC"], "role": ["WR1"], "player_name": ["A"], "stat": ["receiving_yards"],
        "projection": [80.0], "player_avg": [64.0], "normal_ratio": [1.25],
        "expected_grade": ["A+"], "expected_pct": [96.9], "normal_grade": [None],
        "normal_pct": [None],
    })
    row = report.format_grades_table(graded).row(0, named=True)
    assert row["#"] == "1" and row["Stat"] == "rec yds" and row["Proj vs avg"] == "+25%"
    assert row["Expected (in role)"] == "A+ (97)" and row["Beats his normal"] == "n/a"


def test_last5_table_rows_and_summary():
    from test_defense import last5_league

    role_stats = last5_league()
    info = report.defense_last5(role_stats, ["KC", "DEN"], through_week=7)["DEN"]
    assert info["offense"] == "KC"
    table = report.format_last5_table(info, "WR")
    assert table["Wk"].to_list()[:5] == ["7", "6", "5", "4", "2"]
    assert table["Player"].to_list()[5:] == ["5-game avg", "League avg", "vs league"]
    assert table["rec yds"].to_list()[5] == "48.0"
    assert report.format_last5_table(info, "QB").height == 0  # no QB1 rows in this toy data


def test_rain_text_shows_percent_only_when_adjusted():
    assert report.rain_text({"rain_factor": 0.92}) == "🌧 −8%"
    assert report.rain_text({"rain_factor": None}) == ""
    assert report.rain_text({}) == ""
