"""
Prediction slate: every currently-booked **GT Leagues** match on SportyBet.

Fair price
----------
The market's fair probabilities come from `goalcurve.structure_from_rows`:
the 1X2 prices are fitted as a bivariate goal model, any Over/Under line is
added as an extra constraint, and the Double Chance market is used as an
independent consistency check.  Where the structure fit is unavailable the
Shin de-vig of the 1X2 prices is used.  Both are strictly better estimates of
the true probability than raw implied odds.

Our own view
------------
A hierarchical player model (`model.fit`) trained on **all** real eSoccer
competitions: a nickname is a person, so GT ratings borrow strength from the
other 2x6 competitions the same players appear in, and league-level scoring
rates are pooled with per-league offsets.

Publishing
----------
* the model is shrunk toward the market with a weight that rises with sample
  size (5% at 50 matches, capped at 35%),
* published probabilities never stray more than 10pp (12pp for O/U) from the
  market's own view,
* every pick carries a fractional-Kelly stake suggestion rather than a naive
  "bet the favourite".

Usage:  python3 src/predict.py [--min-train 20]
Writes: reports/predictions_latest.{csv,json}
"""
from __future__ import annotations
import argparse, csv, json, os, sys, time
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import model as M
import warehouse as W
import goalcurve as GC
import ledger as L
import totals as T

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(HERE, "reports")
GT_ID = "sr:tournament:33496"
KELLY_FRACTION = 0.25          # quarter Kelly
MAX_STAKE_PCT = 2.0            # never more than 2% of bankroll on one bet
MIN_EDGE_FOR_STAKE = 0.02      # below this the model is just agreeing with the book


def richest_odds(con, event_ids):
    """Pre-kickoff snapshot with the most outcomes, per event."""
    out = {}
    for eid in event_ids:
        stamp = con.execute(
            "SELECT collected_at, COUNT(*) c FROM odds WHERE event_id=? "
            "GROUP BY collected_at ORDER BY c DESC, collected_at DESC LIMIT 1", (eid,)
        ).fetchone()
        if not stamp:
            continue
        rows = con.execute(
            "SELECT market_id, market_desc, outcome_desc, odds FROM odds "
            "WHERE event_id=? AND collected_at=?", (eid, stamp[0])).fetchall()
        out[eid] = (rows, stamp[0])
    return out


def track_records():
    """
    Per-competition history of the cross-market signal, from ou_eval.py.
    A competition with no settled record cannot be staked, however large the
    edge looks: new ESportsBattle competitions appear daily and their scoring
    rates differ from GT, so the first cases must be measured before money moves.
    """
    path = os.path.join(OUT, "ou_evaluation.json")
    if not os.path.exists(path):
        return {}
    try:
        return (json.load(open(path)) or {}).get("by_competition") or {}
    except Exception:
        return {}


MIN_TRACK_N = 8          # settled cross-method cases needed before staking a competition


def kelly(prob, odds, fraction=KELLY_FRACTION, cap=MAX_STAKE_PCT):
    """Fractional Kelly stake as % of bankroll (0 when there is no edge)."""
    if not prob or not odds or odds <= 1.0:
        return 0.0
    b = odds - 1.0
    f = (prob * odds - 1.0) / b
    if f <= 0:
        return 0.0
    return float(min(cap, 100.0 * fraction * f))


