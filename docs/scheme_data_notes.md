# Scheme data notes (Phase 7, step 1)

Checked in the installed nflreadpy on 2026-12-05 (current season 2026, week 13).
Raw files cached with `ingest.load_cached()` as `data/raw/participation_<s>.parquet`,
`ftn_charting_<s>.parquet`, `pbp_<s>.parquet`.

## Functions
- `load_participation(seasons)` and `load_ftn_charting(seasons)` both exist (same
  `seasons: int | list | bool | None` argument as the other loaders).
- `load_participation(2026)` raises `ValueError: Season must be between 2016 and 2025`.
  So coverage data = 2023-2025 only, as planned.
- `load_ftn_charting(2026)` works: weeks 1-13 (week 13 = only the 1 game played so far).
  Every played 2026 game has FTN rows.

## Participation (2023-2025): 26 columns
`nflverse_game_id, old_game_id, play_id (Float64), possession_team, offense_formation,
offense_personnel, defenders_in_box, defense_personnel, number_of_pass_rushers, players_on_play,
offense_players, defense_players, n_offense, n_defense, ngs_air_yards, time_to_throw,
was_pressure, route, defense_man_zone_type, defense_coverage_type, offense_names,
defense_names, offense_positions, defense_positions, offense_numbers, defense_numbers`

- Columns in the plan exist with these exact names: `defense_man_zone_type`,
  `defense_coverage_type`, `defenders_in_box`. No `season`/`week`/`defteam` column: get them from pbp.
- Join to pbp: `participation.nflverse_game_id = pbp.game_id` and `participation.play_id = pbp.play_id`
  (both Float64). Every participation row matches a pbp play and every pbp pass play has a
  participation row (2023-2025).
- Targets: pbp `receiver_player_id` (gsis id, same as player_stats `player_id`) on
  `pass_attempt == 1 & sack == 0`. Yards = pbp `yards_gained`, TD = `pass_touchdown`.
  Defense = pbp `defteam`. Filter `season_type == "REG"`; participation also has playoff weeks 19-22.
- `defense_man_zone_type`: `MAN_COVERAGE` / `ZONE_COVERAGE`, or empty string `""` (not null)
  when coverage is missing.
- `defense_coverage_type` labels (targeted REG passes, % of season):

| label | 2023 | 2024 | 2025 | man/zone |
|---|---|---|---|---|
| COVER_1 | 31.7 | 36.3 | 22.2 | MAN |
| COVER_3 | 18.6 | 17.7 | 27.9 | ZONE |
| COVER_2 | 15.7 | 20.9 | 23.0 | ZONE |
| COVER_4 | 12.1 | 6.0 | 10.1 | ZONE |
| 2_MAN | 6.0 | 7.4 | 4.4 | MAN |
| COMBO | 5.3 | 2.0 | 0.3 | ZONE |
| COVER_6 | 5.1 | 3.4 | 5.3 | ZONE |
| COVER_0 | 3.2 | 4.5 | 4.0 | MAN |
| COVER_9 | 2.0 | 1.5 | 2.5 | ZONE |
| BLOWN | 0.2 | 0.2 | 0.1 | ZONE |
| null | 0.3 | 0.1 | 0.1 | "" |

  Targeted REG passes: 17,558 / 17,103 / 16,699. No game is missing coverage entirely.
- Watch: the league mix shifts a lot by season (man 41% -> 48% -> 31%; COMBO 5.3% -> 0.3%).
  Likely partly a charting-definition change, not only real scheme change. League averages
  per coverage should be computed per season or pooled carefully. COMBO/BLOWN/COVER_9 are
  small: decide (ask Preet) whether to drop or merge them.
- ~7% of run plays also carry a coverage label (RPOs/scrambles?). Use pass plays only.
- `was_pressure` (bool, 0 nulls on dropbacks, ~30% rate) and `number_of_pass_rushers` exist
  here but only for 2023-2025.

## FTN charting (2022+, 2026 available): 29 columns
`ftn_game_id, nflverse_game_id, season, week, ftn_play_id, nflverse_play_id (Int32), starting_hash,
qb_location, n_offense_backfield, n_defense_box, is_no_huddle, is_motion, is_play_action,
is_screen_pass, is_rpo, is_trick_play, is_qb_out_of_pocket, is_interception_worthy, is_throw_away,
read_thrown, is_catchable_ball, is_contested_ball, is_created_reception, is_drop, is_qb_sneak,
n_blitzers, n_pass_rushers, is_qb_fault_sack, date_pulled`

- Join to pbp: `nflverse_game_id = game_id`, `nflverse_play_id = play_id`
  (cast Int32 -> Float64 first). All REG dropbacks (pbp `qb_dropback == 1`) have an FTN row.
