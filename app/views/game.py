"""Page 2: one game's matchup report (report.build_report), team-first per docs/UI_SPEC.md:
at a glance, then one offense, one position, one opened player at a time."""

import altair as alt
import polars as pl
import streamlit as st

from components import (HEAT_CLAMP, HEAT_COLOR_BY, NEUTRAL_GRAY, PAGES, chart_team_color, context,
                        defense_card, grade_chips, grade_row, grades_table, heatmap_rows,
                        injury_label, injury_panel, last5_tab, link_params, load_report, load_teams,
                        logo_html, loser, matchup_heatmap, need_param, ordered_blocks, player_card,
                        primetime_badge, quick_view, results_table, scheme_edge_table, seed_from_url,
                        switch_view, weather_chip)
from nflmodel import report

context()
game_id = need_param("game", "Pick a game on the Week slate.")
try:
    data = load_report(game_id)
except ValueError as error:  # unknown game_id in the URL
    st.error(str(error))
    st.page_link(PAGES["slate"], label="← Week slate", query_params=link_params())
    st.stop()

header = data.header
season = int(game_id[:4])
away, home = game_id.split("_")[2:4]
teams = load_teams(season)
GROUPS = list(report.POSITION_GROUPS)

# View state from the URL (invalid -> default, silently). Written to the URL only on change:
# every query-param write adds a browser history entry (Streamlit 1.68), so Back steps through
# real view changes only.
offense = seed_from_url("off", [away, home], away)
group = seed_from_url("pos", GROUPS, "QB")
defense = home if offense == away else away

# ---------- A. at a glance ----------
lost = loser(away, home, header["away_score"], header["home_score"])
sides = []
for team, score in [(away, header["away_score"]), (home, header["home_score"])]:
    side = logo_html(team, teams, 36, underline=True, lost=team == lost)
    if score is not None:
        side += f'<span class="score{" lost" if team == lost else ""}">{score}</span>'
    sides.append(side)
with st.container(horizontal=True, vertical_alignment="center"):
    st.page_link(PAGES["slate"], label="← Week slate", query_params=link_params())
    st.markdown(f'<div class="game-title">{sides[0]}<span>@</span>{sides[1]}</div>',
                unsafe_allow_html=True)

final = report.score_text(header)
with st.container(horizontal=True, vertical_alignment="center"):
    # Season + week up front: on phones the sidebar (which shows the week) is collapsed.
    st.markdown(f'{header["title"].split(" — ")[1]} · {header["kickoff"]}')
    if header["is_primetime"]:
        primetime_badge(header["slot_code"])
    weather_chip(header)
    if final:
        st.markdown(f"**{final}**")

if data.message:
    st.info(data.message)
    st.stop()

with st.expander(injury_label(data.injuries)):
    injury_panel(data, teams)

if data.grades.height:
    st.markdown("**Best expected output** "
                '<span class="muted">(1st badge = Expected output, 2nd = Beats his normal)</span>',
                unsafe_allow_html=True)
    st.markdown(grade_chips(data.grades, data.positions, game_id), unsafe_allow_html=True)
    with st.expander(f"All {data.grades.height} grades"):
        grades_table(data.grades, data.positions, teams, game_id)
        st.caption("Bands within the week: A+ top 5% · A next 10% · B 20% · C 30% · D 20% · "
                   "F bottom 15%. Main yds stat only (QB pass, RB rush, WR/TE rec). "
                   f"* = fewer than {report.SMALL} games in this role or overall. n/a = no formula "
                   "for this stat (projection = his season avg). Full method in Notes.")
else:
    st.caption("No grades for this game yet.")

# ---------- B. team switch ----------
st.segmented_control("Offense", [away, home], key="off", on_change=switch_view, args=("off",),
                     format_func=lambda team: f"{team} offense vs {home if team == away else away} D",
                     label_visibility="collapsed", width="stretch")

# ---------- C. team view: picked offense vs the other defense ----------
st.segmented_control("Position", GROUPS, key="pos", on_change=switch_view, args=("pos",),
                     label_visibility="collapsed", width="stretch")

table = data.positions.get(group, pl.DataFrame())
team_table = table.filter(pl.col("team") == offense) if table.height else table
held = set(team_table.filter(pl.col("if_sits").is_null())["role"].to_list()) if team_table.height else set()
blocks = ordered_blocks(team_table) if team_table.height else []

# The open quick view: the picked player's own card first, else his "if he sits" card.
pick = st.query_params.get("pick")
picked = [b for b, _ in blocks if b["raw"][0]["player_id"] == pick]
picked += [b for _, backups in blocks for b in backups if b["raw"][0]["player_id"] == pick]
open_block = picked[0] if picked else None

for role in report.POSITION_GROUPS[group]:
    if role not in held:
        st.caption(f"{offense}: no {role} in data (see Injuries).")
for block, backups in blocks:
    for card in [block] + backups:
        first = card["raw"][0]
        graded = None if first["if_sits"] else grade_row(data.grades, first["player_id"])
        player_card(card, game_id, offense, teams, graded, card is open_block)
        if card is open_block:
            quick_view(card, data, game_id, offense, season, teams, graded)
