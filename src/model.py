"""
Goal-based forecasting model for GT Leagues (eFootball, 2 x 6 min).

Structure
---------
    lambda_home = exp(mu + home_adv + att[player_h] + att_team[team_h]
                                  - def[player_a] - def_team[team_a])
    lambda_away = exp(mu + att[player_a] + att_team[team_a]
                          - def[player_h] - def_team[team_h])

* Player (nickname) effects are the primary signal: in GT Leagues the *player*
  behind the controller drives results far more than the club badge (squads are
  normalised to a common rating).
* Club effects are included but heavily ridge-penalised (diagnostic only).
* Dixon-Coles low-score correction (rho) fixes the known Poisson bias at 0-0,
  1-0, 0-1, 1-1 for short-format matches.
* Exponential time decay (half-life in days) so recent form dominates while the
  multiverse of a 24/7 league keeps the sample usable.

Everything is fit by penalised maximum likelihood (L-BFGS-B) with closed-form
gradients approximated numerically by scipy -> fine for a few hundred params.
"""
from __future__ import annotations
import numpy as np
from scipy.optimize import minimize
from scipy.stats import poisson

MAX_GOALS = 12


# --------------------------------------------------------------------------- #
# data prep
# --------------------------------------------------------------------------- #
def load_matches(con, min_kickoff_ms=None):
    q = ("SELECT event_id, kickoff_ms, home_player, away_player, home_team, away_team,"
         " home_score, away_score, cancelled, tournament_name FROM events "
         "WHERE home_score IS NOT NULL AND away_score IS NOT NULL AND cancelled=0 "
         "AND status IN ('Ended','Retired','Awarded','After Extra Time','After Penalties')")
    args = ()
    if min_kickoff_ms:
        q += " AND kickoff_ms >= ?"
        args = (min_kickoff_ms,)
    q += " ORDER BY kickoff_ms"
    rows = con.execute(q, args).fetchall()
    cols = ["event_id", "kickoff_ms", "home_player", "away_player", "home_team",
            "away_team", "home_score", "away_score", "cancelled", "league"]
    out = []
    for r in rows:
        d = dict(zip(cols, r))
        if not d["home_player"] or not d["away_player"]:
            continue
        out.append(d)
    return out


class Encoder:
    """Maps player nicks / club names to parameter indices."""

    def __init__(self, matches):
        self.players = sorted({m["home_player"] for m in matches} |
                              {m["away_player"] for m in matches})
        self.teams = sorted({m["home_team"] for m in matches if m["home_team"]} |
                            {m["away_team"] for m in matches if m["away_team"]})
        self.leagues = sorted({(m.get("league") or "GT Leagues") for m in matches})
        self.pi = {p: i for i, p in enumerate(self.players)}
        self.ti = {t: i for i, t in enumerate(self.teams)}
        self.li = {l: i for i, l in enumerate(self.leagues)}
        self.np_, self.nt, self.nl = len(self.players), len(self.teams), len(self.leagues)
        # params: mu, home_adv, rho, att_pl, def_pl, att_tm, def_tm, mu_league, ha_league
        self.n_params = 3 + 2 * self.np_ + 2 * self.nt + 2 * self.nl


def _unpack(theta, enc):
    i = 0
    mu, home_adv, rho = theta[0], theta[1], theta[2]
    i = 3
    att_p = theta[i:i + enc.np_]; i += enc.np_
    def_p = theta[i:i + enc.np_]; i += enc.np_
    att_t = theta[i:i + enc.nt]; i += enc.nt
    def_t = theta[i:i + enc.nt]; i += enc.nt
    mu_l = theta[i:i + enc.nl]; i += enc.nl
    ha_l = theta[i:i + enc.nl]
    return mu, home_adv, rho, att_p, def_p, att_t, def_t, mu_l, ha_l


def _dc_tau(x, y, lh, la, rho):
    """Dixon-Coles correction factor for the four low-score cells."""
    tau = np.ones_like(lh, dtype=float)
    m00 = (x == 0) & (y == 0)
    m10 = (x == 1) & (y == 0)
    m01 = (x == 0) & (y == 1)
    m11 = (x == 1) & (y == 1)
    tau[m00] = 1.0 - lh[m00] * la[m00] * rho
    tau[m10] = 1.0 + la[m10] * rho
    tau[m01] = 1.0 + lh[m01] * rho
    tau[m11] = 1.0 - rho
    return np.clip(tau, 1e-6, None)


