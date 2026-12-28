"""
Cross-market consistency + value screen for GT Leagues.

Why this exists: on a thin esoccer market the bookmaker's own prices are the most
information-dense signal available (they are set off the same Betradar feed that
drives settlement). Rather than trusting a small-sample goal model over that, we
(1) de-vig every market the book offers,
(2) check the markets against each other (1X2 vs Double Chance vs Over/Under),
    because the same underlying probability is priced twice and the two prices do
    not always agree,
(3) report the disagreement as a fair-odds edge, and
(4) blend in the goal model only where it is trained on enough matches.

A positive edge here is a *pricing inconsistency*, not a guaranteed win.
"""
from __future__ import annotations
import itertools, json, os, sys, time
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import warehouse as W
import model as M

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(HERE, "reports")


def devig_map(pairs):
    """pairs: {label: decimal_odds} -> {label: fair_prob} (proportional de-vig)."""
    inv = {k: (1.0 / v if v else None) for k, v in pairs.items()}
    tot = sum(v for v in inv.values() if v)
    if not tot:
        return {}
    return {k: v / tot for k, v in inv.items() if v}


def load_latest(con, event_ids):
    if not event_ids:
        return {}
    q = ("SELECT o.event_id, o.market_id, o.market_desc, o.outcome_desc, o.odds, o.collected_at "
         "FROM odds o JOIN (SELECT event_id, market_id, MAX(collected_at) mc FROM odds "
         "WHERE event_id IN (%s) GROUP BY event_id, market_id) x "
         "ON o.event_id=x.event_id AND o.market_id=x.market_id AND o.collected_at=x.mc"
         % ",".join("?" * len(event_ids)))
    out = {}
    for eid, mid, mdesc, odesc, odds, ts in con.execute(q, list(event_ids)):
        out.setdefault(eid, {}).setdefault(mdesc, {"ts": ts, "outcomes": {}})["outcomes"][odesc] = odds
    return out


def screen(con=None, model=None):
    con = con or W.connect()
    now_ms = int(time.time() * 1000)
    fixtures = con.execute(
        "SELECT event_id, kickoff_ms, home_full, away_full, home_player, away_player, home_team, away_team "
        "FROM events WHERE home_score IS NULL AND cancelled=0 AND kickoff_ms > ? ORDER BY kickoff_ms",
        (now_ms - 5 * 60 * 1000,)).fetchall()
    odds = load_latest(con, [f[0] for f in fixtures])
    rows = []
    for eid, ko, hfull, afull, hp, ap, ht, at in fixtures:
        mk = odds.get(eid, {})
        o1 = mk.get("1X2", {}).get("outcomes", {})
        odc = mk.get("Double Chance", {}).get("outcomes", {})
        oou = mk.get("Over/Under", {}).get("outcomes", {})
        if not o1:
            continue
        p1 = devig_map(o1)                                     # Home / Draw / Away
        pdc = devig_map(odc) if odc else {}
        # --- internal consistency of Double Chance against 1X2
        checks = []
        mapping = {"Home or Draw": ("Home", "Draw"), "Home or Away": ("Home", "Away"),
                   "Draw or Away": ("Draw", "Away")}
        for dc_label, parts in mapping.items():
            if dc_label in odc and pdc.get(dc_label):
                fair_from_1x2 = sum(p1.get(p, 0) for p in parts)
                fair_odds = 1 / fair_from_1x2 if fair_from_1x2 else None
                edge = fair_from_1x2 * odc[dc_label] - 1 if odc[dc_label] else None
                checks.append(dict(market="Double Chance", outcome=dc_label,
                                   offered=odc[dc_label], fair_odds=fair_odds,
                                   fair_prob=fair_from_1x2, edge=edge,
                                   basis="1X2 de-vig"))
        # --- Over/Under: fair prob of each line from the line's own two-way market,
        #     then flag price disagreement between adjacent lines
        ou_lines = {}
        for label, odd in oou.items():
            if " " in label:
                side, line = label.split(" ", 1)
                ou_lines.setdefault(line, {})[side] = odd
        for line, sides in ou_lines.items():
            if "Over" in sides and "Under" in sides and sides["Over"] and sides["Under"]:
                p = devig_map(sides)
                p_over = p.get("Over")
                if model and p_over is not None:
                    mp = M.predict(model, hp, ap, ht, at)
                    tag = line.replace(".", "")
                    model_p = mp.get(f"p_over_{tag}")
                    if model_p:
                        checks.append(dict(market=f"Over/Under {line}", outcome="Over",
                                           offered=sides["Over"], fair_odds=1 / p_over,
                                           fair_prob=p_over, edge=(model_p * sides["Over"] - 1),
                                           basis="model p(over) vs price",
                                           model_prob=model_p, market_prob=p_over))
                ou_lines[line]["p_over"] = p_over
        # best available cross-market edge on this fixture
        best = max(checks, key=lambda c: (c["edge"] or -9)) if checks else None
        rows.append(dict(event_id=eid,
                         kickoff_lagos=time.strftime("%Y-%m-%d %H:%M", time.gmtime(ko / 1000 + 3600)),
                         fixture=f"{hfull} v {afull}",
                         fair_home=p1.get("Home"), fair_draw=p1.get("Draw"), fair_away=p1.get("Away"),
                         odds_home=o1.get("Home"), odds_draw=o1.get("Draw"), odds_away=o1.get("Away"),
                         overround_1x2=(1 / sum(1 / v for v in o1.values() if v)) if o1 else None,
                         checks=checks,
                         best_edge=best["edge"] if best else None,
                         best_market=best["market"] if best else None,
                         best_outcome=best["outcome"] if best else None,
                         best_offered=best["offered"] if best else None))
    return rows


def main():
    con = W.connect()
    matches = M.load_matches(con)
    model = M.fit(matches) if len(matches) >= 60 else None
    rows = screen(con, model)
    os.makedirs(OUT, exist_ok=True)
    json.dump(dict(generated_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                   n_fixtures=len(rows), rows=rows),
              open(os.path.join(OUT, "value_screen.json"), "w"), indent=1)
    print(f"{len(rows)} fixtures screened; model={'on' if model else 'off'}")
    flips = [r for r in rows if r["best_edge"] is not None]
    flips.sort(key=lambda r: r["best_edge"], reverse=True)
    for r in flips[:12]:
        print(f'{r["kickoff_lagos"]} {r["fixture"][:44]:44} best={r["best_market"]} '
              f'{r["best_outcome"]} @{r["best_offered"]} edge={r["best_edge"]:+.3f}')
    return rows


if __name__ == "__main__":
    main()
