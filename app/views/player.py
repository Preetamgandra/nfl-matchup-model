"""Page 3: one player. Main focus: his stats vs this game's defense (with projection and
grades). Then box/coverage splits, primetime vs normal, trend, game log."""

import altair as alt
import polars as pl
import streamlit as st

from html import escape

from components import (EXPECTED_TIP, NORMAL_TIP, PAGES, SMALL_FLAG, chart_team_color, context,
                        coverage_chart, coverage_rows, coverage_table, detail_expander, edge_html,
                        edge_parts, grade_badge, label_pill, last_completed_week, link_params,
                        load_player_log, load_report, load_splits, load_teams, logo_html, need_param,
                        player_blocks, proj_cell, table_html)
from nflmodel import grades, report, scheme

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

# ---------- header ----------
game_rows = None  # all his stat rows in the game report (one role, one if_sits)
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
game_row = game_rows.row(0, named=True) if game_rows is not None else None
if game_row:
    role = game_row["role"]

if game_id:
    away, home = game_id.split("_")[2:4]
    st.page_link(PAGES["game"], label=f"← {away} @ {home}", query_params=link_params(game=game_id))
teams = load_teams(season)
title = f'{logo_html(team, teams, 40, underline=True)} <span class="player-name">{escape(name)}</span>'
st.markdown(f'<div class="game-title">{title}</div>', unsafe_allow_html=True)
role_text = role or "no tracked role last game"
st.caption(f"{team} · {role_text}" + ("" if game_row else " (role in his latest game)"))
position = role or (log["position"][0] if log.height else None) or ""
group = report.role_group(position)
key_stats = report.KEY_STATS.get(group, [])

# ---------- player vs defense (main section) ----------
if game_rows is not None:
    opponent = game_row["opponent"]
    sits = f" if {game_row['if_sits']} sits" if game_row["if_sits"] else ""
    st.subheader(f"vs {opponent} defense{sits}")
    main = game_rows.filter(pl.col("stat") == grades.MAIN_STAT[group]).row(0, named=True)
    rank = "n/a" if main["def_rank"] is None else f"#{main['def_rank']}"
    proj = ""
    if main["projection"] is not None:
        miss = f" {report._miss_text(main)}" if main["typical_miss"] is not None else ""
        proj = f"; proj {report._proj_text(main)}{miss}"
    st.markdown(
        f"{opponent} allows {report._fmt(main['def_allowed'])} {report.stat_label(main['stat'])} "
        f"per game to {role}s (rank {rank}) {edge_html(main['defense_vs_league'])} vs league avg "
        f"{report._fmt(main['league_avg'])}. He averages {report._fmt(main['player_avg'])}{proj}.",
        unsafe_allow_html=True)
    graded = data.grades.filter(pl.col("player_id") == player_id) if data.grades.height else None
    if graded is not None and graded.height and not game_row["if_sits"]:
        g = graded.row(0, named=True)
        st.markdown("Grades: Expected " +
                    grade_badge(g["expected_grade"], g["expected_pct"], EXPECTED_TIP.format(role=g["role"])) +
                    " · Beats his normal " +
                    grade_badge(g["normal_grade"], g["normal_pct"], NORMAL_TIP, g.get("normal_note")) +
                    (f' <span class="muted">({escape(g["normal_note"])})</span>' if g.get("normal_note") else ""),
                    unsafe_allow_html=True)
    block = player_blocks(game_rows)[0]
    rows = []
    for raw, text in zip(block["raw"], block["shown"]):
        # Verdict (Defense edge) right after the projection so it stays on screen on phones.
        rows.append(([escape(text["Stat"]), text["Avg"], proj_cell(raw),
                      edge_html(raw["defense_vs_league"]), text["Opp allows"],
                      "n/a" if raw["def_rank"] is None else f"#{raw['def_rank']}", text["Lg avg"]], ""))
    headers = ["Stat", "His avg", "Proj ±", "Defense edge", f"{opponent} allows to {role}", "Rank",
               "Lg avg"]
    st.markdown(table_html(headers, rows, numeric_from=1, css="vsdef"), unsafe_allow_html=True)
    st.caption(f"Games: {block['shown'][0]['G (in role)']}. Defense edge = what {opponent} allows "
               f"to {role}s vs the league avg (▲ = easier matchup). Rank 1 = fewest allowed. "
               "Proj ± = projection, typical miss, method. * = small sample.")
    detail_expander(block)
elif game_id:
    st.caption("Not a projected role-holder in this game, so no matchup vs this defense.")
else:
    st.caption("Open from a game to see the matchup and projection.")

# ---------- vs box (RB rushing, context only) ----------
# RBs are judged on rushing first, so this comes before the (receiving) coverage section.
box_splits = data.scheme.get("rush_splits", {}).get(player_id) if data is not None else None
if group == "RB" and data is not None and data.scheme:
    st.subheader("vs box (rushing)")
    if box_splits is None:
        st.caption("Box splits show when opened from a game where he's a projected RB1/RB2.")
