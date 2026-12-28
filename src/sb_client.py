"""
SportyBet public factsCenter client (GT Leagues / eFootball).

Endpoints discovered by inspecting www.sportybet.com front-end bundles:
  GET /api/{locale}/factsCenter/sportList            -> sports, categories, tournaments
  GET /api/{locale}/factsCenter/pcUpcomingEvents     -> upcoming events + odds (bulk, 1 call)
  GET /api/{locale}/factsCenter/liveOrPrematchEvents -> in-play + upcoming
  GET /api/{locale}/factsCenter/event?eventId=...    -> single event, includes final score when Ended

The single-event endpoint is the only way to read *finished* results, and it is
soft rate-limited (HTTP 202 / empty body when hammered). This client therefore
implements an adaptive token bucket: it speeds up while responses are clean and
backs off globally for a cool-down window when 202s appear.
"""
from __future__ import annotations
import json, random, threading, time, urllib.parse, urllib.request, urllib.error

BASE = "https://www.sportybet.com/api/{locale}/factsCenter"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-NG,en;q=0.9",
    "Referer": "https://www.sportybet.com/ng/sport/eFootball",
    "Origin": "https://www.sportybet.com",
}

EFOOTBALL_SPORT_ID = "sr:sport:137"
GT_TOURNAMENT_ID = "sr:tournament:33496"
GT_CATEGORY_NAME = "GT Sports League"


class RateLimiter:
    """Global adaptive token bucket shared by all worker threads."""

    def __init__(self, rate=5.0, min_rate=2.0, max_rate=11.0):
        self.rate = rate
        self.min_rate = min_rate
        self.max_rate = max_rate
        self.next_ok = time.time()
        self.lock = threading.Lock()
        self.pause_until = 0.0
        self.ok = 0
        self.blocked = 0

    def acquire(self):
        while True:
            with self.lock:
                now = time.time()
                if now < self.pause_until:
                    wait = self.pause_until - now
                    if wait > 120.0:          # stale pause after clock jump
                        self.pause_until = 0.0
                        wait = 0.0
                else:
                    wait = max(0.0, self.next_ok - now)
                    if wait == 0.0:
                        self.next_ok = now + 1.0 / self.rate
                        return
                    if wait > 30.0:
                        # clock skew or wedged bucket -> resynchronise
                        self.next_ok = now
                        wait = 0.0
            time.sleep(min(wait, 1.0) + random.uniform(0, 0.01))

    def report_ok(self):
        with self.lock:
            self.ok += 1
            if self.rate < self.max_rate:
                self.rate = min(self.max_rate, self.rate * 1.001)

    def report_block(self, cooldown=25.0):
        with self.lock:
            self.blocked += 1
            # multiplicative decrease + global cool-down
            self.rate = max(self.min_rate, self.rate * 0.7)
            self.pause_until = max(self.pause_until, time.time() + cooldown)


