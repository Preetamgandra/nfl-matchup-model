"""Smoke tests for the Streamlit app (app/streamlit_app.py + app/views/) with AppTest.

requests.get is patched, so the Game page's forecast never hits the network.
"""

from pathlib import Path

import nflreadpy
import polars as pl
import pytest
import requests
from streamlit.testing.v1 import AppTest

from nflmodel import ingest, report
from test_report import fake_get

APP = Path(__file__).resolve().parents[1] / "app" / "streamlit_app.py"
GAME_ID = "2026_13_HOU_PIT"


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setattr(requests, "get", fake_get)  # build_report looks this up at call time
    return AppTest.from_file(str(APP), default_timeout=120)


def all_text(app):
    """Every markdown/caption/badge/subheader string on the page."""
    parts = []
    for kind in ["markdown", "caption", "subheader", "info", "warning"]:
        parts += [element.value for element in getattr(app, kind)]
    parts += [str(element.proto) for element in app.get("badge")]
    parts += [element.proto.label for element in app.get("page_link")]
    return "\n".join(parts)


def test_slate_shows_a_card_per_game_for_current_week(app):
    app.run()
    assert not app.exception
    season, week = nflreadpy.get_current_season(), nflreadpy.get_current_week()
    assert app.sidebar.number_input[0].value == season
    assert app.sidebar.selectbox[0].value == week
    assert app.subheader[0].value == f"Week {week} · {season}"
    assert len(app.sidebar.selectbox) == 1  # Week only: no other control

    games = ingest.load_schedules(season).filter(pl.col("week") == week, pl.col("game_type") == "REG")
    open_links = [link for link in app.get("page_link") if link.proto.label == "Open →"]
    assert len(open_links) == games.height
    first_game = games.sort("gameday", "gametime", "game_id")["game_id"][0]
    assert any(first_game in str(link.proto) for link in open_links)  # link carries ?game=
    text = all_text(app)
    assert "SNF" in text  # every REG week has a Sunday night game
    assert app.query_params["week"] == str(week)


def test_slate_shows_td_board(app):
    app.query_params.update({"season": "2026", "week": "13"})
    app.run()
    assert not app.exception
    text = all_text(app)
    assert "TD board" in text
    assert "Top TD scorers" in text and "Where defenses give up TDs" in text
    assert text.count('class="grid tdboard') == 2
    assert "Stats through week 12" in text and "QBs are left out" in text
    assert "top TD role vs" in text  # at least one 🎯 signal this week


def test_game_page_shows_every_section(app):
    app.query_params["game"] = GAME_ID
    app.run().switch_page("views/game.py")
    app.run()
    assert not app.exception
    text = all_text(app)

    assert "HOU @ PIT — 2026 Week 13" in text
    assert "Sun Dec 6, 8:20 PM ET" in text
    # Weather chip: the (fake) forecast before kickoff; recorded numbers (or none) once final.
    assert "40°F · 5 mph" in text or "Final:" in text
    if "Final:" in text:
        assert "Results vs model" in text and 'table class="grid results"' in text
    assert "Injuries" in text and "PIT — " in "\n".join(e.label for e in app.expander)
    assert "Aaron Rodgers" in text  # PIT QB listed OUT, only in the Injuries panel

    tab_labels = [tab.label for tab in app.tabs]
    groups = list(report.POSITION_GROUPS)
    assert tab_labels[-8:] == groups * 2  # matchup grid + defense last 5 (results tabs first)
    for role in ["QB1", "RB1", "RB2", "WR1", "WR2", "WR3", "TE1"]:
        assert f'<span class="sub">{role} · ' in text, role  # role · games, under the name
    for label in ["pass yds (gross)", "rush yds", "carries", "receptions", "rec yds"]:
        assert f"<td class=\"\">{label}</td>" in text, label
    assert "Proj ±" in text and 'class="sub method"' in text
    assert "Matchup heat map" in text

    # Grades: one ranked table, both teams' holders.
    assert "Grades — best expected output this game" in text
    assert 'table class="grid grades"' in text and 'class="grade grade-' in text
    assert "Bands within the week: A+ top 5%" in text
    # Defense last 5: control, weeks line, role tables with avg/league footer rows.
    assert "What each defense allowed (last 5 games)" in text
    assert "PIT weeks " in text  # default = home defense
    assert 'table class="grid last5"' in text and "League avg" in text and "vs league" in text
    assert "QB1 vs PIT" in text and "-game avg " in text
    assert '<span class="sub">for ' in text and '<span class="sub">vs ' not in text  # his own team
    assert "All stats" in [e.label for e in app.expander]
    assert text.index("Grades — best") < text.index("Matchup heat map") < text.index(
        "What each defense allowed")

    assert "Primetime splits — this game is SNF" in text
    assert "player?season=2026" in text and 'target="_self"' in text  # player links in the grid
    assert "Takeaways" in text
    assert "Footnotes & caveats" in [e.label for e in app.expander]
    for line in ["1 = fewest allowed", "Pass yards are gross", "Game-day inactives",
                 "Grades: projected main yds"]:
        assert line in text, line


