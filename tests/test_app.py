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


def open_game(app, **params):
    app.query_params.update({"game": GAME_ID} | params)
    app.run().switch_page("views/game.py")
    app.run()
    assert not app.exception
    return all_text(app)


def expander(app, prefix):
    found = [e for e in app.expander if e.label.startswith(prefix)]
    assert found, prefix
    return found[0]


def test_game_page_default_view(app):
    text = open_game(app)
    # A. At a glance: title row, one line (kickoff, badge, weather chip, final score).
    assert "Sun Dec 6, 8:20 PM ET" in text and "SNF" in text
    assert "40°F · 5 mph" in text or "Final:" in text
    injuries = expander(app, "Injuries · HOU ")
    assert " · PIT " in injuries.label and not injuries.proto.expanded
    assert "Aaron Rodgers" in text  # PIT QB listed OUT, only in the Injuries panel
    assert "Game-day inactives" in text
    # No top-5 strip; the full grades table sits in a collapsed "Player grades (N)" expander.
    assert "Best expected output" not in text and 'class="gchip"' not in text
    grades = expander(app, "Player grades (")
    assert grades.label.endswith(")") and not grades.proto.expanded
    assert 'table class="grid grades"' in text and "Bands within the week: A+ top 5%" in text

    # B/C. Default = away offense (HOU), QB: one card with the main-stat table.
    assert [c.value for c in app.segmented_control] == ["HOU", "QB"]
    assert text.count('table class="grid card"') == 1 and '<span class="muted">QB1 · ' in text
    assert "pass yds (gross)" in text and "Proj ±" in text and 'class="sub method"' in text
    assert [b.label for b in app.button] == ["Quick view"]
    assert "Last 5 vs this D" not in [t.label for t in app.tabs]  # no quick view open
    assert expander(app, "More stats")
    assert "player?season=2026" in text and 'target="_self"' in text  # player links

    # Final game: Results vs model is listed first among the sections and expanded.
    if "Final:" in text:
        results = expander(app, "Results vs model")
        assert results.proto.expanded and 'table class="grid results"' in text
    for prefix in ["What PIT allowed to QBs · last 5", "Team vs team · HOU offense vs PIT D",
                   "Scheme: coverage + box", "Notes · "]:
        assert not expander(app, prefix).proto.expanded, prefix
    assert 'table class="grid last5"' in text and "QB1 vs PIT" in text

    # Heat map: toggle off by default, nothing rendered.
    assert app.toggle[0].label == "Heat map" and app.toggle[0].value is False
    assert "Each cell = the player's per-game avg" not in text

    # Notes: takeaways, weather note, footnotes, legends.
    for line in ["1 = fewest allowed", "Pass yards are gross", "Grades: projected main yds",
                 "Proj is not a promise"]:
        assert line in text, line


def test_game_page_heat_map_toggle(app):
    open_game(app)
    app.toggle[0].set_value(True).run()
    assert not app.exception
    text = all_text(app)
    assert "Each cell = the player's per-game avg" in text and "**QB**" in text


def test_game_page_offense_switch(app):
    open_game(app)
    app.segmented_control[0].set_value("PIT").run()
    assert not app.exception
    text = all_text(app)
    assert app.query_params["off"] == "PIT"
    assert expander(app, "What HOU allowed to QBs · last 5")
    assert expander(app, "Team vs team · PIT offense vs HOU D")


def test_game_page_position_switch(app):
    open_game(app)
    app.segmented_control[1].set_value("RB").run()
    assert not app.exception
    text = all_text(app)
    assert app.query_params["pos"] == "RB"
    assert '<span class="muted">RB1 · ' in text and '<span class="muted">RB2 · ' in text
    assert "rush yds" in text and [b.label for b in app.button] == ["Quick view", "Quick view"]
    assert expander(app, "What PIT allowed to RBs · last 5")


def test_game_page_quick_view_from_pick(app):
    data = report.build_report(GAME_ID, get=fake_get)
    rb1 = data.positions["RB"].filter(pl.col("team") == "PIT", pl.col("role") == "RB1").row(0, named=True)
    text = open_game(app, off="PIT", pos="RB", pick=rb1["player_id"])
    assert [t.label for t in app.tabs][:2] == ["Last 5 vs this D", "Splits"]
    assert "vs HOU defense" in text and "; proj " in text
    assert "RB1 vs HOU" in text
    assert "HOU weeks " in text  # last 5 caption
    assert "vs box (rushing)" in text and "Primetime vs normal · this game is SNF" in text
    assert 'table class="grid splits"' in text
    assert "Full page →" in text
    labels = [b.label for b in app.button]
    assert "✕ Close" in labels
    # Close clears pick.
    app.button[labels.index("✕ Close")].click().run()
    assert not app.exception
    assert "pick" not in app.query_params
    assert "Last 5 vs this D" not in [t.label for t in app.tabs]


