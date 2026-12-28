"""
Builds the deliverables from warehouse + predictions + evaluation:
  reports/GT_Leagues_Forecast.xlsx   (multi-sheet workbook for Excel/Sheets)
  reports/model_card.md              (methodology, validation, limitations)
  reports/summary.json               (machine-readable status for the dashboard)
"""
from __future__ import annotations
import json, os, sys, time
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import model as M
import warehouse as W
import evaluate as E

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(HERE, "reports")


def player_table(con, model):
    rows = con.execute(
        "SELECT home_player, home_score, away_score, kickoff_ms FROM events WHERE home_score IS NOT NULL AND cancelled=0 "
        "UNION ALL SELECT away_player, away_score, home_score, kickoff_ms FROM events WHERE home_score IS NOT NULL AND cancelled=0"
    ).fetchall()
    agg = {}
    for p, gf, ga, ko in rows:
        d = agg.setdefault(p, dict(matches=0, goals_for=0, goals_against=0))
        d["matches"] += 1; d["goals_for"] += gf; d["goals_against"] += ga
    enc = model["encoder"] if model else None
    out = []
    for p, d in agg.items():
        row = dict(player=p, matches=d["matches"], goals_for=d["goals_for"],
                   goals_against=d["goals_against"],
                   gf_per_match=round(d["goals_for"] / d["matches"], 2),
                   ga_per_match=round(d["goals_against"] / d["matches"], 2))
        if enc and p in enc.pi:
            i = enc.pi[p]
            row["attack_rating"] = round(float(model["att_player"][i]), 3)
            row["defence_rating"] = round(float(model["def_player"][i]), 3)
            row["net_rating"] = round(float(model["att_player"][i] + model["def_player"][i]), 3)
        out.append(row)
    out.sort(key=lambda r: r.get("net_rating", 0), reverse=True)
    return out


