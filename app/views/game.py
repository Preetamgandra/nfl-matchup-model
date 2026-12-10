"""Page 2: one game's matchup report (report.build_report), top to bottom per docs/UI_SPEC.md."""

import altair as alt
import polars as pl
import streamlit as st

from html import escape

from components import (HEAT_CLAMP, HEAT_COLOR_BY, NEUTRAL_GRAY, PAGES, SMALL_FLAG, chart_team_color,
                        context, defense_card, grades_table, heatmap_rows, last5_section, link_params,
                        load_report, load_teams, logo_html, loser, matchup_heatmap, need_param,
                        pill_html, primetime_badge, results_table, scheme_edge_table, sub, table_html,
                        team_grid, weather_chip)
from nflmodel import report

season, week = context()
game_id = need_param("game", "Pick a game on the Week slate.")
try:
    data = load_report(game_id)
except ValueError as error:  # unknown game_id in the URL
    st.error(str(error))
    st.page_link(PAGES["slate"], label="← Week slate", query_params=link_params())
    st.stop()

header = data.header
away, home = game_id.split("_")[2:4]
teams = load_teams(int(game_id[:4]))

# ---------- 1. header ----------
st.page_link(PAGES["slate"], label="← Week slate", query_params=link_params())
lost = loser(away, home, header["away_score"], header["home_score"])
sides = []
for team, score in [(away, header["away_score"]), (home, header["home_score"])]:
    side = logo_html(team, teams, 48, underline=True, lost=team == lost)
    if score is not None:
        side += f'<span class="score{" lost" if team == lost else ""}">{score}</span>'
    sides.append(side)
st.markdown(f'<div class="game-title">{sides[0]}<span>@</span>{sides[1]}</div>',
            unsafe_allow_html=True)
st.subheader(header["title"])
with st.container(horizontal=True, vertical_alignment="center"):
    st.markdown(header["kickoff"])
    if header["is_primetime"]:
        primetime_badge(header["slot_code"])
    weather_chip(header)

final = report.score_text(header)
if final:
    st.markdown(f"**{final}**")

if data.message:
    st.info(data.message)
    st.stop()

# ---------- 2. injuries ----------
st.subheader("Injuries")
messages, _ = report.injury_lines(data)
for team, info in data.injuries.items():
    if info["message"]:
        st.warning(info["message"], icon="⚠️")  # always visible, outside the panel
    rows = info["rows"]
    with st.expander(f"{team} — {len(rows)} listed", expanded=bool(rows)):
        if not rows:
            line = next((m for m in messages if m.startswith(f"- {team}:")), None)
            st.caption(line[2:] if line else "Nobody listed on the report.")
            continue
        shown = report.format_injury_table(rows)
        table_rows = []
        for row, text in zip(rows, shown.iter_rows(named=True)):
            table_rows.append(([
                escape(f"{text['Player']} {text['Pos']}"), pill_html(row["status"]),
                escape(text["Injury"] or "—"), escape(text["Practice (latest)"] or "—"),
                escape(text["Source"]), escape(text["Projection change"] or "—"),
            ], ""))
        headers = ["Player", "Status", "Injury", "Practice", "Source", "Projection change"]
        st.markdown(table_html(headers, table_rows, numeric_from=99, css="wrap injuries"),
                    unsafe_allow_html=True)
st.caption("Game-day inactives are not in the data: nobody here is confirmed active.")

# ---------- 3. grades ----------
st.subheader("Grades — best expected output this game")
if data.grades.height:
    grades_table(data.grades, data.positions, teams, game_id)
    st.caption("Bands within the week: A+ top 5% · A next 10% · B 20% · C 30% · D 20% · "
               "F bottom 15%. Main yds stat only (QB pass, RB rush, WR/TE rec). "
               f"* = fewer than {report.SMALL} games in this role or overall. n/a = no formula "
               "for this stat (projection = his season avg). Full method in Footnotes.")
else:
    st.caption("No grades for this game yet.")

# ---------- 4. results vs model (final games) ----------
if data.results.height:
    st.subheader("Results vs model")
    summary = report.results_summary(data.results)
    if summary:
        st.caption(summary)
    for tab, team in zip(st.tabs([away, home]), [away, home]):
        with tab:
            results_table(data.results.filter(pl.col("team") == team))
    st.caption("Pre-game avg and Proj use only games before this week (what the model knew at "
               f"kickoff). vs avg: ▲/▼ = actual at least {report.EDGE_PCT:.0%} above/below his avg "
               "(TDs: plain difference). \"no stats\" = no stat line for this game (didn't play, or "
               "played without a touch).")

