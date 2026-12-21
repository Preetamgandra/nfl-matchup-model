# Build Plan

## Phase 0 — Setup
- [x] Create repo, open in VS Code, install Python 3.11+ and `uv`
- [x] `uv init` then `uv add nflreadpy polars pyarrow requests pytest streamlit`
- [x] Create folder layout from AGENTS.md
- [x] Notebook: load one season of schedules + player_stats, eyeball the columns
- [ ] Generate docs/nflreadpy_reference.md: every load_* function, its arguments, and the
      column list for schedules, player_stats, snap_counts, depth_charts (from a real sample)

## Phase 1 — Data ingest (data-engineer)
- [x] `ingest.py`: pull + cache schedules, player_stats, snap_counts, depth_charts, rosters_weekly
- [x] Add `opponent` column to player stats via schedules (nflverse provides `opponent_team` / `opponent`; verified vs schedules)
- [x] Tests: row counts, no duplicates

## Phase 2 — Roles (data-engineer)
- [x] `roles.py`: weekly RB1/RB2, WR1/WR2/WR3, TE1 per team
- [x] Season role = most common weekly role
- [x] Tests: one RB1 + one WR1 per team per game

Notes from Phase 1 review:
- snap_counts uses `pfr_player_id`, player_stats uses gsis `player_id`: join via rosters_weekly (`pfr_id` → `gsis_id`). 21 depth-player snap rows don't map.
- depth_charts has no week: use the latest `dt` snapshot *before* kickoff (later ones leak future info).
- Drop the 12 null-`player_id` rows in player_stats (team penalties only). Decide whether FB counts as RB.
- Filter to `season_type == "REG"` so playoff games don't mix into season averages.

## Phase 3 — Defense vs. role + matchups (matchup-analyst)
- [x] `defense.py`: allowed-per-game by role + league rank
- [x] `matchups.py`: player avg vs. defense allowed vs. league avg
- [x] Also team level: rush/pass yards per game vs. defense allowed
- [x] stats-reviewer pass

Notes from Phase 2 review:
- Defense-allowed must use **weekly** roles (`roles_weekly`), never season roles: season roles span the whole season and leak later weeks into earlier ones.
- `season_role` is NOT unique per team (e.g. KC has two season WR1s). For a single "team WR1", take max `games_in_role`.
- Low-volume games make WR2/WR3 noisy (a WR3 can have 0 targets). Consider showing targets alongside role.

## Phase 4 — Weather + primetime (matchup-analyst)
- [x] `primetime.py`: flag games + player splits with game counts
  (note: 2026 has a Wednesday 8 PM game, `2026_12_GB_LA`: use the 8 PM ET rule, not a weekday list. `gametime` is ET.)
- [x] `weather.py`: historical from schedules, forecast from Open-Meteo (stadium lat/lon table)
- [x] stats-reviewer pass

## Phase 5 — Report + dashboard
- [x] `report.py`: one matchup report per game (CLI)

Notes from Phase 3 review (for report wording):
- `player_avg` covers all his games, any role; show `games_in_role` next to it so "+70% vs RB2 avg" isn't misread.
- Volume-stat ranks (attempts, carries, targets): say "rank 1 = fewest allowed", not "toughest" (game script).
- Pass yards are gross (sacks not subtracted); points allowed include D/ST TDs scored on that offense.
- Week-1 games return an empty table — show a message instead. `matchup_for_game` should take the season from the game_id.
- `player_avg` denominator skips games with snaps but no stat row (depth players inflated slightly); switch to offense_snaps > 0 if it matters.
- **Leakage:** report.py must always pass `through_week = week - 1` to `primetime.load_splits()` (its default is "last completed week", only safe for next week; past seasons default to week 18). Add a test.
- Neutral-site games sometimes carry the home team's stadium_id (e.g. 2025_10_ATL_IND in Berlin reads "Indoors" from IND's roof). Add a game_id → stadium_id override CSV before the next international game.
- Primetime/role denominators skip games with snaps but no stat row, and count return-man games (0 offensive snaps) as zeros. Small for starters.
- Melbourne 2026_01_SF_LA is TNF by the ET rule (Friday morning locally).
- `test_real_week13_matchup` hardcodes `2026_13_HOU_PIT`; pick the game from the schedule before next season.
- [x] Streamlit app: pick week → pick game → see report
- [x] stats-reviewer pass