def fit(matches, enc=None, half_life_days=10.0, l2_player=1.0, l2_team=6.0,
        reference_ms=None, fit_rho=True, l2_league=8.0):
    """Penalised MLE. Returns dict with encoder + parameters."""
    enc = enc or Encoder(matches)
    n = len(matches)
    if n == 0:
        raise ValueError("no matches to fit")
    hp = np.array([enc.pi[m["home_player"]] for m in matches])
    ap = np.array([enc.pi[m["away_player"]] for m in matches])
    ht = np.array([enc.ti.get(m["home_team"], 0) for m in matches])
    at = np.array([enc.ti.get(m["away_team"], 0) for m in matches])
    lg = np.array([enc.li[(m.get("league") or "GT Leagues")] for m in matches])
    x = np.array([m["home_score"] for m in matches], dtype=float)
    y = np.array([m["away_score"] for m in matches], dtype=float)
    ko = np.array([m["kickoff_ms"] for m in matches], dtype=float)
    ref = reference_ms if reference_ms is not None else ko.max()
    age_days = (ref - ko) / 86400000.0
    w = 0.5 ** (age_days / half_life_days)          # time-decay weights
    w = w / w.mean()

    def negll(theta):
        mu, ha, rho, att_p, def_p, att_t, def_t, mu_l, ha_l = _unpack(theta, enc)
        lh = np.exp(mu + mu_l[lg] + ha + ha_l[lg] + att_p[hp] + att_t[ht] - def_p[ap] - def_t[at])
        la = np.exp(mu + mu_l[lg] + att_p[ap] + att_t[at] - def_p[hp] - def_t[ht])
        lh = np.clip(lh, 1e-3, 40); la = np.clip(la, 1e-3, 40)
        tau = _dc_tau(x, y, lh, la, rho)
        ll = (np.log(tau) + poisson.logpmf(x, lh) + poisson.logpmf(y, la))
        pen = (l2_player * (np.sum(att_p ** 2) + np.sum(def_p ** 2)) +
               l2_team * (np.sum(att_t ** 2) + np.sum(def_t ** 2)) +
               l2_league * (np.sum(mu_l ** 2) + np.sum(ha_l ** 2)) +
               50.0 * rho ** 2)
        return -(np.sum(w * ll) - pen)

    x0 = np.zeros(enc.n_params)
    x0[0] = np.log(max(0.2, (x.mean() + y.mean()) / 2))
    x0[1] = np.log(1.1)
    bounds = [(None, None), (None, None), (-0.35, 0.35)]
    bounds += [(-3, 3)] * (2 * enc.np_)
    bounds += [(-3, 3)] * (2 * enc.nt)
    bounds += [(-1.5, 1.5)] * (2 * enc.nl)
    if not fit_rho:
        bounds[2] = (0.0, 0.0)
    res = minimize(negll, x0, method="L-BFGS-B", bounds=bounds,
                   options=dict(maxiter=2000, maxfun=200000, ftol=1e-10))
    mu, ha, rho, att_p, def_p, att_t, def_t, mu_l, ha_l = _unpack(res.x, enc)
    return dict(encoder=enc, mu=mu, home_adv=ha, rho=rho,
                att_player=att_p, def_player=def_p,
                att_team=att_t, def_team=def_t,
                mu_league=mu_l, ha_league=ha_l,
                n_matches=n, converged=bool(res.success), nit=int(res.nit),
                fitted_utc=__import__("time").strftime("%Y-%m-%dT%H:%M:%SZ",
                                                       __import__("time").gmtime()))


# --------------------------------------------------------------------------- #
# prediction
# --------------------------------------------------------------------------- #
def expected_goals(model, home_player, away_player, home_team=None, away_team=None,
                   league=None):
    enc = model["encoder"]
    hp = enc.pi.get(home_player); ap = enc.pi.get(away_player)
    ht = enc.ti.get(home_team); at = enc.ti.get(away_team)
    zero = np.zeros(1)
    a_h = model["att_player"][hp] if hp is not None else -0.25
    d_h = model["def_player"][hp] if hp is not None else -0.25
    a_a = model["att_player"][ap] if ap is not None else -0.25
    d_a = model["def_player"][ap] if ap is not None else -0.25
    t_ah = model["att_team"][ht] if ht is not None else 0.0
    t_dh = model["def_team"][ht] if ht is not None else 0.0
    t_aa = model["att_team"][at] if at is not None else 0.0
    t_da = model["def_team"][at] if at is not None else 0.0
    ml = ha_l = 0.0
    if league is not None:
        li = enc.li.get(league)
        if li is not None and "mu_league" in model:
            ml = float(model["mu_league"][li])
            ha_l = float(model["ha_league"][li]) if "ha_league" in model else 0.0
    lh = np.exp(model["mu"] + ml + model["home_adv"] + ha_l + a_h + t_ah - d_a - t_da)
    la = np.exp(model["mu"] + ml + a_a + t_aa - d_h - t_dh)
    return float(np.clip(lh, 0.05, 40)), float(np.clip(la, 0.05, 40))