if blocks:
    st.caption("Opp allows = per game to this role · Rank 1 = fewest allowed · "
               f"▲/▼ at ±{report.EDGE_PCT:.0%} · * / ⚑ fewer than {report.SMALL} games · "
               "grades: Expected, then Beats his normal (percentile)")

# ---------- C.4 collapsed sections ----------
if data.results.height:
    summary = report.results_summary(data.results)
    with st.expander(f"Results vs model · {summary}" if summary else "Results vs model", expanded=True):
        results_table(data.results.filter(pl.col("team") == offense))
        st.caption("Pre-game avg and Proj use only games before this week (what the model knew at "
                   f"kickoff). vs avg: ▲/▼ = actual at least {report.EDGE_PCT:.0%} above/below his "
                   "avg (TDs: plain difference). \"no stats\" = no stat line for this game (didn't "
                   "play, or played without a touch).")

if data.defense_last5:
    with st.expander(f"What {defense} allowed to {group}s · last 5"):
        info = last5_tab(data, defense, group)
        if info is not None:
            st.markdown("**All stats**")
            st.dataframe(report.format_last5_table(info, group), hide_index=True)

TEAM_CHARTS = {"rush_yards": "Rush yds", "pass_yards": "Pass yds (gross)", "points": "Points"}


def team_chart(stat):
    """This offense's avg (team color) vs what the other defense allows (gray), value + rank
    in the axis label (themed text, no overlap), and a dashed league-avg line."""
    rows = data.team_table.filter(pl.col("stat") == stat, pl.col("team") == offense)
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
        title=f"{TEAM_CHARTS[stat]} · lg avg {report._fmt(league)}", height=160
    ).configure_axis(grid=False).configure_view(stroke=None)


if data.team_table.height and data.team_table.filter(pl.col("team") == offense).height:
    with st.expander(f"Team vs team · {offense} offense vs {defense} D"):
        for column, stat in zip(st.columns(3), TEAM_CHARTS):
            with column:
                st.altair_chart(team_chart(stat), width="stretch")
        st.caption("Colored bar = offense avg (off rank: 1 = most). Gray bar = what that defense "
                   "allows (def rank: 1 = fewest allowed). Pass yds are gross (sack yards not "
                   "subtracted).")

if data.scheme:
    with st.expander(f"Scheme: coverage + box · {defense} D"):
        st.caption("Context only. In the 2026 backtest (weeks 4–12) neither the coverage edge nor "
                   "the RB rush (box) edge predicted results, so they are not used in projections "
                   "or takeaways.")
        defense_card(data.scheme["defenses"][defense], offense)
        rush_edges = data.scheme.get("rush_edges")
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
        st.markdown("**How the scheme edges work**")
        lines = report.scheme_footnotes() + (report.rush_footnotes() if rush_edges is not None else [])
        st.markdown("\n".join(f"- {line}" for line in lines))

if st.toggle("Heat map", False, key="heat"):
    heat_rows = heatmap_rows(data.positions)
    heat_rows = heat_rows.filter(pl.col("team") == offense) if heat_rows.height else heat_rows
    if heat_rows.height:
        color_by = st.segmented_control(
            "Color by", list(HEAT_COLOR_BY), default="defense_vs_league",
            format_func=lambda key: HEAT_COLOR_BY[key]) or "defense_vs_league"
        heat_groups = heat_rows["group"].unique(maintain_order=True).to_list()
        for heat_group in heat_groups:
            st.markdown(f"**{heat_group}**")
            st.altair_chart(matchup_heatmap(heat_rows.filter(pl.col("group") == heat_group), color_by,
                                            legend=heat_group == heat_groups[-1]), width="stretch")
        st.caption("Each cell = the player's per-game avg. Color: green = this defense allows more "
                   "of that stat to his role than the league avg (or, with Player avg vs league, he "
                   "produces more than a typical player in his role); red = less; scale tops out at "
                   f"±{HEAT_CLAMP:.0%}. Hover a cell for the numbers. ⚑ small sample.")
    else:
        st.caption(f"No projected {offense} players.")

# ---------- D. notes ----------
with st.expander(f"Notes · {len(data.notes)} takeaways, footnotes"):
    st.markdown("**Takeaways**")
    if data.notes:
        st.markdown("\n".join(f"- {note}" for note in data.notes))
    else:
        st.markdown(report.NO_NOTES)
    st.markdown("**Weather**")
    st.markdown(header["weather_note"])
    st.markdown("**Footnotes & legends**")
    legends = [
        "Opp allows = what this defense gives up per game to the player holding this role. "
        f"Rank 1 = fewest allowed (toughest). Edge = that vs the league avg: ▲ ≥ "
        f"+{report.EDGE_PCT:.0%}, ▼ ≤ −{report.EDGE_PCT:.0%}, ≈ in between. Proj ± = projection, "
        "typical miss, method. * = small sample (< 3 games; on Proj: < 3 games in this role). "
        "⚑ small sample.",
        "Last 5: each row = the player who held that role against this defense that game (weekly "
        "roles). League avg = that role's league avg this season to date.",
        "Scheme (coverage + box) edges are context only: not used in projections or takeaways.",
    ]
    st.markdown("\n".join(f"- {line}" for line in data.footnotes + legends))
    st.caption("\\* small sample · Rank 1 = fewest allowed · Proj is not a promise")
