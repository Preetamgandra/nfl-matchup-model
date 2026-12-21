"""Matchup dashboard entry: sidebar controls + navigation (docs/UI_SPEC.md).

    uv run streamlit run app/streamlit_app.py

State lives in the URL: ?season=2026&week=13&game=<game_id>&off=<abbr>&pos=RB&pick=<id>
(game page), &player=<id>&team=<abbr>&tab=splits (player page).
Pages: app/views/slate.py, game.py, player.py. Everything shown comes from nflmodel.
"""

from pathlib import Path

import streamlit as st

from components import PAGES, current_season_and_week, load_schedule, save_param, seed_from_url

APP_DIR = Path(__file__).parent
FIRST_SEASON = 2016

st.set_page_config(page_title="NFL Matchup Model", page_icon="🏈", layout="wide",
                   initial_sidebar_state="auto")  # auto = collapsed on narrow screens
st.html(f"<style>{(APP_DIR / 'style.css').read_text()}</style>")  # all custom CSS, once per run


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

# Keep the URL complete so it is shareable (page params like game/player stay as they are).
st.query_params.update(season=str(st.session_state["season"]), week=str(st.session_state["week"]))

slate = st.Page(PAGES["slate"], title="Week slate", icon="📅", default=True)
game = st.Page(PAGES["game"], title="Game", icon="🏟️")
player = st.Page(PAGES["player"], title="Player", icon="👤")
st.navigation([slate, game, player]).run()
