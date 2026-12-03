"""Page 3: one player. Primetime vs normal split, season trend, game log."""

import altair as alt
import polars as pl
import streamlit as st

from components import (PAGES, context, link_params, load_player_log, load_report, load_splits,
                        load_teams, logo_html, need_param, table_html)
from nflmodel import report

season, week, scoring = context()
player_id = need_param("player", "Pick a game on the Week slate, then a player in its grid.")
game_id = st.query_params.get("game")
team = st.query_params.get("team")

# The game (if any) sets the season/week; stats are cut before that week (no leakage).
data = None
if game_id:
    try:
        data = load_report(game_id, scoring)
        season, week = int(game_id[:4]), int(game_id.split("_")[1])
    except ValueError:
        game_id = None
through_week = week - 1
log = load_player_log(player_id, season, scoring, through_week)
split_rows = load_splits(season, through_week, scoring).filter(pl.col("player_id") == player_id)

# ---------- header ----------
game_row = None  # this player's fantasy-pts row in the game report
if data is not None and not data.message:
    for table in data.positions.values():
        found = table.filter(pl.col("player_id") == player_id, pl.col("stat") == "fantasy_points")
        if team:
            found = found.filter(pl.col("team") == team)
        if found.height:
            found = found.sort(pl.col("if_sits").is_not_null())  # his own row before backup rows
            game_row = found.row(0, named=True)
            break

if log.height:
    name = log["player_name"][0]
    team = team or log["team"][0]
    role = log["role"][0]
elif split_rows.height:
    name, team, role = split_rows["player_name"][0], team or split_rows["team"][0], None
else:
    st.info(f"No {season} games through week {through_week} for this player.")
    st.stop()
if game_row:
    role = game_row["role"]

if game_id:
    away, home = game_id.split("_")[2:4]
    st.page_link(PAGES["game"], label=f"← {away} @ {home}", query_params=link_params(game=game_id))
teams = load_teams(season)
title = f'{logo_html(team, teams, 40, underline=True)} <span class="player-name">{name}</span>'
st.markdown(f'<div class="game-title">{title}</div>', unsafe_allow_html=True)
role_text = role or "no tracked role last game"
st.caption(f"{team} · {role_text}" + ("" if game_row else " (role in his latest game)"))
if game_row:
    proj = report._proj_text(game_row)
    miss = f" (±{data.typical_miss:.1f} typical miss)" if data.typical_miss is not None else ""
    sits = f" if {game_row['if_sits']} sits" if game_row["if_sits"] else ""
    st.markdown(f"**Proj this game{sits}: {proj}**{miss}")
elif game_id:
    st.caption("Not a projected role-holder in this game, so no projection.")

# ---------- primetime vs normal ----------
SPLIT_STATS = {
    "QB": ["fantasy_points", "passing_yards", "rushing_yards"],
    "RB": ["fantasy_points", "rushing_yards", "targets", "receiving_yards"],
    "WR": ["fantasy_points", "targets", "receiving_yards"],
    "TE": ["fantasy_points", "targets", "receiving_yards"],
}
SPLIT_LABELS = {"fantasy_points": "fantasy pts", "passing_yards": "pass yds", "rushing_yards": "rush yds",
                "targets": "tgt", "receiving_yards": "rec yds"}

st.subheader("Primetime vs normal")
if split_rows.height == 0:
    st.caption("No games in the split window.")
else:
    split = split_rows.row(0, named=True)
    stats = SPLIT_STATS.get(split["position"], ["fantasy_points"])
    headers = ["Per game", f"Primetime · {split['games_prime'] or 0} G",
               f"Normal · {split['games_normal'] or 0} G", "Diff"]
    rows = []
    for stat in stats:
        rows.append(([SPLIT_LABELS[stat], report._fmt(split[f"{stat}_prime"]),
                      report._fmt(split[f"{stat}_normal"]), report._pct(split[f"{stat}_diff"])], ""))
    st.markdown(table_html(headers, rows, numeric_from=1), unsafe_allow_html=True)
    if split["small_sample"]:
        st.markdown(f":orange[⚑ small sample] (fewer than {report.SMALL} games on a side)")
    st.caption(f"Per game, {report.SCORING_LABEL[scoring]}. Window: last 3 REG seasons through "
               f"{season} week {through_week}.")

# ---------- trend sparkline ----------
st.subheader(f"Trend ({season})")
if log.height:
    trend = log.select("week", "fantasy_points", "is_primetime", "slot").sort("week")
    base = alt.Chart(trend).encode(x=alt.X("week:Q", title="Week", axis=alt.Axis(tickMinStep=1)))
    line = base.mark_line(point=alt.OverlayMarkDef(size=20)).encode(
        y=alt.Y("fantasy_points:Q", title="Fpts"), tooltip=["week", "fantasy_points", "slot"])
    prime = base.transform_filter("datum.is_primetime").mark_point(
        filled=True, size=180, color="#8E6CEF", stroke="#FFFFFF", strokeWidth=1.5).encode(
        y="fantasy_points:Q", tooltip=["week", "fantasy_points", "slot"])
    # Season avg drawn by the chart itself (Vega-Lite aggregate), not computed in Python.
    avg = alt.Chart(trend).mark_rule(strokeDash=[4, 4], color="#9AA0A6").encode(
        y="mean(fantasy_points):Q")
    avg_label = alt.Chart(trend).mark_text(align="left", dx=4, dy=-6, color="#9AA0A6").encode(
        y="mean(fantasy_points):Q", x=alt.value(0),
        text=alt.Text("mean(fantasy_points):Q", format=".1f"))
    chart = (line + prime + avg + avg_label).properties(height=160)
    st.altair_chart(chart.configure_axis(grid=False).configure_view(stroke=None), width="stretch")
    st.caption("Dashed line = season avg. Large purple dots = primetime games.")

# ---------- game log ----------
st.subheader("Game log")
LOG_COLUMNS = {"fantasy_points": "Fpts", "carries": "Car", "rushing_yards": "Rush yds",
               "targets": "Tgt", "receptions": "Rec", "receiving_yards": "Rec yds",
               "total_tds": "TDs", "attempts": "Att", "passing_yards": "Pass yds"}
if log.height == 0:
    st.caption("No games yet.")
else:
    shown = log.select(
        pl.col("week").alias("Wk"),
        pl.when(pl.col("is_home")).then(pl.col("opponent"))
        .otherwise(pl.lit("@") + pl.col("opponent")).alias("Opp"),
        pl.col("role").fill_null("—").alias("Role"),
        pl.col("slot").fill_null("").alias("Slot"),
        *[pl.col(stat).alias(label) for stat, label in LOG_COLUMNS.items()],
    )
    zero = [label for label in LOG_COLUMNS.values() if not (shown[label] != 0).any()]
    shown = shown.drop(zero)  # hide all-zero columns
    config = {label: st.column_config.NumberColumn(label, format="%d") for label in shown.columns
              if label in LOG_COLUMNS.values()}
    config["Fpts"] = st.column_config.NumberColumn("Fpts", format="%.1f")
    config["TDs"] = st.column_config.NumberColumn("TDs", format="%d", help="Rushing + receiving TDs")
    # Tall enough for every game (no inner scroll box): ~35 px per row + header.
    st.dataframe(shown, hide_index=True, column_config=config, height=35 * (shown.height + 1) + 3)
    if log["team"].n_unique() > 1:
        st.caption("Played for " + " and ".join(log["team"].unique(maintain_order=True)) +
                   " this season (newest first).")