def build_workbook(preds, ev, players, baseline, matches, path):
    from openpyxl import Workbook
    from openpyxl.styles import Font, Alignment, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    head_fill = PatternFill("solid", fgColor="1F3864")
    head_font = Font(color="FFFFFF", bold=True, size=10)

    def sheet(title, headers, rows, widths=None, first=False):
        ws = wb.active if first else wb.create_sheet(title)
        ws.title = title
        ws.append(headers)
        for c in range(1, len(headers) + 1):
            cell = ws.cell(row=1, column=c)
            cell.fill = head_fill; cell.font = head_font
            cell.alignment = Alignment(wrap_text=True, vertical="center")
        for r in rows:
            ws.append(r)
        for i, h in enumerate(headers, start=1):
            ws.column_dimensions[get_column_letter(i)].width = (widths or {}).get(h, 14)
        ws.freeze_panes = "A2"
        return ws

    # --- Predictions -------------------------------------------------------
    ph = ["Competition", "Live", "Kickoff (Lagos)", "Match", "Home", "Away", "Pick", "Pick prob",
          "Fair odds", "SportyBet odds", "Edge", "Model 1", "Model X", "Model 2",
          "Market 1", "Market X", "Market 2", "Blend 1", "Blend X", "Blend 2",
          "Over 2.5 (model)", "Over 2.5 (market)", "Over 2.5 (blend)",
          "O2.5 odds", "O2.5 edge", "xG", "Top score", "2nd score", "Event ID"]
    rows = []
    for r in preds:
        rows.append([
            r.get("competition") or "", "live" if r.get("live") else "",
            r.get("kickoff_lagos"), f'{r.get("home","")} v {r.get("away","")}',
            r.get("home"), r.get("away"), r.get("pick"),
            rnd(r.get("pick_prob")), rnd(r.get("fair_odds_pick"), 2), rnd(r.get("odds_pick"), 2),
            rnd(r.get("edge_pick"), 3), rnd(r.get("model_home"), 3), rnd(r.get("model_draw"), 3),
            rnd(r.get("model_away"), 3), rnd(r.get("mkt_home"), 3), rnd(r.get("mkt_draw"), 3),
            rnd(r.get("mkt_away"), 3), rnd(r.get("blend_home"), 3), rnd(r.get("blend_draw"), 3),
            rnd(r.get("blend_away"), 3), rnd(r.get("model_over25"), 3), rnd(r.get("mkt_over25"), 3),
            rnd(r.get("blend_over25"), 3), rnd(r.get("odds_over25"), 2), rnd(r.get("edge_over25"), 3),
            rnd(r.get("model_exp_goals"), 2), r.get("top_score_1"), r.get("top_score_2"),
            r.get("event_id")])
    sheet("Predictions", ph, rows,
          widths={"Competition": 26, "Match": 46, "Home": 30, "Away": 30, "Event ID": 22},
          first=True)

    # --- Model performance -------------------------------------------------
    perf = []
    if ev and ev.get("walk_forward"):
        s = ev["walk_forward"]["summary"]
        perf += [["Walk-forward log loss (1X2)", rnd(s.get("logloss"), 4), "lower is better; 1.0986 = coin-flip on 3 outcomes"],
                 ["Walk-forward Brier (1X2)", rnd(s.get("brier"), 4), "lower is better"],
                 ["1X2 hit rate", rnd(s.get("acc_1x2"), 3), "share of matches where top pick won"],
                 ["Double-chance hit rate", rnd(s.get("acc_dc"), 3), "max(DC) pick covered"],
                 ["Over 2.5 hit rate", rnd(s.get("acc_ou25"), 3), "pick vs actual"],
                 ["Mean predicted goals", rnd(s.get("pred_goals"), 2), "vs actual below"],
                 ["Mean actual goals", rnd(s.get("avg_goals"), 2), ""],
                 ["Test matches scored", ev["walk_forward"].get("n_test"), "out-of-sample only"]]
    perf += [["League results in warehouse", baseline.get("n"), "training corpus size"],
             ["Home win rate", rnd(baseline.get("p_home"), 3), ""],
             ["Draw rate", rnd(baseline.get("p_draw"), 3), ""],
             ["Away win rate", rnd(baseline.get("p_away"), 3), ""],
             ["Over 2.5 rate", rnd(baseline.get("p_over25"), 3), ""],
             ["Average total goals", rnd(baseline.get("avg_total_goals"), 2), ""],
             ["Average home goals", rnd(baseline.get("avg_home"), 2), ""],
             ["Average away goals", rnd(baseline.get("avg_away"), 2), ""],
             ["Data window start", min((m["kickoff_ms"] for m in matches), default=None) and
              time.strftime("%Y-%m-%d", time.gmtime(min(m["kickoff_ms"] for m in matches) / 1000)), ""],
             ["Data window end", max((m["kickoff_ms"] for m in matches), default=None) and
              time.strftime("%Y-%m-%d", time.gmtime(max(m["kickoff_ms"] for m in matches) / 1000)), ""]]
    sheet("Model performance", ["Metric", "Value", "Note"], perf, widths={"Metric": 34, "Note": 46})

    # --- Calibration -------------------------------------------------------
    cal_rows = []
    for c in (ev or {}).get("calibration") or []:
        cal_rows.append([c["bucket"], c["n"], rnd(c["mean_pred"], 3), rnd(c["observed"], 3),
                         rnd(c["observed"] - c["mean_pred"], 3)])
    sheet("Calibration", ["Probability bucket", "n", "Mean predicted", "Observed", "Gap"], cal_rows,
          widths={"Probability bucket": 20})

    # --- Players -----------------------------------------------------------
    pcols = ["player", "matches", "goals_for", "goals_against", "gf_per_match",
             "ga_per_match", "attack_rating", "defence_rating", "net_rating"]
    sheet("Players", ["Player", "Matches", "Goals for", "Goals against", "GF/match",
                      "GA/match", "Attack", "Defence", "Net"],
          [[r.get(k) for k in pcols] for r in players], widths={"Player": 18})

    # --- Market structure -------------------------------------------------
    vs_path = os.path.join(OUT, "value_screen.json")
    if os.path.exists(vs_path):
        vs = json.load(open(vs_path))
        mrows = []
        for r in vs.get("rows", []):
            marg = None
            if r.get("overround_1x2"):
                marg = round(1 - r["overround_1x2"], 4)
            mrows.append([r.get("kickoff_lagos"), r.get("fixture"),
                          rnd(r.get("odds_home"), 2), rnd(r.get("odds_draw"), 2), rnd(r.get("odds_away"), 2),
                          rnd(r.get("fair_home"), 3), rnd(r.get("fair_draw"), 3), rnd(r.get("fair_away"), 3),
                          marg, r.get("best_market"), r.get("best_outcome"),
                          rnd(r.get("best_offered"), 2), rnd(r.get("best_edge"), 3)])
        sheet("Market structure", ["Kickoff (Lagos)", "Fixture", "Odds 1", "Odds X", "Odds 2",
                                   "Fair 1", "Fair X", "Fair 2", "1X2 margin",
                                   "Best cross-market", "Outcome", "Offered", "Edge vs fair"],
              mrows, widths={"Fixture": 44})

    # --- Totals plan (the staking surface) ----------------------------------
    preds_all = preds or []
    trows = []
    for r in preds_all:
        if not r.get("ou_line") and r.get("ou_line") != 0:
            continue
        trows.append([r.get("competition") or "", "live" if r.get("live") else "",
                      r.get("kickoff_lagos"), r.get("home"), r.get("away"),
                      r.get("ou_line"), r.get("ou_side"), rnd(r.get("ou_prob"), 3),
                      rnd(r.get("ou_fair_odds"), 2), rnd(r.get("ou_odds"), 2),
                      rnd(r.get("ou_edge_cross"), 4), rnd(r.get("ou_gap"), 4),
                      r.get("ou_decision"), rnd(r.get("ou_stake_pct"), 2),
                      rnd(r.get("mu_1x2"), 2), rnd(r.get("mu_model"), 2), r.get("ou_note")])
    if trows:
        ws = sheet("Totals plan",
                   ["Competition", "Live", "Kickoff (Lagos)", "Home", "Away", "Line", "Side",
                    "Prob", "Fair odds", "Offered", "Edge", "1X2 vs line gap", "Decision",
                    "Stake %", "Book implied total", "Model total", "Why"],
                   trows, widths={"Competition": 26, "Home": 28, "Away": 28, "Why": 46})

    # --- Totals evaluation (walk-forward) -----------------------------------
    ouev_path = os.path.join(OUT, "ou_evaluation.json")
    if os.path.exists(ouev_path):
        oe = json.load(open(ouev_path))
        orow = [["Method", "n", "Log loss", "Accuracy", "Bets", "Wins", "P&L (1u)", "ROI"]]
        for m in oe.get("methods", []):
            orow.append([m["method"], m["n"], rnd(m["logloss"], 4), rnd(m["accuracy"], 3),
                         m["bets"], m["wins"], rnd(m["pnl_1u"], 2),
                         (rnd(m["roi"], 4) if m.get("roi") is not None else "")])
        cal = oe.get("calibration") or {}
        orow.append([])
        orow.append(["Settled matches with a pre-kickoff O/U line", oe.get("n_cases")])
        orow.append(["Dispersion phi (fitted)", rnd(cal.get("phi"), 3)])
        orow.append(["Mean-total scale (fitted)", rnd(cal.get("scale"), 3)])
        orow.append([])
        orow.append(["market", "The de-vigged Over/Under line - the book's own view"])
        orow.append(["cross", "Price the line off the book's own 1X2. Needs no model and cannot "
                     "look ahead: it only uses prices posted before kickoff."])
        orow.append(["poisson / nb", "The player model's total goals, Poisson and Negative Binomial"])
        orow.append(["blend", "model and market combined, as published"])
        orow.append(["Read", "cross is the only method here that can be right even when our model "
                     "is wrong. Judge it on the shadow P&L column at 100+ cases."])
        sheet("Totals evaluation", orow[0], orow[1:], widths={"Method": 22, "cross": 90})

    # --- Fair-price methods (walk-forward evaluation) -----------------------
    ev_path = os.path.join(OUT, "evaluation.json")
    if os.path.exists(ev_path):
        ev = json.load(open(ev_path))
        brows = [["Method", "n", "Log loss", "Brier", "Accuracy", "Mean prob of realised"]]
        for m in ev.get("methods", []):
            brows.append([m["method"], m["n"], rnd(m["logloss"], 4), rnd(m["brier"], 4),
                          rnd(m["accuracy"], 3), rnd(m["mean_prob_realised"], 3)])
        brows.append([])
        brows.append(["Uniform-guess log loss (3 outcomes)", 1.0986, "", "", "", ""])
        brows.append(["Priced matches evaluated", ev.get("n_priced"), "", "", "", ""])
        brows.append(["Model refits", ev.get("refits"), "", "", "", ""])
        brows.append(["Generated (UTC)", ev.get("generated_utc"), "", "", "", ""])
        brows.append(["Read", "Lower log loss is better. prop/shin = de-vig of 1X2 only; "
                      "struct = 1X2 fitted as a goal model with the O/U line; model = hierarchical "
                      "player model; blend = what is published.", "", "", "", ""])
        sheet("Fair-price methods", brows[0], brows[1:], widths={"Method": 30})

    # --- Data intake --------------------------------------------------------
    con2 = W.connect()
    diet = con2.execute(
        "SELECT COALESCE(tournament_name,'?') comp, COUNT(*) n, "
        "SUM(CASE WHEN status='Ended' THEN 1 ELSE 0 END) ended, "
        "SUM(CASE WHEN status IN ('H1','H2','OT') THEN 1 ELSE 0 END) live, "
        "MIN(kickoff_utc), MAX(kickoff_utc) FROM events GROUP BY 1 ORDER BY n DESC").fetchall()
    orows = con2.execute(
        "SELECT COALESCE(e.tournament_name,'?'), COUNT(DISTINCT o.event_id), COUNT(*) "
        "FROM odds o JOIN events e USING(event_id) GROUP BY 1 ORDER BY 3 DESC").fetchall()
    con2.close()
    drows = [["Competition", "Events", "Settled", "In play", "First event", "Last event", "Odds rows"]]
    ormap = {r[0]: r[2] for r in orows}
    for comp, n, ended, live, mn, mx in diet:
        drows.append([comp, n, ended or 0, live or 0, mn, mx, ormap.get(comp, 0)])
    drows.append([])
    drows.append(["GT Leagues is the only competition that is stakable; the others are 2x6 "
                  "eSoccer competitions used to pool player ratings and scoring rates.", "", "", "", "", "", ""])
    sheet("Data intake", drows[0], drows[1:], widths={"Competition": 30})

    # --- Ledger -------------------------------------------------------------
    led_path = os.path.join(OUT, "ledger.csv")
    if os.path.exists(led_path):
        import csv as _csv
        lrows = list(_csv.DictReader(open(led_path)))
        header = ["Kickoff (UTC)", "Home", "Away", "Pick", "Pick prob", "Published", "Closing",
                  "CLV", "Score", "Result", "Hit", "P&L (1u)", "Tier", "Stake %"]
        body = [[r["kickoff_utc"], r["home"], r["away"], r["pick"], rnd(float(r["pick_prob"] or 0), 3),
                 r["published_price"], r["closing_price"], r["clv"], r["score"], r["result"],
                 r["hit"], r["pnl_1u"], r["tier"], r["stake_pct"]] for r in lrows]
        sm_path = os.path.join(OUT, "ledger_summary.json")
        if os.path.exists(sm_path):
            sm = json.load(open(sm_path))
            body.append([])
            body.append(["Cumulative", "", "", "", "", "", "", sm.get("mean_clv"), "", "",
                         f'{sm.get("hits")}/{sm.get("settled")}', sm.get("pnl_1u"),
                         f'ROI {sm.get("roi")}', ""])
            body.append(["Read", "CLV = published price / closing price - 1. Positive CLV over many "
                         "bets is the earliest evidence of a real edge.", "", "", "", "", "", "", "", "", "", "", "", ""])
        sheet("Ledger", header, body, widths={"Home": 28, "Away": 28, "Read": 90})

    # --- Scorecard ---------------------------------------------------------
    sc_path = os.path.join(OUT, "scorecard.json")
    if os.path.exists(sc_path):
        sc = json.load(open(sc_path))
        srow = []
        for r in sc.get("rows", []):
            srow.append([r.get("kickoff_lagos"), r.get("home"), r.get("away"),
                         f'{r.get("home_goals")}-{r.get("away_goals")}' if r.get("home_goals") is not None else "",
                         r.get("result") or "", r.get("pick") or "", rnd(r.get("pick_prob"), 3),
                         rnd(r.get("odds_pick"), 2), rnd(r.get("fair_odds_pick"), 2),
                         "HIT" if r.get("hit") is True else ("MISS" if r.get("hit") is False else ""),
                         rnd(r.get("pnl"), 2), r.get("value_tier") or "", r.get("status")])
        sheet("Scorecard", ["Kickoff (Lagos)", "Home", "Away", "Score", "Result", "Pick", "Pick prob",
                            "Odds", "Fair odds", "Hit", "P/L (1u)", "Tier", "Status"],
              srow, widths={"Home": 30, "Away": 30})
        sm = sc.get("summary", {})
        srow2 = [["Metric", "Value"],
                 ["Published", sm.get("published")], ["Settled", sm.get("settled")],
                 ["Scored", sm.get("scored")], ["Hits", sm.get("hits")],
                 ["Hit rate", rnd(sm.get("hit_rate"), 3)],
                 ["Flat-stake P&L (units)", rnd(sm.get("pnl_units"), 2)],
                 ["Mean pick probability", rnd(sm.get("mean_pick_prob"), 3)],
                 ["Mean offered odds", rnd(sm.get("mean_offered_odds"), 2)],
                 ["Log loss — published", rnd(sm.get("logloss_published"), 4)],
                 ["Log loss — market", rnd(sm.get("logloss_market"), 4)],
                 ["Brier — published", rnd(sm.get("brier_published"), 4)],
                 ["Brier — market", rnd(sm.get("brier_market"), 4)],
                 ["Over 2.5 hits", f'{sm.get("ou_hits")}/{sm.get("ou_scored")}'],
                 ["Generated (UTC)", sm.get("generated_utc")]]
        sheet("Scorecard summary", ["Metric", "Value"], srow2, widths={"Metric": 26})

    # --- Results (raw) -----------------------------------------------------
    con = W.connect()
    res = con.execute("SELECT kickoff_utc, home_full, away_full, home_score, away_score, ht_home, ht_away, "
                      "status, event_id FROM events WHERE home_score IS NOT NULL ORDER BY kickoff_ms DESC").fetchall()
    sheet("Results", ["Kickoff (UTC)", "Home", "Away", "HG", "AG", "HT H", "HT A", "Status", "Event ID"],
          [list(r) for r in res], widths={"Home": 30, "Away": 30, "Event ID": 22})

    wb.save(path)


