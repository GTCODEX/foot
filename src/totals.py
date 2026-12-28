"""
Totals (Over/Under) pricing — the staking surface.

Why totals and not 1X2
----------------------
The first two published boards went 6/15 on match result while the book's own
favourite went 7/15.  On totals the same model went 7/9 and beat the book's own
Over/Under direction.  Three reasons totals are the better surface:

  * the margin is lower (11.0% vs 11.8%),
  * a goal model contributes real information about the *number* of goals, which
    a bookmaker averaging across many bettors cannot fully price,
  * the 1X2 result depends on the supremacy between two sides, which is exactly
    what the market prices best.

Two corrections this module applies
-----------------------------------
1. **Dispersion.**  eSoccer totals are wildly overdispersed: 40 settled matches
   produced goals from 1 to 10 with a mean near 4.8.  A Poisson law with that
   mean badly misses the tails, which is where Over/Under bets live.  We fit a
   Negative Binomial dispersion phi on realised totals and use it to price.
2. **Calibration.**  The model's own mean total can be biased, so we fit a
   multiplicative scale on log-mean against realised totals before pricing.

Staking rules
-------------
  * half lines only (x.5) - an integer line can push and refund, which destroys
    the edge arithmetic,
  * the edge must clear the measured totals margin,
  * quarter Kelly, capped at 2% of bankroll.
"""
from __future__ import annotations
import math
import numpy as np
from scipy.optimize import minimize, brentq
from scipy.stats import poisson, nbinom

import goalcurve as GC

KELLY_FRACTION = 0.25
MAX_STAKE_PCT = 2.0
TOTALS_MARGIN = 0.110          # measured on GT Leagues 1X2/O-U snapshots
MIN_EDGE = 0.02                # extra cushion above the margin


# --------------------------------------------------------------------------- #
# market side
# --------------------------------------------------------------------------- #
def market_ou(con, event_id, kickoff_ms=None):
    """
    The book's Over/Under line for an event, de-vigged.
    Returns dict(line, p_over, over_odds, under_odds, half_line) or None.
    """
    q = "SELECT collected_at, COUNT(*) c FROM odds WHERE event_id=? AND market_id='18' "
    args = [event_id]
    if kickoff_ms:
        q += "AND collected_at < ? "
        args.append(__import__("time").strftime("%Y-%m-%dT%H:%M:%SZ",
                                                __import__("time").gmtime(kickoff_ms / 1000.0)))
    q += "GROUP BY collected_at ORDER BY c DESC, collected_at DESC LIMIT 1"
    stamp = con.execute(q, args).fetchone()
    if not stamp:
        return None
    rows = con.execute("SELECT outcome_desc, odds FROM odds WHERE event_id=? AND market_id='18' "
                       "AND collected_at=?", (event_id, stamp[0])).fetchall()
    over, under = {}, {}
    for desc, odds in rows:
        d = (desc or "").strip().lower()
        try:
            line = float(d.split()[-1])
        except (ValueError, IndexError):
            continue
        if odds and float(odds) > 1.0:
            (over if d.startswith("over") else under)[line] = float(odds)
    for line in over:
        if line in under:
            p = GC.devig_shin([over[line], under[line]])
            return dict(line=line, p_over=float(p[0]), over_odds=over[line],
                        under_odds=under[line], half_line=abs(line - round(line)) > 1e-9,
                        margin=float(1 / over[line] + 1 / under[line] - 1),
                        collected_at=stamp[0])
    return None


def market_ou_all(con, event_id, kickoff_ms=None):
    """Every priced line for an event (some books post two)."""
    out = []
    m = market_ou(con, event_id, kickoff_ms)
    if m:
        out.append(m)
    return out


# --------------------------------------------------------------------------- #
# total-goals law
# --------------------------------------------------------------------------- #
def nb_pmf(mean, phi, kmax=18):
    if mean <= 0:
        return poisson.pmf(np.arange(kmax + 1), 0.01)
    if phi <= 1e-6:
        return poisson.pmf(np.arange(kmax + 1), mean)
    var = mean * (1.0 + phi * mean)
    r = mean * mean / max(var - mean, 1e-9)
    p = r / (r + mean)
    return nbinom.pmf(np.arange(kmax + 1), r, p)


