# NFL Matchup Model — Agent Instructions

## What this project is
A stat tool that takes an upcoming NFL game and compares both teams' season stats head to head,
with a focus on **player-vs-defense matchups**:
- RB1/RB2 production vs. what the opposing defense allows to RB1s/RB2s
- WR1/WR2 (and TE1) production vs. what the defense allows to those roles
- QB vs. pass defense, team rush/pass offense vs. defense
- **Weather note** for the game (temp, wind, precip, dome/outdoor)
- **Primetime splits**: how a player performs in TNF/SNF/MNF games vs. normal slots

Output per game: a matchup report (table + short notes) and later a simple dashboard.

## Tech stack
- Python 3.11+, managed with `uv` (or a plain venv + pip)
- Data: `nflreadpy` (nflverse). Do NOT use `nfl_data_py` — it is deprecated.
- DataFrames: `polars` (nflreadpy returns polars). Convert to pandas only if a library needs it.
- Weather forecasts: Open-Meteo API (free, no key). Historical game weather comes from nflverse schedules (`temp`, `wind`, `roof`, `surface`).
- Storage: parquet files in `data/` (raw → processed). No database needed yet.
- Dashboard (phase 5): Streamlit.
- Tests: `pytest`.

## Folder layout
```
src/nflmodel/
  ingest.py        # pull + cache nflverse data
  roles.py         # assign RB1/RB2/WR1/WR2/TE1 per team per week
  defense.py       # points/yards allowed by defense to each role
  matchups.py      # join offense role stats vs opponent defense allowed
  weather.py       # game weather note (historical + forecast)
  primetime.py     # primetime flag + player splits
  injuries.py      # injury/inactive check on projected role-holders
  report.py        # build the per-game matchup report
app/streamlit_app.py
data/raw/  data/processed/
tests/
notebooks/         # scratch exploration only, never imported
```

## Key data sources (nflreadpy)
- `load_schedules()` — games, kickoff time, weekday, home/away, roof, temp, wind, stadium
- `load_player_stats()` — weekly player stats (rush/rec/pass, targets)
- `load_snap_counts()` — offensive snap % (used for role ranking)
- `load_depth_charts()` — depth chart order (backup for role ranking)
- `load_rosters_weekly()` — player positions/teams by week
- `load_pbp()` — play-by-play, only if a stat isn't in player_stats
- `load_injuries()` — weekly injury report: one row per player per week (`gsis_id`, `team`, `week`,
  `report_status` Out/Doubtful/Questionable/null, `practice_status` = latest practice only,
  `report_primary_injury`). No timestamp column.

## Core definitions (keep consistent everywhere)
- **Role ranking (RB1, WR1, etc.)**: per team per week, rank players at a position by
  offensive snap share (RBs) or target share (WRs/TEs). Ties → depth chart order.
  Season role = role held in the most games, but always compute weekly too.
- **Projected role-holder (for an upcoming game)**: from the team's last 4 games, the player
  with the most games in that role (lower roles like RB2/WR3 also count games at a higher role
  at the same position, and skip players already picked). Ties → most recent starter.
- **Injury check (projected holders)**: for a week-W game use only the week-W injury report and
  week-W roster `status` (never later weeks; stats stay through W-1).
  - OUT: `report_status` Out, or roster status not ACT (RES = IR/PUP/NFI/suspended, DEV, CUT, ...),
    or not on the team's week-W roster → removed; everyone behind him moves up one spot
    (`projected_role_holders(exclude_ids=...)` closes the gap per game, then picks as usual).
    Roster `INA` (game-day inactive) is ignored: it only exists after the fact.
  - DOUBTFUL: removed like OUT, but listed in the report's Injuries section.
  - QUESTIONABLE: kept as the holder, marked "(Q)", plus "if he sits" rows = the projection with
    him excluded. Show injury + latest practice status. Never invent play probabilities.
  - No designation → normal. If a team has no report (or no designations yet), say so; don't
    imply players are healthy. Game-day inactives are not in the data (footnote it).
- **Defense allowed to role**: for each defense, sum/avg the stats of the *opposing* player who
  held that role in each game. Report per game, plus league rank (1 = toughest).
- **Matchup edge**: player's per-game avg vs. the league avg allowed to that role, compared with
  what this defense allows. Express as % above/below league average.
- **Primetime**: kickoff ≥ 8:00 PM ET, or any Thursday/Monday game, or Sunday night.
  Exclude international/holiday early games unless they meet the time rule.
- **Weather flags**: wind ≥ 15 mph, temp ≤ 32°F, precip ≥ 50% chance → note it.
  Dome/closed roof → "indoors, no weather impact."
- **No fantasy points anywhere** (code, report, app). Real stats only. Never add fantasy_points,
  PPR or scoring options back (decided 2026-12-10).
- **Projections**: one per real stat in the role's stat list (formula in `projection.py`,
  walk-forward backtested vs the plain season avg; a stat keeps the plain avg if the formula loses).
- **Grades (A+ to F)**, on the role's main yards stat (QB pass, RB rush, WR/TE rec yds), percentile
  bands among all projected holders that week: A+ top 5%, A next 10%, B 20%, C 30%, D 20%, F last 15%.
  - Expected output = projected yds percentile within his role.
  - Beats his normal = projected yds / his season avg, percentile across all holders.
- Blowouts / halftime margin are NOT used (user decision). Vegas total + spread are allowed pre-game inputs.
- **Rain adjustment** (`projection.RAIN_FACTORS`): outdoor game with forecast precip chance >= 50% ->
  WR/TE rec yds x0.92, WR/TE TDs x0.80, RB receptions x0.86 / targets x0.87 / rec yds x0.90,
  QB pass TDs x0.92. Measured on Open-Meteo archived forecasts 2024-26 and kept only where it held up
  out of sample. No RB rushing boost (user asked; data showed rush yds -4% in rain). Tagged 🌧 on screen.

## Rules for agents
- Small, testable functions. Every transform in `src/` gets at least one pytest test.
- Never hardcode a season — use `nflreadpy.get_current_season()` / `get_current_week()`.
- Cache downloads to `data/raw/`; don't re-download inside loops.
- Use nflverse team abbreviations everywhere (e.g., `LA` for Rams, `LV` for Raiders).
- Watch sample size: flag any split with < 3 games (primetime splits especially).
- Keep code readable for a beginner: clear names, short comments, no clever one-liners.
- Don't invent stats. If a column doesn't exist, check the nflverse data dictionary first.
- Update `docs/PLAN.md` checkboxes when a step is finished.
- Before using any nflreadpy function, check it in the installed package instead of guessing:
  `uv run python -c "import nflreadpy as nfl; print([f for f in dir(nfl) if f.startswith('load')])"`
  and `uv run python -c "import nflreadpy as nfl; help(nfl.load_player_stats)"`.
- Before using a column, load a small sample and print `df.columns` / `df.head()`.
- nflreadpy returns polars DataFrames, not pandas.

## Commands
```
uv sync                         # install deps
uv run pytest                   # run tests
uv run python -m nflmodel.report --game "BUF@KC"   # build one matchup report
uv run streamlit run app/streamlit_app.py           # dashboard
```
