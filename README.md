# eSoccer forecasting — all SportyBet eFootball / EA FC competitions

Probabilistic forecasting for the esoccer competitions SportyBet books under
**eFootball**: GT Sports League (now one of 15), plus Club World Cup, Champions
League A/B, Europa League, MLS, Serie A, Premier League, Premier League 2x6,
LaLiga 2x6, Volta BundesLiga, Volta Champions League A, Volta FA Cup, Volta World
Cup B/C, Esoccer H2H GG League and eAdriatic League.

Every fixture the model scores is pulled from SportyBet's own feed, so anything in
the output is by definition a match you can stake on. Live fixtures are included and
flagged; they never publish a totals price, because the in-play line already contains
the current score.

## What it does

- **1X2**: hierarchical Dixon-Coles on a four-market Shin de-vig, used as the forecast.
- **Totals**: an independent over/under read fitted from the 1X2, compared against the
  line SportyBet posts, with each competition's own scoring rate as a prior (they are
  genuinely different games: 2.75 goals a match in Esoccer H2H, 12 in LaLiga 2x6).
- **Staking gate**: a candidate is only staked on a half line, when the edge clears an
  11.0% margin plus a 2.2% cushion, when the 1X2-implied total and the line agree
  within 18%, and when that competition has 8+ settled walk-forward calls with positive
  P&L. Until then everything is published as `watch` with its numbers attached.
- **Honest states**: `suspect` marks fixtures where the model cannot identify a total
  (edge > 25%, or 1X2 and line more than 18% apart). Those are never staked.

## Read this before staking

On the current evidence the book forecasts totals better than this model does
(walk-forward log loss 0.7086 for the market vs 1.0447 for the cross-market method).
An earlier version showed +0.47u, but only by producing 97-150% "edges" off poorly
identified fits; once each competition's own scoring prior is enforced that profit
disappears. The pipeline's job today is to say which fixtures it cannot read, not to
manufacture a number for them. Sizes stay at quarter Kelly with a 2% cap.

GT Sports League also carried public integrity allegations in 2022.

## Layout

```
src/         harvester, warehouse (SQLite), leagues registry, goalcurve, totals,
             model, predict, ou_eval, ledger, outcomes, report, nightly
scripts/     watch.sh, run_all.sh, restart_harvester.sh
docs/        ACCURACY_UPGRADE.md, TOTALS_SURFACE.md, MULTI_COMPETITION.md
reports/     workbook, latest predictions, walk-forward evaluation, ledger
data/        gt.sqlite (odds + results), leagues.json
dist/        packaged copies for sharing
```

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