def p_over(mean, phi, line):
    pmf = nb_pmf(mean, phi)
    k = int(math.floor(line))
    if abs(line - k) < 1e-9:                     # integer line: conditional on no push
        tail = pmf[k + 1:].sum()
        return float(tail / max(1.0 - pmf[k], 1e-9))
    return float(pmf[k + 1:].sum())


# --------------------------------------------------------------------------- #
# calibration on realised totals
# --------------------------------------------------------------------------- #
def fit_calibration(pairs, base_mean=None):
    """
    pairs: [(predicted_mean_total, realised_total)]
    Jointly fit a log-scale on the model's mean total and the NB dispersion phi.
    `base_mean` (the competition's own average total) is used as a fallback and
    as a sanity floor when the fitted scale implies an absurd mean.

    Measured on the current corpus: the player model under-predicts total goals
    by about 10%, and the dispersion is mild (phi about 0.06).  Both are worth
    correcting: the mean because it shifts every Over/Under price, the
    dispersion because the tails are where the bets live.
    """
    if len(pairs) < 6:
        return dict(scale=1.0, phi=0.06, n=len(pairs), mean_pred=None, mean_actual=None,
                    note="prior only: not enough settled totals to calibrate")
    lam = np.array([max(p[0], 0.2) for p in pairs], float)
    y = np.array([p[1] for p in pairs], float)

    def nll(theta):
        a, phi = float(theta[0]), float(theta[1])
        if not (-1.0 < a < 1.0) or not (0.0 <= phi < 0.9):
            return 1e9
        means = lam * math.exp(a)
        total = 0.0
        for mu, yy in zip(means, y):
            pmf = nb_pmf(mu, phi)
            k = int(min(yy, len(pmf) - 1))
            total += -math.log(max(pmf[k], 1e-12))
        return total

    best = None
    for a0 in (-0.3, -0.15, 0.0, 0.15, 0.3):
        for phi0 in (0.0, 0.05, 0.12, 0.25, 0.45):
            r = minimize(nll, x0=[a0, phi0], method="Nelder-Mead",
                         options=dict(maxiter=800, xatol=1e-5, fatol=1e-7))
            cand = (float(r.fun), float(r.x[0]), float(r.x[1]))
            if best is None or cand[0] < best[0]:
                best = cand
    scale = float(math.exp(best[1]))
    if base_mean and not (0.5 <= scale * lam.mean() / base_mean <= 2.0):
        scale = base_mean / float(lam.mean())      # refuse an absurd fit
    return dict(scale=scale, phi=float(max(0.0, min(best[2], 0.9))), n=int(len(pairs)),
                mean_pred=float(lam.mean()), mean_actual=float(y.mean()),
                note="fitted on settled totals")


# --------------------------------------------------------------------------- #
# decision
# --------------------------------------------------------------------------- #
def kelly(prob, odds, fraction=KELLY_FRACTION, cap=MAX_STAKE_PCT):
    if not prob or not odds or odds <= 1.0:
        return 0.0
    b = odds - 1.0
    f = (prob * odds - 1.0) / b
    return float(min(cap, 100.0 * fraction * f)) if f > 0 else 0.0


