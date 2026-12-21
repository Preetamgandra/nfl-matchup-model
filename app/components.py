"""Cached loaders + reusable UI pieces shared by the pages.

No stat math here: every number comes from nflmodel (report.py and the
loaders it uses). This file only picks, formats and lays out.
"""

from html import escape

import altair as alt
import nflreadpy
import polars as pl
import streamlit as st

from nflmodel import (defense, grades, ingest, matchups, primetime, projection, report, scheme, tds,
                      weather)

PAGES = {"slate": "views/slate.py", "game": "views/game.py", "player": "views/player.py"}
NEUTRAL_GRAY = "#9AA0A6"  # defense bars; readable on light and dark backgrounds
STATUS_COLOR = {"OUT": "red", "DOUBTFUL": "orange", "QUESTIONABLE": "yellow"}


# ---------- cached loads (keyed on season / week / game) ----------

@st.cache_data(ttl=3600)
def load_schedule(season):
    """REG schedule with is_primetime/slot and the game's roof (stadium table fills gaps)."""
    games = primetime.flag_primetime(ingest.load_schedules(season)).filter(pl.col("game_type") == "REG")
    stadiums = weather.load_stadiums().select("stadium_id", pl.col("roof_type").alias("stadium_roof_type"))
    games = games.join(stadiums, on="stadium_id", how="left")
    roofs = [weather.game_roof(r, s) for r, s in zip(games["roof"], games["stadium_roof_type"])]
    return games.with_columns(pl.Series("game_roof", roofs, dtype=pl.String))


@st.cache_data(ttl=3600)
def load_teams(season):
    """abbr -> teams row (team_color, team_logo_espn, ...)."""
    teams = ingest.load_teams(season)
    return {row["team_abbr"]: row for row in teams.iter_rows(named=True)}


@st.cache_resource(show_spinner="Loading model…")
def load_model(season):
    """projection.load_model is slow (~10 s): load it once per season."""
    return projection.load_model(season)


@st.cache_data(ttl=3600)  # also caches the Open-Meteo forecast for an hour
def _build_report(game_id, _model):
    return report.build_report(game_id, model=_model)  # _model: not hashed, keyed on game_id


def load_report(game_id):
    """Cached report for a game (ValueError for an unknown game_id)."""
    try:
        season = int(game_id[:4])
    except ValueError:
        raise ValueError(f"game_id {game_id} is not a valid game id") from None
    return _build_report(game_id, load_model(season))


@st.cache_data(ttl=3600)
def load_player_log(player_id, season, through_week):
    return matchups.load_player_game_log(player_id, season, through_week)


@st.cache_data(ttl=3600)
def load_splits(season, through_week):
    return primetime.load_splits(season, through_week)


@st.cache_data(ttl=3600)
def load_td_board(season, week):
    """Week TD board (scorers, defenses, footnote)."""
    return tds.week_td_board(season, week)


@st.cache_data(ttl=3600)
def last_completed_week(season):
    return defense.last_completed_week(ingest.load_schedules(season))


@st.cache_data(ttl=3600)
def current_season_and_week():
    return nflreadpy.get_current_season(), nflreadpy.get_current_week()


# ---------- shared state (sidebar controls live in streamlit_app.py) ----------

def save_param(key):
    """Widget on_change: write the new value to the URL before the rerun reads it."""
    # The value can be missing when Streamlit dropped widget state (e.g. a run cut short by
    # another click, or a segmented control clicked off): skip, the rerun re-seeds it from
    # the URL via seed_from_url.
    value = st.session_state.get(key)
    if value is not None:
        st.query_params[key] = str(value)


def seed_from_url(key, valid, default, cast=str):
    """Set the widget's value from the URL (if valid), else keep it, else default."""
    try:
        value = cast(st.query_params.get(key))
    except (TypeError, ValueError):
        value = None
    if value not in valid:
        value = st.session_state.get(key)
    if value not in valid:
        value = default
    st.session_state[key] = value
    return value


def context():
    """(season, week) from the sidebar controls."""
    return st.session_state["season"], st.session_state["week"]


def link_params(**extra):
    """Query params for a page link: current controls + page-specific keys."""
    season, week = context()
    params = {"season": str(season), "week": str(week)}
    params.update({key: str(value) for key, value in extra.items()})
    return params


def need_param(name, message):
    """Value of a required query param, or show `message` + a link to the slate and stop."""
    value = st.query_params.get(name)
    if not value:
        st.info(message)
        st.page_link(PAGES["slate"], label="← Week slate", query_params=link_params())
        st.stop()
    return value


# ---------- team colors (accents only) ----------

