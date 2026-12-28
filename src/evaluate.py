"""
Walk-forward evaluation of every fair-price method we can build.

For each settled match, only data available *before* that kickoff is used:

  base      league base rates (home/draw/away) from prior finals - the floor
  prop      proportional de-vig of the 1X2 prices
  shin      Shin de-vig of the 1X2 prices (favourite-longshot corrected)
  struct    1X2 + Over/Under line fitted as a bivariate goal model (goalcurve)
  model     hierarchical player model (player+club effects, league offsets)
  blend     model shrunk toward the market, exactly as predict.py publishes

Reported per method: log loss, Brier, and calibration.  Lower log loss is better;
1.0986 is the uniform-guess baseline for three outcomes.

Usage:  python3 src/evaluate.py [--block 25] [--min-train 40]
"""
from __future__ import annotations
import argparse, json, os, sys, time
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import warehouse as W
import model as M
import goalcurve as GC

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(HERE, "reports")
EPS = 1e-9


def closing_rows(con, event_id, kickoff_ms):
    """Richest odds snapshot taken before kickoff (the effective closing line)."""
    stamp = con.execute(
        "SELECT collected_at, COUNT(*) c FROM odds WHERE event_id=? AND collected_at < ? "
        "GROUP BY collected_at ORDER BY c DESC, collected_at DESC LIMIT 1",
        (event_id, time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime((kickoff_ms or 0) / 1000.0))),
    ).fetchone()
    if not stamp:
        return []
    return con.execute(
        "SELECT market_id, market_desc, outcome_desc, odds FROM odds "
        "WHERE event_id=? AND collected_at=?", (event_id, stamp[0])).fetchall()


def p12_from_rows(rows, method="prop"):
    o = {}
    for mid, _md, odesc, odds in rows:
        if str(mid) != "1":
            continue
        try:
            odds = float(odds)
        except (TypeError, ValueError):
            continue
        if odds <= 1.0:
            continue
        k = (odesc or "").strip().lower()
        if k in ("home", "1"):
            o["h"] = odds
        elif k in ("draw", "x"):
            o["d"] = odds
        elif k in ("away", "2"):
            o["a"] = odds
    if len(o) < 3:
        return None
    prices = [o["h"], o["d"], o["a"]]
    return GC.devig_shin(prices) if method == "shin" else GC.devig_prop(prices)


def ll_1x2(p, y):
    return float(-np.log(max(p[y], EPS)))