def build(min_train=20, blend_weight=0.35, gt_only=False, include_live=True):
    con = W.connect()
    matches = M.load_matches(con)
    n_gt = sum(1 for m in matches if (m.get("league") or "") == "GT Leagues")
    now_ms = int(time.time() * 1000)

    # Upcoming *and* in-play: the live board is worth forecasting too, but an
    # in-play match is flagged so nobody stakes a prematch model mid-game.
    back = 25 * 60 * 1000 if include_live else 5 * 60 * 1000
    q = ("SELECT event_id, kickoff_ms, home_player, away_player, home_team, away_team, "
         "home_full, away_full, status, tournament_id, tournament_name, home_score, away_score "
         "FROM events WHERE cancelled=0 AND kickoff_ms > ? AND home_player IS NOT NULL "
         "AND (status IS NULL OR status NOT IN ('Ended','Retired','Awarded','Postponed','Cancelled')) ")
    args = [now_ms - back]
    if gt_only:
        q += "AND (tournament_id=? OR tournament_name='GT Leagues') "
        args.append(GT_ID)
    q += "ORDER BY kickoff_ms LIMIT 400"
    upcoming = con.execute(q, args).fetchall()

    model, model_note = None, "insufficient history"
    if len(matches) >= min_train:
        model = M.fit(matches, half_life_days=14.0, l2_player=2.0, l2_team=6.0)
        model_note = (f"hierarchical player model on {len(matches)} results "
                      f"({n_gt} GT, {len(matches)-n_gt} other 2x6 comps)")
    # pool size that earns model weight: GT matches count fully, others half
    effective_n = n_gt + 0.5 * max(0, len(matches) - n_gt)
    w_cap = M.adaptive_weight(effective_n)
    blend_weight = min(blend_weight, w_cap) if model else 0.0

    ids = [r[0] for r in upcoming]
    odds_map = richest_odds(con, ids)
    records = track_records()

    # Competition scoring-rate prior: settled average total, else the median line
    # the book itself posts for that competition. Both are strong evidence of how
    # many goals this competition produces, and the 1X2 alone is not.
    comp_prior = {}
    for comp, avg, n in con.execute(
            "SELECT COALESCE(tournament_name,'?'), AVG(home_score+away_score), COUNT(*) "
            "FROM events WHERE status='Ended' AND home_score IS NOT NULL GROUP BY 1"):
        if avg and (n or 0) >= 3:
            comp_prior[comp] = float(avg)
    for comp, malline, n in con.execute(
            "SELECT COALESCE(e.tournament_name,'?'), "
            "AVG(CAST(substr(o.outcome_desc, 6) AS REAL)), COUNT(DISTINCT o.event_id) "
            "FROM odds o JOIN events e USING(event_id) "
            "WHERE o.market_id='18' AND o.outcome_desc LIKE 'Over%' GROUP BY 1"):
        if comp in comp_prior or not malline:
            continue
        comp_prior[comp] = float(malline) + 0.5      # a line sits below the mean
    GLOBAL_PRIOR = 4.2

    rows = []
    for (eid, ko, hp, ap, ht, at, hfull, afull, status, tid, tname,
         live_hs, live_as) in upcoming:
        rows_snap, snap_ts = odds_map.get(eid, ([], None))
        st = GC.structure_from_rows(rows_snap) if rows_snap else None
        p_shin = None
        if rows_snap:
            p1 = {}
            for mid, _md, odesc, odds in rows_snap:
                if str(mid) != "1":
                    continue
                k = (odesc or "").strip().lower()
                try:
                    odds = float(odds)
                except (TypeError, ValueError):
                    continue
                if k in ("home", "1"):
                    p1["h"] = odds
                elif k in ("draw", "x"):
                    p1["d"] = odds
                elif k in ("away", "2"):
                    p1["a"] = odds
            if len(p1) == 3:
                p_shin = GC.devig_shin([p1["h"], p1["d"], p1["a"]])
        # market fair view: structure when we have it, else Shin
        mkt_fair = st["fair_p12"] if st else p_shin
        mkt_prop = GC.devig_prop([p1["h"], p1["d"], p1["a"]]) if p_shin is not None else None

        row = dict(event_id=eid,
                   kickoff_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ko / 1000)),
                   kickoff_lagos=time.strftime("%Y-%m-%d %H:%M", time.gmtime(ko / 1000 + 3600)),
                   home=f"{ht} ({hp})" if ht else hfull, away=f"{at} ({ap})" if at else afull,
                   home_player=hp, away_player=ap, status=status,
                   competition=tname, odds_ts=snap_ts,
                   live=int(bool(status in ("H1", "H2", "OT"))),
                   live_score=(f"{live_hs}-{live_as}" if status in ("H1", "H2", "OT") and live_hs is not None else ""),
                   stakable=int((tname or "") == "GT Leagues" or tid == GT_ID))

        if model:
            p = M.predict(model, hp, ap, ht, at, league=tname) \
                if "league" in M.predict.__code__.co_varnames else M.predict(model, hp, ap, ht, at)
            row.update(model_home=p["p_home"], model_draw=p["p_draw"], model_away=p["p_away"],
                       model_over25=p["p_over_25"], model_btts=p["p_btts_yes"],
                       model_exp_goals=p["exp_goals"],
                       top_score_1=f'{p["top_scores"][0][0]} ({p["top_scores"][0][1]:.1%})',
                       top_score_2=f'{p["top_scores"][1][0]} ({p["top_scores"][1][1]:.1%})',
                       lambda_home=p["lambda_home"], lambda_away=p["lambda_away"])
        else:
            row.update({k: None for k in ("model_home", "model_draw", "model_away",
                                          "model_over25", "model_btts", "model_exp_goals",
                                          "top_score_1", "top_score_2", "lambda_home",
                                          "lambda_away")})

        if st:
            row.update(mkt_lambda_home=st["lambda_home"], mkt_lambda_away=st["lambda_away"],
                       mkt_total_goals=st["mu"], structure_residual=st["residual"],
                       dc_residual=st.get("dc_residual"), margin_1x2=st.get("margin_1x2"))
        else:
            row.update(mkt_lambda_home=None, mkt_lambda_away=None, mkt_total_goals=None,
                       structure_residual=None, dc_residual=None, margin_1x2=None)

        if mkt_fair is not None:
            row.update(mkt_home=float(mkt_fair[0]), mkt_draw=float(mkt_fair[1]),
                       mkt_away=float(mkt_fair[2]),
                       mkt_method=("structure" if st else "shin"))
            if mkt_prop is not None:
                row.update(mkt_home_prop=float(mkt_prop[0]), mkt_draw_prop=float(mkt_prop[1]),
                           mkt_away_prop=float(mkt_prop[2]))
            if model:
                b = M.blend_probs([row["model_home"], row["model_draw"], row["model_away"]],
                                  [float(x) for x in mkt_fair], blend_weight)
                b = M.cap_deviation(b, [float(x) for x in mkt_fair], max_dev=0.10)
                row.update(blend_home=float(b[0]), blend_draw=float(b[1]), blend_away=float(b[2]))
            else:
                row.update(blend_home=row["mkt_home"], blend_draw=row["mkt_draw"],
                           blend_away=row["mkt_away"])

            vec = [row["blend_home"], row["blend_draw"], row["blend_away"]]
            fam = int(np.argmax(vec))
            pick = ["Home", "Draw", "Away"][fam]
            offered = None
            for mid, _md, odesc, o in rows_snap:
                if str(mid) == "1" and (odesc or "").strip().lower() in (pick.lower(),
                                                                        {"home": "1", "draw": "x", "away": "2"}[pick.lower()]):
                    offered = float(o)
            row.update(pick=pick, pick_prob=float(vec[fam]), odds_pick=offered,
                       fair_odds_pick=(1.0 / vec[fam]) if vec[fam] else None,
                       mkt_fair_pick=float(mkt_fair[fam]),
                       disagreement=float(vec[fam] / mkt_fair[fam] - 1.0) if mkt_fair[fam] else None,
                       margin_on_pick=((1.0 / mkt_fair[fam]) / offered - 1.0) if (offered and mkt_fair[fam]) else None,
                       edge_pick=(vec[fam] * offered - 1.0) if offered else None)
            # Tiers are defined on the EDGE AGAINST THE OFFERED PRICE, not on
            # disagreement with fair value: with an 11.8% margin, agreeing the
            # book is wrong is not enough - the price has to pay after it.
            edge = row["edge_pick"]
            d = row["disagreement"] or 0.0
            row["value_tier"] = ("A" if edge is not None and edge >= 0.05 and vec[fam] >= 0.35
                                 else "B" if edge is not None and edge >= 0.02 and vec[fam] >= 0.30
                                 else "C" if edge is not None and edge > 0 else "pass")
            stake = kelly(vec[fam], offered) if (offered and edge is not None and edge >= MIN_EDGE_FOR_STAKE) else 0.0
            if row["value_tier"] == "pass":
                stake = 0.0
            row["beats_margin"] = bool(edge is not None and edge > 0)
            row["stake_pct"] = round(stake, 2)
            if stake == 0:
                why = ("no odds" if not offered else
                       "no bet: margin eats any edge" if (edge or 0) <= 0 else
                       f"no bet: edge {edge:.1%} below the {MIN_EDGE_FOR_STAKE:.0%} threshold")
                row["stake_note"] = why
            else:
                row["stake_note"] = f"quarter Kelly, {stake:.2f}% of bankroll"
        else:
            row.update({k: None for k in ("mkt_home", "mkt_draw", "mkt_away", "mkt_method",
                                          "blend_home", "blend_draw", "blend_away", "pick",
                                          "pick_prob", "odds_pick", "edge_pick",
                                          "fair_odds_pick", "mkt_fair_pick", "disagreement",
                                          "margin_on_pick", "value_tier", "stake_pct",
                                          "stake_note")})

        # ---- Totals: the staking surface ------------------------------------
        # Primary signal is the book disagreeing with itself: the 1X2 prices are
        # fitted as a goal model and used to price the Over/Under line the book
        # itself posted. Model probabilities are a secondary view.
        # An in-play match is not comparable: the Over/Under line covers the whole
        # match including the current score, while the 1X2 is conditional on that
        # score. Pricing one off the other produces fantasy edges (we saw 97%), so
        # live fixtures get no totals price at all.
        is_live = bool(row.get("live"))
        mkt_ou = T.market_ou(con, eid) if (rows_snap and not is_live) else None
        mu_prior = comp_prior.get(tname, GLOBAL_PRIOR)
        cons = (T.consistency(rows_snap, mu_prior=mu_prior) if (rows_snap and not is_live) else None)
        cross = T.edge_vs_line(cons, mkt_ou) if (cons and mkt_ou) else None
        row["ou_line"] = mkt_ou["line"] if mkt_ou else None
        row["ou_half_line"] = mkt_ou["half_line"] if mkt_ou else None
        row["ou_market_margin"] = round(mkt_ou["margin"], 4) if mkt_ou else None
        row["mu_1x2"] = round(cross["mu_1x2"], 2) if cross else None
        row["mu_model"] = (round(float(row.get("lambda_home") or 0) + float(row.get("lambda_away") or 0), 2)
                           if row.get("lambda_home") else None)
        if cross:
            row.update(ou_side=cross["best_side"], ou_p_cross=round(cross["p_over_1x2"], 4),
                       ou_p_market=round(cross["p_over_market"], 4),
                       ou_gap=round(cross["gap"], 4),
                       ou_edge_cross=round(cross["best_edge"], 4),
                       ou_edge_over=round(cross["edge_over"], 4),
                       ou_edge_under=round(cross["edge_under"], 4),
                       ou_plausible=bool(cross.get("plausible", True)))
            side_over = cross["best_side"] == "Over"
            prob = cross["p_over_1x2"] if side_over else 1 - cross["p_over_1x2"]
            odds = (mkt_ou["over_odds"] if side_over else mkt_ou["under_odds"])
            row["ou_prob"] = round(float(prob), 4)
            row["ou_odds"] = odds
            row["ou_fair_odds"] = round(1.0 / prob, 3) if prob else None
            edge = cross["best_edge"]
            comp_rec = records.get(tname or "", {})
            proven = (comp_rec.get("n", 0) >= MIN_TRACK_N and (comp_rec.get("pnl") or 0) > 0)
            plausible = bool(cross.get("plausible", True))
            clears = edge >= T.TOTALS_MARGIN + T.MIN_EDGE

            if not mkt_ou["half_line"]:
                dec, stake = "no_bet", 0.0
                note = "integer line can push and refund"
            elif not plausible:
                dec, stake = "suspect", 0.0
                note = (f"1X2 and line disagree by {cross['gap']:+.0%} - too far apart to "
                        "identify, never staked")
            elif edge > 0.25:
                dec, stake = "suspect", 0.0
                note = f"edge {edge:.0%} implausible - treated as a data mismatch, never staked"
            elif is_live:
                dec, stake = "live", 0.0
                note = "in play - prematch model and live lines are not comparable"
            elif clears and proven:
                dec = "bet"
                stake = T.kelly(prob, odds)
                note = (f"cross-market edge {edge:.1%} clears the {T.TOTALS_MARGIN:.1%} margin "
                        f"and {tname} has {comp_rec.get('n')} settled calls, "
                        f"{comp_rec.get('pnl'):+.2f}u")
            elif clears:
                dec, stake = "watch", 0.0
                note = (f"edge {edge:.1%} clears the margin but {tname or 'this competition'} has "
                        f"{comp_rec.get('n', 0)} settled calls and no proven record yet")
            elif edge > 0:
                dec, stake = "watch", 0.0
                note = f"edge {edge:.1%} positive but below margin plus cushion"
            else:
                dec, stake = "no_bet", 0.0
                note = f"edge {edge:.1%}: the line is fair or better"
            row.update(ou_decision=dec, ou_stake_pct=round(stake, 2), ou_note=note)
        else:
            row.update({k: None for k in ("ou_side", "ou_p_cross", "ou_p_market", "ou_gap",
                                          "ou_edge_cross", "ou_edge_over", "ou_edge_under",
                                          "ou_prob", "ou_odds", "ou_fair_odds",
                                          "ou_stake_pct")})
            if is_live:
                row["ou_decision"] = "live"
                row["ou_note"] = "in play - not priced"
            else:
                row["ou_decision"] = None
                row["ou_note"] = "no 1X2+O/U pair posted yet"

        # legacy over/under 2.5 fields, kept for the workbook and the ledger
        if mkt_ou and abs(mkt_ou["line"] - 2.5) < 1e-9:
            row["mkt_over25"] = mkt_ou["p_over"]
            row["odds_over25"] = mkt_ou["over_odds"]
            row["blend_over25"] = (row.get("ou_prob") if row.get("ou_side") == "Over"
                                   else (1 - row["ou_prob"]) if row.get("ou_prob") is not None
                                   else mkt_ou["p_over"])
            row["edge_over25"] = ((row["blend_over25"] * mkt_ou["over_odds"] - 1.0)
                                  if mkt_ou["over_odds"] else None)
        else:
            row["mkt_over25"] = None
            row["odds_over25"] = None
            row["blend_over25"] = None
            row["edge_over25"] = None

        # 1X2 is published as a forecast but is not a staking surface
        row["staking_surface"] = "totals"
        row["x12_bet_allowed"] = False

        row["model_note"] = model_note
        row["blend_weight"] = blend_weight
        rows.append(row)

    dec_rank = {"bet": 0, "watch": 1, "no_bet": 2, "suspect": 3, "live": 4, None: 5}
    rows.sort(key=lambda r: (dec_rank.get(r.get("ou_decision"), 4), r.get("kickoff_utc") or ""))
    os.makedirs(OUT, exist_ok=True)
    if rows:
        keys = list(rows[0].keys())
        with open(os.path.join(OUT, "predictions_latest.csv"), "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=keys); w.writeheader(); w.writerows(rows)
    json.dump(dict(generated_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                   n_matches_trained=len(matches), n_gt=n_gt, model_note=model_note,
                   blend_weight=blend_weight, effective_n=effective_n, rows=rows),
              open(os.path.join(OUT, "predictions_latest.json"), "w"), indent=1)

    try:
        n_arch = L.archive_run(rows)
        print(f"archived {n_arch} picks for CLV tracking")
    except Exception as e:
        print("archive failed:", e)

    n_live = sum(1 for r in rows if r.get("live"))
    print(f"{len(rows)} fixtures ({n_live} in play) across "
          f"{len({r.get('competition') for r in rows})} competitions | trained on {len(matches)} results "
          f"({n_gt} GT) | model weight {blend_weight:.1%}")
    for r in rows[:15]:
        st = r.get("stake_pct")
        print(f'{r["kickoff_lagos"]} | {r["home"][:26]:26} v {r["away"][:26]:26} | '
              f'O/U {str(r.get("ou_line")):>4} {str(r.get("ou_side")):5} '
              f'p={r.get("ou_prob")} @{r.get("ou_odds")} | edge={r.get("ou_edge_cross")} '
              f'| {r.get("ou_decision")} | stake {r.get("ou_stake_pct")}%')
    return rows


def _under_odds(rows_snap):
    for mid, _md, odesc, o in rows_snap:
        if str(mid) == "18" and (odesc or "").strip().lower() == "under 2.5":
            try:
                return float(o)
            except (TypeError, ValueError):
                return None
    return None


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--min-train", type=int, default=20)
    ap.add_argument("--blend-weight", type=float, default=0.35)
    ap.add_argument("--gt-only", action="store_true", help="restrict to GT Leagues")
    ap.add_argument("--no-live", action="store_true", help="exclude in-play matches")
    a = ap.parse_args()
    build(a.min_train, a.blend_weight, gt_only=a.gt_only, include_live=not a.no_live)