Notes from Phase 5 review (later):
- Real-data tests need `data/raw` and re-download after 12h (fail offline); consider a conftest that raises MAX_CACHE_AGE_HOURS or skips offline.
- Postseason CLI reports say "Week 20" and "weeks 1-19" instead of the playoff round.
- Primetime splits mix a player's teams (e.g. Pittman's normal-slot avg is mostly IND); mention in the splits footnote.
- AppTest only covers the default path; add a scoring switch run.

## Phase 6 — Stretch
- [x] Simple projection model (e.g., regression on player avg + defense allowed + weather)
- [x] Backtest against actual results from earlier weeks (stats-reviewer passed)
  Result: season avg (baseline) is the default. Defense adjustment worse in 2025+2026; OLS
  regression tied 2026, slightly better 2025; in-role avg worse (over-projects promoted
  backups by ~1.5-3 pts), so projections with < 3 in-role games are starred instead.
  Review notes for later: `played` comes from the game log, so 35 of 88 "didn't play" rows
  had snaps but no stats (MAE unaffected, labels off) -> use snap counts; team-games with no
  projectable QB1 (backup never started) are missing from the backtest, so the typical miss
  is slightly optimistic; per-role typical miss would be more useful than one number;
  QB promoted-backup sample is tiny (6 games in 2 seasons), revisit in-role for QBs later.
- [x] Injury/inactive check so a hurt RB1 doesn't show up (stats-reviewer passed)
  (`injuries.py`, rules in AGENTS.md. Data notes: one practice
  entry per week (latest), no feed timestamp (cache download time shown), week-W rosters_weekly
  has INA only after games (ignored). Only ranked roles exist (QB1, RB1-2, WR1-3, TE1), so a
  backup who never held one of them can't be projected; "missed last game, no designation" flag
  skipped: needs snap counts to tell "missed" from "played, no stats".)
  Review notes for later: practice-squad (DEV) holders are treated as OUT but can be called up
  (consider Q-style handling); backtests see game-day rosters (Saturday call-ups/IR moves), so
  they look slightly better than a mid-week live report; a role with no replacement (e.g. QB1
  out, backup never started) disappears from its table with no line there, only in Injuries.

Real-stats-first UI (player page leads with "vs OPP defense"). Fantasy pts removed in Phase 9.
UI review notes for later: on phones the primetime-splits and injuries tables still scroll sideways,
and the player page's "His avg vs lg" column is off-screen (scrollable); the trend chart's avg label can
sit on the line; the game log uses st.dataframe styling, unlike the HTML tables; a primetime split can
show a different team's avg than the takeaway (mixed teams), so mention that in the splits footnote.

Final-game results (slate winner/score, game page "Results vs model": actual vs pre-game avg and
projection; `report.game_results`). Data note: nflverse posts snap counts ~a day after player stats, so a
just-finished game has results but no week-W roles yet (roles test counts only weeks with snaps).
Not done: big games by players who weren't projected holders aren't listed in Results.

## Phase 7 — Scheme / coverage matchups (scheme-analyst)
Coverage data = nflverse participation, 2023–2025 only (2026 not released until season ends).
- [x] Check data first; write docs/scheme_data_notes.md (columns, coverage labels, gaps)
- [x] Coach list: agent researches 2023–2026 HC, DC, and defensive play-caller per team → data/manual/coaches.csv. Preet confirms before use.
- [x] Player vs coverage splits (targets, yds/target, TD rate) per coverage type
- [x] 4-game rule: a game counts only if player had ≥1 target vs that coverage; need ≥4 games for the coverage to be valid
- [x] Under 4 games: show role average (e.g., WR1 league avg) flagged FILLED (n games) — display only, NOT used in scheme edge
  (`scheme.py`: splits, FILLED/VALID, k=30 shrink, labels, `coverage_mix(team, season, weeks)`; no edge/coaches yet.)
