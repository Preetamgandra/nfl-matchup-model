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
├ Primetime vs normal (rush yds, car, rec, rec yds, fpts) ─┤
├ Trend (2026) ▁▃▅▂▇▅▆▃▅▇  avg 17.8 ─ ─ ─ ─────────────────┤
├ Game log ────────────────────────────────────────────────┤
│ Wk12 @MIA RB1 SNF 22.3 | 18 car 91 yds | 5 tgt 4 rec 31  │
└──────────────────────────────────────────────────────────┘
```

## Style
- Use the Streamlit theme `base` unset so it follows the OS light/dark setting, with neutral surfaces.
  Team colors (`team_color`) appear **only as accents**: the 4px card edge, the header underline and the
  offense bars. Never put text on a team color.
- Semantic colors use Streamlit's native `:green[]` / `:red[]` / `:gray[]` / `:orange[]` markdown, which
  is readable in both themes. Status pills use `st.badge` if available, otherwise colored markdown.
- Numbers are right-aligned with one decimal and tabular figures. There are no gridlines on charts and
  no 3-D effects.
- Mobile: columns stack, the grid collapsed row stays at ≤ 8 columns with the Player column first, and
  the detail stats live in the expander. The sidebar collapses by default on narrow screens.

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
