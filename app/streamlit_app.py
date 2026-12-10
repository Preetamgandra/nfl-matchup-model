"""Matchup dashboard entry: sidebar controls + navigation (docs/UI_SPEC.md).

    uv run streamlit run app/streamlit_app.py

State lives in the URL: ?season=2026&week=13&scoring=ppr&game=<game_id>&player=<id>&team=<abbr>
Pages: app/views/slate.py, game.py, player.py. Everything shown comes from nflmodel.
"""

from pathlib import Path

import streamlit as st

from components import PAGES, current_season_and_week, load_schedule
from nflmodel import report

APP_DIR = Path(__file__).parent
FIRST_SEASON = 2016

st.set_page_config(page_title="NFL Matchup Model", page_icon="🏈", layout="wide",
                   initial_sidebar_state="auto")  # auto = collapsed on narrow screens
st.html(f"<style>{(APP_DIR / 'style.css').read_text()}</style>")  # all custom CSS, once per run


def save_param(key):
    """Widget on_change: write the new value to the URL before the rerun reads it."""
    # The value can be missing when Streamlit dropped widget state (e.g. a run cut short by
    # another click): skip, the rerun re-seeds it from the URL via seed_from_url.
    value = st.session_state.get(key)
    if value is not None:
        st.query_params[key] = str(value)


def seed_from_url(key, valid, default, cast=str):
    """Set the widget's value from the URL (if valid), else keep it, else default."""
    try:
        value = cast(st.query_params.get(key))
    except (TypeError, ValueError):
        value = None
    if value not in valid:
        value = st.session_state.get(key)
    if value not in valid:
        value = default
    st.session_state[key] = value


current_season, current_week = current_season_and_week()
seasons = list(range(FIRST_SEASON, current_season + 1))
seed_from_url("season", seasons, current_season, int)
st.sidebar.number_input("Season", min_value=FIRST_SEASON, max_value=current_season, step=1,
                        key="season", on_change=save_param, args=("season",))

weeks = sorted(load_schedule(st.session_state["season"])["week"].unique().to_list())
default_week = current_week if st.session_state["season"] == current_season else weeks[-1]
if default_week not in weeks:
    default_week = weeks[-1]
seed_from_url("week", weeks, default_week, int)
st.sidebar.selectbox("Week", weeks, key="week", on_change=save_param, args=("week",))

seed_from_url("scoring", list(report.SCORING), "ppr")
st.sidebar.selectbox("Scoring", list(report.SCORING), key="scoring",
                     format_func=lambda key: report.SCORING_LABEL[key],
                     on_change=save_param, args=("scoring",))

# Keep the URL complete so it is shareable (page params like game/player stay as they are).
st.query_params.update(season=str(st.session_state["season"]), week=str(st.session_state["week"]),
                       scoring=st.session_state["scoring"])

slate = st.Page(PAGES["slate"], title="Week slate", icon="📅", default=True)
game = st.Page(PAGES["game"], title="Game", icon="🏟️")
player = st.Page(PAGES["player"], title="Player", icon="👤")
st.navigation([slate, game, player]).run()