if box_splits is not None:
    rush_row = data.scheme["rush_edges"].filter(pl.col("player_id") == player_id).row(0, named=True)
    opponent = rush_row["opponent"]
    box_mix = data.scheme["defenses"][opponent]["box_mix"]
    if rush_row["label"]:
        st.markdown(label_pill(rush_row["label"], "info"), unsafe_allow_html=True)
    rows = coverage_rows(box_splits, box_mix, opponent, key="box")
    st.altair_chart(coverage_chart(rows, chart_team_color(rush_row["team"], teams),
                                   show_player=not rush_row["label"], key="box", value="shown_ypc",
                                   league="league_ypc", unit="Yds/carry"), width="stretch")
    bar_text = (f"No player data ({rush_row['label']}): ticks only. " if rush_row["label"] else
                f"Bar = his yds/carry, shrunk toward the league avg (k = {scheme.SHRINK_K} carries); ")
    st.caption(f"{bar_text}"
               f"tick = {rush_row['role']} league avg. FILLED = fewer than {scheme.MIN_GAMES} games "
               "with a carry vs that box: league avg shown, not his number, never in the edge. "
               f"{opponent} box mix % = {data.scheme['defenses'][opponent]['box_source']}. "
               f"Light ≤ {scheme.LIGHT_BOX_MAX} in the box, Stacked ≥ {scheme.STACKED_BOX_MIN} "
               "(often short yardage / goal line).")
    if rush_row["label"] is None and rush_row["edge"] is not None:
        edge_text, _ = edge_parts(rush_row["edge"])
        st.caption(f"Rush edge vs {opponent}: {edge_text} (covers "
                   f"{report._pct_plain(rush_row['mix_covered'])} of mix). Context only: didn't "
                   "predict results in the 2026 backtest.")
    coverage_table(box_splits, key="box", count="carries", ypt="ypc", league="league_ypc",
                   headers=("Box", "G", "Carries", "Yds/carry", "TD rate", "RB lg yds/carry"),
                   css="coverage box")

# ---------- vs coverage (2023-2025, context only) ----------
coverage_splits = data.scheme.get("splits", {}).get(player_id) if data is not None else None
if data is not None and data.scheme:
    st.subheader("vs coverage (2023–2025)")
if coverage_splits is None:
    if data is None or data.scheme:
        st.caption("Coverage splits show when opened from a game where he's a projected "
                   "RB/WR/TE holder.")
else:
    edge_row = data.scheme["edges"].filter(pl.col("player_id") == player_id).row(0, named=True)
    opponent = edge_row["opponent"]
    mix = data.scheme["defenses"][opponent]["mix"]
    if edge_row["label"]:
        st.markdown(label_pill(edge_row["label"], "info"), unsafe_allow_html=True)
    rows = coverage_rows(coverage_splits, mix, opponent)
    st.altair_chart(coverage_chart(rows, chart_team_color(edge_row["team"], teams),
                                   show_player=not edge_row["label"]), width="stretch")
    source = data.scheme["defenses"][opponent]["source"]
    unsplit = report._pct_plain(report.unsplit_share(mix)) if mix.height else "n/a"
    bar_text = (f"No player data ({edge_row['label']}): ticks only. " if edge_row["label"] else
                f"Bar = his yds/target, shrunk toward the league avg (k = {scheme.SHRINK_K} targets); ")
    st.caption(f"{bar_text}"
               f"tick = {edge_row['role']} league avg. FILLED = fewer than {scheme.MIN_GAMES} games "
               "with a target vs that coverage: league avg shown, not his number, never in the edge. "
               f"{opponent} mix % = {source}. COMBO/BLOWN/COVER_9 are not split ({unsplit} of "
               f"{opponent}'s mix).")
    if edge_row["label"] is None and edge_row["edge"] is not None:
        edge_text, _ = edge_parts(edge_row["edge"])
        st.caption(f"Scheme edge vs {opponent}: {edge_text} (covers "
                   f"{report._pct_plain(edge_row['mix_covered'])} of mix). Context only: didn't "
                   "predict results in the 2026 backtest.")
    coverage_table(coverage_splits)

# ---------- primetime vs normal ----------
st.subheader("Primetime vs normal")
if split_rows.height == 0:
    st.caption("No games in the split window.")
else:
    split = split_rows.row(0, named=True)
    stats = key_stats or report.KEY_STATS.get(report.role_group(split["position"] or ""), [])
    prime_g, normal_g = split["games_prime"] or 0, split["games_normal"] or 0
    rows = []
    for stat in stats:
        rows.append(([report.stat_label(stat), f"{report._fmt(split[f'{stat}_prime'])} ({prime_g})",
                      f"{report._fmt(split[f'{stat}_normal'])} ({normal_g})",
                      report._pct(split[f"{stat}_diff"])], ""))
    st.markdown(table_html(["Stat", "Prime (G)", "Normal (G)", "Diff"], rows, numeric_from=1),
                unsafe_allow_html=True)
    if prime_g < report.SMALL or normal_g < report.SMALL:
        st.markdown(f"{SMALL_FLAG} small sample (fewer than {report.SMALL} games on a side)",
                    unsafe_allow_html=True)
    st.caption(f"Last 3 REG seasons, all his teams. Per game, through {season} week {through_week}.")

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
