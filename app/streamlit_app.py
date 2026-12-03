"""Matchup dashboard: pick season/week/scoring -> pick a game -> see its report.

    uv run streamlit run app/streamlit_app.py

Everything shown comes from nflmodel.report (same data as the CLI).
"""

import nflreadpy
import polars as pl
import streamlit as st

from nflmodel import ingest, report


@st.cache_data(ttl=3600)
def load_schedule(season):
    return ingest.load_schedules(season).filter(pl.col("game_type") == "REG")


@st.cache_data(ttl=3600)  # also caches the weather forecast for an hour
def load_report(game_id, scoring):
    return report.build_report(game_id, scoring)


st.set_page_config(page_title="NFL Matchup Model", layout="wide")

current_season = nflreadpy.get_current_season()
season = st.sidebar.number_input("Season", min_value=2016, max_value=current_season,
                                 value=current_season, step=1)
schedule = load_schedule(season)
weeks = sorted(schedule["week"].unique().to_list())
default_week = nflreadpy.get_current_week() if season == current_season else weeks[-1]
if default_week not in weeks:
    default_week = weeks[-1]
week = st.sidebar.selectbox("Week", weeks, index=weeks.index(default_week))
scoring = st.sidebar.selectbox("Scoring", list(report.SCORING),
                               format_func=lambda key: report.SCORING_LABEL[key])

week_games = schedule.filter(pl.col("week") == week).sort("gameday", "gametime", "game_id")
labels = {row["game_id"]: report.game_label(row) for row in week_games.iter_rows(named=True)}
game_id = st.selectbox("Game", list(labels), format_func=lambda gid: labels[gid])

data = load_report(game_id, scoring)
header = data.header

st.title(header["title"])
st.markdown(f"**Kickoff:** {header['kickoff']} — {header['slot']}")
if header["weather_flags"]:
    st.warning(f"**Weather:** {header['weather_note']}")
else:
    st.info(f"**Weather:** {header['weather_note']}")

if data.message:
    st.write(data.message)
    st.stop()

if data.injuries:
    st.subheader("Injuries")
    messages, injury_rows = report.injury_lines(data)
    if messages:
        st.markdown("\n".join(messages))
    if injury_rows:
        st.dataframe(report.format_injury_table(injury_rows), hide_index=True)
    st.caption("(Q) = questionable, may play. 'if he sits' rows in the position tabs "
               "show who takes the role without him.")

st.subheader("Team offense vs opponent defense (per game)")
st.dataframe(report.format_team_table(data.team_table, scoring), hide_index=True)

tabs = st.tabs(list(data.positions))
for tab, (group, table) in zip(tabs, data.positions.items()):
    with tab:
        st.dataframe(report.format_role_table(table, scoring), hide_index=True,
                     height=35 * (table.height + 1) + 3)
st.caption("Proj pts = projected fantasy pts (1 decimal; a projection, not a promise). "
           "What it is and its typical miss: see Footnotes.")

if header["is_primetime"]:
    st.subheader(f"Primetime splits — this game is {header['slot']}")
else:
    st.subheader("Primetime splits (reference only: regular-slot game)")
if data.splits.height:
    st.dataframe(report.format_splits_table(data.splits, scoring), hide_index=True)

st.subheader("Notes")
if data.notes:
    st.markdown("\n".join(f"- {note}" for note in data.notes))
else:
    st.write(report.NO_NOTES)

with st.expander("Footnotes"):
    st.markdown("\n".join(f"- {note}" for note in data.footnotes))
