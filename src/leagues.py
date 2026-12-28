"""
eSoccer competition registry.

`sportList` shows four real (non-virtual) competitions under sr:sport:137:

    GT Leagues                 sr:tournament:33496            <- the stakable one
    Esoccer H2H GG League      sr:tournament:DM1x2M3...       <- same game, different players
    ESportsBattle (many)       sr:tournament:B*               <- incl. an explicit "2x6" league

Only GT Leagues is bookable per the user's SportyBet requirement, but the *other*
competitions use the same game, the same 95-rated squads and the same 2 x 6 min
clock, and they share players with GT (Andrew, Sheva, Groma all appear in both
GT Leagues and Volta World Cup B).  They are therefore used as extra data:

  * structural priors (goal rates, draw rate, home edge, market margin)
  * direct player ratings, because a nickname is a person, not a club

Virtual eComp events are excluded: they are RNG simulations, not human play.
"""
from __future__ import annotations
import json, os, time

GT_TOURNAMENT_ID = "sr:tournament:33496"
CACHE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                     "data", "leagues.json")
CACHE_TTL = 1800          # competitions are created continuously; refresh every 30 min


def discover(client, force=False):
    """Return {tournament_id: {name, league, format, gt}} for all real eSoccer comps."""
    if not force and os.path.exists(CACHE):
        age = time.time() - os.path.getmtime(CACHE)
        if age < CACHE_TTL:
            try:
                return json.load(open(CACHE))
            except Exception:
                pass
    out = {}
    sl = client.sport_list() or []
    for sport in sl:
        if sport.get("id") != "sr:sport:137":
            continue
        for cat in sport.get("categories") or []:
            cname = cat.get("name") or ""
            virtual = "virtual" in cname.lower()
            for t in cat.get("tournaments") or []:
                if not t.get("id"):
                    continue
                name = t.get("name") or ""
                if virtual or "virtual" in name.lower():
                    continue
                fmt = "2x6" if "2x6" in name.lower() else "unknown"
                out[t["id"]] = dict(name=name, league=cname, format=fmt,
                                    gt=(t["id"] == GT_TOURNAMENT_ID),
                                    events=t.get("eventSize") or 0)
    # GT may not be advertised in the cached list; always include it
    out.setdefault(GT_TOURNAMENT_ID, dict(name="GT Leagues", league="GT Sports League",
                                          format="2x6", gt=True, events=0))
    os.makedirs(os.path.dirname(CACHE), exist_ok=True)
    json.dump(out, open(CACHE, "w"), indent=1)
    return out


def merge_seen(reg, events, save=True):
    """
    Add any competition that turns up in the live feed but is not in the registry
    yet. New ESportsBattle competitions appear several times a day, so discovery
    alone is not enough - the feed always wins.
    """
    added = {}
    for e in events or []:
        t = (((e.get("sport") or {}).get("category") or {}).get("tournament") or {})
        tid, name = t.get("id"), t.get("name") or ""
        if not tid or tid in reg:
            continue
        if "virtual" in name.lower() or "ecomp" in name.lower():
            continue
        reg[tid] = dict(name=name, league="seen in feed", format="2x6" if "2x6" in name.lower() else "unknown",
                        gt=(tid == GT_TOURNAMENT_ID), events=0)
        added[tid] = name
    if added and save:
        os.makedirs(os.path.dirname(CACHE), exist_ok=True)
        json.dump(reg, open(CACHE, "w"), indent=1)
    return added


def all_tournament_ids(reg):
    return list(reg.keys())


def gt_ids(reg):
    return [tid for tid, v in reg.items() if v.get("gt")]


def aux_ids(reg):
    return [tid for tid, v in reg.items() if not v.get("gt")]


if __name__ == "__main__":
    import sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from sb_client import SportyBetClient
    reg = discover(SportyBetClient(), force=True)
    for k, v in sorted(reg.items(), key=lambda x: (not x[1]["gt"], x[1]["name"])):
        print(f'{"GT " if v["gt"] else "   "} {k:70} {v["name"][:40]:42} fmt={v["format"]:8} ev={v["events"]}')