# ---------- 5. matchup heat map ----------
st.subheader("Matchup heat map")
heat_rows = heatmap_rows(data.positions)
if heat_rows.height:
    color_by = st.segmented_control(
        "Color by", list(HEAT_COLOR_BY), default="defense_vs_league",
        format_func=lambda key: HEAT_COLOR_BY[key]) or "defense_vs_league"
    groups = heat_rows["group"].unique(maintain_order=True).to_list()
    for group in groups:
        st.markdown(f"**{group}**")
        st.altair_chart(matchup_heatmap(heat_rows.filter(pl.col("group") == group), color_by,
                                        legend=group == groups[-1]), width="stretch")
    st.caption("Each cell = the player's per-game avg. Color: green = this defense allows more of "
               "that stat to his role than the league avg (or, with Player avg vs league, he "
               "produces more than a typical player in his role); red = less; scale tops out at "
               f"±{HEAT_CLAMP:.0%}. Hover a cell for the numbers. ⚑ small sample.")
else:
    st.caption("No projected players.")

# ---------- 6. matchup grid ----------
tabs = st.tabs(list(data.positions))
for tab, (group, table) in zip(tabs, data.positions.items()):
    with tab:
        for team in [away, home]:
            team_table = table.filter(pl.col("team") == team)
            st.markdown(logo_html(team, teams, 24, underline=True), unsafe_allow_html=True)
            held = set(team_table.filter(pl.col("if_sits").is_null())["role"].to_list())
            for role in report.POSITION_GROUPS[group]:
                if role not in held:
                    st.caption(f"{team}: no {role} in data (see Injuries).")
            if team_table.height:
                team_grid(team_table, game_id, team)
st.caption("Opp allows = what this defense gives up per game to the player holding this role. "
           "Rank 1 = fewest allowed (toughest). Edge = that vs the "
           f"league avg: ▲ ≥ +{report.EDGE_PCT:.0%}, ▼ ≤ −{report.EDGE_PCT:.0%}, ≈ in between. "
           "Proj ± = projection, typical miss, method. * = small sample (< 3 games; on Proj: "
           "< 3 games in this role). ⚑ small sample.")

# ---------- 7. defense: last 5 games ----------
if data.defense_last5:
    st.subheader("What each defense allowed (last 5 games)")
    defenses = [home, away]  # default: the home defense (what the away offense faces)
    labels = {team: f"{team} defense — {data.defense_last5[team]['offense']} faces" for team in defenses}
    picked = st.segmented_control("Defense", defenses, default=home, format_func=labels.get,
                                  label_visibility="collapsed") or home
    info = data.defense_last5[picked]
    if info["games"].height == 0:
        st.caption(f"{picked} hasn't played yet this season.")
    else:
        weeks = sorted(set(info["games"]["week"].to_list()))
        st.caption(f"{picked} weeks {', '.join(map(str, weeks))}")
        for tab, group in zip(st.tabs(list(report.POSITION_GROUPS)), report.POSITION_GROUPS):
            with tab:
                last5_section(info, picked, group)
                with st.expander("All stats"):
                    st.dataframe(report.format_last5_table(info, group), hide_index=True)
        st.caption("Each row = the player who held that role against this defense that game "
                   "(weekly roles). League avg = that role's league avg this season to date. "
                   f"▲/▼ at ±{report.EDGE_PCT:.0%}. * / ⚑ = fewer than {report.SMALL} games.")

# ---------- 8. team vs team ----------
st.subheader("Team vs team (per game)")
TEAM_CHARTS = {"rush_yards": "Rush yds", "pass_yards": "Pass yds (gross)", "points": "Points"}


def team_chart(stat):
    """Per offense: its avg (team color) then what the other defense allows (gray), with
    value + rank in the axis label (themed text, no overlap), and a dashed league-avg line."""
    rows = data.team_table.filter(pl.col("stat") == stat)
    bars = []
    for row in rows.iter_rows(named=True):
        bars.append({"label": f"{row['team']} off · {report._fmt(row['player_avg'])} (#{row['off_rank']})",
                     "value": row["player_avg"], "color": chart_team_color(row["team"], teams)})
        bars.append({"label": f"{row['opponent']} def allows · {report._fmt(row['def_allowed'])} "
                              f"(#{row['def_rank']})",
                     "value": row["def_allowed"], "color": NEUTRAL_GRAY})
    order = [bar["label"] for bar in bars]
    league = rows["league_avg"][0]
    chart = alt.Chart(pl.DataFrame(bars)).mark_bar(stroke=NEUTRAL_GRAY, strokeWidth=1).encode(
        y=alt.Y("label:N", sort=order, title=None, axis=alt.Axis(labelLimit=220)),
        x=alt.X("value:Q", title=None),
        color=alt.Color("color:N", scale=None),
        tooltip=["label", "value"],
    )
    rule = alt.Chart(pl.DataFrame({"league": [league]})).mark_rule(
        strokeDash=[4, 4], color=NEUTRAL_GRAY).encode(x="league:Q", tooltip=["league:Q"])
    return (chart + rule).properties(
        title=f"{TEAM_CHARTS[stat]} · lg avg {report._fmt(league)}", height=170
    ).configure_axis(grid=False).configure_view(stroke=None)


