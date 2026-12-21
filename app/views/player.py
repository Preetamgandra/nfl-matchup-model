"""Page 3: one player, tabbed (docs/UI_SPEC.md). Header: matchup sentence, projections and
grades when opened from a game. Tabs: Matchup | Last 5 vs this D | Splits | Trend & log."""

import altair as alt
import polars as pl
import streamlit as st

from html import escape

from components import (PAGES, context, detail_table, edge_html, grade_row, last5_tab,
                        last_completed_week, link_params, load_player_log, load_report, load_splits,
                        load_teams, logo_html, need_param, player_blocks, player_header_html,
                        proj_cell, save_param, seed_from_url, splits_section, table_html)
from nflmodel import grades, report

season, week = context()
player_id = need_param("player", "Pick a game on the Week slate, then a player in its grid.")
game_id = st.query_params.get("game")
team = st.query_params.get("team")

# The game (if any) sets the season/week; stats are cut before that week (no leakage).
data = None
if game_id:
    try:
        data = load_report(game_id)
        season, week = int(game_id[:4]), int(game_id.split("_")[1])
    except ValueError:
        game_id = None
through_week = week - 1 if data is not None else last_completed_week(season)
log = load_player_log(player_id, season, through_week)
split_rows = load_splits(season, through_week).filter(pl.col("player_id") == player_id)

# His stat rows in the game report (one role, one if_sits).
game_rows = None
if data is not None and not data.message:
    for table in data.positions.values():
        found = table.filter(pl.col("player_id") == player_id) if table.height else table
        if team and found.height:
            found = found.filter(pl.col("team") == team)
        if found.height:
            # His own rows before "if he sits" backup rows.
            first = found.sort(pl.col("if_sits").is_not_null()).row(0, named=True)
            game_rows = found.filter(pl.col("role") == first["role"],
                                     pl.col("if_sits").eq_missing(first["if_sits"]))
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
block = player_blocks(game_rows)[0] if game_rows is not None else None
game_row = block["raw"][0] if block else None
if game_row:
    role = game_row["role"]
position = role or (log["position"][0] if log.height else None) or ""
group = report.role_group(position)
key_stats = report.KEY_STATS.get(group, [])

# ---------- header (always visible) ----------
if game_id:
    away, home = game_id.split("_")[2:4]
    # Back to the same game view (off/pos/pick from the URL; else his team + position).
    back = {"off": team if team in (away, home) else away, "pos": group if group in report.KEY_STATS
            else "QB"}
    back |= {key: st.query_params[key] for key in ("off", "pos", "pick") if st.query_params.get(key)}
    st.page_link(PAGES["game"], label=f"← {away} @ {home}",
                 query_params=link_params(game=game_id, **back))
teams = load_teams(season)
title = f'{logo_html(team, teams, 40, underline=True)} <span class="player-name">{escape(name)}</span>'
st.markdown(f'<div class="game-title">{title}</div>', unsafe_allow_html=True)
role_text = role or "no tracked role last game"
st.caption(f"{team} · {role_text}" + ("" if game_row else " (role in his latest game)"))
if block is not None:
    graded = None if game_row["if_sits"] else grade_row(data.grades, player_id)
    st.markdown(player_header_html(block, graded), unsafe_allow_html=True)
elif game_id:
    st.caption("Not a projected role-holder in this game, so no matchup vs this defense.")
else:
    st.caption("Open from a game to see the matchup and projection.")

# ---------- tabs (one view rendered at a time) ----------
TABS = {"matchup": "Matchup", "last5": "Last 5 vs this D", "splits": "Splits", "trend": "Trend & log"}
tab = seed_from_url("tab", list(TABS), "matchup" if data is not None else "trend")
st.segmented_control("View", list(TABS), key="tab", format_func=TABS.get, on_change=save_param,
                     args=("tab",), label_visibility="collapsed", width="stretch")
no_game = "Open from a game to see the matchup and projection."
not_holder = "Not a projected role-holder in this game, so no matchup vs this defense."