- Blitz: `n_blitzers` (0 nulls). Blitz rate (`n_blitzers > 0` on dropbacks):
  27.2% 2023, 28.8% 2024, 29.3% 2025, 31.0% 2026 (wk 1-12).
  Rushers: `n_pass_rushers` (mean ~4.3).
- Bad values in 2026: two plays with n_blitzers 52 and 63 (`2026_08_ATL_TB` play 3085,
  `2026_09_TB_CHI` play 3275). Treat n_blitzers or n_pass_rushers > 11 as missing.
- **No pressure column in FTN.** For 2026 pressure the options are pbp `sack` + `qb_hit`
  (no hurries, so lower than participation's `was_pressure`). Needs Preet's OK before use.
  2023-2025 pressure can use participation `was_pressure`.

## Leakage
- FTN 2026 has a `week` column; for a week-W report use weeks < W only.
- Participation stops at 2025, so it can't leak 2026 games.

## coaches.csv (data/manual/, confirmed by Preet 2026-12-05)
- One row per team-season 2023-2026. `def_play_caller` = who called most games (2023-2025);
  for 2026 it is the CURRENT caller as of week 13.
- Mid-season switches from the `notes` column are written as week ranges in
  `data/manual/caller_weeks.csv` (used by `coaches.caller_segments`). Weeks are NFL week numbers.
  Judgment calls there: NYJ 2026 wk 11+ = Glenn (notes say "not reported"); BUF 2025 = Babich all
  season (McDermott "together" from wk 8 not split); ARI 2026 wk 12+ = Austin (assumed).
- Rows without a specific article use the Wikipedia team-season page as `source_url`.

## Defenders in the box (RB rushing edge, checked 2026-12-05)
Run plays = pbp REG `play_type == "run"`, `two_point_attempt == 0`.
- Both sources exist: participation `defenders_in_box` (2023-2025) and FTN `n_defense_box`
  (2022+, incl. 2026). 0 nulls in either on run plays; every REG run play has an FTN row
  (14,178 / 14,281 / 14,168 / 9,437 in 2023 / 2024 / 2025 / 2026 wk 1-13). `rusher_player_id` never null.
- **They are the same data.** On 2023-2025 run plays, exact agreement 99.95% / 99.61% / 99.92%
  (same bucket 99.95% / 99.80% / 99.96%). Participation's box count is evidently FTN's.
  -> Use FTN only: one source for 2023-2026, and 2026 (through week W-1) is available.
- Value 0 = not charted (41 / 52 / 16 / 6 run plays, mostly normal RB runs) -> dropped,
  as are values > 11. Range otherwise 1-11.
- Excluded from carries and box mixes: QB scrambles (`qb_scramble == 1`, ~1,050/season, they
  are dropbacks) and QB sneaks (FTN `is_qb_sneak`, ~300/season, almost all stacked boxes).
  QB designed runs otherwise stay in (the RB splits only use the RB's own carries anyway).
- Distribution (designed runs, % of season):

| bucket | 2023 | 2024 | 2025 | 2026 wk1-12 | yds/carry 2023 / 24 / 25 / 26 |
|---|---|---|---|---|---|
| Light (<= 6) | 43% | 58% | 55% | 45% | 4.54 / 4.67 / 4.58 / 4.39 |
| Normal (7) | 36% | 33% | 37% | 46% | 4.05 / 4.08 / 4.08 / 4.05 |
| Stacked (>= 8) | 20% | 10% | 9% | 8% | 3.42 / 3.15 / 3.30 / 3.01 |

- Default buckets kept: yds/carry drops at every step every season, and each bucket has
  >= ~700 carries per season. 6 alone is ~45-55% of runs, so Light is mostly "6".
- Watch: the mix shifts by season (Stacked 20% in 2023 vs ~9% after; Normal 46% in 2026),
  likely partly charting drift. League avgs are per season and role (like coverage).
- Stacked is heavily short-yardage: 14-24% of stacked runs are inside the 5 (vs ~2-3% of
  light), ~6 yds to go vs ~8. Stacked TD rate (~8-12%) is mostly field position, and
  stacked yds/carry is capped by short fields.
- Defense box mix (Preet, 2026-12-05): the defense's own 2026 run plays through W-1, only in the
  weeks the week-W play-caller called (caller_weeks.csv ranges), once that is >= 4 games; else
  his 2023-2025 defenses; else the team's 2025 mix. E.g. HOU week 13 = weeks 5-12 under Ryans
  (7 games), Burke's weeks 1-4 left out.
