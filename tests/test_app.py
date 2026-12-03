"""Smoke test for app/streamlit_app.py with Streamlit's AppTest (no network)."""

from pathlib import Path

import nflreadpy
import requests
from streamlit.testing.v1 import AppTest

from nflmodel import ingest, report
from test_report import fake_get

APP = Path(__file__).resolve().parents[1] / "app" / "streamlit_app.py"


def test_app_runs_default_week_and_shows_game_header(monkeypatch):
    monkeypatch.setattr(requests, "get", fake_get)  # build_report looks this up at call time
    app = AppTest.from_file(str(APP), default_timeout=120)
    app.run()
    assert not app.exception

    week = app.sidebar.selectbox[0].value
    assert week == nflreadpy.get_current_week()

    game_id = app.selectbox[0].value
    game = ingest.load_schedules().filter(game_id=game_id).row(0, named=True)
    assert game["week"] == week
    assert app.title[0].value.startswith(f"{game['away_team']} @ {game['home_team']}")
    assert any("Weather" in info.value for info in list(app.info) + list(app.warning))
    assert len(app.dataframe) >= 2  # team table + at least one position tab
    assert len(app.tabs) == len(report.POSITION_GROUPS)
    assert any(header.value == "Injuries" for header in app.subheader)