class SportyBetClient:
    def __init__(self, locale="ng", limiter=None, timeout=20, retries=3):
        self.locale = locale
        self.limiter = limiter or RateLimiter()
        self.timeout = timeout
        self.retries = retries

    def _get(self, path, params=None):
        url = BASE.format(locale=self.locale) + path
        if params:
            url += "?" + urllib.parse.urlencode(params, safe=":,|")
        last = None
        for _ in range(self.retries):
            self.limiter.acquire()
            try:
                req = urllib.request.Request(url, headers=HEADERS)
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    body = r.read().decode("utf-8", "replace")
                    if r.status == 200 and body.strip():
                        self.limiter.report_ok()
                        data = json.loads(body)
                        if data.get("bizCode") == 10000:
                            return data.get("data")
                        return None
                    # 202 / empty -> soft block
                    self.limiter.report_block()
                    last = "soft-block-%s" % r.status
            except urllib.error.HTTPError as e:
                if e.code in (429, 503, 502, 504):
                    self.limiter.report_block()
                    last = "http-%s" % e.code
                    continue
                return None
            except Exception as e:  # timeout, reset, json
                last = type(e).__name__
                time.sleep(1.5 + random.random())
        return None

    # ---- bulk feeds -------------------------------------------------
    def sport_list(self):
        return self._get("/sportList")

    def gt_events(self, market_id="1,18,10,11,60100", page_size=100):
        """All currently-booked GT Leagues events with odds."""
        out, page, seen = [], 1, set()
        while page <= 10:
            d = self._get("/pcUpcomingEvents", {
                "sportId": EFOOTBALL_SPORT_ID,
                "tournamentId": GT_TOURNAMENT_ID,
                "marketId": market_id,
                "pageSize": page_size,
                "pageNum": page,
                "option": 1,
            })
            if not d:
                break
            got = 0
            for t in d.get("tournaments") or []:
                for ev in t.get("events") or []:
                    if ev["eventId"] not in seen:
                        seen.add(ev["eventId"]); out.append(ev); got += 1
            total = d.get("totalNum") or 0
            if got == 0 or len(seen) >= total:
                break
            page += 1
        return out

    def live_events(self, market_id="1,18,10,11,60100", page_size=100):
        return self._get("/liveOrPrematchEvents", {
            "sportId": EFOOTBALL_SPORT_ID, "marketId": market_id,
            "pageSize": page_size, "pageNum": 1, "option": 1,
        })

    def gt_thumbnail(self):
        """Bulk feed of live + upcoming GT events (includes in-play scores)."""
        d = self._get("/commonThumbnailEvents", {
            "sportId": EFOOTBALL_SPORT_ID, "tournamentId": GT_TOURNAMENT_ID,
            "pageSize": 100, "pageNum": 1,
        })
        out = []
        for t in (d or []):
            if isinstance(t, dict):
                out.extend(t.get("events") or [])
        return out


    # ---- multi-competition eSoccer -----------------------------------
    def events_for(self, tournament_id, market_id="1,18,10,11,60100", page_size=100):
        """Upcoming/in-play events for one tournament id."""
        out, page, seen = [], 1, set()
        while page <= 10:
            d = self._get("/pcUpcomingEvents", {
                "sportId": EFOOTBALL_SPORT_ID, "tournamentId": tournament_id,
                "marketId": market_id, "pageSize": page_size, "pageNum": page,
                "option": 1,
            })
            if not d:
                break
            got = 0
            for ev in _flatten_events(d):
                if ev.get("eventId") and ev["eventId"] not in seen:
                    seen.add(ev["eventId"]); out.append(ev); got += 1
            total = d.get("totalNum") or 0
            if got == 0 or len(seen) >= total:
                break
            page += 1
        return out

    def esoccer_thumbnail(self, page_size=100):
        """One call, every sport-137 event the book is showing (live + upcoming)."""
        d = self._get("/commonThumbnailEvents", {
            "sportId": EFOOTBALL_SPORT_ID, "pageSize": page_size, "pageNum": 1,
        })
        return _flatten_events(d or [])

    # ---- single event -----------------------------------------------
    def event(self, event_id, product_id=3):
        """event_id may be 'sr:match:123' or 123. Returns dict or None."""
        eid = str(event_id)
        if not eid.startswith("sr:match:"):
            eid = "sr:match:" + eid
        return self._get("/event", {"eventId": eid, "productId": product_id})


def _flatten_events(obj, acc=None):
    """Recursively collect every dict that looks like an event out of a nested feed."""
    if acc is None:
        acc = []
    if isinstance(obj, dict):
        if obj.get("eventId") and ("homeTeamName" in obj or "estimateStartTime" in obj):
            acc.append(obj)
            return acc
        for v in obj.values():
            _flatten_events(v, acc)
    elif isinstance(obj, list):
        for v in obj:
            _flatten_events(v, acc)
    return acc


def is_esoccer(event: dict) -> bool:
    """True for any real eSoccer (sr:sport:137) event, virtual eComp excluded."""
    if not event:
        return False
    sid = ((event.get("sport") or {}).get("id"))
    cat = (((event.get("sport") or {}).get("category")) or {})
    name = ((cat.get("tournament") or {}).get("name") or "").lower()
    if "virtual" in name or "ecomp" in name:
        return False
    return sid == EFOOTBALL_SPORT_ID


def is_gt(event: dict) -> bool:
    cat = (((event or {}).get("sport") or {}).get("category") or {})
    return cat.get("name") == GT_CATEGORY_NAME
