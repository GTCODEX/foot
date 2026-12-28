"""
GT Leagues data harvester.

Three jobs, one process (shares a single adaptive rate limiter so we stay
under SportyBet's soft limit):

  1. SNAPSHOT  every SNAPSHOT_SECS: pull all booked GT events + odds, upsert.
  2. RESOLVE   every cycle: re-query events that have kicked off but have no
               final score yet, and store the result once available.
  3. BACKFILL  continuously: walk the Sportradar/Betradar event-id space
               downwards (GT match ids are even), storing every GT event found
               -> builds the historical results corpus used for training.

Run:  python3 src/harvester.py [--backfill-from ID] [--no-backfill]
State: data/scan_state.json  (next_id), data/gt.sqlite (warehouse)
"""
from __future__ import annotations
import argparse, json, os, sys, threading, time
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import warehouse as wh
from sb_client import SportyBetClient, RateLimiter, is_gt, is_esoccer
import leagues

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(HERE, "data")
STATE = os.path.join(DATA, "scan_state.json")
SNAPSHOT_SECS = 60
RESOLVE_SECS = 300
CHUNK = 400          # ids examined per backfill round
WRITE_EVERY = 50     # buffer size before DB write


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def load_state(default_from):
    if os.path.exists(STATE):
        try:
            return json.load(open(STATE))
        except Exception:
            pass
    return {"next_id": default_from, "scanned": 0, "found": 0}


def save_state(st):
    tmp = STATE + ".tmp"
    json.dump(st, open(tmp, "w"))
    os.replace(tmp, STATE)


