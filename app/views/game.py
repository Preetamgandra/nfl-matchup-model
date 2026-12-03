"""Page 2: one game's matchup report (report.build_report), top to bottom per docs/UI_SPEC.md."""

import altair as alt
import polars as pl
import streamlit as st

from html import escape

from components import (NEUTRAL_GRAY, PAGES, chart_team_color, context, link_params, load_report,
                        load_teams, logo_html, need_param, pill_html, primetime_badge, table_html,
                        team_grid, weather_chip)
from nflmodel import report

season, week, scoring = context()
game_id = need_param("game", "Pick a game on the Week slate.")
try:
    data = load_report(game_id, scoring)
except ValueError as error:  # unknown game_id in the URL
    st.error(str(error))
    st.page_link(PAGES["slate"], label="← Week slate", query_params=link_params())
    st.stop()

header = data.header
away, home = game_id.split("_")[2:4]
teams = load_teams(int(game_id[:4]))

# ---------- 1. header ----------
st.page_link(PAGES["slate"], label="← Week slate", query_params=link_params())
st.markdown(f'<div class="game-title">{logo_html(away, teams, 48, underline=True)}'
            f'<span>@</span>{logo_html(home, teams, 48, underline=True)}</div>',
            unsafe_allow_html=True)
st.subheader(header["title"])
with st.container(horizontal=True, vertical_alignment="center"):
    st.markdown(header["kickoff"])
    if header["is_primetime"]:
        primetime_badge(header["slot_code"])
    weather_chip(header)
    st.badge(report.SCORING_LABEL[data.scoring], color="gray")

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
        st.markdown(table_html(headers, table_rows, numeric_from=99, css="wrap"),
                    unsafe_allow_html=True)
st.caption("Game-day inactives are not in the data: nobody here is confirmed active.")

# ---------- 3. matchup grid ----------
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
                team_grid(team_table, data.scoring, game_id, team)
st.caption("Opp allows = what this defense gives up per game to the player holding this role. "
           "Rank: 1 = fewest allowed (toughest). Edge = that vs the "
           f"league avg: ▲ ≥ +{report.EDGE_PCT:.0%}, ▼ ≤ −{report.EDGE_PCT:.0%}, ≈ in between. "
           "⚑ small sample.")

# ---------- 4. team vs team ----------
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

# ---------- 5. primetime splits ----------
if header["is_primetime"]:
    st.subheader(f"Primetime splits — this game is {header['slot_code']}")
else:
    st.subheader("Primetime splits (reference only: regular-slot game)")
if data.splits.height:
    shown = report.format_splits_table(data.splits, data.scoring)
    table_rows = []
    for raw, text in zip(data.splits.iter_rows(named=True), shown.iter_rows(named=True)):
        small = (raw["games_prime"] or 0) < report.SMALL or (raw["games_normal"] or 0) < report.SMALL
        player = escape(f"{text['Player']} ({text['Team']} {text['Role']})")
        if small:
            player += ' <span class="flag" title="small sample">⚑</span>'
        table_rows.append(([player, escape(text["Stat"]), f"{text['Prime']} ({text['Prime G']})",
                            f"{text['Normal']} ({text['Normal G']})", text["Diff"]], ""))
    st.markdown(table_html(["Player", "Stat", "Primetime (G)", "Normal (G)", "Diff"], table_rows,
                           numeric_from=2), unsafe_allow_html=True)
else:
    st.caption("No split data.")

# ---------- 6. takeaways ----------
st.subheader("Takeaways")
SHOWN_NOTES = 5
if data.notes:
    st.markdown("\n".join(f"- {note}" for note in data.notes[:SHOWN_NOTES]))
    if len(data.notes) > SHOWN_NOTES:
        with st.expander(f"Show all {len(data.notes)}"):
            st.markdown("\n".join(f"- {note}" for note in data.notes[SHOWN_NOTES:]))
else:
    st.markdown(report.NO_NOTES)

# ---------- 7. footnotes ----------
st.caption("\\* small sample · Rank 1 = fewest allowed · Proj is not a promise")
with st.expander("Footnotes & caveats"):
    st.markdown("\n".join(f"- {note}" for note in data.footnotes))
