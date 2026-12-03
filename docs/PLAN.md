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

Real-stats-first UI (fantasy pts kept, shown last; player page leads with "vs OPP defense").
UI review notes for later: on phones the primetime-splits and injuries tables still scroll sideways,
and the player page's "His avg vs lg" column is off-screen (scrollable); the trend chart's avg label can
sit on the line; the game log uses st.dataframe styling, unlike the HTML tables; a primetime split can
show a different team's avg than the takeaway (mixed teams), so mention that in the splits footnote.