class Harvester:
    def __init__(self, start_id, do_backfill=True, workers=8, rate=7.0, max_rate=14.0):
        self.limiter = RateLimiter(rate=rate, max_rate=max_rate)
        self.client = SportyBetClient(limiter=self.limiter)
        self.do_backfill = do_backfill
        self.workers = workers
        self.state = load_state(start_id)
        self.stop = threading.Event()
        self._reg_ts = 0.0

    # ---------- job 1: upcoming snapshot (all real eSoccer comps) ----------
    def snapshot(self):
        # bulk sport-wide thumbnail: cheap, carries live scores for in-play events
        thumb = []
        try:
            thumb = self.client.esoccer_thumbnail()
            if thumb:
                con = wh.connect()
                wh.upsert_events(con, [wh.parse_event(e) for e in thumb if is_esoccer(e)])
                con.close()
        except Exception as e:
            log("thumbnail error", e)

        try:
            # refresh periodically, and always absorb anything new in the feed
            stale = (time.time() - self._reg_ts) > 1800
            reg = leagues.discover(self.client, force=stale)
            added = leagues.merge_seen(reg, thumb)
            if added:
                log(f"new competitions discovered: {list(added.values())}")
            self._reg_ts = time.time()
        except Exception as e:
            log("league discovery failed, GT only:", e)
            reg = {leagues.GT_TOURNAMENT_ID: dict(name="GT Leagues", gt=True)}

        total_ev, total_odds, gt_ev = 0, 0, 0
        con = wh.connect()
        for tid, meta in reg.items():
            try:
                events = self.client.events_for(tid)
            except Exception as e:
                log(f"snapshot error {tid}: {e}")
                continue
            if not events:
                continue
            events = [e for e in events if is_esoccer(e)]
            if not events:
                continue
            wh.upsert_events(con, [wh.parse_event(e) for e in events])
            total_odds += sum(wh.store_odds(con, e) for e in events)
            total_ev += len(events)
            if meta.get("gt"):
                gt_ev += len(events)
        con.close()
        con = wh.connect(); wh.checkpoint(con); con.close()
        log(f"snapshot: {total_ev} eSoccer events ({gt_ev} GT), {total_odds} odds rows, "
            f"{len(reg)} competitions")

    # ---------- job 2: resolve finished matches ----------
    def resolve(self):
        con = wh.connect()
        rows = con.execute(
            "SELECT event_id FROM events WHERE cancelled=0 AND (home_score IS NULL "
            "OR status NOT IN ('Ended')) "
            "AND kickoff_ms < ? AND kickoff_ms > ? ORDER BY kickoff_ms DESC LIMIT 150",
            (int(time.time() * 1000) - 20 * 60 * 1000,
             int(time.time() * 1000) - 4 * 3600 * 1000)).fetchall()
        con.close()
        if not rows:
            return
        def work(eid):
            ev = self.client.event(eid)
            return (ev, wh.parse_event(ev)) if ev and is_esoccer(ev) else (None, None)
        done = 0
        with ThreadPoolExecutor(min(4, len(rows))) as ex:
            for ev, row in ex.map(work, [r[0] for r in rows]):
                if row and row.get("home_score") is not None:
                    con = wh.connect(); wh.upsert_events(con, [row]); con.close(); done += 1
        log(f"resolve: {done}/{len(rows)} results stored")

    # ---------- job 3: historical backfill ----------
    def _probe(self, eid):
        ev = self.client.event(eid)
        if ev and is_esoccer(ev):
            return wh.parse_event(ev)
        return None

    def backfill_round(self):
        t_round = time.time()
        start = self.state["next_id"]
        ids = list(range(start, max(start - CHUNK, 2), -2))  # even ids only
        if not ids:
            log("backfill: id space exhausted")
            self.do_backfill = False
            return
        found, buf = 0, []
        with ThreadPoolExecutor(self.workers) as ex:
            for row in ex.map(self._probe, ids):
                if row:
                    buf.append(row); found += 1
                    if len(buf) >= WRITE_EVERY:
                        con = wh.connect(); wh.upsert_events(con, buf); con.close(); buf = []
        if buf:
            con = wh.connect(); wh.upsert_events(con, buf); con.close()
        self.last_round_s = time.time() - t_round
        self.state["next_id"] = ids[-1] - 2
        self.state["scanned"] += len(ids)
        self.state["found"] += found
        save_state(self.state)
        log(f"backfill: ids {start}->{self.state['next_id']} | +{found} esoccer | "
            f"total {self.state['found']} found / {self.state['scanned']} ids | "
            f"rate {self.limiter.rate:.1f}/s ok={self.limiter.ok} blk={self.limiter.blocked}")

    def run_once(self, backfill_rounds=1):
        """One bounded pass: snapshot, resolve, N backfill rounds, then exit.
        This is the mode GitHub Actions runs on a cron - the process must not
        live forever on a runner, the schedule provides the cadence instead."""
        log(f"harvester one-shot: next_id={self.state['next_id']} "
            f"backfill={self.do_backfill} rounds={backfill_rounds}")
        try:
            self.snapshot()
        except Exception as e:
            log(f"snapshot failed: {type(e).__name__}: {e}")
        try:
            self.resolve()
        except Exception as e:
            log(f"resolve failed: {type(e).__name__}: {e}")
        if self.do_backfill:
            for i in range(backfill_rounds):
                try:
                    self.backfill_round()
                except Exception as e:
                    log(f"backfill round {i+1} failed: {type(e).__name__}: {e}")
                    break
        log(f"one-shot done: rate={self.limiter.rate:.1f}/s ok={self.limiter.ok} "
            f"blk={self.limiter.blocked} next_id={self.state['next_id']} "
            f"found={self.state['found']}")
        return self.state

    def run(self):
        log(f"harvester start: next_id={self.state['next_id']} backfill={self.do_backfill}")
        next_snap = next_res = next_beat = 0.0
        while not self.stop.is_set():
            now = time.time()
            if now >= next_snap:
                self.snapshot(); next_snap = now + SNAPSHOT_SECS
            if now >= next_res:
                self.resolve(); next_res = now + RESOLVE_SECS
            if now >= next_beat:
                log(f"heartbeat: rate={self.limiter.rate:.1f}/s ok={self.limiter.ok} "
                    f"blk={self.limiter.blocked} next_id={self.state['next_id']} "
                    f"found={self.state['found']}")
                next_beat = now + 120
            if self.do_backfill:
                self.backfill_round()
            else:
                time.sleep(2)


def current_max_id(client):
    evs = client.gt_events()
    if not evs:
        return 78171600
    return max(int(e["eventId"].split(":")[-1]) for e in evs) + 4


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--backfill-from", type=int, default=0)
    ap.add_argument("--no-backfill", action="store_true")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--rate", type=float, default=7.0)
    ap.add_argument("--max-rate", type=float, default=14.0)
    ap.add_argument("--once", action="store_true",
                    help="snapshot + resolve + one backfill round, then exit (CI mode)")
    ap.add_argument("--backfill-rounds", type=int, default=1,
                    help="backfill rounds to run in --once mode")
    a = ap.parse_args()
    boot = SportyBetClient()
    start = a.backfill_from or load_state(current_max_id(boot))["next_id"]
    if not a.backfill_from and not os.path.exists(STATE):
        start = current_max_id(boot)
    h = Harvester(start, do_backfill=not a.no_backfill, workers=a.workers,
                  rate=a.rate, max_rate=a.max_rate)
    if a.once:
        h.run_once(backfill_rounds=a.backfill_rounds)
    else:
        h.run()
