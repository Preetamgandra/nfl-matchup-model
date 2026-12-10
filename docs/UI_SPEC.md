# UI Spec: Matchup Viewer (Streamlit)

Everything on screen comes from existing functions. Where data is missing, the
**Data gaps** section says so. Builder: do not invent numbers to fill a slot.

**Real stats only (Phase 9, final).** The site shows no fantasy points anywhere: no scoring switch,
no "fantasy pts" rows, no "Proj pts", no fantasy columns, charts, splits or typical miss in pts.
Never add any of it back.

## Global controls (sidebar, every page)
- **Season** (number input, default `nflreadpy.get_current_season()`) and **Week** (REG weeks from
  schedules, default `get_current_week()`). There is no scoring control.
- The model: `projection.load_model(season)` is slow (~10 s). Cache it **once per season** with
  `@st.cache_resource` and pass it as `model`. Cache the report with `@st.cache_data` around
  `report.build_report(game_id, model=_model)` (leading underscore so Streamlit doesn't hash the model;
  key on `game_id`). Show `st.spinner("Loading model…")` on the first load.

## Navigation (multipage)
- `st.navigation([slate, game, player])` with three `st.Page`s. **`st.query_params` holds the state**:
  `?season=2026&week=13&game=2026_13_BUF_KC&player=00-0036355`. Old links with `scoring=` just ignore it.
- Slate card "Open" → `game` page with `game=<game_id>`. Any player name (grades, grid, last-5, scheme)
  → `player` page with `player=<player_id>&team=<team>&game=<game_id>` (the game says which
  projection to show).
- The URL is shareable and the browser back button works. Builder must verify that the installed Streamlit
  supports `query_params=` on `st.switch_page` / `st.page_link`. If not, write `st.query_params` first,
  then call `switch_page`. Each page reads its own params and shows "Pick a game" if one is missing.

## Page 1: Week slate
One card per game, sorted by kickoff (`gameday`, `gametime`). Two columns on desktop, one on mobile.
Each card shows: both teams (logo + abbr), kickoff (`report.kickoff_text`), **primetime badge** with the
slot (TNF/SNF/MNF, from `primetime.flag_primetime`), and a roof chip ("Indoors" for dome/closed). For
finished games it also shows the final score ("Final · **KC 17** – LA 10", winner bold, loser logo dimmed)
and the recorded temp/wind from schedules. Forecasts appear **only on the Game page** (16 Open-Meteo calls
otherwise). No grades on cards (would need a report per game; gap 5).
```
┌ Week 13 · 2026 ─────────────────────────────────────┐
│ ▌BUF  @  KC▐        Sun Dec 6, 8:20 PM ET  [SNF]     │
│                     ☁ Outdoors       [ Open → ]     │
├─────────────────────────────────────────────────────┤
│ ▌DET  @  GB▐        Thu Dec 3, 8:15 PM ET  [TNF]     │
│                     Final 24–27 · 28°F, 12 mph       │
└─────────────────────────────────────────────────────┘
```
(▌▐ = 4px team-color edge accent.)