def test_player_page_shows_split_and_game_log(app):
    data = report.build_report(GAME_ID, get=fake_get)
    rb1 = data.positions["RB"].filter(pl.col("team") == "PIT", pl.col("role") == "RB1").row(0, named=True)
    app.query_params.update({"player": rb1["player_id"], "team": "PIT", "game": GAME_ID})
    app.run().switch_page("views/player.py")
    app.run()
    assert not app.exception
    text = all_text(app)
    assert rb1["player"] in text
    assert "vs HOU defense" in text and "; proj " in text
    assert "rush yds" in text and 'table class="grid vsdef"' in text and "Proj ±" in text
    if data.grades.filter(pl.col("player_id") == rb1["player_id"]).height:
        assert "Beats his normal" in text
    assert "Primetime vs normal" in text and "Prime (G)" in text and "Normal (G)" in text
    assert "Last 3 REG seasons, all his teams." in text
    assert "Game log" in text and 'table class="grid gamelog"' in text



def test_heatmap_rows_cover_every_holder_stat():
    import sys
    sys.path.insert(0, str(APP.parent))
    import components

    data = report.build_report(GAME_ID, get=fake_get)
    rows = components.heatmap_rows(data.positions)
    holders = pl.concat(list(data.positions.values())).filter(pl.col("if_sits").is_null())
    assert rows.height == holders.height  # every stat of every projected holder, no backups
    qb = rows.filter(pl.col("player").str.starts_with("HOU QB1"))
    assert set(qb["stat"]) == {"Pass yds", "Pass TD", "Att", "Rush yds"}
    assert "pass yds (gross)" in qb["stat_name"].to_list()
    assert qb["proj"].is_not_null().all()


def test_game_page_without_game_says_pick_a_game(app):
    app.run().switch_page("views/game.py")
    app.run()
    assert not app.exception
    assert any("Pick a game" in info.value for info in app.info)


def test_edge_text_agrees_with_color_near_cutoff():
    import sys
    sys.path.insert(0, str(APP.parent))
    import components

    assert components.edge_parts(0.24) == ("▲ +24%", "up")
    assert components.edge_parts(-0.15) == ("▼ -15%", "down")
    assert components.edge_parts(-0.146) == ("≈ -14.6%", "flat")  # not "-15%" in gray
    assert components.edge_parts(0.05) == ("≈ +5%", "flat")
    assert components.edge_parts(None) == ("n/a", "flat")


def test_dark_team_colors_get_a_visible_dark_mode_accent():
    import sys
    sys.path.insert(0, str(APP.parent))
    import components

    teams = {"HOU": {"team_color": "#03202F", "team_color2": "#A71930"},
             "BLK": {"team_color": "#000000", "team_color2": "#101010"},
             "KC": {"team_color": "#E31837", "team_color2": "#FFB612"}}
    assert components.team_colors("HOU", teams) == ("#03202F", "#A71930")
    assert components.team_colors("BLK", teams)[1] != "#000000"  # lightened
    assert components.team_colors("KC", teams) == ("#E31837", "#E31837")


def test_game_page_flags_missing_role_and_unrecorded_weather(app):
    app.query_params.update({"game": "2026_12_SEA_SF", "week": "12"})
    app.run().switch_page("views/game.py")
    app.run()
    assert not app.exception
    text = all_text(app)
    assert "Not recorded" in text  # final game, schedule has no temp/wind
    assert "SF: no QB1 in data (see Injuries)." in text


def test_game_page_shows_scheme_section(app):
    app.query_params["game"] = GAME_ID
    app.run().switch_page("views/game.py")
    app.run()
    assert not app.exception
    text = all_text(app)
    assert "Scheme matchups (coverage + box)" in text
    assert "Context only." in text and "Sacks + QB hits" in text
    # "pressure" only ever appears in the "not a full pressure rate" caveat, never as a label.
    lower = text.lower()
    assert lower.count("pressure") == lower.count("not a full pressure rate") > 0
    assert 'table class="grid scheme"' in text
    assert 'table class="grid scheme rush"' in text and "His yds/carry" in text
    assert text.index("RB rushing vs PIT box") < text.index("receiving vs PIT coverage")
    assert "Box mix vs runs" in text
    assert "How the scheme edges work" in [e.label for e in app.expander]


def test_player_page_shows_coverage_from_game(app):
    data = report.build_report(GAME_ID, get=fake_get)
    holder = data.scheme["edges"].filter(pl.col("label").is_null()).row(0, named=True)
    app.query_params.update({"player": holder["player_id"], "team": holder["team"], "game": GAME_ID})
    app.run().switch_page("views/player.py")
    app.run()
    assert not app.exception
    text = all_text(app)
    assert "vs coverage (2023–2025)" in text
    assert 'table class="grid coverage"' in text and "Scheme edge vs " in text


def test_rb_player_page_shows_box_before_coverage(app):
    data = report.build_report(GAME_ID, get=fake_get)
    rb = data.scheme["rush_edges"].row(0, named=True)
    app.query_params.update({"player": rb["player_id"], "team": rb["team"], "game": GAME_ID})
    app.run().switch_page("views/player.py")
    app.run()
    assert not app.exception
    text = all_text(app)
    assert text.index("vs box (rushing)") < text.index("vs coverage (2023–2025)")
    assert 'table class="grid coverage box"' in text and "Yds/carry" in text
