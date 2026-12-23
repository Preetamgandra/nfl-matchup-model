# NFL Matchup Model

Pick an upcoming NFL game and see how every starter matches up against the opposing defense:
real-stat projections, A+ to F grades, weather, Vegas lines and injuries, in a phone-friendly
Streamlit dashboard (or a text report from the command line).

## What it does

- **Roles every week**: QB1, RB1/RB2, WR1-3 and TE1 for each team, from snap and target share
  (depth chart breaks ties). Next week's starters are projected from the last 4 games, and the
  weekly injury report is applied: Out/IR players are removed, everyone behind them moves up, and
  Questionable players get "if he sits" rows.
- **Defense vs. role**: what each defense allows per game to each role (yards, catches, targets,
  carries, TDs), with league rank and % above or below league average.
- **Projections for every real stat**: a least-squares formula per (role, stat), trained
  walk-forward (each week only sees earlier games). Inputs are the player's season, recent and
  in-role averages, what the defense allows, the Vegas total and spread, wind, temperature,
  home/away and primetime. A stat uses the formula only where it beat the player's plain average
  in the backtest. Outdoor games with a 50%+ rain forecast get a small passing-game cut, measured
  from past rain games.
- **Grades**: A+ to F percentile bands across all starters that week, on each role's main yards
  stat. One grade for expected output within his role, one for projection vs. his own normal.
- **Context**: weather (forecast before kickoff, recorded after), primetime splits, the defense's
  last 5 games by role, coverage and box-count matchups, and actual results vs. the model once a
  game is final.

## Results (backtest, 2025-26, ~25,000 player-stat predictions)

- QB passing yards: typical miss 71.4 -> 67.6 yds vs. the season average (about 5% better).
- Most other stats: about equal to the season average. Every projection shows its typical miss (±).
- Tested and left out because the data didn't support them: defense "funnel" effects,
  coverage-scheme edges, and an RB rushing boost in rain (rush yards actually drop in rain).

## How it was built

Built with a team of AI agents in Claude Code (definitions in `.claude/agents/`), each with one
job: data engineering, stats logic, scheme analysis, UI design, UI building, UI review, and a
read-only stats reviewer that has to pass before any phase is marked done. Project rules for the
agents are in `AGENTS.md`; the build log and decisions are in `docs/PLAN.md`.

## Run it

Requires Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```
uv sync                                             # install
uv run streamlit run app/streamlit_app.py           # dashboard
uv run python -m nflmodel.report --game "BUF@KC"    # one game as a text report
uv run python -m nflmodel.backtest                  # re-run the backtest
uv run pytest                                       # tests
```

Data downloads on first run from [nflverse](https://github.com/nflverse) (via `nflreadpy`) and
is cached in `data/raw/`. Weather comes from [Open-Meteo](https://open-meteo.com) (free, no key).

## Stack

Python, polars, NumPy, Streamlit, Altair, pytest, uv, Parquet.