**TD board** (below the cards, `tds.week_td_board(season, week, top)` with the module default `top`,
cached): heading "TD board", two HTML tables (`table.tdboard`) side by side via `st.columns(2)`, stacked
on phones.
- **Top TD scorers** (`scorers`): Player (linked; muted line "TEAM · ROLE vs OPP"; Q pill, ⚑ for < 3
  games, green pill "🎯 top TD role vs OPP" when `signal`, tooltip "His role scores the most TDs against
  this defense.") | TD rate | TD games / G | Total TDs.
- **Where defenses give up TDs** (top 10 of `defenses`): Defense (logo + abbr, ⚑ if < 3 games) | Role
  (bold) | Scores in ("8 / 11 = 73%", muted "lg 47%") | TDs/game (muted league value under it) | Player
  facing them (linked, Q pill, muted "TEAM · ROLE · TD rate x% in n g").
- Captions: stats through week W-1, the 🎯 / ⚑ legend, then `footnote`. Week 1 shows a caption instead.
- Phones: no hidden columns; 0.8rem text and every cell may wrap.

## Page 2: Game page (top to bottom)
1. **Header**: away and home logos, each with a team-color underline. Shows `header.title`,
   `header.kickoff`, a primetime badge (if `is_primetime`, shows `slot`) and a **weather chip**.
   - Chip icon: 🏠 "Indoors" when the note is `weather.INDOOR_NOTE`. Otherwise 💨 windy, ❄ freezing,
     🌧 precip, else ☀. Chip text = temp/wind from the header numbers (never parse the note). Amber when
     `weather_flags` is non-empty; full `weather_note` in the tooltip.
   - Final games: score next to each logo (loser dimmed) plus "Final: KC 17 – LA 10 (KC won)".
   - When `report.message` is set (week 1 / no prior games), show it here and stop.
2. **Injuries** (one panel per team, `report.injury_lines(report)` + `format_injury_table`). Status pill
   (Out red / Doubtful orange / Questionable yellow), injury, latest practice, source, "Projection change".
   Collapsed when a team has no rows. A data-warning `message` is an amber banner, **always visible**.
   Players removed as Out/Doubtful/IR/cut appear **only here**. Phones: stack each row as a card
   (name + pill on line 1, injury · practice on line 2, change on line 3) so it stops scrolling sideways.
3. **Grades: who should produce most** (`report.grades`, already ranked best expected output first; do
   not re-sort). Heading "Grades — best expected output this game". Both teams' projected holders in one
   list (no "if he sits" backups). HTML `table.grid.grades`, **5 columns on every width**:
   `# | Player | Proj | Expected | Beats his normal`.
   - **#** = row order (1 = best). **Player**: linked name, Q pill when his grid row has `status == "Q"`;
     muted second line "BUF · WR1 · rec yds" (`team`, `role`, `stat_label(stat)`) with a small team logo.
     `*` after the name and Proj when `small_sample` (< 3 games in role or overall), explained in the caption.
   - **Proj** = `projection` (1 decimal), muted second line "avg 68.0" (`player_avg`).
   - **Expected** = grade badge `expected_grade` + muted percentile "(97)" (`expected_pct`, 0 decimals).
     Tooltip: "His projection ranked among all {ROLE}s this week."
   - **Beats his normal** = badge `normal_grade` + "(pct)", muted second line "+12% vs avg"
     (`normal_ratio − 1`, sign + ▲/▼). Null grade → gray "n/a" badge; when `normal_note` is set (e.g.
     "no formula for this stat") it is the tooltip and the second line, else tooltip "No season avg to
     compare (avg is 0)." This column wraps on phones. Tooltip otherwise: "Projection vs his own season avg, ranked across all holders this week."
   - **Badge**: `.grade` pill, letter always printed in bold (color is never the only cue), fixed width so
     letters line up. A+ / A green, B teal, C gray, D orange, F red, using light tinted backgrounds with
     dark text in light mode and dark tints with light text in dark mode; both ≥ 4.5:1 contrast.
   - Caption under the table: "Bands within the week: A+ top 5% · A next 10% · B 20% · C 30% · D 20% ·
     F bottom 15%. Main yds stat only (QB pass, RB rush, WR/TE rec)." The full `grades_footnote` text is
     in Footnotes.
   - Empty `report.grades` (no projections) → caption "No grades for this game yet." and skip the table.
4. **Results vs model** (final games only, `report.results` via `format_results_table`, tabs per team).
   Columns: `Stat | Pre-game avg | Proj | Actual | vs proj | vs avg`; each player gets a full-width row
   "**name** · role" above his stat rows (6 columns, fits a phone). Every stat now has a projection. vs avg: ▲/▼ at ±15%; TDs as a plain difference. "no stats" in
   muted text. Summary caption = `report.results_summary(results)` (skip if None).
5. **Matchup heat map**: one Altair heat map per position (QB, RB, WR, TE), rows = each projected holder of
   both teams (no "if he sits" backups), columns = every real stat for that position (`components.HEAT_STATS`,
   short headers). Cell text = his per-game avg. Color toggle: "Defense allows vs league"
   (`defense_vs_league`, default) or "Player avg vs league" (`player_vs_league`), red → gray → green
   clamped at ±50%. Tooltip: avg, proj, opp allows, rank, lg avg.
6. **Matchup grid**: tabs QB | RB | WR | TE (`report.positions[group]`). Roles QB1, RB1, RB2, WR1, WR2,
   WR3, TE1. One row per `report.KEY_STATS` stat per player. Columns (7):
   `Player | Stat | Avg | Proj ± | Opp allows | Rank | Edge`. Player cell (first stat row only)
   = name + muted line "QB1 · 4 (4 as QB1) G" (role + games in role); Q badge.
   - **Proj ±** = `projection` (1 decimal, `*` when `in_role_games < 3`, as `_proj_text`) with a muted
     "±22.3" under it from `typical_miss` (omit the line when null). A small muted method tag under that:
     "formula" or "season avg" (`projection.METHOD_LABEL[method]`). Shown as is: no "why" breakdown.
   - **Edge** = `defense_vs_league`: **≥ +15% green ▲, ≤ −15% red ▼, else gray**, gray "n/a" when null.
     Always sign + arrow. **Rank** shows `#3`; caption "Rank 1 = fewest allowed (toughest)".
   - **⚑** when `small_sample`; values get `*` when `def_games < 3` or `player_games < 3`.
   - Q holders: directly under, an indented muted row **"↳ if {name} sits: {backup} ({role})"** with the
     `if_sits` rows (they have their own Proj). Excluded from grades and takeaways.
   - Expanding a player shows all stats for his role (`matchups.ROLE_STATS`): `Stat | Avg | Proj | ± |
     Method | Opp allows | Rank | Lg avg | Plyr vs lg | Opp vs lg` (scrolls on phones; collapsed by default).
   - Phones: hide nothing; Player cell wraps; 0.8rem.
7. **Defense: last 5 games** (`report.defense_last5`). Heading "What each defense allowed (last 5 games)".
   - Controls: a segmented control picking the defense, labels "KC defense — BUF faces" / "BUF defense —
     KC faces" (default: the home defense, i.e. what the away offense faces), then tabs QB | RB | WR | TE.
     One role-group visible at a time, so it's at most 3 small tables, never 14.
   - Under the control, one muted line: "{DEF} weeks {w1, w2, …}" (sorted weeks in `games`).
   - Per role in the tab (WR tab: WR1, WR2, WR3): role subheading **"WR1 vs KC"** with a summary chip on
     the role's main stat: "5-game avg 81.2 rec yds · lg 72.5 · ▲ +12%" (from `summary`, same ±15% color
     rule as Edge). Then an HTML table `table.grid.last5`:
     `Wk | Player | {KEY_STATS for the group}`; Player cell = linked name + muted "for BUF" (`offense`, the team he played for).
     Single-game rows show whole numbers ("217", not "217.0").
     Footer rows: "{n}-game avg", "League avg", "vs league" (sign + arrow, colored by the Edge rule).
     Max 6 columns (RB: Wk, Player, rush yds, carries, rec, rec yds).
   - `summary.small_sample` (games < 3) → ⚑ on the role heading + `*` on the avg row, caption "small sample". Fewer
     than 5 rows for a role (nobody held it some week) → muted "held in {n} of last {N} games".
   - All `ROLE_STATS` columns: `st.expander("All stats")` per tab showing `format_last5_table(info, group)`
     as a dataframe (scrolls; it's the detail view).
   - Empty `games` for a defense → caption "{DEF} hasn't played yet this season." Empty dict → skip section.
8. **Team vs team** (`report.team_table`): three small grouped-bar charts (rush yds, pass yds, points).
   Two groups each ("BUF off vs KC def", "KC off vs BUF def"): offense-avg bar in team color, defense-allowed
   bar in neutral gray, dashed league-avg line, ranks as labels. Altair. Pass yds labeled "gross".
9. **Scheme matchups (coverage + box)** (`report.scheme`). Unchanged from Phase 7 (all display only):
   skip without a heading if `{}`. Always-visible context caption ("Context only. In the 2026 backtest
   (weeks 4–12) neither the coverage edge nor the RB rush (box) edge predicted results, so they are not
   used in projections or takeaways."). Defense profile cards in `st.columns(2)`: play-caller + NEW DEF
   COACH / NEW COACH – NO HISTORY pills, "Mix from: {source}" as-is, coverage mix bar list (top 6 +
   Other, every % printed), "Blitz · Sacks + QB hits" line (never "pressure"; "No dropbacks yet this
   season." at 0), box mix bars Light / Normal / Stacked (`report.box_mix_rows`). Then per offense: **RB
   rushing vs box** table (`Player | Rush edge | His yds/carry | RB lg yds/carry | Covers`, avg row from
   `report.rush_edge_avg_row`) before the **receiving vs coverage** table (`Player | Scheme edge | His
   yds/tgt | Role lg yds/tgt | Covers`, avg row `report.scheme_edge_avg_row`). Edges muted gray (no
   green/red), ▲/▼ at ±`EDGE_PCT`; ROOKIE / LIMITED DATA pill rows show "—" elsewhere. Expander "How the
   scheme edges work" = `report.scheme_footnotes()` + `report.rush_footnotes()`.
10. **Primetime splits (compact)** (`report.splits` via `format_splits_table(splits)`). Title "this game is
    SNF" or "reference only". Main stat only (`grades.MAIN_STAT`): `Player | Stat | Prime (G) | Normal (G)
    | Diff`, ⚑ when either side < 3 games. Phones: Player cell carries a muted "TEAM · ROLE" line instead
    of separate columns (5 columns, no sideways scroll). Footnote line: "Splits cover all his teams in the
    window (a traded player's normal avg can be mostly another team)."
11. **Takeaways**: first 5 of `report.notes` as bullets (injury notes first), "Show all N" if more. Empty →
    `report.NO_NOTES`.
12. **Footnotes**: `st.expander("Footnotes & caveats")` with every `report.footnotes` line (incl. the
    projection footnote with formula stats + typical-miss weeks, and the grades footnote). Caption above:
    "* small sample · Rank 1 = fewest allowed · Proj is not a promise".
```
┌ [BUF] BUF @ KC [KC]   Sun Dec 6 8:20 PM ET [SNF] [💨 31°F · 17 mph]                ┐
├ Injuries ─────────────────────────────────────────────────────────────────────────┤
│ ⚠ KC: final report isn't out yet. Players NOT confirmed healthy.                   │
│ BUF  J.Cook RB  [Q] hamstring · Ltd   → if he sits: R.Davis RB1                    │
├ Grades — best expected output this game ──────────────────────────────────────────┤
│ #  Player                 Proj          Expected     Beats his normal              │
│ 1  J.Allen                268.4         [A+] (97)    [B] (71)                      │
│    BUF · QB1 · pass yds   avg 251.0                  +7% vs his avg                │
│ 2  J.Cook (Q)             81.2          [A]  (88)    [A+] (96)                     │
│    BUF · RB1 · rush yds   avg 68.0                   ▲ +19% vs his avg             │
│ …  bands: A+ top 5% · A 10% · B 20% · C 30% · D 20% · F bottom 15%                 │
├ Matchup heat map  [Defense allows vs league | Player avg vs league] ──────────────┤
├ [QB] [RB] [WR] [TE] ─────────────────────────────────────────────────────────────┤
│ Player        G(in role) Stat      Avg   Proj ±         Opp allows Rank  Edge      │
│ J.Cook (Q) ⚑  11 (11)    rush yds  68.0  81.2 ±24.1     92.1      #28  ▲ +24%      │
│  RB1                                     formula                                   │
│                          carries   15.2  15.2 ±4.0      20.3      #25  ▲ +18%      │
│                                          season avg                                │
│  ↳ if Cook sits: R.Davis (RB1) ...  (same rows, muted)                             │
├ What each defense allowed (last 5 games) ─────────────────────────────────────────┤
│ [KC defense — BUF faces] [BUF defense — KC faces]     KC weeks 8, 9, 10, 11, 12    │
│ [QB] [RB] [WR] [TE]                                                                │
│ RB1 vs KC   5-game avg 92.4 rush yds · lg 74.3 · ▲ +24%                             │
│ Wk  Player            rush yds carries rec  rec yds                                │
│ 12  D.Achane vs MIA   112.0    19.0    3.0  22.0                                   │
│ …   5-game avg / League avg / vs league                                            │
├ Team vs team · Scheme matchups · Primetime splits · Takeaways ────────────────────┤
└ ▸ Footnotes & caveats ────────────────────────────────────────────────────────────┘
```

## Page 3: Player page
- **Header**: name, team (logo + color edge), current role, back link to the game.
- **vs {OPP} defense (first)**, when opened from a game: one sentence on the main stat ("PIT allows 72.5 rec
  yds per game to WR1s (rank #14) ≈ +0% vs league avg 72.5. He averages 70.9; proj 68.4 ±21.0."), then every
  stat for his role from his `report.positions` rows: `Stat | His avg | Proj ± | Defense edge | OPP allows to
  ROLE | Rank | Lg avg` (verdict right after the projection so it stays on screen on phones). Proj ± and method shown as in the grid. Also his grade badges (Expected / Beats his
  normal) from `report.grades` when he's in it. "His avg vs lg" moves into the expander row detail so the
  table fits a phone (fixes the off-screen column note). Not opened from a game → caption "Open from a game
  to see the matchup and projection."
- **vs box (rushing)** (RBs, right after "vs OPP defense") and **vs coverage (2023–2025)** (after that):
  unchanged from Phase 7. Source `report.scheme["rush_splits"|"splits"][player_id]` + his `rush_edges` /
  `edges` row; only for a game's RB/WR/TE projected holders, else one caption. Chart: VALID solid bar in
  team color (shrunk value printed), FILLED hollow gray dashed "FILLED · n g", league tick on every row,
  y label "COVER_3 · KC 28%", sorted by share. Tables `table.grid.coverage(.box)` with raw values and an
  Average row (`report.coverage_avg_row`). Captions as before, ending "Context only".
- **Primetime vs normal**: `primetime.load_splits(season, through_week)` (through_week = game week − 1 when
  opened from a game, else last completed week; default `seasons`), filtered to the player: the position's
  `KEY_STATS` rows, `Stat | Prime (G) | Normal (G) | Diff`. ⚑ "small sample" when either side < 3 games.
  Caption: "Last 3 REG seasons, all his teams."
- **Trend**: one stat by week from the game log (picker over the position's `KEY_STATS`, default =
  `grades.MAIN_STAT`), dashed season avg with its label placed at the right edge above the line, primetime
  games as large dots.
- **Game log** `matchups.load_player_game_log(player_id, season, through_week)` (any team, newest first),
  rendered as an HTML `table.grid` like the other tables: `Wk | Opp | Role | Slot | Att | Pass yds | Pass
  TDs | Car | Rush yds | Tgt | Rec | Rec yds | TDs` ("@" before Opp when `is_home` is false; hide all-zero
  columns). No Fpts column.
```
┌ ← BUF @ KC   James Cook · BUF · RB1                      ┐
├ vs KC defense ───────────────────────────────────────────┤
│ KC allows 92.1 rush yds/game to RB1s (#28) ▲ +24% …      │
│ Grades: Expected [A] (88) · Beats his normal [A+] (96)   │
│ rush yds | 68.0 | 81.2 ±24.1 | 92.1 | #28 | 74.3 | ▲ +24% │
├ vs box (rushing) · vs coverage (2023–2025) ──────────────┤
├ Primetime vs normal: rush yds 74.1 (4) | 66.0 (27) | +12% ┤
├ Trend [rush yds ▾]  ▁▃▅▂▇▅▆▃▅▇  avg 68.0 ─ ─ ─ ──────────┤
├ Game log ────────────────────────────────────────────────┤
│ Wk12 @MIA RB1 SNF | 18 car 91 yds | 5 tgt 4 rec 31       │
└──────────────────────────────────────────────────────────┘
```

## Style
- Streamlit theme `base` unset (follows OS light/dark), neutral surfaces. Team colors **only as accents**:
  card edge, header underline, offense bars, VALID coverage bars, small logos. Never text on a team color.
- Semantic colors: `:green[]` / `:red[]` / `:gray[]` / `:orange[]` markdown or the CSS vars. Pills:
  `.pill.info` (gray: ROOKIE, LIMITED DATA), `.pill.flagged` (orange: NEW DEF COACH…), new `.grade` badge
  (vars `--grade-a`, `--grade-b`, `--grade-c`, `--grade-d`, `--grade-f` with bg + fg pairs per theme).
- Numbers right-aligned, one decimal, tabular figures. No chart gridlines, no 3-D.
- Mobile (`max-width: 640px`): columns stack; **no hidden columns** in HTML tables; 0.8rem text and the
  first column wraps (`white-space: normal`) for `table.matchup`, `.grades`, `.last5`, `.scheme`,
  `.coverage`; all table headers wrap. Verdict columns (Edge, Defense edge, vs proj, Beats his normal) must
  be on screen at 390 px wide. Detail stats live in expanders. Sidebar collapses by default. Nothing is tooltip-only.

## Data gaps (builder must handle; don't fake)
1. **Logos/colors**: use `ingest.load_teams(season)` (`team_abbr`, `team_color`, `team_logo_espn`).
2. **Projections exist only inside a game report** (holders + "if he sits" backups). The player page shows
   proj/grades only when opened from a game.
3. **Grades cover projected holders only**; backups who'd move up if a Q player sits are not graded.
4. **Report.splits is main stat only**; the player page calls `primetime.load_splits` for all stats.
5. **Slate-level highlights** (best grade/edge on a card) need a report per game: not designed.
   **Headshots**: not designed (no verified column).
6. **Game-day inactives** are not in the data. The UI must not imply a player is confirmed active.
7. **Scheme profile has no league context** (no league blitz %, no man/zone). Show team numbers plain.
8. **Coverage splits exist only for a game's RB/WR/TE projected holders** (not backups or QBs).
9. **Typical miss may be missing** (no saved backtest before this week, or no rows for that role + stat):
   show Proj with no ± line; the projection footnote already explains why.
