"""Page 1: week slate. One card per game, sorted by kickoff. No forecasts here (see Game page)."""

import polars as pl
import streamlit as st

from components import (PAGES, context, link_params, load_schedule, load_teams, matchup_html,
                        primetime_badge, roof_chip)
from nflmodel import report

season, week, scoring = context()
teams = load_teams(season)
games = load_schedule(season).filter(pl.col("week") == week).sort("gameday", "gametime", "game_id")

st.subheader(f"Week {week} · {season} · {report.SCORING_LABEL[scoring]}")
if games.height == 0:
    st.info("No games this week.")
    st.stop()


def final_text(game):
    """'Final 24–27 · 28°F, 12 mph' (away–home); weather only when recorded."""
    text = f"Final {game['away_score']}–{game['home_score']}"
    recorded = []
    if game["temp"] is not None:
        recorded.append(f"{game['temp']}°F")
    if game["wind"] is not None:
        recorded.append(f"{game['wind']} mph")
    if recorded:
        text += " · " + ", ".join(recorded)
    return text


def game_card(game):
    """Two lines, same for every game: teams + kickoff, then chips + Open link."""
    with st.container(border=True):
        top = st.columns([1.2, 1], vertical_alignment="center")
        with top[0]:
            st.markdown(matchup_html(game["away_team"], game["home_team"], teams),
                        unsafe_allow_html=True)
        with top[1]:
            st.markdown(report.kickoff_text(game), text_alignment="right")
        bottom = st.columns([1.2, 1], vertical_alignment="center")
        with bottom[0]:
            with st.container(horizontal=True, vertical_alignment="center"):
                if game["home_score"] is not None:
                    st.markdown(final_text(game))
                else:
                    roof_chip(game["game_roof"])
                primetime_badge(game["slot"])
        with bottom[1]:
            with st.container(horizontal=True, horizontal_alignment="right"):
                st.page_link(PAGES["game"], label="Open →",
                             query_params=link_params(game=game["game_id"]))


rows = list(games.iter_rows(named=True))
for start in range(0, len(rows), 2):  # two columns on desktop; Streamlit stacks them on mobile
    columns = st.columns(2)
    for column, game in zip(columns, rows[start:start + 2]):
        with column:
            game_card(game)