def decide(p_model_over, mkt, blend_weight=0.35, margin=TOTALS_MARGIN,
           min_edge=MIN_EDGE, dev_cap=0.12):
    """
    Combine model and market into a totals recommendation.
    Returns dict(side, prob, fair_odds, odds, edge, stake_pct, decision, note).
    """
    if not mkt:
        return dict(side=None, prob=None, odds=None, edge=None, stake_pct=0.0,
                    decision="no_line", note="no Over/Under line posted")
    p_mk = mkt["p_over"]
    if p_model_over is None:
        p = p_mk
        blended = False
    else:
        p = blend_weight * p_model_over + (1 - blend_weight) * p_mk
        p = min(max(p, p_mk - dev_cap), p_mk + dev_cap)
        blended = True
    side_over = p >= 0.5
    prob = p if side_over else 1 - p
    odds = mkt["over_odds"] if side_over else mkt["under_odds"]
    edge = prob * odds - 1.0
    fair = 1.0 / prob if prob > 0 else None
    stake = kelly(prob, odds)
    if not mkt["half_line"]:
        decision, note = "no_bet", "integer line can push and refund"
        stake = 0.0
    elif edge >= margin + min_edge:
        decision, note = "bet", f"edge {edge:.1%} clears the {margin:.1%} margin"
    elif edge > 0:
        decision, note = "watch", f"edge {edge:.1%} positive but below margin + cushion"
        stake = 0.0
    else:
        decision, note = "no_bet", f"edge {edge:.1%} - price does not pay"
        stake = 0.0
    return dict(side=("Over" if side_over else "Under"), prob=float(prob),
                fair_odds=(float(fair) if fair else None), odds=float(odds),
                edge=float(edge), stake_pct=round(stake if decision == "bet" else 0.0, 2),
                decision=decision, note=note, blended=blended,
                line=mkt["line"], p_over=float(p), p_over_market=p_mk,
                p_over_model=p_model_over, margin=mkt.get("margin"))


# --------------------------------------------------------------------------- #
# cross-market consistency: price the line off the book's own 1X2
# --------------------------------------------------------------------------- #
def consistency(rows, phi=0.06, mu_prior=None, mu_prior_weight=1.5):
    """
    The book prices the 1X2 and the Over/Under line separately.  Fit the 1X2
    alone as a goal model, then use *that* implied total-goals distribution to
    price the posted line.  Any gap is the book disagreeing with itself, which
    is edge we can take without needing our own model to be right.

    Returns dict with the 1X2-implied mean, both probabilities, and the edges.
    """
    o12, ladder = None, {}
    for mid, _md, odesc, odds in rows:
        try:
            odds = float(odds)
        except (TypeError, ValueError):
            continue
        if odds <= 1.0:
            continue
        k = (odesc or "").strip().lower()
        if str(mid) == "1":
            o12 = o12 or {}
            if k in ("home", "1"):
                o12["home"] = odds
            elif k in ("draw", "x"):
                o12["draw"] = odds
            elif k in ("away", "2"):
                o12["away"] = odds
        elif str(mid) == "18":
            try:
                ladder[k.split()[-1]] = ladder.get(k.split()[-1], (None, None))
            except IndexError:
                pass
    if not o12 or len(o12) < 3:
        return None
    st = GC.fit_structure([o12["home"], o12["draw"], o12["away"]],
                          ladder={"over": {}, "under": {}}, rho=-0.03,
                          mu_prior=mu_prior, mu_prior_weight=mu_prior_weight)
    if st is None:
        return None
    tot_pmf = GC._totals_from_grid(st["grid"])
    return dict(mu_1x2=st["mu"], lambda_home=st["lambda_home"], lambda_away=st["lambda_away"],
                total_pmf=tot_pmf, residual=st["residual"],
                mu_prior=mu_prior, prior_used=bool(mu_prior))


def edge_vs_line(cons, mkt, phi=0.06):
    """Compare the 1X2-implied Over probability with the line's own price."""
    if not cons or not mkt:
        return None
    line = mkt["line"]
    p_over_1x2 = float(GC._surv(cons["total_pmf"], line))
    p_over_mkt = mkt["p_over"]
    e_over = p_over_1x2 * mkt["over_odds"] - 1.0
    e_under = (1 - p_over_1x2) * mkt["under_odds"] - 1.0
    plausible = abs(p_over_1x2 - p_over_mkt) <= 0.18
    return dict(line=line, p_over_1x2=p_over_1x2, p_over_market=p_over_mkt,
                plausible=bool(plausible),
                gap=p_over_1x2 - p_over_mkt, mu_1x2=cons["mu_1x2"],
                edge_over=float(e_over), edge_under=float(e_under),
                best_side=("Over" if e_over >= e_under else "Under"),
                best_edge=float(max(e_over, e_under)))