- [x] Scheme edge uses valid coverages only; show % of defense's mix covered
- [x] Player labels: ROOKIE (2026 rookie), LIMITED DATA (no valid coverage)
- [x] Defense profile: follow the defensive play-caller's defenses 2023–2025 (any team, as HC or DC who called it). Flag NEW DEF COACH.
- [x] Play-caller with no 2023–2025 history: team 2025 mix + 2026 FTN blitz/pressure, flag NEW COACH – NO HISTORY
- [x] Add Scheme Edge section to Game page + player coverage chart
- [x] Backtest: does scheme edge beat the basic matchup edge on earlier weeks?
  (`scheme_backtest.py`, 2026 wk 4-12, 1,137 holders with an edge: no. Correlation with actual
  rec yds minus his avg: scheme -0.01, matchup +0.02; with yds/target vs his avg: -0.02 / -0.03.
  MAE rec yds: avg 22.3, avg x (1 + scheme edge) 22.5, x (1 + matchup edge) 23.5. Display only.)
  (Built: `coaches.py` + data/manual/caller_weeks.csv (week ranges from coaches.csv notes),
  `scheme.defense_profile` / `scheme_edge` / `game_scheme`, report.py "Scheme (coverage) matchups"
  text section. 2026 pass rush = FTN blitz % + pbp "sacks + QB hits" %, weeks < W.)
- [x] stats-reviewer pass
- [x] RB rushing edge vs defenders in the box (shown before the RB receiving edge, which stays).
  Source: FTN `n_defense_box` (participation's `defenders_in_box` is the same data, 99.6-99.95%
  exact match 2023-25; FTN also has 2026). Buckets Light <= 6 / Normal 7 / Stacked >= 8.
  Carries 2023 through W-1 (designed runs, no scrambles/QB sneaks), same 4-game VALID / FILLED /
  k = 30 rules, league yds/carry per season + RB1/RB2. Box mix = defense's own 2026 runs through
  W-1 in the weeks the week-W caller called, once >= 4 such games; else that caller's 2023-25
  defenses; else team prior season.
  (`scheme.rush_plays / player_rush_splits / rush_edge / box_profile`, game_scheme `rush_edges`,
  `rush_splits`, profile `box_mix`; report "RB rushing vs box", `report.rush_edge_avg_row`.)
  Backtest 2026 wk 4-12 (437 RB holders with an edge): rush edge does NOT help. Corr with rush
  yds minus his 2026 avg: rush edge -0.04, basic rush matchup edge +0.13. MAE rush yds: avg 23.9,
  avg x (1 + rush edge) 24.4, x (1 + matchup edge) 24.7. Display only.
  Like-for-like (yds/carry vs his 2026 avg, n=415): rush edge -0.09, matchup edge +0.04 (partly
  regression to the mean: his 2026 carries are in both). League reference = RB1+RB2 pooled per
  season x box (RB2 alone too thin; review 2026-12-05). Rush edge stats-reviewer: passed.
  Box mix decisions (Preet, 2026-12-05): own 2026 mix uses only the current caller's weeks
  (HOU, DAL, CAR, ARI switched mid-season); new caller with no history -> team 2025 mix;
  QB sneaks excluded; own-mix cutoff 4 games (`MIN_DEFENSE_GAMES`); section header unchanged.
- [x] stats-reviewer pass (rush edge)
- [x] App: show the RB rush edge on the Game/player pages (game: box mix in defense cards + "RB rushing vs box" table before receiving; player: "vs box (rushing)" chart + table before "vs coverage")

Phase 7 decisions (Preet, 2026-12-05):
- Defense profile = mainly the coverage types the play-caller runs (his coverage mix), and how the
  player performs vs those coverages. Coach details beyond the coverage mix are secondary (flags/notes).
- Mid-season caller changes (2023–2025): split history by week, using the ranges in coaches.csv notes.
- 2026 in-season changes (HOU, DAL, CAR, ARI): a week-W report uses that week's caller (no leakage).
- 2026 "pressure" = pbp sacks + QB hits, labeled "sacks + QB hits" (FTN has no pressure column); blitz from FTN.
- COMBO, BLOWN, COVER_9: out of player splits, kept in the defense mix (so "% of mix covered" stays honest).
- coaches.csv: confirmed by Preet 2026-12-05 (low-confidence rows: NYJ, ARI, BUF, TEN, NYG, NE; see notes column).
- Scheme edge = display/context only, NOT used in projections (backtest wks 4-12: corr -0.01, MAE 22.5 vs 22.3 baseline).
- caller_weeks.csv guesses kept (NYJ wk10 Duker / wk11+ Glenn; ARI wk12+ Austin; BUF 2025 Babich all season).
- Caller mixes stay pooled across 2023-25 (charting shift noted; revisit if the edge ever feeds projections).
- No-history fallback stays team 2025 mix even if from a fired staff (flag covers it).

