# UI Spec: Matchup Viewer (Streamlit)

Everything on screen comes from existing functions. Where data is missing, the
**Data gaps** section says so. Builder: do not invent numbers to fill a slot.

**Real stats only (Phase 9, final).** The site shows no fantasy points anywhere: no scoring switch,
no "fantasy pts" rows, no "Proj pts", no fantasy columns, charts, splits or typical miss in pts.
Never add any of it back.

**Redesign goal (2026-12-20): less scrolling.** One short "at a glance" block, then one offense at a
time, one position at a time, one player opened at a time. Nothing is removed: detail moves behind a
control (segmented control, expander, toggle, tab). Content that is not selected is **not rendered**
(segmented controls, not `st.tabs`, for the big switches; `st.tabs` only for small sub-views).

## Global controls (sidebar, every page)
- **Season** (number input, default `nflreadpy.get_current_season()`) and **Week** (REG weeks from
  schedules, default `get_current_week()`). There is no scoring control.
- The model: `projection.load_model(season)` is slow (~10 s). Cache it **once per season** with
  `@st.cache_resource` and pass it as `model`. Cache the report with `@st.cache_data` around
  `report.build_report(game_id, model=_model)` (leading underscore so Streamlit doesn't hash the model;
  key on `game_id`). Show `st.spinner("Loading model…")` on the first load.

## Navigation + URL state
- `st.navigation([slate, game, player])` with three `st.Page`s. **`st.query_params` holds all state**:
  `?season=2026&week=13&game=2026_13_BUF_KC&off=BUF&pos=RB&pick=00-0036355` on the game page,
  `?…&game=…&player=<id>&team=BUF&tab=splits` on the player page. Old links with `scoring=` ignore it.
- In-page switches (`off`, `pos`, `pick`, `tab`) are widgets seeded from the URL and written back on
  change: reuse the sidebar's `seed_from_url` / `save_param` pattern (move both into `components.py`).
  Invalid or missing values fall back to the defaults below, silently.
- Links: slate "Open" → game (`game=`). Player names → full player page (`player`, `team`, `game`).
  The player page's back link "← BUF @ KC" carries `off`, `pos`, `pick`, so the game page reopens with
  the same team, position and quick view. Refresh and shared links restore the exact view.
- Browser back: page links (`st.page_link`) add history entries. **Checked 2026-12-20 (Streamlit
  1.68, Playwright):** every `st.query_params` write adds a history entry, and Back reruns the page
  with the earlier URL: Back after opening a quick view closes it, the next Back undoes the position
  switch. So the game page writes `off`/`pos`/`pick` only on change (never on load), so Back never
  steps through no-op entries. **✕ Close** stays as the always-present way out.

## Page 1: Week slate (unchanged)
One card per game, sorted by kickoff (`gameday`, `gametime`). Two columns on desktop, one on mobile.
Each card: both teams (logo + abbr), kickoff (`report.kickoff_text`), **primetime badge** (TNF/SNF/MNF,
`primetime.flag_primetime`), roof chip ("Indoors" for dome/closed). Finished games: "Final · **KC 17** –
LA 10" (winner bold, loser logo dimmed) and recorded temp/wind. Forecasts only on the Game page. No grades
on cards (gap 5).
**TD board** below the cards (`tds.week_td_board`), as before: "Top TD scorers" and "Where defenses
give up TDs" (top 10) side by side, stacked on phones, captions through week W-1 + 🎯/⚑ legend +
`footnote`; week 1 → caption. Phones: no hidden columns, 0.8rem, cells wrap.
```
┌ Week 13 · 2026 ─────────────────────────────────────┐
│ ▌BUF  @  KC▐        Sun Dec 6, 8:20 PM ET  [SNF]     │
│                     ☁ Outdoors       [ Open → ]     │
├ TD board: Top TD scorers | Where defenses give up TDs┤
└─────────────────────────────────────────────────────┘
```

## Page 2: Game page (team-first)
### A. At a glance (always visible, ~5 lines)
1. **Title row**: "← Week slate" link; away logo (36 px, team-color underline) @ home logo, final
   score next to each (loser dimmed) when final.
