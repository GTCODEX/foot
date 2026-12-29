# GT Leagues (eFootball) — Statistical Forecasting Model

_Generated 2026-12-29 09:28 UTC · data window 2026-12-26 → 2026-12-28 · 68 results · 106 live fixtures_

## 1. What this forecasts

GT Sports League (GT Leagues, `sr:tournament:33496`) fixtures that are **booked on SportyBet** under eFootball → GT Sports League. Each match is 2 × 6 min on the EA FC engine; the *player* (nickname) behind the controller is the unit of skill, the club badge is a squad shell.

## 2. Data pipeline

| Source | Endpoint | What it gives |
|---|---|---|
| SportyBet factsCenter | `/pcUpcomingEvents` | every booked GT fixture + odds (1X2, DC, O/U) |
| SportyBet factsCenter | `/commonThumbnailEvents` | live in-play scores (bulk) |
| SportyBet factsCenter | `/event?eventId=` | final score, half-time score, status |
| Event-ID backfill | `/event?eventId=` walked downwards | historical results corpus |

The official GT Leagues API (`api.gtleagues.com`) answers HTTP 451 to this environment, so all figures come from SportyBet's licensed feed — which has the advantage that **every fixture the model scores is by construction a fixture you can actually stake on**.

## 3. Model

Bivariate Poisson / Dixon-Coles with player-level attack & defence effects:

```
λ_home = exp(μ + h + att[player_h] + att[club_h] − def[player_a] − def[club_a])
λ_away = exp(μ     + att[player_a] + att[club_a] − def[player_h] − def[club_h])
```

* Club effects ridge-penalised (×6 of player penalty) — squads are normalised, so they act as a diagnostic.
* Exponential time decay, half-life 10 days (a 24/7 league plays ~40 matches/day per roster).
* Dixon-Coles ρ corrects the 0-0/1-0/0-1/1-1 cells.
* Fit by penalised MLE (L-BFGS-B), 12×12 score matrix → all markets derived from one grid.

* **Blend:** log-linear pooling of model × de-vigged SportyBet price, model weight **0.35**. The market is the stronger single forecaster on esoccer; the model earns weight only where it beats the price out-of-sample.

## 4. Validation (walk-forward, no leakage)

_Not enough results yet for a walk-forward run — see limitations._

## 5. Honest limitations

* **Sample size.** GT fixtures on SportyBet are booked in small bursts (~10–16 live at a time). The backfill recovers weeks, not seasons, of results; per-player ratings for players with <10 matches are shrunk toward the league mean and should not be trusted in isolation.
* **No historical odds.** SportyBet serves only *live* prices, so the blend weight and any ROI claim are calibrated on the model side only until odds snapshots accumulate (the harvester stores a snapshot every 60 s, so a proper closing-line study becomes possible after a few days).
* **Market efficiency.** Esoccer prices are set by traders with the same feed and tighter information than a public model; a persistent edge is unlikely on 1X2. Edges shown are *estimates against a blended probability*, not arbitrage.
* **Integrity risk.** GT Sports Leagues has faced public accusations of non-competitive play (Esports News UK, 2022); GT denies them and works with ESIC/Sportradar. Statistical models assume results reflect skill — that assumption can break in any esoccer league.
* **No guarantee of accuracy.** Nothing here is a promise of profit. Forecasts are probabilities, and the correct discipline is flat staking on identified value, not chasing high-odds multiples.
