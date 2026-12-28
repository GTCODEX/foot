"""
Market structure: recover the bookmaker's implied goal distribution.

Why this matters
----------------
De-vigging a single 1X2 market gives three noisy numbers.  SportyBet prices a
*full Over/Under ladder* (1.5, 2, 2.5, 3, 4, 4.5, 5) on every eSoccer event, and
that ladder is a direct read on the two parameters that generate every other
market: expected goals for each side.

Procedure
---------
1. De-vig.  Two methods:
     proportional  p_i = (1/o_i) / sum(1/o_j)
     shin          p_i solving  sum_i  pi_i(1 + z*pi_i) ... via the standard
                   z-root:  pi_i = [sqrt(z^2 + 4(1-z) q_i^2) - z] / (2(1-z))
                   with q_i the normalised implied probabilities.  Shin removes
                   favourite-longshot bias, which proportional keeps.
2. Ladder -> total-goal distribution.  Fit a Negative Binomial total-goals law
   (mean mu, dispersion phi; phi=0 collapses to Poisson) so that its survival
   curve matches the de-vigged ladder.  Integer lines (2, 3, ...) include a
   push, so they are compared as conditional probabilities P(T>L)/(1-P(T=L)).
3. Total + 1X2 -> lambda_home, lambda_away.  With mu fixed by the ladder, solve
   supremacy delta = lambda_h - lambda_a so the Dixon-Coles 1X2 probabilities
   match the de-vigged 1X2.  Two parameters, four constraints: over-determined
   and therefore *checkable* - the residual is a direct measure of whether the
   book's own prices agree with each other.

Output feeds predict.py as the market's fair price, which is a better estimate
than any single de-vigged market because it uses all seven ladder prices.
"""
from __future__ import annotations
import math
import numpy as np
from scipy.optimize import least_squares, brentq
from scipy.stats import poisson

MAX_GOALS = 12


# --------------------------------------------------------------------------- #
# de-vig
# --------------------------------------------------------------------------- #
def devig_prop(odds):
    inv = np.array([1.0 / float(o) for o in odds], float)
    return inv / inv.sum()


def devig_shin(odds):
    """
    Shin (1993) de-vig: strips the margin in proportion to how much of it is an
    insider-trading premium, which removes the systematic favourite-longshot
    bias that plain proportional normalisation leaves behind.

    q_i = (1/o_i) / sqrt(booksum)  is the Shin-consistent scaling; z = 0 gives
    proportional and z solves sum_i pi_i(z) = 1.
    """
    p = np.array([1.0 / float(o) for o in odds], float)
    B = p.sum()
    if B <= 1.0 + 1e-9:
        return p / B
    q = p / np.sqrt(B)

    def pi(z):
        return (np.sqrt(z * z + 4.0 * (1.0 - z) * q * q) - z) / (2.0 * (1.0 - z))

    try:
        z = brentq(lambda zz: pi(zz).sum() - 1.0, 0.0, 0.5, xtol=1e-12)
        out = pi(z)
        return out / out.sum()
    except Exception:
        return p / B


# --------------------------------------------------------------------------- #
# total-goals law
# --------------------------------------------------------------------------- #
def _nb_pmf(mu, phi, kmax=MAX_GOALS):
    """Negative binomial total-goals pmf; phi in [0,1) is extra dispersion."""
    if phi < 1e-6:
        return poisson.pmf(np.arange(kmax + 1), mu)
    var = mu * (1.0 + phi * mu)          # NB2 variance
    r = mu * mu / max(var - mu, 1e-9)
    p = r / (r + mu)
    from scipy.stats import nbinom
    return nbinom.pmf(np.arange(kmax + 1), r, p)


def _surv(pmf, line):
    """P(T > line) with push handling: conditional for integer lines."""
    k = int(math.floor(line))
    if abs(line - k) < 1e-9:                       # integer line -> push exists
        tail = pmf[k + 1:].sum()
        push = pmf[k]
        return tail / max(1.0 - push, 1e-9)
    return pmf[k + 1:].sum()


def parse_ladder(rows):
    """rows: [(outcome_desc, odds)] -> {'over': {line: odds}, 'under': {line: odds}}"""
    out = {"over": {}, "under": {}}
    for desc, odds in rows:
        d = (desc or "").strip().lower()
        try:
            line = float(d.split()[-1])
        except (ValueError, IndexError):
            continue
        if d.startswith("over"):
            out["over"][line] = float(odds)
        elif d.startswith("under"):
            out["under"][line] = float(odds)
    return out