def _luminance(hex_color):
    """Relative luminance 0 (black) .. 1 (white) of '#RRGGBB'."""
    channels = []
    for i in (1, 3, 5):
        c = int(hex_color[i:i + 2], 16) / 255
        channels.append(c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4)
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def _lighten(hex_color, share=0.45):
    """Mix `share` of white into a color."""
    rgb = [int(hex_color[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(c + (255 - c) * share):02X}" for c in rgb)


DARK_ACCENT_MIN = 0.06  # below this luminance a color vanishes on a dark background


def team_colors(team, teams):
    """(color for light theme, color for dark theme). Very dark team colors (navy/black)
    switch to the team's 2nd color in dark mode, or a lightened version of it."""
    info = teams.get(team, {})
    light = info.get("team_color") or NEUTRAL_GRAY
    dark = light
    if _luminance(light) < DARK_ACCENT_MIN:
        second = info.get("team_color2")
        if second and _luminance(second) >= DARK_ACCENT_MIN:
            dark = second
        else:
            dark = _lighten(light)
    return light, dark


def accent_vars(team, teams, name="c"):
    """Inline CSS variables; style.css picks the light or dark one per OS theme."""
    light, dark = team_colors(team, teams)
    return f"--{name}-light:{light};--{name}-dark:{dark};"


def chart_team_color(team, teams):
    """Team color for Altair bars, by the app's current theme (st.context.theme)."""
    light, dark = team_colors(team, teams)
    return dark if st.context.theme.type == "dark" else light


# ---------- small pieces ----------

def logo_html(team, teams, size=40, underline=False, lost=False):
    """Team logo + abbr. Team color only as an underline accent, never behind text.
    `lost` dims the team (final game, the other team won)."""
    info = teams.get(team, {})
    css = "team underline" if underline else "team"
    if lost:
        css += " lost"
    logo = info.get("team_logo_espn")
    img = f'<img src="{logo}" alt="{team} logo" width="{size}" height="{size}">' if logo else ""
    return f'<span class="{css}" style="{accent_vars(team, teams)}">{img}<b>{team}</b></span>'


def loser(away, home, away_score, home_score):
    """Abbr of the team that lost a final game; None before the end or for a tie."""
    if away_score is None or home_score is None or away_score == home_score:
        return None
    return home if away_score > home_score else away


def matchup_html(away, home, teams, size=36, away_score=None, home_score=None):
    """Slate card team line: 4px away-color edge on the left, home-color edge on the right.
    Final games: the loser is dimmed (the score is on the card's Final line)."""
    style = accent_vars(away, teams, "away") + accent_vars(home, teams, "home")
    lost = loser(away, home, away_score, home_score)
    return (f'<div class="matchup" style="{style}">{logo_html(away, teams, size, lost=away == lost)}'
            f'<span class="at">@</span>{logo_html(home, teams, size, lost=home == lost)}</div>')


def primetime_badge(slot):
    if slot:
        st.badge(slot, icon=":material/dark_mode:", color="violet")


def roof_chip(roof):
    """Slate card roof chip from the game's roof (dome/closed/open/outdoors/retractable)."""
    if roof in ("dome", "closed"):
        st.badge("Indoors", icon="🏠", color="gray")
    elif roof == "open":
        st.badge("Roof open", icon="☁️", color="gray")
    elif roof == "retractable":
        st.badge("Retractable roof", icon="☁️", color="gray")
    else:
        st.badge("Outdoors", icon="☁️", color="gray")


def weather_chip(header):
    """Game header chip: icon by flag, temp/wind text, amber when flagged, note as tooltip."""
    flags = " ".join(header["weather_flags"])
    numbers = [header["temp_f"], header["wind_mph"], header["precip_pct"]]
    if header["weather_note"] == weather.INDOOR_NOTE:
        icon, text = "🏠", "Indoors"
    elif all(value is None for value in numbers):
        # Final game with nothing recorded, or a forecast that isn't out yet.
        icon = ":material/help:"
        text = "Not recorded" if header["weather_source"] == "schedule" else "No forecast yet"
    else:
        if "windy" in flags:
            icon = "💨"
        elif "freezing" in flags:
            icon = "❄️"
        elif "precip" in flags:
            icon = "🌧️"
        else:
            icon = "☀️"
        parts = []
        if header["temp_f"] is not None:
            parts.append(f"{header['temp_f']}°F")
        if header["wind_mph"] is not None:
            parts.append(f"{header['wind_mph']} mph")
        if header["precip_pct"] is not None:
            parts.append(f"{header['precip_pct']}% precip")
        text = " · ".join(parts)
    color = "orange" if header["weather_flags"] else "gray"
    st.badge(text, icon=icon, color=color, help=header["weather_note"])


def edge_parts(value):
    """(text, css class) for an Edge cell, using report.EDGE_PCT.

    Arrow + sign are always shown (color is extra). The shown % is rounded to as few
    decimals as needed to agree with the color: -14.6% shows as "-14.6%", not "-15%".
    """
    if value is None:
        return "n/a", "flat"
    up = value >= report.EDGE_PCT
    down = value <= -report.EDGE_PCT
    for decimals in (0, 1, 2):
        text = f"{value * 100:+.{decimals}f}%"
        shown = float(text[:-1]) / 100
        if (shown >= report.EDGE_PCT) == up and (shown <= -report.EDGE_PCT) == down:
            break
    if up:
        return f"▲ {text}", "up"
    if down:
        return f"▼ {text}", "down"
    if float(text[:-1]) == 0:
        text = "0%"  # not "-0%"
    return f"≈ {text}", "flat"


def pill_html(status):
    """Status pill (Out red / Doubtful orange / Questionable yellow) for HTML tables."""
    return f'<span class="pill {status.lower()}">{escape(status.title())}</span>'


def table_html(headers, rows, numeric_from, css=""):
    """One scrollable HTML table. `rows` = list of (cells, row css class); a row with
    a single cell spans every column. Cells are HTML (escape text before passing).
    Columns at index >= numeric_from are right-aligned numbers."""
    head = "".join(f'<th class="{"num" if i >= numeric_from else ""}">{h}</th>'
                   for i, h in enumerate(headers))
    body = []
    for cells, row_css in rows:
        if len(cells) == 1:
            body.append(f'<tr class="{row_css}"><td colspan="{len(headers)}">{cells[0]}</td></tr>')
            continue
        tds = "".join(f'<td class="{"num" if i >= numeric_from else ""}">{c}</td>'
                      for i, c in enumerate(cells))
        body.append(f'<tr class="{row_css}">{tds}</tr>')
    return (f'<div class="scroll"><table class="grid {css}"><thead><tr>{head}</tr></thead>'
            f'<tbody>{"".join(body)}</tbody></table></div>')


def page_href(page, params):
    """Relative link to another page with query params (opens in the same tab)."""
    query = "&".join(f"{key}={value}" for key, value in params.items())
    return f"./{page}?{escape(query)}"


SMALL_FLAG = ' <span class="flag" title="small sample (< 3 games)">⚑</span>'
Q_PILL = ' <span class="pill questionable">Q</span>'


def player_link(name, player_id, team, game_id=None):
    """Link to the player page (the game, if any, says which projection to show)."""
    params = {"player": player_id, "team": team}
    if game_id:  # the player page's back link returns to the same game view
        params |= {"game": game_id} | view_params()
    href = page_href("player", link_params(**params))
    return f'<a href="{href}" target="_self">{escape(name)}</a>'


def sub(text):
    """Muted second line inside a table cell (text is HTML)."""
    return f'<span class="sub">{text}</span>'


def proj_cell(raw):
    """Proj ± cell: projection (with * as report._proj_text), muted ±typical miss, method tag."""
    if raw.get("projection") is None:
        return "—"
    cell = escape(report._proj_text(raw))
    if raw.get("typical_miss") is not None:
        cell += sub(escape(report._miss_text(raw)))
    method = projection.METHOD_LABEL.get(raw.get("method"))
    if method:
        cell += f'<span class="sub method">{method}</span>'
    rain = report.rain_text(raw)
    if rain:
        cell += f'<span class="sub method">{rain}</span>'
    return cell


def edge_html(value):
    text, css = edge_parts(value)
    return f'<span class="edge {css}">{text}</span>'


# ---------- grades ----------

GRADE_CSS = {"A+": "a", "A": "a", "B": "b", "C": "c", "D": "d", "F": "f"}


def grade_badge(grade, pct, tooltip, note=None):
    """Grade pill (letter always bold, fixed width) + muted percentile; gray n/a when null
    (`note` = why, e.g. "no formula for this stat")."""
    if grade is None:
        reason = escape(note or "No season avg to compare (avg is 0).")
        return f'<span class="grade na" title="{reason}">n/a</span>'
    badge = f'<span class="grade grade-{GRADE_CSS[grade]}" title="{escape(tooltip)}">{grade}</span>'
    if pct is None:
        return badge
    return badge + f' <span class="muted">({pct:.0f})</span>'


def grade_badges(row, pct=True, labels=False, show_note=True):
    """Expected + Beats-his-normal badges for one report.grades row; the n/a reason is
    printed after the badge (tooltips don't work on touch)."""
    note = row.get("normal_note")
    expected = grade_badge(row["expected_grade"], row["expected_pct"] if pct else None,
                           EXPECTED_TIP.format(role=row["role"]))
    normal = grade_badge(row["normal_grade"], row["normal_pct"] if pct else None, NORMAL_TIP, note)
    if note and show_note:
        normal += f' <span class="muted">({escape(note)})</span>'
    if labels:
        return f"Expected {expected} · Beats his normal {normal}"
    return f"{expected} {normal}"


def grade_row(game_grades, player_id):
    """His report.grades row, or None (not graded: backup, or no grades)."""
    if not game_grades.height:
        return None
    found = game_grades.filter(pl.col("player_id") == player_id)
    return found.row(0, named=True) if found.height else None


EXPECTED_TIP = "His projection ranked among all {role}s this week."
NORMAL_TIP = "Projection vs his own season avg, ranked across all holders this week."


def ratio_text(ratio, note=None):
    """'▲ +19% vs avg' / '+7% vs avg' (arrow only at ±EDGE_PCT); the n/a reason otherwise."""
    if note:
        return escape(note)
    if ratio is None:
        return "no season avg"
    text, _ = edge_parts(ratio - 1)
    return text.removeprefix("≈ ") + " vs avg"


def grades_table(game_grades, positions, teams, game_id):
    """Report.grades (already ranked, best first) as table.grid.grades: # | Player | Proj |
    Expected | Beats his normal."""
    questionable = set()
    for table in positions.values():
        if table.height:
            q = table.filter(pl.col("if_sits").is_null(), pl.col("status") == "Q")
            questionable |= set(q["player_id"].to_list())
    rows = []
    for rank, row in enumerate(game_grades.iter_rows(named=True), start=1):
        name = player_link(row["player_name"], row["player_id"], row["team"], game_id)
        small = "*" if row.get("small_sample") else ""
        name += small
        if row["player_id"] in questionable:
            name += Q_PILL
        logo = teams.get(row["team"], {}).get("team_logo_espn")
        img = f'<img src="{logo}" alt="" width="14" height="14"> ' if logo else ""
        name += sub(f'{img}{row["team"]} · {row["role"]} · {escape(report.stat_label(row["stat"]))}')
        proj = report._fmt(row["projection"]) + small + sub(f"avg {report._fmt(row['player_avg'])}")
        expected = grade_badge(row["expected_grade"], row["expected_pct"],
                               EXPECTED_TIP.format(role=row["role"]))
        note = row.get("normal_note")
        normal = grade_badge(row["normal_grade"], row["normal_pct"], NORMAL_TIP, note)
        normal += sub(ratio_text(row["normal_ratio"], note))
        rows.append(([str(rank), name, proj, expected, normal], ""))
    headers = ["#", "Player", "Proj", "Expected", "Beats his normal"]
    st.markdown(table_html(headers, rows, numeric_from=2, css="grades"), unsafe_allow_html=True)


# ---------- matchup grid ----------

GRID_HEADERS = ["Stat", "Avg", "Proj ±", "Opp allows", "Rank", "Edge"]
DETAIL_COLUMNS = {"Stat": "Stat", "Avg": "Avg", "Proj": "Proj", "±": "±", "Method": "Method",
                  "Opp allows": "Opp allows", "Opp rank": "Rank", "Lg avg": "Lg avg",
                  "Plyr vs lg": "Plyr vs lg", "Opp vs lg": "Opp vs lg"}


def player_blocks(table):
    """Group one team's position table into per-player blocks (report order kept).

    Returns a list of {"raw": [rows], "shown": [format_role_table rows]}.
    """
    shown = report.format_role_table(table)
    blocks = []
    index = {}
    for raw, text in zip(table.iter_rows(named=True), shown.iter_rows(named=True)):
        key = (raw["role"], raw["player_id"], raw["if_sits"])
        if key not in index:
            index[key] = len(blocks)
            blocks.append({"raw": [], "shown": []})
        blocks[index[key]]["raw"].append(raw)
        blocks[index[key]]["shown"].append(text)
    return blocks


def avg_text(raw):
    """His avg, with * when he has < 3 games."""
    return report._fmt(raw["player_avg"]) + ("*" if raw["player_games"] < report.SMALL else "")


def stat_cells(raw, shown):
    """Stat | Avg | Proj ± | Opp allows | Rank | Edge cells for one stat row."""
    rank = "n/a" if raw["def_rank"] is None else f"#{raw['def_rank']}"
    return [escape(shown["Stat"]), avg_text(raw), proj_cell(raw), shown["Opp allows"], rank,
            edge_html(raw["defense_vs_league"])]


def by_stat(block):
    """stat -> (raw row, formatted row) for one player block."""
    return {raw["stat"]: (raw, shown) for raw, shown in zip(block["raw"], block["shown"])}


def detail_table(block):
    """Every ROLE_STATS row for one player block (dataframe, scrolls)."""
    detail = pl.DataFrame(block["shown"]).select(list(DETAIL_COLUMNS)).rename(DETAIL_COLUMNS)
    right = {col: st.column_config.TextColumn(col, alignment="right")
             for col in detail.columns if col not in ("Stat", "Method")}
    st.dataframe(detail, hide_index=True, column_config=right)


def ordered_blocks(table):
    """Player blocks with each Q holder's 'if he sits' backups right after him
    (backups whose Q player is in another position go last). [(block, backups)]."""
    blocks = player_blocks(table)
    main = [b for b in blocks if b["raw"][0]["if_sits"] is None]
    backups = [b for b in blocks if b["raw"][0]["if_sits"] is not None]
    ordered = []
    used = []
    for block in main:
        mine = [b for b in backups if b["raw"][0]["if_sits"] == block["raw"][0]["player"]]
        used += mine
        ordered.append((block, mine))
    ordered += [(b, []) for b in backups if all(b is not u for u in used)]
    return ordered


# ---------- defense: last 5 games ----------

def last5_section(info, defense_team, group, roles=None):
    """One role group of one defense's last games: per role a heading + summary chip on the
    main stat, then Wk | Player | key stats with avg / league / vs league footer rows.
    `roles` limits it to some roles (the quick view shows his role only)."""
    games, summary = info["games"], info["summary"]
    total = games["week"].n_unique()
    stats = report.KEY_STATS[group]
    main_stat = grades.MAIN_STAT[group]
    for role in roles or report.POSITION_GROUPS[group]:
        role_games = games.filter(pl.col("role") == role)
        role_summary = summary.filter(pl.col("role") == role)
        if role_summary.height == 0:
            st.caption(f"Nobody held {role} against {defense_team} in the last {total} games.")
            continue
        values = {r["stat"]: r for r in role_summary.iter_rows(named=True)}
        count = role_summary["games"][0]
        main = values[main_stat]
        small = main["small_sample"]
        chip = (f"{count}-game avg {report._fmt(main['avg'])} {report.stat_label(main_stat)} · "
                f"lg {report._fmt(main['league_avg'])} · {edge_html(main['vs_league'])}")
        flag = SMALL_FLAG if small else ""
        st.markdown(f'<b>{role} vs {defense_team}</b>{flag} <span class="chip">{chip}</span>',
                    unsafe_allow_html=True)
        rows = []
        for row in role_games.iter_rows(named=True):
            player = player_link(row["player_name"], row["player_id"], row["offense"])
            player += sub(f"for {row['offense']}")
            # One game: whole numbers (yds, TDs, counts), not "217.0".
            rows.append(([str(row["week"]), player] + [str(row[s]) for s in stats], ""))
        label = f"{count}-game avg" + ("*" if small else "")
        rows.append(([label, ""] + [report._fmt(values[s]["avg"]) for s in stats], "avg"))
        rows.append((["League avg", ""] + [report._fmt(values[s]["league_avg"]) for s in stats], "lg"))
        rows.append((["vs league", ""] + [edge_html(values[s]["vs_league"]) for s in stats], "lg"))
        # Short headers (HEAT_STATS) so 6 columns fit a phone; full name in the tooltip.
        headers = ["Wk", "Player"] + [f'<span title="{report.stat_label(s)}">{HEAT_STATS[s]}</span>'
                                      for s in stats]
        st.markdown(table_html(headers, rows, numeric_from=2, css="last5"), unsafe_allow_html=True)
        notes = []
        if small:
            notes.append("⚑ small sample")
        if role_games.height < total:
            notes.append(f"held in {role_games.height} of last {total} games")
        if notes:
            st.caption(" · ".join(notes))


# ---------- matchup heat map ----------

# stat -> short column header (full name is in the tooltip), in column order.
HEAT_STATS = {"passing_yards": "Pass yds", "passing_tds": "Pass TD", "attempts": "Att",
              "rushing_yards": "Rush yds", "carries": "Car", "receptions": "Rec",
              "receiving_yards": "Rec yds", "targets": "Tgt", "total_tds": "TD"}
HEAT_COLOR_BY = {"defense_vs_league": "Defense allows vs league",
                 "player_vs_league": "Player avg vs league"}
HEAT_CLAMP = 0.5  # colors max out at ±50% so one outlier doesn't wash out the rest


def heatmap_rows(positions):
    """Long table for the heat map: every stat row of each projected holder (both teams,
    no 'if he sits' backups), with a row label and a column label. Formatting only."""
    tables = [table for table in positions.values() if table.height]
    if not tables:
        return pl.DataFrame()
    rows = pl.concat(tables, how="diagonal_relaxed").filter(
        pl.col("if_sits").is_null(), pl.col("stat").is_in(list(HEAT_STATS)))
    out = []
    for order, row in enumerate(rows.iter_rows(named=True)):
        label = f"{row['team']} {row['role']} · {row['player']}"
        if row["status"] == "Q":
            label += " (Q)"
        if row["small_sample"]:
            label += " ⚑"
        out.append({
            "group": report.role_group(row["role"]), "team": row["team"], "player": label,
            "order": order,
            "stat": HEAT_STATS[row["stat"]], "stat_name": report.stat_label(row["stat"]),
            "stat_order": list(HEAT_STATS).index(row["stat"]), "avg": row["player_avg"],
            "avg_text": report._fmt(row["player_avg"]), "proj": row.get("projection"),
            "opp_allows": row["def_allowed"], "rank": row["def_rank"], "league_avg": row["league_avg"],
            "defense_vs_league": row["defense_vs_league"], "player_vs_league": row["player_vs_league"],
        })
    return pl.DataFrame(out)


def matchup_heatmap(rows, color_by, legend=True):
    """Players x stats for one position. Cell text = his per-game avg; color = `color_by`
    (% vs league): green = more than league avg, red = less, gray = about average."""
    players = rows.sort("order")["player"].unique(maintain_order=True).to_list()
    stats = rows.sort("stat_order")["stat"].unique(maintain_order=True).to_list()
    base = alt.Chart(rows).encode(
        x=alt.X("stat:N", sort=stats, title=None,
                axis=alt.Axis(orient="top", labelAngle=0, labelOverlap=False, labelLimit=90,
                              labelExpr="split(datum.label, ' ')")),  # "Rec yds" on 2 lines
        y=alt.Y("player:N", sort=players, title=None,
                axis=alt.Axis(labelLimit=170, labelOverlap=False)),
    )
    cells = base.mark_rect(stroke="#FFFFFF", strokeWidth=1).encode(
        color=alt.Color(f"{color_by}:Q", title=HEAT_COLOR_BY[color_by],
                        scale=alt.Scale(domain=[-HEAT_CLAMP, 0, HEAT_CLAMP], clamp=True,
                                        range=["#E06666", "#EDEDED", "#4CAF7A"]),
                        legend=alt.Legend(format="+.0%", orient="bottom") if legend else None),
        tooltip=[alt.Tooltip("player:N", title="Player"), alt.Tooltip("stat_name:N", title="Stat"),
                 alt.Tooltip("avg:Q", title="His avg", format=".1f"),
                 alt.Tooltip("proj:Q", title="Proj", format=".1f"),
                 alt.Tooltip("opp_allows:Q", title="Opp allows", format=".1f"),
                 alt.Tooltip("rank:Q", title="Opp rank (1 = fewest)"),
                 alt.Tooltip("league_avg:Q", title="Lg avg", format=".1f"),
                 alt.Tooltip("defense_vs_league:Q", title="Defense vs lg", format="+.0%"),
                 alt.Tooltip("player_vs_league:Q", title="Player vs lg", format="+.0%")],
    )
    # Dark text on every cell: all three colors are light enough to read it.
    text = base.mark_text(fontSize=12, color="#111111").encode(text="avg_text:N")
    return (cells + text).properties(height=alt.Step(30)).configure_view(stroke=None)


# ---------- results vs model (final games) ----------

def results_table(results):
    """One team's Results rows (report.format_results_table strings): a full-width player row
    (name · role), then Stat | Pre-game avg | Proj | Actual | vs proj | vs avg per stat."""
    shown = report.format_results_table(results)
    rows = []
    last = None
    for raw, text in zip(results.iter_rows(named=True), shown.iter_rows(named=True)):
        if raw["player_id"] != last:
            last = raw["player_id"]
            rows.append(([f'<b>{escape(raw["player"])}</b> <span class="muted">· '
                          f'{escape(raw["role"])}</span>'], "player"))
        if raw["actual"] is None:
            actual, versus = '<span class="muted">no stats</span>', ""
        else:
            actual = text["Actual"]
            versus = text["vs avg"] if raw["diff_pct"] is None else edge_html(raw["diff_pct"])
        rows.append(([escape(text["Stat"]), text["Pre-game avg"], text["Proj"] or "—",
                      actual, text["vs proj"], versus], "more"))
    headers = ["Stat", "Pre-game avg", "Proj", "Actual", "vs proj", "vs avg"]
    st.markdown(table_html(headers, rows, numeric_from=1, css="results"), unsafe_allow_html=True)


# ---------- scheme (coverage) matchups, Phase 7: context only ----------

def label_pill(text, kind, tooltip=None):
    """Gray `info` pill (ROOKIE, LIMITED DATA) or orange `flagged` pill (coach flags)."""
    title = f' title="{escape(tooltip)}"' if tooltip else ""
    return f'<span class="pill {kind}"{title}>{escape(text)}</span>'


def mix_bars_html(rows):
    """Mix as block rows: label · gray bar (width = share) · %. Every % printed.
    `rows` = [(label, share)], e.g. report.mix_rows(mix) or report.box_mix_rows(box_mix)."""
    html = []
    for label, share in rows:
        html.append(f'<div class="mix-row"><span class="mix-label">{escape(label)}</span>'
                    f'<span class="mix-track"><span class="mix-fill" style="width:{share * 100:.1f}%">'
                    f'</span></span><span class="mix-pct">{share * 100:.0f}%</span></div>')
    return f'<div class="mix">{"".join(html)}</div>'


def defense_card(profile, opponent):
    """One defense's scheme profile card (caller + flags, coverage mix + source, pass rush,
    box mix vs runs + source)."""
    with st.container(border=True):
        st.markdown(f"**{profile['team']} defense vs {opponent} offense**")
        tooltip = f"Previous caller: {profile['previous_caller'] or 'unknown'}"
        pills = " ".join(label_pill(flag, "flagged", tooltip) for flag in profile["flags"])
        st.markdown(f"Play-caller: {escape(profile['caller'] or 'unknown')} {pills}",
                    unsafe_allow_html=True)
        st.markdown("**Coverage mix**")
        st.caption(f"Mix from: {profile['source']}")
        if profile["mix"].height:
            st.markdown(mix_bars_html(report.mix_rows(profile["mix"])), unsafe_allow_html=True)
        else:
            st.caption("No coverage mix.")
        if profile["dropbacks"]:
            st.markdown(
                f"This season, wks 1–{profile['through_week']} ({profile['dropbacks']} dropbacks): "
                f"**Blitz** {report._pct_plain(profile['blitz_pct'])} · "
                f'<b title="Not a full pressure rate (no hurries).">Sacks + QB hits</b> '
                f"{report._pct_plain(profile['sacks_hits_pct'])}", unsafe_allow_html=True)
        else:
            st.markdown("No dropbacks yet this season.")
        box_mix = profile.get("box_mix")
        if box_mix is not None:
            st.markdown("**Box mix vs runs**")
            st.caption(f"Mix from: {profile['box_source']}")
            if box_mix.height:
                st.markdown(mix_bars_html(report.box_mix_rows(box_mix)), unsafe_allow_html=True)
            else:
                st.caption("No box mix.")


# Per-kind columns for the scheme edge tables (receiving vs coverage, rushing vs box).
EDGE_TABLES = {
    "coverage": {"player": "player_ypt", "league": "league_ypt", "count": "past_targets",
                 "count_text": "tgts 23–25", "avg": report.scheme_edge_avg_row, "css": "scheme",
                 "headers": ["Player", "Scheme edge", "His yds/tgt", "Role lg yds/tgt", "Covers"]},
    "rush": {"player": "player_ypc", "league": "league_ypc", "count": "carries",
             "count_text": "carries since 23", "avg": report.rush_edge_avg_row, "css": "scheme rush",
             "headers": ["Player", "Rush edge", "His yds/carry", "RB lg yds/carry", "Covers"]},
}


def scheme_edge_table(edges, game_id, kind="coverage"):
    """One offense's scheme edge rows (gray text, no green/red: context, not a verdict).
    kind = "coverage" (receiving, yds/target) or "rush" (RB rushing vs box, yds/carry)."""
    spec = EDGE_TABLES[kind]
    rows = []
    for row in edges.iter_rows(named=True):
        href = page_href("player", link_params(player=row["player_id"], team=row["team"], game=game_id))
        player = (f'<a href="{href}" target="_self">{escape(row["player"])}</a>'
                  f'<span class="sub">{row["role"]} · {row[spec["count"]]} {spec["count_text"]}</span>')
        if row["label"]:
            cells = [label_pill(row["label"], "info"), "—", "—", "—"]
        else:
            text, _ = edge_parts(row["edge"])
            cells = [f'<span class="edge flat">{text}</span>', report._fmt(row[spec["player"]]),
                     report._fmt(row[spec["league"]]), f"{report._pct_plain(row['mix_covered'])} of mix"]
        rows.append(([player] + cells, ""))
    avg = spec["avg"](edges)
    if avg is not None:
        text, _ = edge_parts(avg["edge"])
        rows.append(([f'Average<span class="sub">mean of {avg["players"]} players with an edge</span>',
                      f'<span class="edge flat">{text}</span>', report._fmt(avg[spec["player"]]),
                      report._fmt(avg[spec["league"]]),
                      f"{report._pct_plain(avg['mix_covered'])} of mix"], "avg"))
    st.markdown(table_html(spec["headers"], rows, numeric_from=1, css=spec["css"]),
                unsafe_allow_html=True)


def coverage_rows(splits, mix, opponent, key="coverage"):
    """Player splits + the opponent's mix share and a y label ("COVER_3 · KC 28%"), in chart order.
    key="box" for box splits ("Light · PIT 46%")."""
    if not mix.height:
        return splits.with_columns(pl.col(key).alias("label"), pl.lit(None).alias("share"))
    rows = splits.join(mix.select(key, "share"), on=key, how="left").with_columns(
        pl.col("share").fill_null(0.0))
    rows = rows.with_columns(pl.format("{} · {} {}%", key, pl.lit(opponent),
                                       (pl.col("share") * 100).round(0).cast(pl.Int64)).alias("label"))
    return rows.sort("share", descending=True, maintain_order=True)


def coverage_chart(rows, color, show_player, key="coverage", value="shown_ypt", league="league_ypt",
                   unit="Yds/target"):
    """Horizontal bars per coverage: VALID = solid team-color bar (shrunk yds/tgt, value printed),
    FILLED = hollow dashed gray bar at the league value + "FILLED · n g"; tick = role league avg.
    Box splits: key="box", value="shown_ypc", league="league_ypc", unit="Yds/carry"."""
    order = rows["label"].to_list()
    data = rows.with_columns(
        pl.when(pl.col("valid")).then(pl.col(value).round(1).cast(pl.String))
        .otherwise(pl.format("FILLED · {} g", "games")).alias("text"),
        # Text starts past both the bar end and the tick, so they never overlap.
        pl.max_horizontal(value, league).alias("text_x"))
    # Headroom on the right so "FILLED · n g" fits on phones.
    x_max = max(data[value].max() or 0, data[league].max() or 0) * 1.35
    base = alt.Chart(data).encode(y=alt.Y("label:N", sort=order, title=None,
                                          axis=alt.Axis(labelLimit=200)))
    scale = alt.Scale(domain=[0, x_max])
    x = alt.X(f"{value}:Q", title=unit, scale=scale)
    text_x = alt.X("text_x:Q", scale=scale)
    short = unit.lower().replace("target", "tgt")
    tooltip = [alt.Tooltip(f"{key}:N"), alt.Tooltip("status:N"),
               alt.Tooltip(f"{value}:Q", title=f"Shown {short}", format=".1f"),
               alt.Tooltip(f"{league}:Q", title=f"Role lg {short}", format=".1f")]
    dark = st.context.theme.type == "dark"
    tick_color = "#E8E8E8" if dark else "#222222"
    halo_color = "#0E1117" if dark else "#FFFFFF"  # outline so the tick shows on any bar color
    layers = []
    if show_player:
        valid = base.transform_filter("datum.valid")
        filled = base.transform_filter("!datum.valid")
        layers += [
            valid.mark_bar(color=color).encode(x=x, tooltip=tooltip),
            valid.mark_text(align="left", dx=6).encode(x=text_x, text="text:N"),
            filled.mark_bar(fillOpacity=0, stroke=NEUTRAL_GRAY, strokeDash=[4, 3], strokeWidth=1.5)
            .encode(x=x, tooltip=tooltip),
            filled.mark_text(align="left", dx=6, color=NEUTRAL_GRAY).encode(x=text_x, text="text:N"),
        ]
    league_x = alt.X(f"{league}:Q", title=unit, scale=scale)
    layers.append(base.mark_tick(color=halo_color, thickness=6, size=24).encode(x=league_x))
    layers.append(base.mark_tick(color=tick_color, thickness=2, size=20).encode(
        x=league_x, tooltip=tooltip))
    return alt.layer(*layers).properties(height=alt.Step(28)).configure_axis(
        grid=False).configure_view(stroke=None)


def coverage_table(splits, key="coverage", count="targets", ypt="ypt", league="league_ypt",
                   headers=("Coverage", "G", "Tgts", "Yds/tgt", "TD rate", "Role lg yds/tgt"),
                   css="coverage"):
    """Raw per-coverage (or per-box) splits; the shrunk value is in the chart."""
    rows = []
    for row in splits.iter_rows(named=True):
        if row["valid"]:
            status = '<span class="sub plain">VALID</span>'
        else:
            status = f'<span class="sub">FILLED · {row["games"]} g</span>'
        empty = row[count] == 0
        rows.append(([f"{escape(row[key])}{status}", str(row["games"]), str(row[count]),
                      "—" if empty else report._fmt(row[ypt]),
                      "—" if empty else report._pct_plain(row["td_rate"]),
                      report._fmt(row[league])], ""))
    avg = report.coverage_avg_row(splits, count, ypt, league)
    if avg is not None:
        per = "carry" if count == "carries" else "target"
        rows.append(([f'Average<span class="sub">per {key} / per {per}</span>',
                      report._fmt(avg["games"]), report._fmt(avg[count]),
                      report._fmt(avg[ypt]), report._pct_plain(avg["td_rate"]),
                      report._fmt(avg[league])], "avg"))
    st.markdown(table_html(list(headers), rows, numeric_from=1, css=css), unsafe_allow_html=True)


# ---------- game page: view state (off / pos / pick in the URL) ----------

VIEW_KEYS = ("off", "pos", "pick")


def view_params():
    """The game page's current off/pos/pick (from the URL), for links that come back to it."""
    return {key: st.query_params[key] for key in VIEW_KEYS if st.query_params.get(key)}


def switch_view(key):
    """on_change for the offense / position switches: save it and close the quick view.

    One URL write (from_dict), so it is one browser history entry and Back undoes it.
    Clicking the already-selected option deselects it (value None): change nothing."""
    value = st.session_state.get(key)
    if value is None:
        return
    params = {name: st.query_params[name] for name in st.query_params if name != "pick"}
    params[key] = str(value)
    st.query_params.from_dict(params)


def toggle_pick(player_id):
    """Quick view button: open this player's quick view, or close it if it is open."""
    if st.query_params.get("pick") == player_id:
        del st.query_params["pick"]
    else:
        st.query_params["pick"] = player_id


# ---------- game page: at a glance ----------

STATUS_ORDER = {"OUT": "Out", "DOUBTFUL": "Doubtful", "QUESTIONABLE": "Q"}


def injury_label(injuries):
    """'Injuries · BUF 1 Out · KC ⚠ no report yet' (never implies a team is healthy)."""
    parts = []
    for team, info in injuries.items():
        if info["message"]:
            # Practice entries but no Out/Doubtful/Q yet is not the same as no report at all.
            no_status = "no game designations" in info["message"]
            parts.append(f"{team} ⚠ {'no designations yet' if no_status else 'no report yet'}")
            continue
        statuses = [row["status"] for row in info["rows"]]
        if not statuses:
            parts.append(f"{team} none listed")
            continue
        order = list(STATUS_ORDER) + sorted(set(statuses) - set(STATUS_ORDER))
        counts = [f"{statuses.count(s)} {STATUS_ORDER.get(s, s.title())}" for s in order if s in statuses]
        parts.append(f"{team} {', '.join(counts)}")
    if not parts:
        return "Injuries · no report data"
    return "Injuries · " + " · ".join(parts)


def injury_panel(data, teams):
    """Inside the Injuries expander: per team the data warning, then one card per player
    (name + status pill / injury · practice · source / projection change)."""
    messages, _ = report.injury_lines(data)
    if not data.injuries:
        st.caption("No injury data for this game.")
    for team, info in data.injuries.items():
        st.markdown(logo_html(team, teams, 20), unsafe_allow_html=True)
        if info["message"]:
            st.warning(info["message"], icon="⚠️")
        rows = info["rows"]
        if not rows:
            if not info["message"]:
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


def questionable_ids(positions):
    """Player ids of projected holders marked Q."""
    ids = set()
    for table in positions.values():
        if table.height:
            q = table.filter(pl.col("if_sits").is_null(), pl.col("status") == "Q")
            ids |= set(q["player_id"].to_list())
    return ids


def grade_chips(game_grades, positions, game_id, count=5):
    """First `count` rows of report.grades (report order) as wrapping one-line chips:
    [Expected] [Beats his normal] name (Q) · BUF QB1 · 268.4* pass yds."""
    questionable = questionable_ids(positions)
    chips = []
    for row in game_grades.head(count).iter_rows(named=True):
        name = player_link(row["player_name"], row["player_id"], row["team"], game_id)
        if row["player_id"] in questionable:
            name += Q_PILL
        small = "*" if row.get("small_sample") else ""
        detail = (f"{row['team']} {row['role']} · {report._fmt(row['projection'])}{small} "
                  f"{report.stat_label(row['stat'])}")
        if row.get("normal_note"):
            detail += f" · n/a: {row['normal_note']}"
        chips.append(f'<span class="gchip">{grade_badges(row, pct=False, show_note=False)} {name} '
                     f'<span class="muted">{escape(detail)}</span></span>')
    return f'<div class="gchips">{"".join(chips)}</div>'


# ---------- game page: player cards + quick view ----------

def card_table(raw, shown):
    """Main stat only, one row: Stat | Proj ± | Avg | Opp allows (#rank under it) | Edge."""
    rank = "n/a" if raw["def_rank"] is None else f"#{raw['def_rank']}"
    cells = [escape(shown["Stat"]), proj_cell(raw), avg_text(raw), shown["Opp allows"] + sub(rank),
             edge_html(raw["defense_vs_league"])]
    return table_html(["Stat", "Proj ±", "Avg", "Opp allows", "Edge"], [(cells, "")],
                      numeric_from=1, css="card")


def more_stats(block):
    """'More stats' expander: the other key stats (grid columns), then every role stat."""
    stats = by_stat(block)
    group = report.role_group(block["raw"][0]["role"])
    main = grades.MAIN_STAT[group]
    with st.expander("More stats"):
        rows = [(stat_cells(*stats[s]), "") for s in report.KEY_STATS[group] if s in stats and s != main]
        if rows:
            st.markdown(table_html(GRID_HEADERS, rows, numeric_from=1, css="matchup"),
                        unsafe_allow_html=True)
        detail_table(block)


def card_head_html(block, game_id, team, graded=None):
    """Card line 1: linked name, Q pill, ⚑, muted role · games; grade badges when graded."""
    first = block["raw"][0]
    backup = first["if_sits"] is not None
    name = player_link(first["player"], first["player_id"], team, game_id)
    if backup:
        name = f"↳ if {escape(first['if_sits'])} sits: {name} ({escape(first['role'])})"
    if first["status"] == "Q":
        name += Q_PILL
    if first["small_sample"]:
        name += SMALL_FLAG
    games = block["shown"][0]["G (in role)"]  # "4 (4 as QB1)"
    meta = f"{games} G" if backup else f"{first['role']} · {games} G"
    html = f'<span class="who"><b>{name}</b> <span class="muted">{escape(meta)}</span></span>'
    if graded is not None:
        html += f'<span class="card-grades">{grade_badges(graded)}</span>'
    return html


def player_card(block, game_id, team, teams, graded, is_open):
    """One projected holder (or an 'if he sits' backup: slim and muted, ungraded) as a
    bordered card: head + Quick view button, main-stat table, More stats."""
    first = block["raw"][0]
    backup = first["if_sits"] is not None
    key = f"{team}_{first['role']}_{first['player_id']}_{'b' if backup else 'h'}"
    kind = "backup" if backup else "holder"
    with st.container(border=True, key=f"card_{kind}_{'open_' if is_open else ''}{key}"):
        with st.container(horizontal=True, vertical_alignment="center"):
            accent = f' open" style="{accent_vars(team, teams)}' if is_open else ""
            st.markdown(f'<div class="card-head{accent}">{card_head_html(block, game_id, team, graded)}</div>',
                        unsafe_allow_html=True, width="stretch")
            st.button("✕ Close" if is_open else "Quick view", key=f"qv_{key}", on_click=toggle_pick,
                      args=(first["player_id"],), type="tertiary" if backup else "secondary")
        raw, shown = by_stat(block)[grades.MAIN_STAT[report.role_group(first["role"])]]
        st.markdown(card_table(raw, shown), unsafe_allow_html=True)
        more_stats(block)


def vs_defense_html(block):
    """'vs KC defense: KC allows 92.1 rush yds per game to RB1s (rank 28) ▲ +24% ...'"""
    first = block["raw"][0]
    role, opponent = first["role"], first["opponent"]
    main, _ = by_stat(block)[grades.MAIN_STAT[report.role_group(role)]]
    rank = "n/a" if main["def_rank"] is None else f"#{main['def_rank']}"
    proj = ""
    if main["projection"] is not None:
        miss = f" {report._miss_text(main)}" if main["typical_miss"] is not None else ""
        proj = f"; proj {report._proj_text(main)}{miss}"
    sits = f" if {escape(first['if_sits'])} sits" if first["if_sits"] else ""
    return (f"<b>vs {opponent} defense{sits}</b>: {opponent} allows {report._fmt(main['def_allowed'])} "
            f"{report.stat_label(main['stat'])} per game to {role}s (rank {rank}) "
            f"{edge_html(main['defense_vs_league'])} vs league avg {report._fmt(main['league_avg'])}. "
            f"He averages {report._fmt(main['player_avg'])}{proj}.")


def projection_chips(block):
    """Projection per key stat: '81.2 ±24.1 rush yds · formula' chips."""
    stats = by_stat(block)
    group = report.role_group(block["raw"][0]["role"])
    chips = []
    for stat in report.KEY_STATS[group]:
        if stat not in stats or stats[stat][0]["projection"] is None:
            continue
        raw = stats[stat][0]
        text = report._proj_text(raw)
        if raw["typical_miss"] is not None:
            text += f" {report._miss_text(raw)}"
        text += f" {report.stat_label(stat)}"
        method = projection.METHOD_LABEL.get(raw["method"])
        if method:
            text += f" · {method}"
        if report.rain_text(raw):
            text += f" · {report.rain_text(raw)}"
        chips.append(f'<span class="chip">{escape(text)}</span>')
    return " ".join(chips) or '<span class="muted">No projection.</span>'


def player_header_html(block, graded):
    """vs-defense sentence, projection chips, both grade badges (backups: ungraded)."""
    html = f'{vs_defense_html(block)}<div class="chips">{projection_chips(block)}</div>'
    if graded is not None:
        html += f'<div class="card-grades">{grade_badges(graded, labels=True)}</div>'
    elif block["raw"][0]["if_sits"]:
        html += '<div class="muted">If he sits: not graded.</div>'
    return html


def last5_tab(data, defense_team, group, roles=None):
    """'{DEF} weeks …' caption + last5_section; a caption when the defense hasn't played."""
    info = data.defense_last5.get(defense_team)
    if info is None or info["games"].height == 0:
        st.caption(f"{defense_team} hasn't played yet this season.")
        return None
    weeks = sorted(set(info["games"]["week"].to_list()))
    st.caption(f"{defense_team} weeks {', '.join(map(str, weeks))}")
    last5_section(info, defense_team, group, roles)
    return info


def quick_view(block, data, game_id, team, season, teams, graded):
    """Inline quick view under the picked card: header, Last 5 vs this D / Splits tabs,
    link to the full player page."""
    first = block["raw"][0]
    group = report.role_group(first["role"])
    with st.container(border=True, key="quickview"):
        st.markdown(player_header_html(block, graded), unsafe_allow_html=True)
        last5, splits = st.tabs(["Last 5 vs this D", "Splits"])
        with last5:
            last5_tab(data, first["opponent"], group, [first["role"]])
        with splits:
            split_rows = load_splits(season, data.through_week).filter(
                pl.col("player_id") == first["player_id"])
            splits_section(data, first["player_id"], group, split_rows, teams, season,
                           data.through_week, charts=False)
        st.page_link(PAGES["player"], label="Full page →", query_params=link_params(
            player=first["player_id"], team=team, game=game_id, **view_params()))


# ---------- splits (quick view: tables only; player page: charts too) ----------

def splits_section(data, player_id, group, split_rows, teams, season, through_week, charts):
    """vs box (RBs), vs coverage (RB/WR/TE), primetime vs normal. Missing data -> one
    caption each. `data` = the game report or None (player page not opened from a game)."""
    def heading(text):
        if charts:
            st.subheader(text)
        else:
            st.markdown(f"**{text}**")

    scheme_data = data.scheme if data is not None else {}
    # ----- vs box (RB rushing, context only): before the receiving coverage section -----
    if group == "RB" and scheme_data:
        heading("vs box (rushing)")
        box_splits = scheme_data.get("rush_splits", {}).get(player_id)
        if box_splits is None:
            st.caption("Box splits show when opened from a game where he's a projected RB1/RB2.")
        else:
            rush_row = scheme_data["rush_edges"].filter(pl.col("player_id") == player_id).row(0, named=True)
            opponent = rush_row["opponent"]
            box_mix = scheme_data["defenses"][opponent]["box_mix"]
            if rush_row["label"]:
                st.markdown(label_pill(rush_row["label"], "info"), unsafe_allow_html=True)
            if charts:
                rows = coverage_rows(box_splits, box_mix, opponent, key="box")
                st.altair_chart(coverage_chart(rows, chart_team_color(rush_row["team"], teams),
                                               show_player=not rush_row["label"], key="box",
                                               value="shown_ypc", league="league_ypc",
                                               unit="Yds/carry"), width="stretch")
                bar_text = (f"No player data ({rush_row['label']}): ticks only. " if rush_row["label"]
                            else f"Bar = his yds/carry, shrunk toward the league avg (k = "
                                 f"{scheme.SHRINK_K} carries); ")
                st.caption(f"{bar_text}"
                           f"tick = {rush_row['role']} league avg. FILLED = fewer than "
                           f"{scheme.MIN_GAMES} games with a carry vs that box: league avg shown, not "
                           f"his number, never in the edge. {opponent} box mix % = "
                           f"{scheme_data['defenses'][opponent]['box_source']}. Light ≤ "
                           f"{scheme.LIGHT_BOX_MAX} in the box, Stacked ≥ {scheme.STACKED_BOX_MIN} "
                           "(often short yardage / goal line).")
            if rush_row["label"] is None and rush_row["edge"] is not None:
                edge_text, _ = edge_parts(rush_row["edge"])
                st.caption(f"Rush edge vs {opponent}: {edge_text} (covers "
                           f"{report._pct_plain(rush_row['mix_covered'])} of mix). Context only: "
                           "didn't predict results in the 2026 backtest.")
            else:
                st.caption("Context only: the box edge didn't predict results in the 2026 backtest.")
            coverage_table(box_splits, key="box", count="carries", ypt="ypc", league="league_ypc",
                           headers=("Box", "G", "Carries", "Yds/carry", "TD rate", "RB lg yds/carry"),
                           css="coverage box")

    # ----- vs coverage (2023-2025, context only) -----
    if group in ("RB", "WR", "TE") and (data is None or scheme_data):
        heading("vs coverage (2023–2025)")
        coverage_splits = scheme_data.get("splits", {}).get(player_id) if scheme_data else None
        if coverage_splits is None:
            st.caption("Coverage splits show when opened from a game where he's a projected "
                       "RB/WR/TE holder.")
        else:
            edge_row = scheme_data["edges"].filter(pl.col("player_id") == player_id).row(0, named=True)
            opponent = edge_row["opponent"]
            mix = scheme_data["defenses"][opponent]["mix"]
            if edge_row["label"]:
                st.markdown(label_pill(edge_row["label"], "info"), unsafe_allow_html=True)
            if charts:
                rows = coverage_rows(coverage_splits, mix, opponent)
                st.altair_chart(coverage_chart(rows, chart_team_color(edge_row["team"], teams),
                                               show_player=not edge_row["label"]), width="stretch")
                source = scheme_data["defenses"][opponent]["source"]
                unsplit = report._pct_plain(report.unsplit_share(mix)) if mix.height else "n/a"
                bar_text = (f"No player data ({edge_row['label']}): ticks only. " if edge_row["label"]
                            else f"Bar = his yds/target, shrunk toward the league avg (k = "
                                 f"{scheme.SHRINK_K} targets); ")
                st.caption(f"{bar_text}"
                           f"tick = {edge_row['role']} league avg. FILLED = fewer than "
                           f"{scheme.MIN_GAMES} games with a target vs that coverage: league avg "
                           f"shown, not his number, never in the edge. {opponent} mix % = {source}. "
                           f"COMBO/BLOWN/COVER_9 are not split ({unsplit} of {opponent}'s mix).")
            if edge_row["label"] is None and edge_row["edge"] is not None:
                edge_text, _ = edge_parts(edge_row["edge"])
                st.caption(f"Scheme edge vs {opponent}: {edge_text} (covers "
                           f"{report._pct_plain(edge_row['mix_covered'])} of mix). Context only: "
                           "didn't predict results in the 2026 backtest.")
            else:
                st.caption("Context only: the coverage edge didn't predict results in the 2026 "
                           "backtest.")
            coverage_table(coverage_splits)

    # ----- primetime vs normal -----
    title = "Primetime vs normal"
    if data is not None:
        if data.header["is_primetime"]:
            title += f" · this game is {data.header['slot_code']}"
        else:
            title += " · reference only (regular slot)"
    heading(title)
    if split_rows.height == 0:
        st.caption("No games in the split window.")
        return
    split = split_rows.row(0, named=True)
    stats = report.KEY_STATS.get(group) or report.KEY_STATS.get(
        report.role_group(split["position"] or ""), [])
    prime_g, normal_g = split["games_prime"] or 0, split["games_normal"] or 0
    rows = []
    for stat in stats:
        rows.append(([report.stat_label(stat), f"{report._fmt(split[f'{stat}_prime'])} ({prime_g})",
                      f"{report._fmt(split[f'{stat}_normal'])} ({normal_g})",
                      report._pct(split[f"{stat}_diff"])], ""))
    st.markdown(table_html(["Stat", "Prime (G)", "Normal (G)", "Diff"], rows, numeric_from=1,
                           css="splits"), unsafe_allow_html=True)
    if prime_g < report.SMALL or normal_g < report.SMALL:
        st.markdown(f"{SMALL_FLAG} small sample (fewer than {report.SMALL} games on a side)",
                    unsafe_allow_html=True)
    st.caption(f"Last 3 REG seasons, all his teams in the window (a traded player's normal avg can "
               f"be mostly another team). Per game, through {season} week {through_week}.")
