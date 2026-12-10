# UI Spec: Matchup Viewer (Streamlit)

Everything on screen comes from existing functions. Where data is missing, the
**Data gaps** section says so. Builder: do not invent numbers to fill a slot.

## Global controls (sidebar, every page)
- **Season** (number input, default `nflreadpy.get_current_season()`), **Week** (REG weeks from
  schedules, default `get_current_week()`), **Scoring** (PPR / Half / Standard, from `report.SCORING_LABEL`).
- Changing any control re-runs `build_report(game_id, scoring)`. It is already cached in the app.

## Navigation (multipage)
- `st.navigation([slate, game, player])` with three `st.Page`s. **`st.query_params` holds the state**:
  `?season=2026&week=13&scoring=ppr&game=2026_13_BUF_KC&player=00-0036355`.
- Slate card "Open" → `game` page with `game=<game_id>`. Player name in the grid → `player` page with
  `player=<player_id>&team=<team>&game=<game_id>` (the game tells us which projection to show).
- The URL is shareable and the browser back button works. Builder must verify that the installed Streamlit
  supports `query_params=` on `st.switch_page` / `st.page_link`. If not, write `st.query_params` first,
  then call `switch_page`. Each page reads its own params and shows "Pick a game" if one is missing.

## Page 1: Week slate
One card per game, sorted by kickoff (`gameday`, `gametime`). Two columns on desktop, one on mobile.
Each card shows: both teams (logo + abbr), kickoff (`report.kickoff_text`), **primetime badge** with the
slot (TNF/SNF/MNF, from `primetime.flag_primetime`), and a roof chip ("Indoors" for dome/closed). For
finished games it also shows the final score and the recorded temp/wind from schedules.
Forecasts appear **only on the Game page**: a forecast on every card would cost 16 Open-Meteo calls.
```
┌ Week 13 · 2026 · PPR ───────────────────────────────┐
│ ▌BUF  @  KC▐        Sun Dec 6, 8:20 PM ET  [SNF]     │
│                     ☁ Outdoors       [ Open → ]     │
├─────────────────────────────────────────────────────┤
│ ▌DET  @  GB▐        Thu Dec 3, 8:15 PM ET  [TNF]     │
│                     Final 24–27 · 28°F, 12 mph       │
└─────────────────────────────────────────────────────┘
```
(▌▐ = 4px team-color edge accent.)

**TD board** (below the cards, from `tds.week_td_board(season, week)`, cached): heading "TD board", two
HTML tables (`table.tdboard`) side by side via `st.columns(2)`, stacked on phones.
- **Top 10 TD scorers** (`scorers`): Player (linked to the player page with `game`; muted line
  "TEAM · ROLE vs OPP"; Q pill, ⚑ for < 3 games, green pill "🎯 top TD role vs OPP" when `signal`, tooltip
  "His role scores the most TDs against this defense.") | TD rate | TD games / G | Total TDs.
- **Where defenses give up TDs** (top 10 of `defenses`): Defense (logo + abbr, ⚑ if < 3 games) | Role (bold) |
  Scores in ("8 / 11 = 73%", muted "lg 47%") | TDs/game (muted league value under it) | Player facing them
  (linked, Q pill, muted "TEAM · ROLE · TD rate x% in n g").
- Captions: stats through week W-1, the 🎯 / ⚑ legend, then `footnote` (why QBs are left out).
  Week 1 (no prior games) shows a caption instead.
- Phones: no hidden columns; 0.8rem text and every cell may wrap.

## Page 2: Game page (top to bottom)
1. **Header**: away and home logos, each with a team-color underline. Shows `header.title`, `header.kickoff`,
   a primetime badge (if `is_primetime`, shows `slot`), a **weather chip** and a scoring tag.
   - Chip icon: 🏠 "Indoors" when the note is `weather.INDOOR_NOTE`. Otherwise 💨 if the windy flag is set,
     ❄ if freezing, 🌧 if precip, else ☀. The chip text is the temp/wind (see gap 1). Turn the chip amber
     when `weather_flags` is non-empty. The full `weather_note` goes in the tooltip.
   - When `report.message` is set (week 1 / no prior games), show it here and stop.
