"""Page 3: one player. Main focus: his stats vs this game's defense. Then trend,
primetime vs normal split, game log."""

import altair as alt
import polars as pl
import streamlit as st

from html import escape

from components import (PAGES, chart_team_color, context, coverage_chart, coverage_rows,
                        coverage_table, edge_parts, label_pill, link_params, load_player_log,
                        load_report, load_splits, load_teams, logo_html, need_param, table_html)
from nflmodel import report, scheme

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
game_rows = None  # all his stat rows in the game report (one role, one if_sits)
if data is not None and not data.message:
    for table in data.positions.values():
        found = table.filter(pl.col("player_id") == player_id)
        if team:
            found = found.filter(pl.col("team") == team)
        if found.height:
            # His own rows before "if he sits" backup rows.
            first = found.sort(pl.col("if_sits").is_not_null()).row(0, named=True)
            game_rows = found.filter(pl.col("role") == first["role"],
                                     pl.col("if_sits").eq_missing(first["if_sits"]))
            game_row = game_rows.filter(pl.col("stat") == "fantasy_points").row(0, named=True)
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
position = role or (log["position"][0] if log.height else None) or ""
group = report.role_group(position)
key_stats = report.KEY_STATS.get(group, [])

# ---------- player vs defense (main section) ----------
if game_rows is not None:
    opponent = game_row["opponent"]
    sits = f" if {game_row['if_sits']} sits" if game_row["if_sits"] else ""
    st.subheader(f"vs {opponent} defense{sits}")
    main = game_rows.filter(pl.col("stat") == report.MAIN_STAT[group]).row(0, named=True)
    edge, edge_css = edge_parts(main["defense_vs_league"])
    rank = "n/a" if main["def_rank"] is None else f"#{main['def_rank']}"
    st.markdown(
        f"{opponent} allows **{report._fmt(main['def_allowed'])} {report.STAT_LABELS[main['stat']]}"
        f"** per game to {role}s (rank {rank}, 1 = fewest) "
        f'<span class="edge {edge_css}">{edge}</span> vs league avg '
        f"{report._fmt(main['league_avg'])}. He averages **{report._fmt(main['player_avg'])}**.",
        unsafe_allow_html=True)
    shown = report.format_role_table(game_rows, scoring)
    rows = []
    for raw, text in zip(game_rows.iter_rows(named=True), shown.iter_rows(named=True)):
        opp_edge, opp_css = edge_parts(raw["defense_vs_league"])
        own_edge, own_css = edge_parts(raw["player_vs_league"])
        css = "fpts" if raw["stat"] == "fantasy_points" else ""
        # Verdict columns (edge, rank) right after the numbers so they fit on a phone.
        rows.append(([escape(text["Stat"]), text["Avg"], text["Opp allows"],
                      f'<span class="edge {opp_css}">{opp_edge}</span>',
                      "n/a" if raw["def_rank"] is None else f"#{raw['def_rank']}",
                      f'<span class="edge {own_css}">{own_edge}</span>', text["Lg avg"]], css))
    headers = ["Per game", "His avg", f"{opponent} allows", "Defense edge", "Rank",
               "His avg vs lg", "Lg avg"]
    st.markdown(table_html(headers, rows, numeric_from=1, css="vsdef"), unsafe_allow_html=True)
    proj = report._proj_text(game_row)
    miss = f" (±{data.typical_miss:.1f} typical miss)" if data.typical_miss is not None else ""
    st.caption(f"Games: {shown['G (in role)'][0]}. Defense edge = what {opponent} allows to "
               f"{role}s vs the league avg (▲ = easier matchup). Rank 1 = fewest allowed. "
               f"Fantasy proj this game{sits}: {proj}{miss}. * = small sample.")
elif game_id:
    st.caption("Not a projected role-holder in this game, so no matchup vs this defense.")
else:
    st.caption("Open this player from a game to see him vs that defense.")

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
    stats = report.KEY_STATS.get(report.role_group(split["position"] or ""), []) + ["fantasy_points"]
    headers = ["Per game", f"Primetime · {split['games_prime'] or 0} G",
               f"Normal · {split['games_normal'] or 0} G", "Diff"]
    rows = []
    for stat in stats:
        rows.append(([report.STAT_LABELS[stat], report._fmt(split[f"{stat}_prime"]),
                      report._fmt(split[f"{stat}_normal"]), report._pct(split[f"{stat}_diff"])], ""))
    st.markdown(table_html(headers, rows, numeric_from=1), unsafe_allow_html=True)
    if split["small_sample"]:
        st.markdown(f":orange[⚑ small sample] (fewer than {report.SMALL} games on a side)")
    st.caption(f"Per game, {report.SCORING_LABEL[scoring]}. Window: last 3 REG seasons through "
               f"{season} week {through_week}.")

# ---------- trend sparkline ----------
st.subheader(f"Trend ({season})")
if log.height:
    choices = key_stats + ["fantasy_points"]
    default = report.MAIN_STAT.get(group, "fantasy_points")
    stat = st.segmented_control("Stat", choices, default=default, label_visibility="collapsed",
                                format_func=lambda s: report.STAT_LABELS[s]) or default
    trend = log.select("week", pl.col(stat).alias("value"), "is_primetime", "slot").sort("week")
    base = alt.Chart(trend).encode(x=alt.X("week:Q", title="Week", axis=alt.Axis(tickMinStep=1)))
    line = base.mark_line(point=alt.OverlayMarkDef(size=20)).encode(
        y=alt.Y("value:Q", title=report.STAT_LABELS[stat]), tooltip=["week", "value", "slot"])
    prime = base.transform_filter("datum.is_primetime").mark_point(
        filled=True, size=180, color="#8E6CEF", stroke="#FFFFFF", strokeWidth=1.5).encode(
        y="value:Q", tooltip=["week", "value", "slot"])
    # Season avg drawn by the chart itself (Vega-Lite aggregate), not computed in Python.
    avg = alt.Chart(trend).mark_rule(strokeDash=[4, 4], color="#9AA0A6").encode(
        y="mean(value):Q")
    avg_label = alt.Chart(trend).mark_text(align="left", dx=4, dy=-6, color="#9AA0A6").encode(
        y="mean(value):Q", x=alt.value(0),
        text=alt.Text("mean(value):Q", format=".1f"))
    chart = (line + prime + avg + avg_label).properties(height=160)
    st.altair_chart(chart.configure_axis(grid=False).configure_view(stroke=None), width="stretch")
    st.caption("Dashed line = season avg. Large purple dots = primetime games.")

# ---------- game log ----------
st.subheader("Game log")
LOG_COLUMNS = {"attempts": "Att", "passing_yards": "Pass yds", "passing_tds": "Pass TDs",
               "carries": "Car", "rushing_yards": "Rush yds", "targets": "Tgt",
               "receptions": "Rec", "receiving_yards": "Rec yds", "total_tds": "TDs",
               "fantasy_points": "Fpts"}
if group in ("WR", "TE"):  # receiving first for pass catchers
    LOG_COLUMNS = {stat: LOG_COLUMNS[stat] for stat in
                   ["targets", "receptions", "receiving_yards", "total_tds", "carries",
                    "rushing_yards", "attempts", "passing_yards", "passing_tds", "fantasy_points"]}
if log.height == 0:
    st.caption("No games yet.")
else:
    shown = log.select(
        pl.col("week").alias("Wk"),
        pl.when(pl.col("is_home")).then(pl.col("opponent"))
        .otherwise(pl.lit("@") + pl.col("opponent")).alias("Opp"),
        pl.col("role").fill_null("unranked").alias("Role"),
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
