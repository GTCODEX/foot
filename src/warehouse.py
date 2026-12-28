"""SQLite warehouse for GT Leagues events, results and odds snapshots."""
from __future__ import annotations
import json, os, re, sqlite3, threading, time

DB_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "gt.sqlite")

NAME_RE = re.compile(r"^\s*(?P<team>.*?)\s*\((?P<player>[^)]*)\)\s*$")

def split_name(full: str):
    """"Manchester City FC (Crysis)" -> ("Manchester City FC", "Crysis")"""
    if not full:
        return (None, None)
    m = NAME_RE.match(full)
    if m:
        return (m.group("team").strip(), m.group("player").strip())
    return (full.strip(), None)

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
  event_id TEXT PRIMARY KEY,
  kickoff_utc TEXT,
  kickoff_ms INTEGER,
  home_full TEXT, away_full TEXT,
  home_team TEXT, away_team TEXT,
  home_player TEXT, away_player TEXT,
  home_score INTEGER, away_score INTEGER,
  ht_home INTEGER, ht_away INTEGER,
  status TEXT, period TEXT, played_seconds TEXT,
  tournament_id TEXT, tournament_name TEXT,
  cancelled INTEGER DEFAULT 0,
  first_seen TEXT, last_seen TEXT, source TEXT
);
CREATE INDEX IF NOT EXISTS ix_events_kick ON events(kickoff_ms);
CREATE INDEX IF NOT EXISTS ix_events_players ON events(home_player, away_player);

CREATE TABLE IF NOT EXISTS odds (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  event_id TEXT, collected_at TEXT, minutes_to_ko REAL,
  market_id TEXT, market_desc TEXT,
  outcome_id TEXT, outcome_desc TEXT,
  odds REAL, fair_prob REAL,
  bookmaker_prob REAL,
  UNIQUE(event_id, collected_at, market_id, outcome_id)
);
CREATE INDEX IF NOT EXISTS ix_odds_event ON odds(event_id);

CREATE TABLE IF NOT EXISTS scan_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  started TEXT, direction TEXT, from_id INTEGER, to_id INTEGER,
  scanned INTEGER, found INTEGER, note TEXT
);
"""

FINAL_STATUSES = ("Ended", "Retired", "Awarded", "After Extra Time", "After Penalties")


def is_final(status) -> bool:
    """A result is only real once the match is over. 'Not start' carries a 0:0
    placeholder score in the feed and must never be trained on."""
    return (status or "") in FINAL_STATUSES


def checkpoint(con):
    """Fold the WAL back into the main file so a snapshot cannot lose rows."""
    try:
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    except Exception:
        pass


def connect(path=DB_PATH):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    con = sqlite3.connect(path, timeout=60)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.executescript(SCHEMA)
    return con

def _utc(ms):
    if not ms:
        return None
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ms / 1000))

def parse_event(ev: dict) -> dict:
    """Normalise a SportyBet `event` payload into an events-table row."""
    hs = as_ = ht_h = ht_a = None
    score = ev.get("setScore")
    if score and ":" in score:
        a, b = score.split(":")[:2]
        hs, as_ = int(a), int(b)
    gs = ev.get("gameScore") or []
    if gs and isinstance(gs[0], str) and ":" in gs[0]:
        a, b = gs[0].split(":")[:2]
        try:
            ht_h, ht_a = int(a), int(b)
        except ValueError:
            ht_h = ht_a = None
    terms = (((ev.get("sport") or {}).get("category") or {}).get("tournament") or {})
    home_team, home_player = split_name(ev.get("homeTeamName") or "")
    away_team, away_player = split_name(ev.get("awayTeamName") or "")
    ko = ev.get("estimateStartTime")
    status = ev.get("matchStatus") or ""
    return dict(
        event_id=ev.get("eventId"), kickoff_utc=_utc(ko), kickoff_ms=ko,
        home_full=ev.get("homeTeamName"), away_full=ev.get("awayTeamName"),
        home_team=home_team, away_team=away_team,
        home_player=home_player, away_player=away_player,
        home_score=hs, away_score=as_, ht_home=ht_h, ht_away=ht_a,
        status=status, period=ev.get("period"), played_seconds=ev.get("playedSeconds"),
        tournament_id=terms.get("id"), tournament_name=terms.get("name"),
        cancelled=1 if status in ("Cancelled", "Abandoned", "Postponed") else 0,
        first_seen=None, last_seen=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        source="sportybet",
    )

def upsert_events(con, rows):
    if not rows:
        return 0
    cols = list(rows[0].keys())
    q = (f"INSERT INTO events ({','.join(cols)}) VALUES ({','.join('?'*len(cols))}) "
         f"ON CONFLICT(event_id) DO UPDATE SET " +
         ",".join(f"{c}=COALESCE(excluded.{c},{c})" for c in cols if c != "event_id"))
    con.executemany(q, [tuple(r.get(c) for c in cols) for r in rows])
    con.commit()
    return len(rows)

def store_odds(con, ev: dict, now_iso=None):
    """Persist every priced outcome for an event (one snapshot per call)."""
    now_iso = now_iso or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    ko = ev.get("estimateStartTime")
    mtk = round((ko / 60000.0) - time.time() / 60.0, 1) if ko else None
    rows = []
    for m in ev.get("markets") or []:
        outs = m.get("outcomes") or []
        # de-vig: proportional normalisation of 1/odds
        raw = []
        for o in outs:
            try:
                raw.append(1.0 / float(o.get("odds")))
            except (TypeError, ValueError, ZeroDivisionError):
                raw.append(None)
        tot = sum(x for x in raw if x)
        for o, imp in zip(outs, raw):
            rows.append((ev.get("eventId"), now_iso, mtk, m.get("id"), m.get("desc"),
                         o.get("id"), o.get("desc"), float(o.get("odds") or 0),
                         (imp / tot) if (imp and tot) else None,
                         float(o.get("probability") or 0) or None))
    if rows:
        con.executemany(
            "INSERT OR IGNORE INTO odds (event_id,collected_at,minutes_to_ko,market_id,market_desc,"
            "outcome_id,outcome_desc,odds,fair_prob,bookmaker_prob) VALUES (?,?,?,?,?,?,?,?,?,?)", rows)
        con.commit()
    return len(rows)
