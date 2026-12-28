"""
Walk-forward test of the totals surface.

For every settled match that had a pre-kickoff Over/Under line we compare, using
only data from before that kickoff:

    market     the de-vigged line (the book's own view)
    poisson    the player model's total goals priced with a plain Poisson law
    nb         the same mean, Negative Binomial with a fitted dispersion
    blend      model and market combined 35/65 with a 12pp deviation cap,
               which is exactly what predict.py would publish
    always_o   the base rate of Over on this competition (the floor to beat)

Reported: log loss and accuracy on the direction, plus flat 1-unit P&L at the
offered price for the side each method would have taken (only when it shows a
positive edge).  Integer lines are excluded because they can push and refund.

Usage:  python3 src/ou_eval.py [--block 20]
Writes: reports/ou_evaluation.json
"""
from __future__ import annotations
import argparse, json, math, os, sys, time
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import warehouse as W
import model as M
import totals as T
import goalcurve as GC

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(HERE, "reports")
EPS = 1e-9


def load_cases(con):
    """Settled matches that had an Over/Under line priced before kickoff."""
    rows = con.execute(
        "SELECT event_id, kickoff_ms, home_player, away_player, home_team, away_team, "
        "home_score, away_score, tournament_name FROM events "
        "WHERE status='Ended' AND cancelled=0 AND home_score IS NOT NULL "
        "AND home_player IS NOT NULL ORDER BY kickoff_ms").fetchall()
    out = []
    for r in rows:
        eid, ko, hp, ap, ht, at, hs, as_, comp = r
        mkt = T.market_ou(con, eid, ko)
        if not mkt:
            continue
        out.append(dict(event_id=eid, kickoff_ms=ko, home_player=hp, away_player=ap,
                        home_team=ht, away_team=at, home_score=hs, away_score=as_,
                        league=comp, mkt=mkt, total=hs + as_))
    return out