def test_game_page_ignores_pick_from_other_team(app):
    data = report.build_report(GAME_ID, get=fake_get)
    hou_qb = data.positions["QB"].filter(pl.col("team") == "HOU").row(0, named=True)
    open_game(app, off="PIT", pick=hou_qb["player_id"])
    assert "Last 5 vs this D" not in [t.label for t in app.tabs]


def open_player(app, player_id, team, **params):
    app.query_params.update({"player": player_id, "team": team, "game": GAME_ID} | params)
    app.run().switch_page("views/player.py")
    app.run()
    assert not app.exception
    return all_text(app)


def test_player_page_tabs(app):
    data = report.build_report(GAME_ID, get=fake_get)
    rb1 = data.positions["RB"].filter(pl.col("team") == "PIT", pl.col("role") == "RB1").row(0, named=True)
    text = open_player(app, rb1["player_id"], "PIT", off="PIT", pos="RB")
    # Header: always visible.
    assert rb1["player"] in text and "vs HOU defense" in text and "; proj " in text
    back = [link for link in app.get("page_link") if link.proto.label == "← HOU @ PIT"][0]
    assert "off=PIT" in str(back.proto) and "pos=RB" in str(back.proto)
    if data.grades.filter(pl.col("player_id") == rb1["player_id"]).height:
        assert "Beats his normal" in text
    # Default tab: Matchup.
    assert app.segmented_control[0].value == "matchup"
    assert 'table class="grid vsdef"' in text and "Proj ±" in text
    assert "Game log" not in text

    app.segmented_control[0].set_value("last5").run()
    text = all_text(app)
    assert app.query_params["tab"] == "last5"
    assert 'table class="grid last5"' in text and "RB1 vs HOU" in text

    app.segmented_control[0].set_value("splits").run()
    text = all_text(app)
    assert "Primetime vs normal" in text and "Prime (G)" in text and "Normal (G)" in text
    assert "Last 3 REG seasons, all his teams" in text

    app.segmented_control[0].set_value("trend").run()
    assert not app.exception
    text = all_text(app)
    assert "Trend (2026)" in text
    assert "Game log" in text and 'table class="grid gamelog"' in text


def test_player_page_without_game_defaults_to_trend(app):
    data = report.build_report(GAME_ID, get=fake_get)
    rb1 = data.positions["RB"].filter(pl.col("team") == "PIT", pl.col("role") == "RB1").row(0, named=True)
    app.query_params.update({"player": rb1["player_id"], "team": "PIT", "season": "2026", "week": "13"})
    app.run().switch_page("views/player.py")
    app.run()
    assert not app.exception
    assert app.segmented_control[0].value == "trend"
    assert "Open from a game to see the matchup and projection." in all_text(app)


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
    app.query_params.update({"game": "2026_12_SEA_SF", "week": "12", "off": "SF"})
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
    assert expander(app, "Scheme: coverage + box · PIT D")
    assert "Context only." in text and "Sacks + QB hits" in text
    # "pressure" only ever appears in the "not a full pressure rate" caveat, never as a label.
    lower = text.lower()
    assert lower.count("pressure") == lower.count("not a full pressure rate") > 0
    assert 'table class="grid scheme"' in text
    assert 'table class="grid scheme rush"' in text and "His yds/carry" in text
    assert text.index("RB rushing vs PIT box") < text.index("receiving vs PIT coverage")
    assert "Box mix vs runs" in text
    assert "**How the scheme edges work**" in text


def test_player_page_shows_coverage_from_game(app):
    data = report.build_report(GAME_ID, get=fake_get)
    holder = data.scheme["edges"].filter(pl.col("label").is_null()).row(0, named=True)
    app.query_params.update({"player": holder["player_id"], "team": holder["team"], "game": GAME_ID,
                             "tab": "splits"})
    app.run().switch_page("views/player.py")
    app.run()
    assert not app.exception
    text = all_text(app)
    assert "vs coverage (2023–2025)" in text
    assert 'table class="grid coverage"' in text and "Scheme edge vs " in text


def test_rb_player_page_shows_box_before_coverage(app):
    data = report.build_report(GAME_ID, get=fake_get)
    rb = data.scheme["rush_edges"].row(0, named=True)
    app.query_params.update({"player": rb["player_id"], "team": rb["team"], "game": GAME_ID,
                             "tab": "splits"})
    app.run().switch_page("views/player.py")
    app.run()
    assert not app.exception
    text = all_text(app)
    assert text.index("vs box (rushing)") < text.index("vs coverage (2023–2025)")
    assert 'table class="grid coverage box"' in text and "Yds/carry" in text
