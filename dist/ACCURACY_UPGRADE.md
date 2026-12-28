# Accuracy upgrade — 27/28 Dec 2026

What changed after the first board went 3/10, and why each change raises expected accuracy.

## 1. Four times more data, from competitions that share players

`sr:sport:137` (eSoccer) carries **nine real competitions**, not one:

| Competition | Role |
|---|---|
| GT Leagues (`sr:tournament:33496`) | the only stakable one — every published forecast |
| ESportsBattle (Volta, Premier League, Serie A, LaLiga, Portugal, Argentina 2x6, World Cup A) | same game, same 95-rated squads, same 2×6 clock |
| Esoccer H2H GG League | same format, different player pool |

This matters because **the player nickname is the person**, and people cross over: Andrew, Sheva
and Groma all appeared in GT Leagues *and* Volta World Cup B on the same night. A GT rating for
Andrew is now informed by his Volta results too.

Measured effect on intake: the harvester went from 10 events / 86 odds rows per cycle to
**40 events / 370 odds rows per cycle across 9 competitions** — roughly 4× the settled-result
rate for free.

Virtual eComp events are excluded: they are RNG simulations, not human play.

## 2. Fair prices from the book's implied goal distribution, not from one market

Old: convert 1X2 odds to probabilities and normalise the margin away
(`p = (1/o) / Σ(1/o)`). That keeps the favourite-longshot bias the book builds in.

New (`src/goalcurve.py`):

1. **Shin de-vig** — strips the margin in proportion to an insider-trading premium, which corrects
   the longshot bias. A bug where Shin silently collapsed into proportional de-vig was found and
   fixed; it now moves probability toward favourites, more so when the margin is wide
   (e.g. odds 1.28/4.20/9.00: longshot goes 9.8% → 7.7%).
2. **Fit the 1X2 as a bivariate goal model** (λ_home, λ_away) using the Dixon-Coles grid, with any
   Over/Under line as an extra constraint.
3. **Use Double Chance as an independent check** — a third market that must agree with the 1X2 if
   the book is internally consistent.

Measured on live events: the fitted goal model reproduces the book's own 1X2 to **0.1–4.4pp**
(typically <1pp), and the Double Chance market agrees to **1–3pp**. Events where the residual is
large are events where the book's own prices disagree — exactly where a mispricing can exist.

The structural fit also returns **market-implied expected goals per side**, which the O/U market
can then be priced from directly instead of trusting a single 2.5 line.

## 3. A hierarchical player model that pools competitions

`src/model.py` now carries **per-competition offsets** for scoring rate and home advantage, each
shrunk toward the pooled estimate (L2 = 8). A competition with 3 matches borrows the global rate;
GT with 1,000 matches keeps its own. Player attack/defence effects stay pooled across competitions
because they describe people.

## 4. Tiers now require a real edge, not just disagreement

This was the substantive modelling error behind the 3/10 night. The old tier rule rewarded
"model probability is 6% above the book's fair value" — but with an **11.8% margin**, being 6%
above fair value still loses money at the offered price. Every pick on the old board had a
negative edge while still being labelled tier A/B.

New rule, evaluated **against the offered price**:

| Tier | Condition | Stake |
|---|---|---|
| A | edge ≥ +5% and p ≥ 35% | quarter Kelly, capped 2% bankroll |
| B | edge ≥ +2% and p ≥ 30% | quarter Kelly, capped 2% bankroll |
| C | edge > 0 | no stake |
| pass | edge ≤ 0 | no bet |

On the current board **every fixture is a pass** — that is the honest output when the book's
margin exceeds our disagreement.

## 5. Closing-line value becomes the early-warning signal

P&L needs hundreds of bets before it means anything; CLV does not. Every published pick is
archived (`reports/predictions_archive.jsonl`) with its price, and compared against the closing
price at kickoff:

    CLV = published price / closing price - 1

Positive average CLV over a few dozen bets means we are consistently taking prices the market
later moves away from — the earliest reliable evidence of a real edge. `src/ledger.py` reports it
alongside hit rate, ROI and flat-stake P&L.

## 6. Corrected scoring discipline

Three errors were found and fixed in how results are recorded:

- **In-play scores were being scored as final.** Two of the ten fixtures on the first board were
  0-0 in the second half when checked. The corrected record is 8 settled, 3 hits, −1.45u — not the
  −3.45u first reported (which had counted two unfinished matches).
- **Placeholder 0-0 scores.** SportyBet returns `setScore = "0:0"` with status `Not start`. Training
  on `home_score IS NOT NULL` would have taught the model that unplayed matches are draws. Only
  `status = 'Ended'` counts now, everywhere.
- **Lost history.** The SQLite file was in WAL mode and the `-wal` sidecar did not survive between
  sessions, silently dropping ~30 rows. The database now runs in DELETE journal mode with FULL
  sync and checkpoints after every snapshot.

## 7. What is still missing, honestly

- Corpus is 16 final results as of this build (14 GT). The model weight is 5%, capped at 10pp of
  deviation from the market, and every published probability is therefore ~95% the book's own view.
- The walk-forward harness (`src/evaluate.py`) currently evaluates 9 priced matches. Rankings
  between de-vig methods at n=9 are noise. It refits in blocks and will become meaningful at
  n≈100–300, which the wider intake should reach within a day.
- Even with perfect probabilities, an 11.8% margin means only picks with a genuine ≥12% edge are
  worth staking. Expect most boards to be no-bets.
- GT Sports Leagues has faced public match-integrity allegations (Esports News UK, 2022). No
  statistical model prices a deliberately conceded goal.
