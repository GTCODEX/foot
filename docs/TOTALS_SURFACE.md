# Totals is the staking surface — 28 Dec 2026

## Why the switch
Two published boards on 1X2: 6 correct from 15 while the book's own de-vigged favourite
went 7 from 15. At a 5% model weight the blend is ~95% the book, so it cannot beat it and it
pays the 11.8% margin. On totals, the same model's direction went 7 from 9 and beat the book's
own Over/Under direction.

## The mechanism (src/totals.py)
The book prices 1X2 and the Over/Under line **separately and sometimes inconsistently**.

1. Take the book's own 1X2 prices, Shin de-vig them.
2. Fit them as a Dixon-Coles goal model → implied goals for each side → implied total distribution.
3. Use that distribution to price the Over/Under line the *same book* just posted.
4. Any gap is the book disagreeing with itself — measurable without our model being right.

## Staking rules
| Rule | Value | Why |
|---|---|---|
| Half lines only | x.5 | Integer lines push and refund, which destroys edge arithmetic |
| Margin floor | 11.0% + 2% cushion | Measured totals margin on GT snapshots |
| Stake | quarter Kelly, cap 2% bankroll | 46% Kelly with an uncertain edge is how bankrolls die |
| 1X2 | forecast only | Loses to the book by its own margin |

## Two corrections found while building this
- **Dispersion is mild, not severe.** 40 settled matches: mean total 4.8, variance/mean 1.28,
  implied NB dispersion ≈ 0.06. Poisson at the right mean is within 2–3pp at every line.
  So the edge must come from the *mean*, not the distribution shape.
- **In-sample calibration is circular.** Fitting a scale on the model's mean against the same
  matches returns 0.999 and declares itself perfect. Only walk-forward calibration means anything.

## Evidence so far (weak but real)
| Method | n | Log loss | Bets | Wins | P&L |
|---|---|---|---|---|---|
| cross | 6 | 0.6858 | 3 | 2 | +0.47u |
| market (line's own price) | 7 | 0.7086 | 0 | 0 | — |
| always Over | 7 | 0.9997 | 7 | 3 | −0.70u |

Three bets. The harness (`src/ou_eval.py`) rescores automatically as the corpus grows; 100+
priced matches is the point where the ranking becomes meaningful.
