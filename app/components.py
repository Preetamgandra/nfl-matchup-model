"""Cached loaders + reusable UI pieces shared by the pages.

No stat math here: every number comes from nflmodel (report.py and the
loaders it uses). This file only picks, formats and lays out.
"""

from html import escape

import nflreadpy
import polars as pl
import streamlit as st

from nflmodel import defense, ingest, matchups, primetime, report, weather

PAGES = {"slate": "views/slate.py", "game": "views/game.py", "player": "views/player.py"}
NEUTRAL_GRAY = "#9AA0A6"  # defense bars; readable on light and dark backgrounds
STATUS_COLOR = {"OUT": "red", "DOUBTFUL": "orange", "QUESTIONABLE": "yellow"}


# ---------- cached loads (keyed on season / week / scoring / game) ----------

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


@st.cache_data(ttl=3600)  # also caches the Open-Meteo forecast for an hour
def load_report(game_id, scoring):
    return report.build_report(game_id, scoring)


@st.cache_data(ttl=3600)
def load_player_log(player_id, season, scoring, through_week):
    return matchups.load_player_game_log(player_id, season, report.SCORING[scoring], through_week)


@st.cache_data(ttl=3600)
def load_splits(season, through_week, scoring):
    return primetime.load_splits(season, through_week, scoring=report.SCORING[scoring])


@st.cache_data(ttl=3600)
def last_completed_week(season):
    return defense.last_completed_week(ingest.load_schedules(season))


@st.cache_data(ttl=3600)
def current_season_and_week():
    return nflreadpy.get_current_season(), nflreadpy.get_current_week()


# ---------- shared state (sidebar controls live in streamlit_app.py) ----------

def context():
    """(season, week, scoring) from the sidebar controls."""
    state = st.session_state
    return state["season"], state["week"], state["scoring"]


def link_params(**extra):
    """Query params for a page link: current controls + page-specific keys."""
    season, week, scoring = context()
    params = {"season": str(season), "week": str(week), "scoring": scoring}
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

def logo_html(team, teams, size=40, underline=False):
    """Team logo + abbr. Team color only as an underline accent, never behind text."""
    info = teams.get(team, {})
    css = "team underline" if underline else "team"
    logo = info.get("team_logo_espn")
    img = f'<img src="{logo}" alt="{team} logo" width="{size}" height="{size}">' if logo else ""
    return f'<span class="{css}" style="{accent_vars(team, teams)}">{img}<b>{team}</b></span>'


def matchup_html(away, home, teams, size=36):
    """Slate card team line: 4px away-color edge on the left, home-color edge on the right."""
    style = accent_vars(away, teams, "away") + accent_vars(home, teams, "home")
    return (f'<div class="matchup" style="{style}">'
            f'{logo_html(away, teams, size)}<span class="at">@</span>{logo_html(home, teams, size)}</div>')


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


# ---------- matchup grid ----------

GRID_HEADERS = ["Player", "Role", "G (in role)", "Stat", "Avg", "Opp allows", "Rank", "Edge"]
DETAIL_COLUMNS = {"Stat": "Stat", "Avg": "Avg", "Opp allows": "Opp allows", "Opp rank": "Rank",
                  "Lg avg": "Lg avg", "Plyr vs lg": "Plyr vs lg", "Opp vs lg": "Opp vs lg"}


def player_blocks(table, scoring):
    """Group one team's position table into per-player blocks (report order kept).

    Returns a list of {"raw": [rows], "shown": [format_role_table rows]}.
    """
    shown = report.format_role_table(table, scoring)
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


def stat_cells(raw, shown):
    """Stat | Avg | Opp allows | Rank | Edge cells for one stat row."""
    edge, edge_css = edge_parts(raw["defense_vs_league"])
    rank = "n/a" if raw["def_rank"] is None else f"#{raw['def_rank']}"
    return [escape(shown["Stat"]), shown["Avg"], shown["Opp allows"], rank,
            f'<span class="edge {edge_css}">{edge}</span>']


def grid_rows(block, game_id, team):
    """Table rows for one player block: one row per key stat for his position, then
    fantasy pts (muted, with the projection). Player cells only on the first row."""
    first = block["raw"][0]
    backup = first["if_sits"] is not None
    href = page_href("player", link_params(player=first["player_id"], team=team, game=game_id))
    name = f'<a href="{href}" target="_self">{escape(first["player"])}</a>'
    if backup:
        name = f"↳ if {escape(first['if_sits'])} sits: {name}"
    if first["status"] == "Q":
        name += ' <span class="pill questionable">Q</span>'
    if first["small_sample"]:
        name += ' <span title="small sample">⚑</span>'
    by_stat = {raw["stat"]: (raw, shown) for raw, shown in zip(block["raw"], block["shown"])}
    stats = [s for s in report.KEY_STATS[report.role_group(first["role"])] if s in by_stat]
    row_css = "backup" if backup else ""
    rows = []
    for i, stat in enumerate(stats + ["fantasy_points"]):
        raw, shown = by_stat[stat]
        cells = stat_cells(raw, shown)
        if stat == "fantasy_points":
            cells[0] = f"{escape(shown['Stat'])} · proj {escape(shown['Proj pts'])}"
        # Role shows under the name on phones, where the Role/G columns are hidden.
        phone = f'<span class="phone-only">{escape(first["role"])}</span>'
        lead = [name + phone, first["role"], block["shown"][0]["G (in role)"]] if i == 0 else ["", "", ""]
        css = "fpts" if stat == "fantasy_points" else ("first" if i == 0 else "more")
        rows.append((lead + cells, f"{css} {row_css}"))
    return rows


def detail_expander(block):
    raw = block["raw"][0]
    label = f"All {raw['role']} stats — {raw['player']}"
    if raw["if_sits"] is not None:
        label += f" (if {raw['if_sits']} sits)"
    with st.expander(label):
        detail = pl.DataFrame(block["shown"]).select(list(DETAIL_COLUMNS)).rename(DETAIL_COLUMNS)
        right = {col: st.column_config.TextColumn(col, alignment="right")
                 for col in detail.columns if col != "Stat"}
        st.dataframe(detail, hide_index=True, column_config=right)


def team_grid(table, scoring, game_id, team):
    """One HTML table per team per position tab ('if he sits' rows under their Q player),
    then one expander per player with every stat for his role."""
    blocks = player_blocks(table, scoring)
    main = [b for b in blocks if b["raw"][0]["if_sits"] is None]
    backups = [b for b in blocks if b["raw"][0]["if_sits"] is not None]
    ordered = []
    for block in main:
        ordered.append(block)
        ordered += [b for b in backups if b["raw"][0]["if_sits"] == block["raw"][0]["player"]]
    ordered += [b for b in backups if all(b is not o for o in ordered)]  # Q player is in another tab
    rows = []
    for block in ordered:
        rows += grid_rows(block, game_id, team)
    st.markdown(table_html(GRID_HEADERS, rows, numeric_from=4, css="matchup"), unsafe_allow_html=True)
    for block in ordered:
        detail_expander(block)