def score_grid(lh, la, rho=0.0, max_goals=MAX_GOALS):
    g = np.arange(max_goals + 1)
    px = poisson.pmf(g, lh); py = poisson.pmf(g, la)
    grid = np.outer(px, py)
    for i, j in ((0, 0), (1, 0), (0, 1), (1, 1)):
        if i <= max_goals and j <= max_goals:
            f = {(0, 0): 1 - lh * la * rho, (1, 0): 1 + la * rho,
                 (0, 1): 1 + lh * rho, (1, 1): 1 - rho}[(i, j)]
            grid[i, j] *= max(f, 1e-6)
    return grid / grid.sum()


def markets_from_grid(grid):
    """All SportyBet-relevant markets derived from one score matrix."""
    n = grid.shape[0]
    idx = np.arange(n)
    H = np.sum(np.tril(grid, -1))     # home win
    D = float(np.trace(grid))
    A = np.sum(np.triu(grid, 1))
    tot = idx[:, None] + idx[None, :]
    out = {
        "p_home": float(H), "p_draw": float(D), "p_away": float(A),
        "p_dc_1x": float(H + D), "p_dc_12": float(H + A), "p_dc_x2": float(D + A),
        "p_btts_yes": float(1.0 - grid[0, :].sum() - grid[:, 0].sum() + grid[0, 0]),
    }
    for line in (1.5, 2.5, 3.5, 4.5, 5.5):
        tag = str(line).replace(".", "")          # 2.5 -> "25"
        out[f"p_over_{tag}"] = float(grid[tot > line].sum())
        out[f"p_under_{tag}"] = float(grid[tot < line].sum())
    flat = [(grid[i, j], i, j) for i in range(n) for j in range(n)]
    flat.sort(reverse=True)
    out["top_scores"] = [(f"{i}-{j}", float(p)) for p, i, j in flat[:6]]
    out["exp_goals"] = float((grid * tot).sum())
    return out


def predict(model, home_player, away_player, home_team=None, away_team=None):
    lh, la = expected_goals(model, home_player, away_player, home_team, away_team)
    grid = score_grid(lh, la, model.get("rho", 0.0))
    m = markets_from_grid(grid)
    m["lambda_home"], m["lambda_away"] = lh, la
    return m


# --------------------------------------------------------------------------- #
# blending with the market
# --------------------------------------------------------------------------- #
def adaptive_weight(n_matches, cap=0.35, floor=0.05, full_trust_at=800):
    """How much to trust the goal model over the market, given corpus size.

    A player-effect model fitted on a few dozen matches is noise-dominated; the
    weight ramps from `floor` at ~0 matches to `cap` once the corpus is large
    (>= full_trust_at results). This is shrinkage, not tuning.
    """
    return float(min(cap, max(floor, cap * n_matches / full_trust_at)))


def cap_deviation(p, p_market, max_dev=0.10, eps=1e-6):
    """Keep a blend within max_dev probability of the market on each outcome."""
    p = np.asarray(p, float); p_market = np.asarray(p_market, float)
    lo = np.clip(p_market - max_dev, eps, 1); hi = np.clip(p_market + max_dev, eps, 1)
    q = np.clip(p, lo, hi)
    return q / q.sum()


def blend_probs(p_model, p_market, weight_model=0.35, eps=1e-6):
    """Log-linear pooling: weights are fitted out-of-sample in evaluate.py."""
    p_model = np.clip(np.asarray(p_model, float), eps, 1)
    p_market = np.clip(np.asarray(p_market, float), eps, 1)
    p = np.exp(weight_model * np.log(p_model) + (1 - weight_model) * np.log(p_market))
    return p / p.sum()


def devig(odds):
    """Multiplicative (proportional) de-vig."""
    inv = np.array([1.0 / o for o in odds], float)
    return inv / inv.sum()
