"""Page 1: week slate. One card per game, sorted by kickoff. No forecasts here (see Game page)."""

from html import escape

import polars as pl
import streamlit as st

from components import (PAGES, context, label_pill, link_params, load_schedule, load_td_board,
                        load_teams, logo_html, matchup_html, page_href, primetime_badge, roof_chip,
                        table_html)
from nflmodel import report

season, week, scoring = context()
teams = load_teams(season)
games = load_schedule(season).filter(pl.col("week") == week).sort("gameday", "gametime", "game_id")

st.subheader(f"Week {week} · {season} · {report.SCORING_LABEL[scoring]}")
if games.height == 0:
    st.info("No games this week.")
    st.stop()


def final_text(game):
    """'Final · **KC 17** – LA 10 · 28°F, 12 mph' (winner bold); weather only when recorded."""
    away = f"{game['away_team']} {game['away_score']}"
    home = f"{game['home_team']} {game['home_score']}"
    if game["away_score"] > game["home_score"]:
        away = f"**{away}**"  # winner in bold
    elif game["home_score"] > game["away_score"]:
        home = f"**{home}**"
    text = f"Final · {away} – {home}"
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
            st.markdown(matchup_html(game["away_team"], game["home_team"], teams,
                                     away_score=game["away_score"], home_score=game["home_score"]),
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


# ---------- TD board (numbers from nflmodel.tds; formatting only) ----------

SMALL_FLAG = ' <span title="small sample (< 3 games)">⚑</span>'
Q_PILL = ' <span class="pill questionable">Q</span>'


def player_link(name, player_id, team, game_id):
    href = page_href("player", link_params(player=player_id, team=team, game=game_id))
    return f'<a href="{href}" target="_self">{escape(name)}</a>'


def scorer_rows(scorers):
    rows = []
    for row in scorers.iter_rows(named=True):
        name = player_link(row["player"], row["player_id"], row["team"], row["game_id"])
        if row["status"] == "Q":
            name += Q_PILL
        if row["small_sample"]:
            name += SMALL_FLAG
        if row["signal"]:
            name += " " + label_pill(f"🎯 top TD role vs {row['opponent']}", "signal",
                                     "His role scores the most TDs against this defense.")
        name += f'<span class="sub">{row["team"]} · {row["role"]} vs {row["opponent"]}</span>'
        rows.append(([name, report._pct_plain(row["td_rate"]), f"{row['td_games']} / {row['games']}",
                      str(row["total_tds"])], ""))
    return rows


def defense_rows(defenses):
    rows = []
    for row in defenses.iter_rows(named=True):
        defense = logo_html(row["defense"], teams, size=24)
        if row["small_sample"]:
            defense += SMALL_FLAG
        scores_in = (f"{row['td_games']} / {row['games']} = {report._pct_plain(row['td_rate'])}"
                     f'<span class="sub">lg {report._pct_plain(row["league_td_rate"])}</span>')
        per_game = (f"{report._fmt(row['tds_per_game'])}"
                    f'<span class="sub">lg {report._fmt(row["league_tds_per_game"])}</span>')
        if row["player"] is None:  # no projected holder in that role this week
            player = '<span class="sub">no projected holder</span>'
        else:
            player = player_link(row["player"], row["player_id"], row["offense"], row["game_id"])
            if row["player_status"] == "Q":
                player += Q_PILL
            if row["player_games"] is not None and row["player_games"] < 3:
                player += SMALL_FLAG
            player += (f'<span class="sub">{row["offense"]} · {row["role"]} · TD rate '
                       f'{report._pct_plain(row["player_td_rate"])} in {row["player_games"]} g</span>')
        rows.append(([defense, f'<b class="role">{row["role"]}</b>', scores_in, per_game, player], ""))
    return rows


st.subheader("TD board")
if week <= 1:
    st.caption("No TD board for week 1: there are no earlier games this season.")
    st.stop()
board = load_td_board(season, week)
if board["scorers"].height == 0 and board["defenses"].height == 0:
    st.caption(f"No TD data through week {week - 1}.")
    st.stop()
st.caption(f"Stats through week {week - 1} (week-{week} injury report). "
           "🎯 = his role is the one his opponent's defense gives up TDs to most often. "
           "⚑ = fewer than 3 games.")
left, right = st.columns(2)  # stacked on phones
with left:
    st.markdown("**Top 10 TD scorers**")
    st.markdown(table_html(["Player", "TD rate", "TD games / G", "Total TDs"],
                           scorer_rows(board["scorers"]), numeric_from=1, css="tdboard"),
                unsafe_allow_html=True)
with right:
    st.markdown("**Where defenses give up TDs**")
    st.markdown(table_html(["Defense", "Role", "Scores in", "TDs/game", "Player facing them"],
                           defense_rows(board["defenses"].head(10)), numeric_from=2,
                           css="tdboard defenses"),
                unsafe_allow_html=True)
st.caption(board["footnote"])
