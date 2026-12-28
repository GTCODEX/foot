"""
Running ledger + closing-line value (CLV).

Every forecast run appends its picks to reports/predictions_archive.jsonl, so we
can score *what was actually published*, not a reconstruction.  For each bet we
record:

  published price    the odds on offer when the pick was published
  closing price      the last price before kickoff (the sharpest number the book
                     posts, after all money and information has arrived)
  CLV                published/closing - 1.  Positive means we took a price that
                     the market later moved away from - the earliest reliable
                     evidence of edge, available long before P&L is conclusive
  result, P&L        flat one-unit staking, plus the fractional-Kelly stake
                     published alongside the pick

Closing fair probability comes from the same structure fit used in prediction,
so CLV is measured against a de-vigged close rather than a raw price.

Usage:  python3 src/ledger.py [--rebuild]
Writes: reports/ledger.csv, reports/ledger_summary.json
"""
from __future__ import annotations
import argparse, csv, json, os, sys, time
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import warehouse as W
import goalcurve as GC

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(HERE, "reports")
ARCHIVE = os.path.join(OUT, "predictions_archive.jsonl")
LEDGER = os.path.join(OUT, "ledger.csv")
IDX = {"Home": 0, "Draw": 1, "Away": 2}


def archive_run(rows, run_utc=None):
    """Append the current slate to the immutable publication history."""
    run_utc = run_utc or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    os.makedirs(OUT, exist_ok=True)
    seen = set()
    if os.path.exists(ARCHIVE):
        for line in open(ARCHIVE):
            try:
                r = json.loads(line)
                seen.add((r.get("run_utc"), r.get("event_id")))
            except Exception:
                pass
    n = 0
    with open(ARCHIVE, "a") as f:
        for r in rows:
            key = (run_utc, r.get("event_id"))
            if key in seen:
                continue
            f.write(json.dumps(dict(
                run_utc=run_utc, event_id=r.get("event_id"),
                kickoff_utc=r.get("kickoff_utc"), home=r.get("home"), away=r.get("away"),
                pick=r.get("pick"), pick_prob=r.get("pick_prob"), odds_pick=r.get("odds_pick"),
                blend_home=r.get("blend_home"), blend_draw=r.get("blend_draw"),
                blend_away=r.get("blend_away"), mkt_home=r.get("mkt_home"),
                mkt_draw=r.get("mkt_draw"), mkt_away=r.get("mkt_away"),
                value_tier=r.get("value_tier"), stake_pct=r.get("stake_pct"),
                edge_pick=r.get("edge_pick"), blend_over25=r.get("blend_over25"),
                odds_over25=r.get("odds_over25"), mkt_over25=r.get("mkt_over25"),
                mkt_method=r.get("mkt_method"), model_note=r.get("model_note"),
                ou_line=r.get("ou_line"), ou_side=r.get("ou_side"),
                ou_prob=r.get("ou_prob"), ou_odds=r.get("ou_odds"),
                ou_decision=r.get("ou_decision"), ou_stake_pct=r.get("ou_stake_pct"),
                ou_edge_cross=r.get("ou_edge_cross"), ou_p_cross=r.get("ou_p_cross"),
                ou_p_market=r.get("ou_p_market"),
            )) + "\n")
            n += 1
    return n


def closing_snapshot(con, event_id, kickoff_ms):
    stamp = con.execute(
        "SELECT collected_at, COUNT(*) c FROM odds WHERE event_id=? AND collected_at < ? "
        "GROUP BY collected_at ORDER BY c DESC, collected_at DESC LIMIT 1",
        (event_id, time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime((kickoff_ms or 0) / 1000.0)))
    ).fetchone()
    if not stamp:
        return [], None
    rows = con.execute(
        "SELECT market_id, market_desc, outcome_desc, odds FROM odds "
        "WHERE event_id=? AND collected_at=?", (event_id, stamp[0])).fetchall()
    return rows, stamp[0]