def rnd(v, n=3):
    try:
        return None if v is None else round(float(v), n)
    except (TypeError, ValueError):
        return v


def model_card(ev, baseline, matches, preds, path, blend_weight, half_life=10.0):
    s = (ev or {}).get("walk_forward", {}).get("summary", {}) if ev else {}
    L = []
    L.append("# GT Leagues (eFootball) — Statistical Forecasting Model\n")
    L.append(f"_Generated {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())} · "
             f"data window {time.strftime('%Y-%m-%d', time.gmtime(min(m['kickoff_ms'] for m in matches)/1000))} → "
             f"{time.strftime('%Y-%m-%d', time.gmtime(max(m['kickoff_ms'] for m in matches)/1000))} · "
             f"{len(matches)} results · {len(preds)} live fixtures_\n")
    L.append("## 1. What this forecasts\n")
    L.append("GT Sports League (GT Leagues, `sr:tournament:33496`) fixtures that are **booked on SportyBet** "
             "under eFootball → GT Sports League. Each match is 2 × 6 min on the EA FC engine; "
             "the *player* (nickname) behind the controller is the unit of skill, the club badge is a squad shell.\n")
    L.append("## 2. Data pipeline\n")
    L.append("| Source | Endpoint | What it gives |\n|---|---|---|\n"
             "| SportyBet factsCenter | `/pcUpcomingEvents` | every booked GT fixture + odds (1X2, DC, O/U) |\n"
             "| SportyBet factsCenter | `/commonThumbnailEvents` | live in-play scores (bulk) |\n"
             "| SportyBet factsCenter | `/event?eventId=` | final score, half-time score, status |\n"
             "| Event-ID backfill | `/event?eventId=` walked downwards | historical results corpus |\n")
    L.append("The official GT Leagues API (`api.gtleagues.com`) answers HTTP 451 to this environment, so all "
             "figures come from SportyBet's licensed feed — which has the advantage that **every fixture the model "
             "scores is by construction a fixture you can actually stake on**.\n")
    L.append("## 3. Model\n")
    L.append("Bivariate Poisson / Dixon-Coles with player-level attack & defence effects:\n")
    L.append("```\nλ_home = exp(μ + h + att[player_h] + att[club_h] − def[player_a] − def[club_a])\n"
             "λ_away = exp(μ     + att[player_a] + att[club_a] − def[player_h] − def[club_h])\n```\n")
    L.append(f"* Club effects ridge-penalised (×6 of player penalty) — squads are normalised, so they act as a diagnostic.\n"
             f"* Exponential time decay, half-life {half_life:.0f} days (a 24/7 league plays ~40 matches/day per roster).\n"
             f"* Dixon-Coles ρ corrects the 0-0/1-0/0-1/1-1 cells.\n"
             f"* Fit by penalised MLE (L-BFGS-B), 12×12 score matrix → all markets derived from one grid.\n")
    L.append(f"* **Blend:** log-linear pooling of model × de-vigged SportyBet price, model weight **{blend_weight:.2f}**. "
             "The market is the stronger single forecaster on esoccer; the model earns weight only where it beats "
             "the price out-of-sample.\n")
    L.append("## 4. Validation (walk-forward, no leakage)\n")
    if s:
        L.append("| Metric | Value |\n|---|---|\n"
                 f"| Log loss (1X2) | {s.get('logloss', float('nan')):.4f} |\n"
                 f"| Brier (1X2) | {s.get('brier', float('nan')):.4f} |\n"
                 f"| 1X2 hit rate | {s.get('acc_1x2', float('nan')):.1%} |\n"
                 f"| Double-chance hit rate | {s.get('acc_dc', float('nan')):.1%} |\n"
                 f"| Over 2.5 hit rate | {s.get('acc_ou25', float('nan')):.1%} |\n"
                 f"| Mean predicted / actual goals | {s.get('pred_goals', float('nan')):.2f} / {s.get('avg_goals', float('nan')):.2f} |\n")
    else:
        L.append("_Not enough results yet for a walk-forward run — see limitations._\n")
    L.append("## 5. Honest limitations\n")
    L.append("* **Sample size.** GT fixtures on SportyBet are booked in small bursts (~10–16 live at a time). "
             "The backfill recovers weeks, not seasons, of results; per-player ratings for players with <10 matches "
             "are shrunk toward the league mean and should not be trusted in isolation.\n"
             "* **No historical odds.** SportyBet serves only *live* prices, so the blend weight and any ROI claim "
             "are calibrated on the model side only until odds snapshots accumulate (the harvester stores a snapshot "
             "every 60 s, so a proper closing-line study becomes possible after a few days).\n"
             "* **Market efficiency.** Esoccer prices are set by traders with the same feed and tighter information "
             "than a public model; a persistent edge is unlikely on 1X2. Edges shown are *estimates against a blended "
             "probability*, not arbitrage.\n"
             "* **Integrity risk.** GT Sports Leagues has faced public accusations of non-competitive play "
             "(Esports News UK, 2022); GT denies them and works with ESIC/Sportradar. Statistical models assume "
             "results reflect skill — that assumption can break in any esoccer league.\n"
             "* **No guarantee of accuracy.** Nothing here is a promise of profit. Forecasts are probabilities, and "
             "the correct discipline is flat staking on identified value, not chasing high-odds multiples.\n")
    open(path, "w").write("\n".join(L))


def main():
    con = W.connect()
    matches = M.load_matches(con)
    model = M.fit(matches) if len(matches) >= 20 else None
    players = player_table(con, model) if model else []
    ev = E.walk_forward(matches) if len(matches) >= 100 else None
    if ev:
        ev["calibration"] = E.calibration(matches)
    base = E.baseline_frequency(matches) if matches else {}
    preds = []
    pj = os.path.join(OUT, "predictions_latest.json")
    if os.path.exists(pj):
        preds = json.load(open(pj)).get("rows", [])
    os.makedirs(OUT, exist_ok=True)
    json.dump(dict(evaluation=ev, baseline=base, n_matches=len(matches),
                   n_predictions=len(preds),
                   generated_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())),
              open(os.path.join(OUT, "summary.json"), "w"), indent=1)
    build_workbook(preds, ev, players, base, matches,
                   os.path.join(OUT, "GT_Leagues_Forecast.xlsx"))
    model_card(ev, base, matches, preds, os.path.join(OUT, "model_card.md"), blend_weight=0.35)
    print("wrote reports/GT_Leagues_Forecast.xlsx, reports/model_card.md, reports/summary.json")


if __name__ == "__main__":
    main()