if data.team_table.height:
    for column, stat in zip(st.columns(3), TEAM_CHARTS):
        with column:
            st.altair_chart(team_chart(stat), width="stretch")
    st.caption("Colored bar = offense avg (off rank: 1 = most). Gray bar = what that defense allows "
               "(def rank: 1 = fewest allowed). Pass yds are gross (sack yards not subtracted).")

# ---------- 9. scheme matchups (coverage + box, context only) ----------
if data.scheme:
    st.subheader("Scheme matchups (coverage + box)")
    st.caption("Context only. In the 2026 backtest (weeks 4–12) neither the coverage edge nor the "
               "RB rush (box) edge predicted results, so they are not used in projections or "
               "takeaways.")
    for column, (defense, offense) in zip(st.columns(2), [(home, away), (away, home)]):
        with column:
            defense_card(data.scheme["defenses"][defense], offense)
    rush_edges = data.scheme.get("rush_edges")
    for offense, defense in [(away, home), (home, away)]:
        # RBs are judged on rushing first; their receiving edge follows in the coverage table.
        if rush_edges is not None:
            rush = rush_edges.filter(pl.col("team") == offense)
            st.markdown(f"{logo_html(offense, teams, 24, underline=True)} RB rushing vs {defense} box",
                        unsafe_allow_html=True)
            if rush.height:
                scheme_edge_table(rush, game_id, kind="rush")
            else:
                st.caption(f"No projected {offense} RB holders.")
        edges = data.scheme["edges"].filter(pl.col("team") == offense)
        st.markdown(f"{logo_html(offense, teams, 24, underline=True)} receiving vs {defense} coverage",
                    unsafe_allow_html=True)
        if edges.height:
            scheme_edge_table(edges, game_id)
        else:
            st.caption(f"No projected {offense} RB/WR/TE holders.")
    with st.expander("How the scheme edges work"):
        lines = report.scheme_footnotes() + (report.rush_footnotes() if rush_edges is not None else [])
        st.markdown("\n".join(f"- {line}" for line in lines))

# ---------- 10. primetime splits ----------
if header["is_primetime"]:
    st.subheader(f"Primetime splits — this game is {header['slot_code']}")
else:
    st.subheader("Primetime splits (reference only: regular-slot game)")
if data.splits.height:
    shown = report.format_splits_table(data.splits)
    table_rows = []
    for raw, text in zip(data.splits.iter_rows(named=True), shown.iter_rows(named=True)):
        small = (raw["games_prime"] or 0) < report.SMALL or (raw["games_normal"] or 0) < report.SMALL
        player = escape(text["Player"]) + (SMALL_FLAG if small else "")
        player += sub(f"{text['Team']} · {text['Role']}")
        table_rows.append(([player, escape(text["Stat"]), f"{text['Prime']} ({text['Prime G']})",
                            f"{text['Normal']} ({text['Normal G']})", text["Diff"]], ""))
    st.markdown(table_html(["Player", "Stat", "Prime (G)", "Normal (G)", "Diff"], table_rows,
                           numeric_from=2, css="splits"), unsafe_allow_html=True)
    st.caption("Main stat only. ⚑ = fewer than 3 games on a side. Splits cover all his teams in "
               "the window (a traded player's normal avg can be mostly another team).")
else:
    st.caption("No split data.")

# ---------- 11. takeaways ----------
st.subheader("Takeaways")
SHOWN_NOTES = 5
if data.notes:
    st.markdown("\n".join(f"- {note}" for note in data.notes[:SHOWN_NOTES]))
    if len(data.notes) > SHOWN_NOTES:
        with st.expander(f"Show all {len(data.notes)}"):
            st.markdown("\n".join(f"- {note}" for note in data.notes[SHOWN_NOTES:]))
else:
    st.markdown(report.NO_NOTES)

# ---------- 12. footnotes ----------
st.caption("\\* small sample · Rank 1 = fewest allowed · Proj is not a promise")
with st.expander("Footnotes & caveats"):
    st.markdown("\n".join(f"- {note}" for note in data.footnotes))