def build(rebuild=False):
    con = W.connect()
    if not os.path.exists(ARCHIVE):
        print("no archive yet - run predict.py first")
        return
    pubs = [json.loads(l) for l in open(ARCHIVE) if l.strip()]
    # last publication before kickoff wins (that is the final recommendation)
    best = {}
    for p in pubs:
        ko = p.get("kickoff_utc")
        if not ko or not p.get("pick"):
            continue
        if p["run_utc"] >= ko:
            continue                                  # published after kickoff
        cur = best.get(p["event_id"])
        if cur is None or p["run_utc"] > cur["run_utc"]:
            best[p["event_id"]] = p

    rows_out = []
    for eid, p in best.items():
        ev = con.execute(
            "SELECT home_score, away_score, status, kickoff_ms, tournament_name "
            "FROM events WHERE event_id=?", (eid,)).fetchone()
        if not ev:
            continue
        hs, as_, status, ko_ms, comp = ev
        final = W.is_final(status) and hs is not None and as_ is not None
        y = None
        if final:
            y = 0 if hs > as_ else (1 if hs == as_ else 2)
        close_rows, close_ts = closing_snapshot(con, eid, ko_ms)
        st = GC.structure_from_rows(close_rows) if close_rows else None
        close_fair = None
        if st:
            close_fair = st["fair_p12"]
        elif close_rows:
            o = {}
            for mid, _md, odesc, odds in close_rows:
                if str(mid) == "1":
                    k = (odesc or "").strip().lower()
                    try:
                        odds = float(odds)
                    except (TypeError, ValueError):
                        continue
                    if k in ("home", "1"):
                        o["h"] = odds
                    elif k in ("draw", "x"):
                        o["d"] = odds
                    elif k in ("away", "2"):
                        o["a"] = odds
            if len(o) == 3:
                close_fair = GC.devig_shin([o["h"], o["d"], o["a"]])
        pick = p["pick"]
        k = IDX.get(pick)
        close_price = close_fair_odds = None
        if close_fair is not None and k is not None and close_fair[k] > 0:
            close_fair_odds = float(1.0 / close_fair[k])
            # the book's actual closing price for that outcome
            for mid, _md, odesc, odds in close_rows:
                if str(mid) == "1" and (odesc or "").strip().lower() in (
                        pick.lower(), {"home": "1", "draw": "x", "away": "2"}[pick.lower()]):
                    close_price = float(odds)
        pub_price = p.get("odds_pick")
        clv = (pub_price / close_price - 1.0) if (pub_price and close_price) else None
        clv_fair = (pub_price / close_fair_odds - 1.0) if (pub_price and close_fair_odds) else None
        hit = (k == y) if (y is not None and k is not None) else None
        pnl = None
        if hit is not None and pub_price:
            pnl = (pub_price - 1.0) if hit else -1.0
        stake = p.get("stake_pct") or 0.0
        pnl_staked = (pnl * stake / 100.0) if (pnl is not None and stake) else 0.0
        # ---- totals scoring (the staking surface) --------------------------
        ou_line, ou_side = p.get("ou_line"), p.get("ou_side")
        ou_hit = ou_pnl = ou_pnl_staked = None
        if final and ou_line is not None and ou_side:
            tot = hs + as_
            if abs(ou_line - round(ou_line)) > 1e-9:      # half line: no push
                ou_hit = (tot > ou_line) if ou_side == "Over" else (tot < ou_line)
                if p.get("ou_odds"):
                    ou_pnl = (float(p["ou_odds"]) - 1.0) if ou_hit else -1.0
                    if p.get("ou_decision") == "bet" and (p.get("ou_stake_pct") or 0) > 0:
                        ou_pnl_staked = ou_pnl * float(p["ou_stake_pct"]) / 100.0
        rows_out.append(dict(
            kickoff_utc=p.get("kickoff_utc"), competition=comp, home=p.get("home"),
            away=p.get("away"), pick=pick, pick_prob=p.get("pick_prob"),
            published_price=pub_price, closing_price=close_price,
            closing_fair_odds=(round(close_fair_odds, 3) if close_fair_odds else None),
            clv=(round(clv, 4) if clv is not None else None),
            clv_vs_fair=(round(clv_fair, 4) if clv_fair is not None else None),
            score=(f"{hs}-{as_}" if final else ""), result=(["Home", "Draw", "Away"][y] if y is not None else ""),
            hit=("HIT" if hit else ("MISS" if hit is False else "")),
            pnl_1u=(round(pnl, 2) if pnl is not None else None),
            tier=p.get("value_tier"), stake_pct=stake,
            pnl_staked=(round(pnl_staked, 3) if stake else 0.0),
            edge_published=(round(p["edge_pick"], 4) if p.get("edge_pick") is not None else None),
            published_at=p.get("run_utc"),
            ou_line=ou_line, ou_side=ou_side, ou_decision=p.get("ou_decision"),
            ou_stake_pct=p.get("ou_stake_pct"), ou_odds=p.get("ou_odds"),
            ou_prob=p.get("ou_prob"), ou_edge=(round(p["ou_edge_cross"], 4) if p.get("ou_edge_cross")
                                               is not None else None),
            total_goals=((hs + as_) if final else None),
            ou_hit=("HIT" if ou_hit else ("MISS" if ou_hit is False else "")),
            ou_pnl_1u=(round(ou_pnl, 2) if ou_pnl is not None else None),
            ou_pnl_staked=(round(ou_pnl_staked, 4) if ou_pnl_staked is not None else None),
        ))
    rows_out.sort(key=lambda r: r["kickoff_utc"] or "")
    os.makedirs(OUT, exist_ok=True)
    if rows_out:
        with open(LEDGER, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows_out[0].keys()))
            w.writeheader(); w.writerows(rows_out)

    settled = [r for r in rows_out if r["hit"]]
    n = len(settled)
    hits = sum(1 for r in settled if r["hit"] == "HIT")
    pnl = sum(r["pnl_1u"] or 0 for r in settled)
    clvs = [r["clv"] for r in rows_out if r["clv"] is not None]
    bets_with_stake = [r for r in settled if (r["stake_pct"] or 0) > 0]
    summary = dict(
        generated_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        published=int(len(rows_out)), settled=int(n), hits=int(hits),
        hit_rate=(round(hits / n, 4) if n else None),
        pnl_1u=round(pnl, 2),
        roi=(round(pnl / n, 4) if n else None),
        mean_clv=(round(float(np.mean(clvs)), 4) if clvs else None),
        clv_n=len(clvs),
        beat_close_pct=(round(float(np.mean([c > 0 for c in clvs])), 3) if clvs else None),
        staked_bets=len(bets_with_stake),
        pnl_on_stakes=round(sum(r["pnl_staked"] or 0 for r in bets_with_stake), 3),
        mean_edge=(round(float(np.mean([r["edge_published"] for r in rows_out
                                        if r["edge_published"] is not None])), 4)
                   if any(r["edge_published"] is not None for r in rows_out) else None),
    )
    # ---- totals aggregates --------------------------------------------------
    ou_settled = [r for r in rows_out if r.get("ou_hit")]
    ou_bets = [r for r in ou_settled if r.get("ou_decision") == "bet"]
    ou_watch = [r for r in ou_settled if r.get("ou_decision") == "watch"]
    summary.update(
        ou_published=len([r for r in rows_out if r.get("ou_side")]),
        ou_settled=len(ou_settled),
        ou_hits=sum(1 for r in ou_settled if r["ou_hit"] == "HIT"),
        ou_hit_rate=(round(sum(1 for r in ou_settled if r["ou_hit"] == "HIT") / len(ou_settled), 4)
                     if ou_settled else None),
        ou_pnl_shadow_1u=round(sum(r["ou_pnl_1u"] or 0 for r in ou_settled), 2) if ou_settled else None,
        ou_bets=len(ou_bets),
        ou_bets_won=sum(1 for r in ou_bets if r["ou_hit"] == "HIT"),
        ou_bets_pnl_1u=round(sum(r["ou_pnl_1u"] or 0 for r in ou_bets), 2) if ou_bets else 0.0,
        ou_bets_pnl_staked=round(sum(r["ou_pnl_staked"] or 0 for r in ou_bets), 4) if ou_bets else 0.0,
        ou_watch_n=len(ou_watch),
        ou_watch_pnl_1u=round(sum(r["ou_pnl_1u"] or 0 for r in ou_watch), 2) if ou_watch else 0.0,
    )
    json.dump(summary, open(os.path.join(OUT, "ledger_summary.json"), "w"), indent=1)
    print(f"ledger: {summary['published']} published, {summary['settled']} settled, "
          f"{summary['hits']} hits ({summary['hit_rate']}), P&L {summary['pnl_1u']:+}u")
    print(f"CLV: n={summary['clv_n']} mean {summary['mean_clv']} "
          f"beat-close {summary['beat_close_pct']}")
    shadow = summary['ou_pnl_shadow_1u']
    print(f"TOTALS: {summary['ou_settled']} settled O/U calls, "
          f"{summary['ou_hits']} correct ({summary['ou_hit_rate']}), "
          f"shadow P&L {shadow if shadow is None else round(shadow,2)}u")
    print(f"        staked: {summary['ou_bets']} bets, {summary['ou_bets_won']} won, "
          f"{summary['ou_bets_pnl_staked']:+} units of bankroll | "
          f"watch list: {summary['ou_watch_n']} calls, {summary['ou_watch_pnl_1u']:+}u")
    return summary


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--rebuild", action="store_true")
    ap.parse_args()
    build()