def ll(p, y):
    return float(-math.log(max(p if y else 1 - p, EPS)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--block", type=int, default=15)
    ap.add_argument("--min-train", type=int, default=12)
    a = ap.parse_args()

    con = W.connect()
    cases = load_cases(con)
    # the same per-competition prior that production uses
    comp_prior = {}
    for comp, avg, n in con.execute(
            "SELECT COALESCE(tournament_name,'?'), AVG(home_score+away_score), COUNT(*) "
            "FROM events WHERE status='Ended' AND home_score IS NOT NULL GROUP BY 1"):
        if avg and (n or 0) >= 3:
            comp_prior[comp] = float(avg)
    for comp, malline in con.execute(
            "SELECT COALESCE(e.tournament_name,'?'), "
            "AVG(CAST(substr(o.outcome_desc, 6) AS REAL)) FROM odds o JOIN events e USING(event_id) "
            "WHERE o.market_id='18' AND o.outcome_desc LIKE 'Over%' GROUP BY 1"):
        if comp not in comp_prior and malline:
            comp_prior[comp] = float(malline) + 0.5
    print(f"settled matches with a pre-kickoff O/U line: {len(cases)}")
    if len(cases) < 6:
        print("not enough priced totals yet")
        return
    comps = {}
    for c in cases:
        comps[c["league"]] = comps.get(c["league"], 0) + 1
    print("by competition:", comps)

    res = {k: [] for k in ("market", "cross", "poisson", "nb", "blend", "always_o")}
    calib = None
    n_fit = 0
    for start in range(0, len(cases), a.block):
        block = cases[start:start + a.block]
        train = cases[:start]
        model = None
        if len(train) >= a.min_train:
            matches = M.load_matches(con)
            cut = train[-1]["kickoff_ms"]
            matches = [m for m in matches if m["kickoff_ms"] < cut]
            if len(matches) >= a.min_train:
                try:
                    model = M.fit(matches, half_life_days=14.0, l2_player=2.0)
                    n_fit += 1
                    pairs = []
                    for t in train:
                        if model["encoder"].pi.get(t["home_player"]) is None:
                            continue
                        lh, la = M.expected_goals(model, t["home_player"], t["away_player"],
                                                  t["home_team"], t["away_team"], t["league"])
                        pairs.append((lh + la, t["total"]))
                    calib = T.fit_calibration(pairs)
                except Exception as e:
                    print("  fit failed:", e)

        for c in block:
            line = c["mkt"]["line"]
            y = c["total"] > line
            if not c["mkt"]["half_line"]:
                continue                      # pushes distort everything; skip
            # cross-market: price the line off the book's own 1X2 (no fitting,
            # no look-ahead - it only uses prices posted before kickoff)
            try:
                snap = con.execute(
                    "SELECT market_id, market_desc, outcome_desc, odds FROM odds "
                    "WHERE event_id=? AND collected_at=?",
                    (c["event_id"], c["mkt"]["collected_at"])).fetchall()
                cons = T.consistency(snap, mu_prior=comp_prior.get(c["league"], 4.2))
                ed = T.edge_vs_line(cons, c["mkt"]) if cons else None
                if ed:
                    res["cross"].append((ed["p_over_1x2"], y, c))
            except Exception:
                pass
            pm = c["mkt"]["p_over"]
            res["market"].append((pm, y, c))
            over_rate = np.mean([1.0 if t["total"] > line else 0.0 for t in cases]) if cases else 0.5
            res["always_o"].append((float(over_rate), y, c))
            if model is None or model["encoder"].pi.get(c["home_player"]) is None:
                continue
            try:
                lh, la = M.expected_goals(model, c["home_player"], c["away_player"],
                                          c["home_team"], c["away_team"], c["league"])
            except Exception:
                continue
            scale = (calib or {}).get("scale", 1.0)
            phi = (calib or {}).get("phi", 0.25)
            mean = (lh + la) * scale
            p_pois = T.p_over(mean, 0.0, line)
            p_nb = T.p_over(mean, phi, line)
            res["poisson"].append((p_pois, y, c))
            res["nb"].append((p_nb, y, c))
            w = min(0.35, M.adaptive_weight(model["n_matches"]))
            p_bl = w * p_nb + (1 - w) * pm
            p_bl = min(max(p_bl, pm - 0.12), pm + 0.12)
            res["blend"].append((float(p_bl), y, c))
        print(f"  block {start:>3}-{min(start+a.block, len(cases)):<3} "
              f"model={'yes' if model else 'no '} n_fit={n_fit}")

    rows = []
    for k, vals in res.items():
        if not vals:
            continue
        P = np.array([v[0] for v in vals], float)
        Y = np.array([1.0 if v[1] else 0.0 for v in vals])
        loss = float(np.mean([ll(P[i], Y[i] > 0.5) for i in range(len(Y))]))
        acc = float(np.mean((P > 0.5) == (Y > 0.5)))
        # flat 1u at the offered price on the side the method prefers, only if +EV
        pnl, nbet, correct = 0.0, 0, 0
        for p, yy, c in vals:
            mkt = c["mkt"]
            over = p >= 0.5
            odds = mkt["over_odds"] if over else mkt["under_odds"]
            prob = p if over else 1 - p
            if prob * odds - 1.0 <= 0:
                continue
            nbet += 1
            win = (yy > 0.5) == over
            correct += int(win)
            pnl += (odds - 1.0) if win else -1.0
        rows.append(dict(method=k, n=len(vals), logloss=round(loss, 4), accuracy=round(acc, 4),
                         bets=nbet, wins=correct,
                         pnl_1u=round(pnl, 2),
                         roi=(round(pnl / nbet, 4) if nbet else None)))
    rows.sort(key=lambda r: r["logloss"])
    print(f"\n{'method':9} {'n':>4} {'log loss':>9} {'acc':>6} {'bets':>5} {'wins':>5} {'P&L':>7} {'ROI':>7}")
    for r in rows:
        print(f"{r['method']:9} {r['n']:4d} {r['logloss']:9.4f} {r['accuracy']:6.3f} "
              f"{r['bets']:5d} {r['wins']:5d} {r['pnl_1u']:7.2f} {str(r['roi']):>7}")
    print("\ncalibration:", {k: (round(v, 3) if isinstance(v, float) else v)
                             for k, v in (calib or {}).items()})
    # per-competition track record: what predict.py gates staking on
    by_comp = {}
    for k in ("cross", "market"):
        for p_, yy, c in res.get(k, []):
            comp = c["league"] or "?"
            d = by_comp.setdefault(comp, dict(n=0, hits=0, bets=0, wins=0, pnl=0.0))
            correct = (p_ >= 0.5) == (yy > 0.5)
            if k == "cross":
                d["n"] += 1
                d["hits"] += int(correct)
                mkt = c["mkt"]
                over = p_ >= 0.5
                odds = mkt["over_odds"] if over else mkt["under_odds"]
                prob = p_ if over else 1 - p_
                if prob * odds - 1.0 > 0:
                    d["bets"] += 1
                    d["wins"] += int((yy > 0.5) == over)
                    d["pnl"] += (odds - 1.0) if ((yy > 0.5) == over) else -1.0
    for comp, d in by_comp.items():
        d["pnl"] = round(d["pnl"], 2)
        d["hit_rate"] = round(d["hits"] / d["n"], 3) if d["n"] else None
        d["roi"] = round(d["pnl"] / d["bets"], 3) if d["bets"] else None
    print("\nper-competition track record (cross method):")
    for comp, d in sorted(by_comp.items(), key=lambda x: -x[1]["n"]):
        print(f"  {comp[:34]:36} n={d['n']:3d} hits={d['hits']:3d} bets={d['bets']:3d} "
              f"wins={d['wins']:3d} pnl={d['pnl']:+6.2f}")

    json.dump(dict(generated_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                   n_cases=len(cases), refits=n_fit, calibration=calib, methods=rows,
                   by_competition=by_comp),
              open(os.path.join(OUT, "ou_evaluation.json"), "w"), indent=1)
    print("wrote reports/ou_evaluation.json")


if __name__ == "__main__":
    main()