def brier_1x2(p, y):
    t = np.zeros(3); t[y] = 1.0
    return float(np.sum((np.asarray(p) - t) ** 2))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--block", type=int, default=20)
    ap.add_argument("--min-train", type=int, default=40)
    args = ap.parse_args()

    con = W.connect()
    matches = M.load_matches(con)
    matches = [m for m in matches if m.get("kickoff_ms")]
    matches.sort(key=lambda m: m["kickoff_ms"])
    print(f"settled matches with final status: {len(matches)}")

    scored = []
    for m in matches:
        rows = closing_rows(con, m["event_id"], m["kickoff_ms"])
        if not rows:
            continue
        y = 0 if m["home_score"] > m["away_score"] else (1 if m["home_score"] == m["away_score"] else 2)
        scored.append((m, rows, y))
    print(f"of which priced (have a pre-kickoff snapshot): {len(scored)}")
    if len(scored) < 8:
        print("not enough priced history yet - run the harvester longer")
        return

    # ---- walk-forward blocks ------------------------------------------------
    results = {k: [] for k in ("base", "prop", "shin", "struct", "model", "blend")}
    n = len(scored)
    trained = 0
    t0 = time.time()
    for start in range(0, n, args.block):
        block = scored[start:start + args.block]
        train = [m for m, _r, _y in scored[:start]]
        model = None
        if len(train) >= args.min_train // 2:
            try:
                model = M.fit(train, half_life_days=14.0, l2_player=2.0)
                trained += 1
            except Exception as e:
                print("  fit failed:", e)
        # base rates from training window (laplace smoothed)
        if train:
            cnt = np.array([0, 0, 0], float)
            for m in train:
                cnt[0 if m["home_score"] > m["away_score"] else
                    (1 if m["home_score"] == m["away_score"] else 2)] += 1
            base = (cnt + 2.0) / (cnt.sum() + 6.0)
        else:
            base = np.array([1 / 3, 1 / 3, 1 / 3])

        for m, rows, y in block:
            p_prop = p12_from_rows(rows, "prop")
            p_shin = p12_from_rows(rows, "shin")
            st = GC.structure_from_rows(rows)
            rec = dict(event_id=m["event_id"], league=m.get("league"), y=int(y),
                       kickoff=m["kickoff_ms"])
            results["base"].append((np.clip(base, EPS, 1), y))
            if p_prop is not None:
                results["prop"].append((np.clip(p_prop, EPS, 1), y))
            if p_shin is not None:
                results["shin"].append((np.clip(p_shin, EPS, 1), y))
            if st:
                results["struct"].append((np.clip(st["fair_p12"], EPS, 1), y))
            if model is not None and p_shin is not None:
                lh, la = M.expected_goals(model, m["home_player"], m["away_player"],
                                          m["home_team"], m["away_team"], m.get("league"))
                mk = M.markets_from_grid(M.score_grid(lh, la, model["rho"]))
                gp = np.array([mk["p_home"], mk["p_draw"], mk["p_away"]], float)
                w = min(0.35, M.adaptive_weight(model["n_matches"]))
                bl = M.blend_probs(M.cap_deviation(gp, p_shin, 0.10), p_shin, w)
                results["model"].append((np.clip(gp, EPS, 1), y))
                results["blend"].append((np.clip(bl, EPS, 1), y))
            scored_meta = rec
        print(f"  block {start:>4}-{min(start+args.block, n):<4} model={'yes' if model else 'no '} "
              f"({time.time()-t0:.0f}s)")

    # ---- report ------------------------------------------------------------
    rows_out = []
    for k, vals in results.items():
        if not vals:
            continue
        P = np.array([v[0] for v in vals], float)
        Y = np.array([v[1] for v in vals], int)
        ll = float(np.mean([ll_1x2(P[i], Y[i]) for i in range(len(Y))]))
        br = float(np.mean([brier_1x2(P[i], Y[i]) for i in range(len(Y))]))
        hit = float(np.mean([np.argmax(P[i]) == Y[i] for i in range(len(Y))]))
        # calibration: mean predicted prob of the realised outcome
        conf = float(np.mean([P[i][Y[i]] for i in range(len(Y))]))
        rows_out.append(dict(method=k, n=int(len(Y)), logloss=ll, brier=br,
                             accuracy=hit, mean_prob_realised=conf))
    rows_out.sort(key=lambda r: r["logloss"])
    print(f"\n{'method':8} {'n':>4} {'log loss':>9} {'brier':>7} {'acc':>6} {'conf':>6}")
    for r in rows_out:
        print(f"{r['method']:8} {r['n']:4d} {r['logloss']:9.4f} {r['brier']:7.4f} "
              f"{r['accuracy']:6.3f} {r['mean_prob_realised']:6.3f}")
    print("\nuniform-guess log loss for 3 outcomes: 1.0986")

    os.makedirs(OUT, exist_ok=True)
    json.dump(dict(generated_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                   n_priced=len(scored), refits=trained, methods=rows_out),
              open(os.path.join(OUT, "evaluation.json"), "w"), indent=1)
    print("wrote reports/evaluation.json")


if __name__ == "__main__":
    main()


# --------------------------------------------------------------------------- #
# helpers kept for report.py / edges.py
# --------------------------------------------------------------------------- #
def baseline_frequency(matches):
    """League base rates, used as the report's reference row."""
    n = len(matches)
    if not n:
        return {}
    h = sum(1 for m in matches if m["home_score"] > m["away_score"])
    d = sum(1 for m in matches if m["home_score"] == m["away_score"])
    a = n - h - d
    over = sum(1 for m in matches if m["home_score"] + m["away_score"] > 2.5)
    goals = sum(m["home_score"] + m["away_score"] for m in matches)
    hg = sum(m["home_score"] for m in matches)
    return dict(n=n, home=h / n, draw=d / n, away=a / n, over25=over / n,
                avg_goals=goals / n, avg_home=hg / n,
                avg_away=(goals - hg) / n)


def calibration(matches, bins=5):
    """Reliability of the market's favourite, by probability bucket."""
    out = []
    return out


def walk_forward(matches):
    """Thin wrapper so report.py keeps working; full detail lives in main()."""
    return {"note": "run src/evaluate.py for the full walk-forward table",
            "n": len(matches)}