def fit_total(ladder, method="shin"):
    """Fit (mu, phi) for the total-goals law from the two-way ladder."""
    obs = []
    for line, o_over in ladder["over"].items():
        o_under = ladder["under"].get(line)
        if not o_under or o_over <= 1.0 or o_under <= 1.0:
            continue
        p = devig_shin([o_over, o_under]) if method == "shin" else devig_prop([o_over, o_under])
        obs.append((line, float(p[0])))
    if len(obs) < 2:
        return None
    lines = np.array([o[0] for o in obs])
    target = np.array([o[1] for o in obs])

    def resid(theta):
        mu, phi = theta
        if mu <= 0.15 or mu > 12 or phi < 0 or phi > 0.95:
            return np.full(len(lines), 1e3)
        pmf = _nb_pmf(mu, phi)
        return np.array([_surv(pmf, L) - t for L, t in zip(lines, target)])

    best = None
    for mu0 in (1.0, 2.0, 3.0, 4.0, 5.0):
        try:
            r = least_squares(resid, x0=[mu0, 0.05], bounds=([0.2, 0.0], [12.0, 0.9]),
                              xtol=1e-10, ftol=1e-10)
        except Exception:
            continue
        if best is None or r.cost < best.cost:
            best = r
    if best is None:
        return None
    mu, phi = float(best.x[0]), float(best.x[1])
    rmse = float(np.sqrt(np.mean(best.fun ** 2)))
    return dict(mu=mu, phi=phi, rmse=rmse, n_lines=len(lines),
                lines=[float(x) for x in lines], target=[float(x) for x in target])


# --------------------------------------------------------------------------- #
# Dixon-Coles score grid + 1X2
# --------------------------------------------------------------------------- #
def _dc_tau(x, y, lh, la, rho):
    if x == 0 and y == 0:
        return 1.0 - lh * la * rho
    if x == 0 and y == 1:
        return 1.0 + lh * rho
    if x == 1 and y == 0:
        return 1.0 + la * rho
    if x == 1 and y == 1:
        return 1.0 - rho
    return 1.0


def grid(lh, la, rho=-0.03, kmax=MAX_GOALS):
    h = poisson.pmf(np.arange(kmax + 1), lh)
    a = poisson.pmf(np.arange(kmax + 1), la)
    g = np.outer(h, a)
    for x in (0, 1):
        for y in (0, 1):
            g[x, y] *= max(_dc_tau(x, y, lh, la, rho), 0.0)
    return g / g.sum()


def one_x_two(g):
    home = float(np.tril(g, -1).sum())
    away = float(np.triu(g, 1).sum())
    draw = float(np.trace(g))
    return np.array([home, draw, away])


# --------------------------------------------------------------------------- #
# the structure fit
# --------------------------------------------------------------------------- #
def fit_structure(p_home_draw_away_odds, ladder=None, dc=None, method="shin", rho=-0.03,
                  mu_prior=None, mu_prior_weight=0.0):
    """
    Fit market-implied (lambda_home, lambda_away) from the 1X2 prices, using any
    Over/Under line as an extra constraint and the Double Chance market as an
    out-of-sample check.

    Two parameters, up to five constraints: the least-squares residual tells us
    whether the book's own prices are internally consistent, which is a direct
    measure of pricing noise on that event.
    """
    p12 = devig_shin(p_home_draw_away_odds) if method == "shin" else devig_prop(p_home_draw_away_odds)
    ladder = ladder or {"over": {}, "under": {}}
    obs = []
    for line, o_over in ladder["over"].items():
        o_under = ladder["under"].get(line)
        if not o_under or o_over <= 1.0 or o_under <= 1.0:
            continue
        p = devig_shin([o_over, o_under]) if method == "shin" else devig_prop([o_over, o_under])
        obs.append((line, float(p[0])))

    def resid(theta):
        lh, la = theta
        if not (0.05 <= lh <= 14 and 0.05 <= la <= 14):
            return np.full(3 + len(obs) + (1 if mu_prior else 0), 1e3)
        g = grid(lh, la, rho)
        r = [*(one_x_two(g) - p12)]
        for line, target in obs:
            pmf = _totals_from_grid(g)
            r.append(_surv(pmf, line) - target)
        if mu_prior:
            # 1X2 alone only weakly identifies the total for lopsided matches, so
            # pull log(mu) toward the competition's own scoring rate. Without this
            # a 6-goal competition can be fitted as a 3.5-goal one.
            r.append(mu_prior_weight * (math.log(max(lh + la, 0.05)) - math.log(mu_prior)))
        return np.array(r)

    best = None
    starts = (0.8, 1.4, 2.0, 2.8, 3.6, 4.4)
    for lh0 in starts:
        for la0 in starts:
            try:
                r = least_squares(resid, x0=[lh0, la0], bounds=([0.05, 0.05], [14.0, 14.0]),
                                  xtol=1e-10, ftol=1e-10)
            except Exception:
                continue
            if best is None or r.cost < best.cost:
                best = r
    if best is None:
        return None
    lh, la = float(best.x[0]), float(best.x[1])
    g = grid(lh, la, rho)
    fit = one_x_two(g)
    out = dict(
        lambda_home=lh, lambda_away=la, mu=lh + la, rho=rho,
        p_1x2=fit, p_1x2_target=p12,
        residual=float(np.sqrt(np.mean((fit - p12) ** 2))),
        mu_prior=mu_prior, lam=min([lh, la]), mui=lh+la,
        fair_p12=fit,
        fair_ou=dict(),
        grid=g, method=method, ladder_lines=len(obs),
        total_rmse=(float(np.sqrt(np.mean([( _surv(_totals_from_grid(g), L) - t) ** 2
                                           for L, t in obs]))) if obs else None),
    )
    tot = _totals_from_grid(g)
    for line in set(list(ladder["over"]) + list(ladder["under"]) + [2.5]):
        out["fair_ou"][line] = float(_surv(tot, line))
    out["fair_ou25"] = out["fair_ou"].get(2.5)
    # Double Chance check: is the book consistent across markets?
    if dc and len(dc) == 3:
        order = ["Home or Draw", "Draw or Away", "Home or Away"]
        prices = [dc.get(k) for k in order]
        if all(p and p > 1.0 for p in prices):
            # Double Chance pairs are complementary: P(HD)+P(DA)+P(HA) == 2
            inv = np.array([1.0 / p for p in prices], float)
            p_dc = 2.0 * inv / inv.sum()
            fair_dc = np.array([fit[0] + fit[1], fit[1] + fit[2], fit[0] + fit[2]])
            out["p_dc"] = p_dc
            out["fair_dc"] = fair_dc
            out["dc_residual"] = float(np.sqrt(np.mean((fair_dc - p_dc) ** 2)))
            out["dc_margin"] = float(sum(1.0 / p for p in prices) / 2.0 - 1.0)
    out["margin_1x2"] = float(sum(1.0 / o for o in p_home_draw_away_odds) - 1.0)
    return out