2. **Injuries** (one panel per team, from `report.injury_lines(report)` + `format_injury_table`).
   The panel shows the status pill (Out red / Doubtful orange / Questionable yellow), injury, latest practice,
   source and "Projection change" (who replaced whom). It opens collapsed when a team has no rows. A
   data-warning `message` (e.g. "final report isn't out yet") shows as an amber banner that is **always
   visible**. Players removed as Out/Doubtful/IR/cut appear **only here**, never in the grid.
1b. **Final games**: the score sits next to each logo in the title (loser dimmed), plus a
   "Final: KC 17 – LA 10 (KC won)" line. **Results vs model** (`report.results`, tabs per team): each
   projected holder's actual stats vs his pre-game avg (▲/▼ at ±15%; TDs as a plain difference), and
   on the fantasy row the projection and actual − proj. Summary caption = `report.results_summary`.
   Slate cards for final games: "Final · **KC 17** – LA 10" (winner bold), loser logo dimmed.
2b. **Matchup heat map** (above the grid): one Altair heat map per position (QB, RB, WR, TE), rows =
   each projected holder of both teams (no "if he sits" backups), columns = every stat for that position
   (`components.HEAT_STATS`, short headers; fantasy last). Cell text = his per-game avg. Color = a
   toggle: "Defense allows vs league" (`defense_vs_league`, default) or "Player avg vs league"
   (`player_vs_league`), red → gray → green clamped at ±50%. Tooltip shows avg, opp allows, rank, lg avg.
3. **Matchup grid**: tabs QB | RB | WR | TE (`report.positions`). Roles are QB1, RB1, RB2, WR1, WR2, WR3,
   TE1. **Real stats lead, not fantasy pts**: each player gets one row per `report.KEY_STATS` stat
   (QB pass yds, pass TDs, rush yds · RB rush yds, carries, rec, rec yds · WR/TE rec, rec yds, targets),
   then a small muted `fantasy pts (PPR) · proj X` row last. Columns:
   `Player | Role | G (in role) | Stat | Avg | Opp allows | Rank | Edge` (player cells on the first row only).
   - **Edge** = `defense_vs_league`, using the same rule as `report.EDGE_PCT`: **≥ +15% green ▲, ≤ −15% red ▼,
     otherwise gray**, and gray "n/a" when null. Always show the sign and arrow, never color alone.
   - **Rank** shows as `#3`. A caption under the grid reads "1 = fewest allowed (toughest)".
   - **⚑ small-sample icon** appears when `small_sample` is true. Values get a `*` when `def_games < 3` or
     `player_games < 3`, as in `format_role_table`.
   - **Proj** (fantasy row only): `projection` to one decimal, `*` when `in_role_games < 3`.
   - **(Q) badge** goes after the name when `status == "Q"`. Directly under that row, an indented muted
     row reads **"↳ if {name} sits: {backup} ({role})"**. It holds the rows where `if_sits` is set and is
     excluded from takeaways.
   - Expanding a row shows all stats for its role (`matchups.ROLE_STATS`) with `Avg | Opp allows | Rank |
     Lg avg | Plyr vs lg | Opp vs lg`.
4. **Team vs team** (`report.team_table`): three small grouped-bar charts (rush yds, pass yds, points).
   Each has two groups ("BUF off vs KC def", "KC off vs BUF def"). Each group has an offense-avg bar in that
   team's color and a defense-allowed bar in neutral gray, with a dashed league-avg line. The off/def ranks
   are labels. Use Altair, which ships with Streamlit. Pass yds are labeled "gross".