if tab == "matchup":
    if block is None:
        st.caption(not_holder if game_id else no_game)
    else:
        opponent = game_row["opponent"]
        rows = []
        for raw, text in zip(block["raw"], block["shown"]):
            # Verdict (Defense edge) right after the projection so it stays on screen on phones.
            rows.append(([escape(text["Stat"]), text["Avg"], proj_cell(raw),
                          edge_html(raw["defense_vs_league"]), text["Opp allows"],
                          "n/a" if raw["def_rank"] is None else f"#{raw['def_rank']}",
                          text["Lg avg"]], ""))
        headers = ["Stat", "His avg", "Proj ±", "Defense edge", f"{opponent} allows to {role}",
                   "Rank", "Lg avg"]
        st.markdown(table_html(headers, rows, numeric_from=1, css="vsdef"), unsafe_allow_html=True)
        st.caption(f"Games: {block['shown'][0]['G (in role)']}. Defense edge = what {opponent} "
                   f"allows to {role}s vs the league avg (▲ = easier matchup). Rank 1 = fewest "
                   "allowed. Proj ± = projection, typical miss, method. * = small sample.")
        with st.expander("All stats"):
            detail_table(block)

elif tab == "last5":
    if block is None:
        st.caption(not_holder if game_id else no_game)
    else:
        last5_tab(data, game_row["opponent"], group, [role])

elif tab == "splits":
    splits_section(data, player_id, group, split_rows, teams, season, through_week, charts=True)

else:
    # ---------- trend ----------
    st.subheader(f"Trend ({season})")
    if log.height and key_stats:
        default = grades.MAIN_STAT[group]
        stat = st.segmented_control("Stat", key_stats, default=default, label_visibility="collapsed",
                                    format_func=report.stat_label) or default
        trend = log.select("week", pl.col(stat).alias("value"), "is_primetime", "slot").sort("week")
        base = alt.Chart(trend).encode(x=alt.X("week:Q", title="Week", axis=alt.Axis(tickMinStep=1)))
        line = base.mark_line(point=alt.OverlayMarkDef(size=20)).encode(
            y=alt.Y("value:Q", title=report.stat_label(stat)), tooltip=["week", "value", "slot"])
        prime = base.transform_filter("datum.is_primetime").mark_point(
            filled=True, size=180, color="#8E6CEF", stroke="#FFFFFF", strokeWidth=1.5).encode(
            y="value:Q", tooltip=["week", "value", "slot"])
        # Season avg drawn by the chart itself (Vega-Lite aggregate), not computed in Python.
        avg = alt.Chart(trend).mark_rule(strokeDash=[4, 4], color="#9AA0A6").encode(y="mean(value):Q")
        # Label at the right edge, above the dashed line (clear of the line itself).
        avg_label = alt.Chart(trend).mark_text(align="right", baseline="bottom", dy=-4,
                                               color="#9AA0A6").encode(
            x="max(week):Q", y="mean(value):Q",
            text=alt.Text("mean(value):Q", format=".1f"))
        chart = (line + prime + avg + avg_label).properties(height=160)
        st.altair_chart(chart.configure_axis(grid=False).configure_view(stroke=None), width="stretch")
        st.caption("Dashed line = season avg. Large purple dots = primetime games.")
    else:
        st.caption("No games yet.")

    # ---------- game log ----------
    st.subheader("Game log")
    LOG_COLUMNS = {"attempts": "Att", "passing_yards": "Pass yds", "passing_tds": "Pass TDs",
                   "carries": "Car", "rushing_yards": "Rush yds", "targets": "Tgt",
                   "receptions": "Rec", "receiving_yards": "Rec yds", "total_tds": "TDs"}
    if log.height == 0:
        st.caption("No games yet.")
    else:
        shown = [stat for stat in LOG_COLUMNS if (log[stat] != 0).any()]  # hide all-zero columns
        rows = []
        for row in log.iter_rows(named=True):
            opp = row["opponent"] if row["is_home"] else f"@{row['opponent']}"
            rows.append(([str(row["week"]), opp, row["role"] or "unranked", row["slot"] or ""] +
                         [str(row[stat]) for stat in shown], ""))
        st.markdown(table_html(["Wk", "Opp", "Role", "Slot"] + [LOG_COLUMNS[s] for s in shown], rows,
                               numeric_from=4, css="gamelog"), unsafe_allow_html=True)
        st.caption("Newest first. TDs = rushing + receiving TDs.")
        if log["team"].n_unique() > 1:
            st.caption("Played for " + " and ".join(log["team"].unique(maintain_order=True)) +
                       " this season.")