2. **One line**: `header.kickoff` · primetime badge (`slot_code`) · **weather chip** (🏠 "Indoors" when
   the note is `weather.INDOOR_NOTE`; else 💨 windy / ❄ freezing / 🌧 precip / ☀; text = header temp/wind,
   never parsed from the note; amber when `weather_flags`; full `weather_note` in the tooltip **and** in
   Notes, since tooltips don't work on touch). Final games add "Final: KC 17 – LA 10 (KC won)".
   `report.message` set (week 1 / no prior games) → `st.info` here and stop.
3. **Injury badges**: one expander whose label is the summary, e.g. "Injuries · BUF 1 Out · KC 2 Q".
   Counts per team by status (Out, Doubtful, Q). A team with a data-warning `message` shows
   "KC ⚠ no report yet" in the label (never implies healthy); no designations → "KC none listed".
   Collapsed by default. Inside: each team's warning (`st.warning`), then rows from
   `report.injury_lines` + `format_injury_table` as stacked cards (name + status pill / injury ·
   practice / source · projection change), then "Game-day inactives are not in the data: nobody here is
   confirmed active." Out/Doubtful/IR/cut players appear only here.
4. **Top grades**: label "Best expected output" (+ muted "1st badge = Expected output, 2nd = Beats his
   normal") then the first 5 rows of `report.grades` (report order, never re-sorted) as compact chips
   that wrap: `[A+] [B] J.Allen BUF QB1 · 268.4* pass yds` (**both** badges, no percentiles; linked
   name, Q pill, `*` when `small_sample`; n/a badge with "· n/a: {normal_note}" at the chip's end). A
   chip may wrap to two lines on phones (user decision 2026-12-20). `st.expander("All N grades")` holds
   the full 5-column grades table (`# | Player | Proj | Expected | Beats his normal`, badges, percentiles,
   "+12% vs avg", n/a badge + `normal_note`) and the bands caption. Empty grades → "No grades for this
   game yet."

### B. Team switch
`st.segmented_control` (full width, `off` param): **[BUF offense vs KC D] [KC offense vs BUF D]**,
default = away offense. Below it, only the picked offense renders. (Built: same label at every width;
the server can't tell a phone, and the full label fits at 390 px.)

### C. Team view (picked offense vs the other defense), top to bottom
1. **Position switch** `st.segmented_control` QB | RB | WR | TE (`pos` param, default QB).
2. **Player cards**, one per projected holder of this offense in that group (`report.positions[group]`
   filtered to the team; roles in `report.POSITION_GROUPS` order). Card = bordered container:
   - Line 1: linked name, Q pill, ⚑ when `small_sample`, muted "RB1 · 11 (11 as RB1) G"; right side
     (wraps under the name on phones):
     Expected + Beats-his-normal grade badges (n/a badge with `normal_note`) and a **Quick view** button.
   - Line 2: one-row HTML `table.card`, main stat only (`grades.MAIN_STAT`), 5 columns:
     `Stat | Proj ± | Avg | Opp allows | Edge`. Proj ± = `proj_cell` (`*`, ±typical miss line when not
     null, method tag). Avg `*` when < 3 games. Opp allows with muted "#28" under it. Edge = ▲/▼ color
     rule (≥ +15% green, ≤ −15% red, else gray, "n/a" gray). Fits 390 px: Edge always on screen.
   - `st.expander("More stats")` (collapsed): the other `KEY_STATS` rows in the old grid columns
     (`Stat | Avg | Proj ± | Opp allows | Rank | Edge`) then the all-`ROLE_STATS` detail dataframe
     (`Stat | Avg | Proj | ± | Method | Opp allows | Rank | Lg avg | Plyr vs lg | Opp vs lg`, scrolls).
   - Q holder: directly under his card a slim muted card "↳ if {name} sits: {backup} ({role})" with the
     backup's main-stat line, its own More stats and Quick view (not graded, not in takeaways).
   - Role with no holder → caption "{team}: no {role} in data (see Injuries)."
   - One legend line under the cards: "Opp allows = per game to this role · Rank 1 = fewest allowed ·
     ▲/▼ at ±15% · * / ⚑ fewer than 3 games · grades: Expected, then Beats his normal (percentile)".
   - Selected card: team-color left edge on its header line (Streamlit can't style a bordered
     container per team without per-page CSS).
3. **Quick view (inline, no dialog)**: renders directly under the selected card; button flips to
   "✕ Close" and clears `pick`. One open at a time. `pick` for a player not in this team/position
   → ignored. Switching offense or position clears `pick`. A player who is both a holder and an
   "if he sits" backup in the same view opens under his own holder card (`pick` is the player id
   only). Contents:
   - Header: "vs KC defense" sentence on the main stat (as the player page), projections for all his
     `KEY_STATS` as compact chips ("81.2 ±24.1 rush yds · formula"), both grade badges.
   - `st.tabs(["Last 5 vs this D", "Splits"])`:
     - **Last 5 vs this D**: `last5_section` for his role only (`report.defense_last5[opp]`), with
       summary chip, footer rows, "held in n of N", ⚑; "{DEF} weeks …" caption; empty → "{DEF} hasn't
       played yet this season."
     - **Splits**: RBs: vs box table (`coverage_table`, key="box") + rush edge line; RB/WR/TE: vs
       coverage table + scheme edge line; everyone: primetime vs normal (`load_splits(season, week-1)`
       for his `KEY_STATS`, title "this game is SNF" or "reference only", ⚑ when a side < 3 games,
       footnote "all his teams in the window"). Tables only, charts live on the full page. Missing
       data → one caption each (as today). "Context only" caption on box/coverage.
   - `st.page_link` "Full page →" (player page with `player`, `team`, `game`).
4. **Collapsed sections** (all `st.expander`, collapsed, labels carry a hint so closed ones still say
   something):
   - "**Results vs model** · {results_summary}" (final games only, listed first and **expanded** when
     final): `results_table` for this team, caption as today.
   - "**What KC allowed to {group}s · last 5**": `last5_section(info, def, group)` for the current
     position (all its roles) + the all-stats dataframe below it.
   - "**Team vs team**": the three charts (rush yds, pass yds gross, points) reduced to this offense vs
     this defense (two bars + dashed league line each), side by side, stacked on phones.
   - "**Scheme: coverage + box**" (skip if `report.scheme` is `{}`): "Context only…" caption, the
     opposing `defense_card`, this offense's RB rushing vs box table then receiving vs coverage table
     (avg rows), "How the scheme edges work" text at the end (plain markdown, no nested expander).
   - **Heat map**: `st.toggle("Heat map", False)` at the bottom of the team view; when on, this
     offense's heat map for all four positions with the existing color-by control. Off = not rendered.

### D. Notes (page bottom, collapsed)
`st.expander("Notes · N takeaways, footnotes")`: all `report.notes` (injury notes first; empty →
`report.NO_NOTES`), then the full weather note, then every `report.footnotes` line (projection and
grades footnotes included), the grid/scheme/last-5 legends, and "* small sample · Rank 1 = fewest
allowed · Proj is not a promise".
```
┌ ← Week slate   [BUF] 24 @ [KC] 27                               ┐
│ Sun Dec 6 8:20 PM ET [SNF] [💨 31°F · 17 mph]                    │
│ ▸ Injuries · BUF 1 Q · KC ⚠ no report yet                        │
│ Best expected output: [A+] J.Allen QB1 268.4 · [A] J.Cook (Q) RB1 │
│   81.2 · [A] T.Kelce TE1 70.2 · …        ▸ All 14 grades          │
├ [ BUF offense vs KC D ] [ KC offense vs BUF D ] ─────────────────┤
│ [QB] [RB•] [WR] [TE]                                             │
│ ┌ J.Cook (Q) ⚑  RB1 · 11 (11) G         [A] [A+]  [Quick view]  ┐ │
│ │ rush yds | 81.2 ±24.1 formula | 68.0 | 92.1 #28 | ▲ +24%      │ │
│ │ ▸ More stats                                                  │ │
│ ├ QUICK VIEW ── vs KC: allows 92.1 rush yds to RB1s (#28) …  ✕  ┤ │
│ │ 81.2 ±24.1 rush yds · 15.2 ±4.0 carries · …   [A] (88) [A+] (96)│ │
│ │ [Last 5 vs this D] [Splits]                                   │ │
│ │ Wk Player        Rush yds Car Rec Rec yds  … avg / lg / vs lg │ │
│ │                                          Full page →          │ │
│ └ ↳ if Cook sits: R.Davis (RB1)  54.0 ±22 | … [Quick view]      ┘ │
│ ▸ What KC allowed to RBs · last 5   ▸ Team vs team               │
│ ▸ Scheme: coverage + box            ( ) Heat map                 │
└ ▸ Notes · 7 takeaways, footnotes ────────────────────────────────┘
```

## Page 3: Player page (tabbed)
- **Header (always visible)**: "← BUF @ KC" back link (carries `off`/`pos`/`pick`), logo + name, "BUF ·
  RB1"; when opened from a game: the "vs KC defense" sentence, projection chips for his `KEY_STATS`
  (± and method), both grade badges (n/a + note). "if X sits" rows are labeled as such and ungraded.
  Not from a game → caption "Open from a game to see the matchup and projection."
- **Tabs**: `st.segmented_control` (`tab` param; renders one view): **Matchup | Last 5 vs this D |
  Splits | Trend & log**. Default Matchup when opened from a game, else Trend & log (Matchup and
  Last 5 then show their one-line caption).
  - **Matchup**: the full vs-defense table `Stat | His avg | Proj ± | Defense edge | OPP allows to ROLE
    | Rank | Lg avg` (verdict right after Proj) + games caption + "All stats" expander (detail).
  - **Last 5 vs this D**: same as the quick view tab.
  - **Splits**: vs box (RBs, chart + table, first), vs coverage 2023–2025 (chart + table), primetime vs
    normal (`load_splits`, `KEY_STATS`, ⚑, "Last 3 REG seasons, all his teams" + traded-player note).
    Same captions, labels (ROOKIE / LIMITED DATA) and "Context only" lines as today.
  - **Trend & log**: trend chart (stat picker over `KEY_STATS`, default `MAIN_STAT`, dashed season
    avg labeled at the right edge above the line, primetime dots) then the game log `table.gamelog`
    (`Wk | Opp | Role | Slot | …`, all-zero columns hidden, newest first, multi-team caption).
```
┌ ← BUF @ KC   [BUF] James Cook · BUF · RB1                ┐
│ vs KC: allows 92.1 rush yds/game to RB1s (#28) ▲ +24%    │
│ 81.2 ±24.1 rush yds · 15.2 carries …  [A] (88) [A+] (96) │
├ [Matchup] [Last 5 vs this D] [Splits] [Trend & log] ─────┤
│ (one view at a time)                                     │
└──────────────────────────────────────────────────────────┘
```

## Style
- Theme follows OS light/dark, neutral surfaces. Team colors **only as accents** (header underline,
  card left edge on the selected card, offense bars, VALID coverage bars, logos). Never text on color.
- Semantic colors via the existing CSS vars; `.pill`, `.grade` badges (letter always bold, fixed width,
  ≥ 4.5:1 contrast both themes). Numbers right-aligned, one decimal, tabular figures. No gridlines.
- Mobile (`max-width: 640px`): columns stack; no hidden columns; 0.8rem; first column + headers wrap for
  `table.card`, `.matchup`, `.grades`, `.last5`, `.scheme`, `.coverage`. Verdict columns (Edge, Defense
  edge, vs proj, Beats his normal) on screen at 390 px. Segmented controls wrap to two rows if needed.
  Sidebar collapsed by default. Nothing is tooltip-only (every tooltip text is also in Notes/captions).

## Data gaps (builder must handle; don't fake)
1. **Logos/colors**: `ingest.load_teams(season)` (`team_abbr`, `team_color`, `team_logo_espn`).
2. **Projections exist only inside a game report** (holders + "if he sits" backups). The player page
   shows proj/grades only when opened from a game.
3. **Grades cover projected holders only**; "if he sits" backups are not graded.
4. **report.splits is main stat only**; quick view and player page call `primetime.load_splits`.
5. **Slate-level highlights** need a report per game: not designed. **Headshots**: not designed.
6. **Game-day inactives** are not in the data. Never imply a player is confirmed active.
7. **Scheme profile has no league context** (no league blitz %, man/zone). Show team numbers plain.
8. **Coverage splits exist only for a game's RB/WR/TE projected holders** (not backups or QBs).
9. **Typical miss may be missing**: show Proj with no ± line; the projection footnote explains why.
