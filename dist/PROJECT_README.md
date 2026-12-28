# GT Leagues (eFootball) — Forecasting System

Probabilistic forecasting for **GT Sports League / GT Leagues** (`sr:tournament:33496`),
the esoccer competition SportyBet books under **eFootball → GT Sports League**.

Every fixture the model scores is pulled from SportyBet's own feed, so anything in
the output is by definition a match you can stake on.

## Quick start

```bash
pip install -r requirements.txt

# 1. collect (leave running; it harvests history + snapshots odds every 60 s)
python3 src/harvester.py --workers 6 --rate 5 --max-rate 9

# 2. forecast the current SportyBet slate
python3 src/predict.py --min-train 150

# 3. validate (walk-forward, no leakage)
python3 src/evaluate.py

# 4. build the workbook + model card
python3 src/report.py
```

Outputs land in `reports/`:
| file | contents |
|---|---|
| `predictions_latest.csv` | one row per live GT fixture: model / market / blended probabilities, pick, fair odds, edge |
| `GT_Leagues_Forecast.xlsx` | Predictions · Model performance · Calibration · Players · Results |
| `model_card.md` | method, validation numbers, limitations |
| `evaluation.json`, `summary.json` | machine-readable metrics |

## Architecture

```
src/sb_client.py   SportyBet factsCenter client + adaptive token bucket (handles HTTP 202 soft-blocks)
src/warehouse.py   SQLite schema; normalises "Club (Player)" strings; de-vigs odds snapshots
src/harvester.py   3 jobs in one process: snapshot odds, resolve finished scores, backfill history
src/model.py       player-effects Dixon-Coles (penalised MLE), score matrix -> all markets, market blending
src/predict.py     joins upcoming fixtures to model + latest odds -> predictions
src/evaluate.py    walk-forward log loss / Brier / hit-rates / calibration
src/report.py      workbook + model card
scripts/           restart_harvester.sh (safe process restart)
```

## Data model notes

* `events` — one row per GT fixture: kickoff, club, player nickname, score, half-time
  score, status. Player nickname is the unit of skill (`Punk`, `Amado`, `Fox`, …).
* `odds` — append-only snapshots (every 60 s) of 1X2, Double Chance, Over/Under,
  with the bookmaker's own implied probability and a proportional de-vig.
  Snapshots enable closing-line value studies and market-blend calibration.
* `scan_state.json` — backfill cursor over the Betradar event-id space.

## Rules of engagement with the endpoint

`/event` is soft rate-limited: sustained >~15 req/s returns HTTP 202 with an empty
body and the penalty lasts minutes. The client therefore:
1. runs a global adaptive token bucket, 2. halves the rate and applies a 25 s
   global cool-down on the first 202, 3. resynchronises if the host clock jumps.

Only even event-ids carry events, so the backfill steps by 2.

## Honest limitations

See `reports/model_card.md`. Short version: esoccer prices are set by traders with
the same feed; the market is a strong baseline, edges are estimates, and no model
guarantees accuracy. Treat output as probabilities for disciplined flat staking.