def _totals_from_grid(g):
    """Total-goals pmf implied by a score grid."""
    kmax = g.shape[0] + g.shape[1] - 1
    out = np.zeros(kmax)
    for i in range(g.shape[0]):
        for j in range(g.shape[1]):
            out[i + j] += g[i, j]
    return out


def richest_snapshot(con, event_id):
    """Rows from the snapshot with the most outcomes (full ladder), latest first."""
    stamp = con.execute(
        "SELECT collected_at, COUNT(*) c FROM odds WHERE event_id=? "
        "GROUP BY collected_at ORDER BY c DESC, collected_at DESC LIMIT 1",
        (event_id,)).fetchone()
    if not stamp:
        return []
    return con.execute(
        "SELECT market_id, market_desc, outcome_desc, odds FROM odds "
        "WHERE event_id=? AND collected_at=?", (event_id, stamp[0])).fetchall()


def structure_from_rows(rows):
    """rows: list of (market_id, market_desc, outcome_desc, odds) for one event."""
    o12, ladder_rows, dc = None, [], {}
    for mid, mdesc, odesc, odds in rows:
        try:
            odds = float(odds)
        except (TypeError, ValueError):
            continue
        if odds <= 1.0:
            continue
        key = (odesc or "").strip()
        if str(mid) == "1":
            o12 = o12 or {}
            k = key.lower()
            if k in ("home", "1"):
                o12["home"] = odds
            elif k in ("draw", "x"):
                o12["draw"] = odds
            elif k in ("away", "2"):
                o12["away"] = odds
        elif str(mid) == "18":
            ladder_rows.append((odesc, odds))
        elif str(mid) == "10":
            dc[key] = odds
    if not o12 or len(o12) < 3:
        return None
    return fit_structure([o12["home"], o12["draw"], o12["away"]],
                         parse_ladder(ladder_rows), dc=dc)


if __name__ == "__main__":
    import sqlite3, os, json, sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import warehouse as W
    con = sqlite3.connect(W.DB_PATH)
    evs = [r[0] for r in con.execute(
        "SELECT event_id FROM odds GROUP BY event_id HAVING COUNT(*) > 8 LIMIT 8")]
    for eid in evs:
        rows = richest_snapshot(con, eid)
        st = structure_from_rows(rows)
        if not st:
            print(eid, "insufficient"); continue
        print(f"{eid}  mu={st['mu']:.2f} "
              f"lh={st['lambda_home']:.2f} la={st['lambda_away']:.2f} "
              f"L={st['ladder_lines']} 1x2resid={st['residual']:.4f} "
              f"dcresid={st.get('dc_residual', float('nan')):.4f}")
        print("   1X2 fit   ", np.round(st["p_1x2"], 3), " target", np.round(st["p_1x2_target"], 3),
              " O2.5", round(st["fair_ou25"], 3))