## Phase 8 — Current-season coverage (when nflverse publishes it)
nflverse participation stops at 2025 (`load_participation(2026)` raises "Season must be between 2016
and 2025"; FTN 2026 has no coverage column). Usually released after the season ends.
- [ ] Check: `uv lock --upgrade-package nflreadpy && uv sync`, then try `load_participation(2026)`
- [ ] Add 2026 to the coverage seasons (`scheme.PAST_SEASONS`) and update the leakage guard so a week-W
      report only uses that season's coverage through week W-1
- [ ] Defense mix: the team's own current-season games (through W-1) first; play-caller history only as
      fallback for early weeks (decide the cutoff, e.g. < 4 games)
- [ ] Player splits + league avgs include current-season targets through W-1
- [ ] Re-run the scheme backtest; stats-reviewer pass

- [x] Weekly TD board logic (`tds.week_td_board`: top TD scorers by TD rate among injury-aware
  projected holders RB1-TE1, + each defense's most TD-prone role vs league avg). UI not wired yet.

## Phase 9 — Real-stat projections, grades, defense last-5 (decisions: Preet, 2026-12-10)
Pattern study 2023-2026 (13k pre-game holders, miss = actual - season avg going in):
over/under <= 40 -> QB pass yds -23; wind 15+ -> QB -37, WR/TE -6; temp <= 45F -> QB -30, WR -4;
RB rush yds barely move with weather/total. Teammates' misses ~uncorrelated (no crowd-out), QB1-WR1 +0.37.
Blowouts (halftime margin) measured, then dropped by Preet.
- [x] Remove fantasy points everywhere (defense, matchups, primetime, projection, backtest, report, app, tests, UI spec)
- [x] Projection per real stat: walk-forward OLS per (role, stat) on 2023-2026 with player avg, recent avg,
      games, defense allowed vs league, defense funnel, Vegas total + spread, wind, temp, home, primetime;
      keep the plain avg for any stat where the formula doesn't beat it in the backtest
- [x] Defense-funnel test (defense allows a lot to one role vs its other roles -> does that role beat his avg?)
- [x] Grades A+..F (expected output in role, beats his normal), percentile bands, main yards stat
- [x] Defense last-5 table per role (last 5 games played this season, all 7 roles) in report + game page
- [x] stats-reviewer pass (3 blockers fixed + tested: stale typical miss, season-avg ties in
      beats-normal grade -> n/a, mixed weather in the grading pool -> each game's own forecast/recorded weather)
Results: formula clearly beats the season avg only for QB stats (pass yds MAE 71.4 -> 67.6); most others
about equal (< 1.5%). Defense funnel: no help (not used). Vegas total + spread: small gain (kept).
Fallback where the formula loses = season avg (user, 2026-12-10). ui-reviewer: phone widths fixed (verdict
columns on-screen at 390px).
Notes for later: STAT_METHOD picked on the same 2025-26 backtest (require a win in both seasons?);
holder cache only invalidated by bumping `_v1` by hand; backtest uses closing lines + recorded weather
(slightly optimistic vs a mid-week report); RB2/WR3 Expected grade ranks a season avg that includes
higher-role games; player trend avg line spans all his teams while the header avg is this team only;
badge tooltips don't work on touch.

- [x] Rain adjustment (user request 2026-12-20: "buff RBs, deflate WR/QB when rain >= 50%").
  Open-Meteo archive (actual) + historical-forecast API (precip chance) for all 705 outdoor REG games
  2023-26; chance only exists 2024+ (49 games >= 50%). Out of sample (learn 2024 -> test 2025-26 and
  reverse), kept: WR/TE rec yds -8%, WR/TE TDs -20%, RB rec/targets/rec yds -10 to -14%, QB pass TDs -8%.
  Dropped: RB rushing boost (carries +2% made it worse, rush yds -4% in rain), QB pass yds/attempts
  (mixed), WR/TE receptions/targets (no effect). Avg miss in rain games 9.54 -> 9.50 / 10.15 -> 9.99.
  Live forecasts only (not in the backtest: nflverse has no past precip chance). User chose the 🌧 tag.
  Not stats-reviewed yet.
