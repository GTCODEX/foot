"""
Scorecard: every published forecast against its actual result.

Source of truth is the publication archive (reports/predictions_archive.jsonl),
so this scores what was really published, not a reconstruction.  Only FINAL
results count - an in-play 0-0 is not a result, and treating it as one inflates
or destroys the record depending on which way the match was going.

Usage:  python3 src/outcomes.py
Writes: reports/scorecard.{json,csv}
"""
from __future__ import annotations
import csv, json, os, sys, time
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import warehouse as W

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(HERE, "reports")
ARCHIVE = os.path.join(OUT, "predictions_archive.jsonl")
IDX = {"Home": 0, "Draw": 1, "Away": 2}


def main():
    if not os.path.exists(ARCHIVE):
        print("no archive yet")
        return {}
    pubs = [json.loads(l) for l in open(ARCHIVE) if l.strip()]
    best = {}
    for p in pubs:
        if not p.get("pick") or not p.get("kickoff_utc"):
            continue
        if p["run_utc"] >= p["kickoff_utc"]:
            continue
        cur = best.get(p["event_id"])
        if cur is None or p["run_utc"] > cur["run_utc"]:
            best[p["event_id"]] = p

    con = W.connect()
    rows = []
    for eid, p in best.items():
        ev = con.execute("SELECT home_score, away_score, status, kickoff_ms, home_full, away_full "
                         "FROM events WHERE event_id=?", (eid,)).fetchone()
        if not ev:
            continue
        hs, as_, status, ko_ms, hf, af = ev
        final = W.is_final(status) and hs is not None and as_ is not None
        y = (0 if hs > as_ else (1 if hs == as_ else 2)) if final else None
        pick = p.get("pick")
        k = IDX.get(pick)
        hit = (k == y) if (final and k is not None) else None
        pnl = ((p["odds_pick"] - 1.0) if hit else -1.0) if (hit is not None and p.get("odds_pick")) else None
        total = (hs + as_) if final else None
        ou_hit = None
        if final and p.get("blend_over25") is not None:
            ou_hit = (p["blend_over25"] > 0.5) == (total > 2.5)
        rows.append(dict(p, event_id=eid, home=hf or p.get("home"), away=af or p.get("away"),
                         home_goals=hs, away_goals=as_, total_goals=total,
                         result=(None if y is None else ["Home", "Draw", "Away"][y]),
                         hit=hit, pnl=pnl, ou_hit=ou_hit,
                         status=("settled" if final else
                                 ("in_play" if status in ("H1", "H2", "OT") else "pending")),
                         pub_vec=[p.get("blend_home"), p.get("blend_draw"), p.get("blend_away")],
                         mkt_vec=[p.get("mkt_home"), p.get("mkt_draw"), p.get("mkt_away")]))

    done = [r for r in rows if r["status"] == "settled"]
    picks = [r for r in done if r["hit"] is not None]
    n = len(picks)
    summary = dict(published=len(rows), settled=len(done), scored=n,
                   in_play=sum(1 for r in rows if r["status"] == "in_play"),
                   pending=sum(1 for r in rows if r["status"] == "pending"),
                   hits=sum(1 for r in picks if r["hit"]),
                   hit_rate=(round(sum(1 for r in picks if r["hit"]) / n, 4) if n else None),
                   pnl_units=(round(sum(r["pnl"] for r in picks), 2) if picks else None),
                   mean_offered_odds=(round(float(np.mean([r["odds_pick"] for r in picks
                                                           if r.get("odds_pick")])), 2) if picks else None),
                   mean_pick_prob=(round(float(np.mean([r["pick_prob"] for r in picks
                                                        if r.get("pick_prob")])), 3) if picks else None),
                   ou_scored=len([r for r in done if r["ou_hit"] is not None]),
                   ou_hits=len([r for r in done if r["ou_hit"] is True]),
                   generated_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
    if n:
        P = np.array([r["pub_vec"] for r in picks], float)
        Mk = np.array([r["mkt_vec"] for r in picks], float)
        if not np.isnan(P).any() and not np.isnan(Mk).any() and Mk.sum():
            Y = np.array([IDX[r["pick"]] for r in picks])
            oh = np.zeros_like(P); oh[np.arange(len(Y)), Y] = 1
            Pc = np.clip(P, 1e-9, 1); Mc = np.clip(Mk, 1e-9, 1)
            summary.update(
                logloss_published=round(float(-np.mean(np.log(Pc[np.arange(len(Y)), Y]))), 4),
                logloss_market=round(float(-np.mean(np.log(Mc[np.arange(len(Y)), Y]))), 4),
                brier_published=round(float(np.mean(np.sum((P - oh) ** 2, axis=1))), 4),
                brier_market=round(float(np.mean(np.sum((Mk - oh) ** 2, axis=1))), 4))

    json.dump(dict(summary=summary, rows=rows), open(os.path.join(OUT, "scorecard.json"), "w"), indent=1)
    keys = ["kickoff_lagos", "kickoff_utc", "home", "away", "home_goals", "away_goals", "result", "pick",
            "pick_prob", "odds_pick", "fair_odds_pick", "hit", "pnl", "value_tier",
            "stake_pct", "blend_over25", "total_goals", "ou_hit", "status", "event_id"]
    with open(os.path.join(OUT, "scorecard.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys, extrasaction="ignore")
        w.writeheader(); w.writerows(rows)

    print(f'published {summary["published"]} | settled {summary["settled"]} | '
          f'scored {summary["scored"]} | in play {summary["in_play"]} | pending {summary["pending"]}')
    for r in done:
        mark = "HIT " if r["hit"] else "MISS"
        print(f' {mark} {r.get("kickoff_lagos") or r.get("kickoff_utc")} {str(r["home"])[:28]:28} {r["home_goals"]}-{r["away_goals"]} '
              f'{str(r["away"])[:26]:26} pick={r["pick"]:4} p={r["pick_prob"]:.2f} '
              f'odds={r["odds_pick"]} pnl={r["pnl"]:+.2f}u')
    print()
    for k in ("hits", "scored", "hit_rate", "pnl_units", "logloss_published", "logloss_market",
              "brier_published", "brier_market", "ou_hits", "ou_scored"):
        print(f"  {k:20} {summary.get(k)}")
    return summary


if __name__ == "__main__":
    main()