4b. **Scheme matchups (coverage + box)** (`report.scheme`, Phase 7). Sits **after Team vs team, before Primetime
   splits**: the grid and team bars are this season's real numbers and lead; scheme is 2023–2025 context.
   If `report.scheme` is `{}` (seasons ≤ 2025, or week-1 message) skip the section without a heading.
   - **Context caption, directly under the heading, always visible**: "Context only. In the 2026 backtest
     (weeks 4–12) neither the coverage edge nor the RB rush (box) edge predicted results, so they are not
     used in projections or takeaways."
     Scheme rows never feed `report.notes`, the heat map or the grid Edge column.
   - **Defense profiles**: `st.columns(2)` (stacks on phones), one card per defense in
     `report.scheme["defenses"]`, titled "{TEAM} defense vs {OPP} offense". Card lines:
     1. "Play-caller: {caller}" + flag pills from `flags`: **NEW DEF COACH** (orange) and
        **NEW COACH – NO HISTORY** (orange). Previous caller goes in the pill tooltip.
     2. Muted "Mix from: {source}" (e.g. "Spagnuolo's defenses: KC 2023, KC 2024, KC 2025 (wk 1-8)",
        from `coaches.history_text`). Show the string as-is, never rebuild it.
     3. **Coverage mix**: HTML bar list (top 6 rows of `mix` by `share` + "Other X%" for the rest).
        Row = `COVER_3 | ████░░ | 28%`; bar = neutral gray, width = share. Every % printed (no hover-only).
        COMBO / BLOWN / COVER_9 stay in the mix (they are why "covers X% of mix" can be < 100%).
     4. "This season, wks 1–{through_week} ({dropbacks} dropbacks): **Blitz** 31% · **Sacks + QB hits**
        14%". Use `_pct_plain` (null → "n/a"). When `dropbacks` is 0, show "No dropbacks yet this season."
        **The label is always "Sacks + QB hits", never "pressure"** (no hurries in the data); tooltip:
        "Not a full pressure rate (no hurries)." No color: there is no league comparison (gap 9).
     5. **Box mix vs runs** (`box_mix`): muted "Mix from: {box_source}", then the same bar list with
        Light / Normal / Stacked in that order (`report.box_mix_rows`), every % printed.
   - **RB rushing vs box table** (before each offense's coverage table; RBs are judged on rushing first):
     `table.grid.scheme.rush`, heading "{logo} RB rushing vs KC box", rows from `rush_edges` (RB1/RB2).
     Columns: `Player | Rush edge | His yds/carry | RB lg yds/carry | Covers`; sub line
     "RB1 · 653 carries since 23". Same rules as the coverage table (muted edge, ROOKIE / LIMITED DATA pill,
     Average row from `report.rush_edge_avg_row`, class `avg`). The coverage table heading reads
     "{logo} receiving vs KC coverage".
   - **Scheme edge table**: one HTML `table.grid.scheme` per offense (logo heading "BUF vs KC coverage"),
     rows from `edges` (RB1, RB2, WR1, WR2, WR3, TE1 holders only; no QBs, no "if he sits" backups).
     Columns: `Player | Scheme edge | His yds/tgt | Role lg yds/tgt | Covers`. Five columns on every width.
     - Player cell: linked name (player page with `game`), then a muted second line "WR1 · 212 tgts 23–25"
       (`role`, `past_targets`). Role and targets live here so nothing gets hidden on phones.
     - Scheme edge: `_pct(edge)` with ▲/▼ at ±`EDGE_PCT`, **muted gray text, no green/red** (context, not
       a verdict). His yds/tgt = `player_ypt`, Role lg = `league_ypt`, Covers = "covers 64% of mix"
       (`mix_covered`). All one decimal / whole %.
     - `label` set → Edge cell = gray pill **ROOKIE** or **LIMITED DATA**; the other three cells "—".
       Never show an edge number for these rows.
   - Under the tables, `st.expander("How the scheme edges work")` holds `report.scheme_footnotes()` plus
     `report.rush_footnotes()`, the caveat lines `report.scheme_lines` prints (2023–2025 data only, VALID ≥ 4 games + k = 30 shrink, FILLED never
     used, blitz/sacks + QB hits sources). Per-coverage splits are **not** repeated here: the player page
     shows them (one click from the name).
5. **Primetime splits (compact)** (`report.splits` via `format_splits_table`). The title follows the
   CLI: "this game is SNF" or "reference only". Each row reads `Player | Stat | Primetime (G) | Normal (G) |
   Diff` on the role's main stat (`report.MAIN_STAT`: QB pass yds, RB rush yds, WR/TE rec yds), with ⚑
   when either side has < 3 games. Takeaway notes use the same main stat.
6. **Takeaways**: the first 5 of `report.notes` as bullets (injury notes come first by design), with
   "Show all N" if there are more. If the list is empty, show `report.NO_NOTES`.
7. **Footnotes**: an `st.expander("Footnotes & caveats")` with every `report.footnotes` line. It is never
   dropped, and it covers rank meaning, gross pass yds, `*` small sample, the injury caveat and the
   projection plus typical miss. A one-line caption above it reads "* small sample · Rank 1 = fewest
   allowed · Proj is not a promise".
```
┌ [BUF logo] BUF @ KC [KC logo]   Sun Dec 6 8:20 PM ET [SNF] [💨 31°F · 17 mph] PPR ┐
├ Injuries ─────────────────────────────────────────────────────────────────────────┤
│ ⚠ KC: final report isn't out yet. Players NOT confirmed healthy.                   │
│ BUF  J.Cook RB  [Q] hamstring  Ltd   → if he sits: R.Davis RB1                     │
│ KC   X.Worthy WR [OUT] ankle   DNP   → WR2 Worthy OUT → J.Smith projected WR2      │
├ [QB] [RB] [WR] [TE] ─────────────────────────────────────────────────────────────┤
│ Player         Role G(in role) Stat         Avg  Opp allows Rank  Edge              │
│ J.Cook (Q) ⚑   RB1  11 (11)    rush yds    68.0   92.1      #28  ▲ +24%             │
│                                carries     15.2   20.3      #25  ▲ +18%             │
│                                rec / rec yds ...                                     │
│                                fantasy pts (PPR) · proj 17.5   (small, muted)        │
│  ↳ if Cook sits: R.Davis ...   (same rows, muted)                                    │
│ RB2  ...                                                                           │
├ Team vs team ─────────────────────────────────────────────────────────────────────┤
│ Rush yds  BUF off ███████ 132 (#4) | KC def ██████ 118 (#21)  ┆ lg 115             │
│ Pass yds  ...                         Points ...                                   │
├ Scheme matchups (coverage + box) ─────────────────────────────────────────────────┤
│ Context only. In the 2026 backtest the scheme edge did not predict results ...     │
│ ┌ KC defense vs BUF receivers ────────┐ ┌ BUF defense vs KC receivers ──────────┐ │
│ │ Play-caller: S.Spagnuolo            │ │ Play-caller: J.Doe [NEW DEF COACH]    │ │
│ │ Mix from: Spagnuolo's defenses:     │ │ Mix from: Doe's defenses: PIT 2024 …  │ │
│ │   KC 2023, KC 2024, KC 2025         │ │ COVER_3 ██████░░ 31%                  │ │
│ │ COVER_1 ██████░░ 30%                │ │ ...                                   │ │
│ │ COVER_3 ████░░░░ 22%  ... Other 9%  │ │                                       │ │
│ │ Wks 1–12 (412 dropbacks):           │ │                                       │ │
│ │ Blitz 34% · Sacks + QB hits 15%     │ │                                       │ │
│ └─────────────────────────────────────┘ └───────────────────────────────────────┘ │
│ BUF vs KC coverage                                                                 │
│ Player                Scheme edge   His yds/tgt  Role lg yds/tgt  Covers           │
│ K.Shakir              ≈ +6%         8.4          7.9              64% of mix       │
│   WR1 · 212 tgts 23–25                                                              │
│ R.Rookie  WR2         [ROOKIE]      —            —                —                │
│ ▸ How the scheme edge works                                                        │
├ Primetime splits — this game is SNF ─────────────────────────────────────────────┤
│ J.Allen QB1  Prime 24.1 (9) | Normal 21.0 (31) | +15%                              │
├ Takeaways ───────────────────────────────────────────────────────────────────────┤
│ • Questionable: BUF RB1 J.Cook ... • Favorable: ... • Weather flags: windy ...     │
└ ▸ Footnotes & caveats ────────────────────────────────────────────────────────────┘
```

## Page 3: Player page
- **Header**: name, team (logo + color edge), current role, a back link to the game.
- **vs {OPP} defense (main section, first)**, when opened from a game: one sentence on the main stat
  ("PIT allows 72.5 rec yds per game to WR1s (rank #14) ≈ +0% vs league avg 72.5. He averages 70.9."),
  then every stat for his role (real stats first, fantasy last): `Per game | His avg | OPP allows to ROLE |
  Rank | Lg avg | Defense edge | His avg vs lg`. Fantasy proj ± typical miss goes in the caption.
- **vs box (rushing)** (RBs only, right after "vs OPP defense", before "vs coverage"). Source:
  `report.scheme["rush_splits"][player_id]` + his `rush_edges` row (RB1/RB2 projected holders only;
  otherwise one caption). Same chart and table as "vs coverage", reused with box columns
  (`coverage_rows/coverage_chart/coverage_table(key="box", ...)`): bars = `shown_ypc`, tick = `league_ypc`,
  FILLED hollow dashed, labels "Light · PIT 46%". Caption names the box mix source and the bucket cutoffs,
  plus "Rush edge vs PIT: ... Context only". Table `table.grid.coverage.box`:
  `Box | G | Carries | Yds/carry | TD rate | RB lg yds/carry` + Average row
  (`report.coverage_avg_row(splits, count="carries", ypt="ypc", league="league_ypc")`).
- **vs coverage (2023–2025)** (right after "vs box" for RBs, else after "vs OPP defense"; Phase 7; for RBs
  this is their receiving). Source:
  `report.scheme["splits"][player_id]` and his row in `report.scheme["edges"]`, so it shows **only when
  opened from a game where he is a RB/WR/TE projected holder** (gap 10). Otherwise one caption: "Coverage
  splits show when opened from a game where he's a projected RB/WR/TE holder." If his row has a `label`,
  show the pill (ROOKIE / LIMITED DATA) plus the table (all FILLED), and skip the chart's player bars.
  - **Chart** (Altair horizontal bars, one row per coverage in his splits, height ≈ 28 px per row):
    - **VALID**: solid bar = `shown_ypt` (shrunk) in his team color (offense accent, like Team vs team),
      value printed at the bar end.
    - **FILLED**: no solid bar. Hollow bar, gray dashed outline, width = `shown_ypt` (= league value), text
      "FILLED · n g" at its end. It must not read as his number: different fill, color and text.
    - **Role league avg** (`league_ypt`): a dark tick on every row, same in both states.
    - Y label = coverage, plus the opponent's share when the profile exists: "COVER_3 · KC 28%". Rows are
      sorted by that share (descending), coverages not in the mix last ("· KC 0%"). Without a mix, sort as
      the splits table already is (targets, descending).
    - Caption: "Bar = his yds/target, shrunk toward the league avg (k = 30 targets); tick = {ROLE} league
      avg. FILLED = fewer than 4 games with a target vs that coverage: league avg shown, not his number,
      never in the edge. KC mix % = {source}. COMBO/BLOWN/COVER_9 are not split ({x}% of KC's mix)." Plus
      one line: "Scheme edge vs KC: ≈ +6% (covers 64% of mix). Context only: didn't predict results in
      the 2026 backtest."
  - **Table** `table.grid.coverage`: `Coverage | G | Tgts | Yds/tgt | TD rate | Role lg yds/tgt`.
    Coverage cell = label + a second line with the status: "VALID" (plain) or muted "FILLED · 2 g".
    Yds/tgt and TD rate are the **raw** values (`ypt`, `td_rate`; "—" when 0 targets); the shrunk value
    is in the chart. Six columns, so it fits a phone with no hiding.
- **Primetime vs normal**: from `primetime.load_splits(season, through_week, scoring)` filtered to the
  player: the position's `KEY_STATS`, then fantasy pts, plus Diff %. ⚑ "small sample" when either side
  has < 3 games. Window: last 3 REG seasons, cut at the selected week.
- **Trend**: one stat by week (picker over KEY_STATS + fantasy pts, default = main stat), dashed season
  avg, primetime games as large dots.
- **Game log** table, newest first: `Wk | Opp | Role | Slot | Att | Pass yds | Pass TDs | Car | Rush yds |
  Tgt | Rec | Rec yds | TDs | Fpts` (hide all-zero columns).
```
┌ ← BUF @ KC   James Cook · BUF · RB1                      ┐
├ vs KC defense ───────────────────────────────────────────┤
│ KC allows 92.1 rush yds/game to RB1s (#28) ▲ +24% ...    │
│ rush yds 68.0 | 92.1 | #28 | 74.3 | ▲ +24% | ≈ -8%  ...  │
├ vs coverage (2023–2025) ─────────────────────────────────┤
│ COVER_1 · KC 30%  ████████ 8.9   |                       │
│ COVER_3 · KC 22%  ██████ 7.1   |                         │
│ COVER_0 · KC 5%   ┄┄┄┄┄┄┄ FILLED · 2 g  |   (| = RB1 lg) │
│ Coverage     G  Tgts Yds/tgt TD rate Role lg             │
│ COVER_1      9  31   9.6     6%      7.4                 │
│  VALID                                                    │
│ COVER_0      2  3    4.0     0%      6.8                 │
│  FILLED · 2 g                                             │
├ Primetime vs normal (rush yds, car, rec, rec yds, fpts) ─┤
├ Trend (2026) ▁▃▅▂▇▅▆▃▅▇  avg 17.8 ─ ─ ─ ─────────────────┤
├ Game log ────────────────────────────────────────────────┤
│ Wk12 @MIA RB1 SNF 22.3 | 18 car 91 yds | 5 tgt 4 rec 31  │
└──────────────────────────────────────────────────────────┘
```

## Style
- Use the Streamlit theme `base` unset so it follows the OS light/dark setting, with neutral surfaces.
  Team colors (`team_color`) appear **only as accents**: the 4px card edge, the header underline, the
  offense bars and the VALID coverage bars. Never put text on a team color.
- Semantic colors use Streamlit's native `:green[]` / `:red[]` / `:gray[]` / `:orange[]` markdown, which
  is readable in both themes. Status pills use `st.badge` if available, otherwise colored markdown.
  New pills: `.pill.info` (gray: ROOKIE, LIMITED DATA) and `.pill.flagged` (orange: NEW DEF COACH,
  NEW COACH – NO HISTORY), using the existing `--muted`/`--line` and `--orange`/`--orange-bg` vars.
- Numbers are right-aligned with one decimal and tabular figures. There are no gridlines on charts and
  no 3-D effects.
- Mobile: columns stack, the grid collapsed row stays at ≤ 8 columns with the Player column first, and
  the detail stats live in the expander. The sidebar collapses by default on narrow screens.
- Phones (`max-width: 640px`), Phase 7 tables: **no hidden columns**. `table.scheme` and
  `table.coverage` drop to 0.8rem and let the first column wrap (`white-space: normal`), like
  `table.matchup`. Mix bar rows are block HTML (label · bar · %), so they wrap instead of scrolling.
  Chart rows keep their printed values; nothing is tooltip-only.

## Data gaps (builder must handle; don't fake)
1. **Weather numbers are not in `Report.header`**: it only has `weather_note` and `weather_flags`. The
   `weather_for_game` dict has `temp_f`, `wind_mph`, `precip_pct`, `roof` and `source`. Add it to the header
   (a small report.py change). Do not parse the note text.
2. **Logos/colors**: `nflreadpy.load_teams()` exists (it loads `teams/teams_colors_logos`) but is **not cached
   in ingest.py**. Its columns were not checked. Expected names are `team_abbr`, `team_color`,
   `team_color2`, `team_logo_espn` and `team_wordmark`, so **builder must verify**. It also contains
   historical abbreviations. Add a cached `ingest.load_teams()` and join on nflverse abbrs.
3. **Player game log**: no single function exists. Build it from `matchups.player_games` (stats by game_id,
   **one team only**, with no week/opp/role), join `role_stats` for week, opponent and role, and
   `primetime.primetime_games()` for the slot. A traded player needs each team's games.
4. **Sparkline**: `projection.player_game_log` gives fantasy_points per game (season/week/team/player_id).
   Filter it to the player and season. Scoring follows the `load_history(..., scoring)` input.
5. **Full-stat primetime splits**: `Report.splits` keeps fantasy pts only. The Player page must call
   `primetime.load_splits` (all `STAT_COLUMNS` prime/normal/diff).
6. **Proj pts exists only inside a game report** (for projected holders and backups). The Player page
   shows it only when it is opened from a game.
7. **Slate-level matchup highlights** (e.g. "best edge" on a card) would mean building a report for every
   game, so they are not designed. **Headshots**: not designed for, since no column was verified.
8. **Game-day inactives** are not in the data (see injury footnote). The UI must not imply that a player
   is confirmed active.
9. **Scheme profile has no league context**: no league blitz % / sacks + QB hits % and no man/zone split
   (`defense_man_zone_type` is not aggregated). Show the team numbers plain; don't add comparisons.
10. **Coverage splits exist only for a game's RB/WR/TE projected holders** (`game_scheme` takes `holders`,
   not "if he sits" backups or QBs). The player page does not call `scheme.player_coverage_splits` on its
   own (it needs `load_scheme_data`, which is heavy, plus a role). Add later if wanted.
11. **Scheme caveat text** lives inside `report.scheme_lines`. Split those three bullets into a small
   `report.scheme_footnotes()` so the app and CLI share one copy (no retyping in the app).
