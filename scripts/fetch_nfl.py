"""Pull NFL game logs, rosters, this week's slate and head-to-head history
from ESPN and save them to data/nfl.json for the alt line scanner page.
Runs in GitHub Actions; uses only the Python standard library."""
import json, os, time, urllib.request, concurrent.futures as cf
from datetime import datetime
from zoneinfo import ZoneInfo

SITE = "https://site.api.espn.com/apis/site/v2/sports/football/nfl"
LOG = "https://site.web.api.espn.com/apis/common/v3/sports/football/nfl/athletes/"
TZ = ZoneInfo("America/Chicago")
H2H_MAX = 8
SEASONS_BACK = 5
SKILL = {"QB": "QB", "RB": "RB", "FB": "RB", "WR": "WR", "TE": "TE"}
# compact game record, in this order
KEYS = ["d", "oid", "cmp", "patt", "pyd", "ptd", "int", "ratt", "ryd", "rtd", "rec", "tgt", "recyd", "rectd"]
SRC = ["completions", "passingAttempts", "passingYards", "passingTouchdowns", "interceptions",
       "rushingAttempts", "rushingYards", "rushingTouchdowns",
       "receptions", "receivingTargets", "receivingYards", "receivingTouchdowns"]


def get(url, tries=4):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 alt-line-scanner"})
            with urllib.request.urlopen(req, timeout=25) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:  # noqa: BLE001
            if i == tries - 1:
                print("FAILED", url, e)
                return None
            time.sleep(1.5 * (i + 1))


def num(v):
    try:
        return float(str(v).replace(",", ""))
    except (TypeError, ValueError):
        return 0.0


def parse_log(j):
    if not j:
        return []
    names = j.get("names") or []
    ix = {n: i for i, n in enumerate(names)}
    ev = j.get("events") or {}
    out, seen = [], set()
    for st in j.get("seasonTypes") or []:
        if "pre" in (st.get("displayName") or "").lower():
            continue
        for c in st.get("categories") or []:
            for e in c.get("events") or []:
                eid, s = e.get("eventId"), e.get("stats")
                if not eid or not isinstance(s, list) or eid in seen:
                    continue
                seen.add(eid)
                m = ev.get(eid) or {}
                vals = [num(s[ix[k]]) if k in ix and ix[k] < len(s) else 0.0 for k in SRC]
                out.append([m.get("gameDate", ""), str((m.get("opponent") or {}).get("id", ""))] + vals)
    out.sort(key=lambda g: g[0])
    return out


def pmap(fn, items, workers=8):
    with cf.ThreadPoolExecutor(workers) as ex:
        return list(ex.map(fn, items))


def slate():
    j = get(f"{SITE}/scoreboard") or {}

    def open_games(sj):
        gs = []
        for e in sj.get("events") or []:
            comp = (e.get("competitions") or [{}])[0]
            st = (comp.get("status") or {}).get("type") or {}
            if st.get("state") not in ("pre", "in"):
                continue
            cs = comp.get("competitors") or []
            if len(cs) != 2:
                continue
            home = cs[0] if cs[0].get("homeAway") == "home" else cs[1]
            away = cs[1] if home is cs[0] else cs[0]
            gs.append({"h": str(home["team"]["id"]), "a": str(away["team"]["id"]),
                       "ha": home["team"].get("abbreviation", ""), "aa": away["team"].get("abbreviation", ""),
                       "t": st.get("shortDetail", "")})
        return gs

    games = open_games(j)
    wk = (j.get("week") or {}).get("number")
    stype = (j.get("season") or {}).get("type", 2)
    if not games and wk:
        j2 = get(f"{SITE}/scoreboard?week={wk + 1}&seasontype={stype}") or {}
        games, wk = open_games(j2), (j2.get("week") or {}).get("number", wk + 1)
    label = ("Week %s" % wk) if stype == 2 else ("Playoffs" if stype == 3 else "Week %s" % wk)
    return label, games


def main():
    now = datetime.now(TZ)
    season = now.year if now.month >= 8 else now.year - 1

    tj = get(f"{SITE}/teams") or {}
    teams = [{"id": str(t["team"]["id"]), "ab": t["team"]["abbreviation"]}
             for t in (((tj.get("sports") or [{}])[0].get("leagues") or [{}])[0].get("teams") or [])]
    if len(teams) < 32:
        raise SystemExit(f"Only {len(teams)} NFL teams returned; not overwriting data.")

    def roster(t):
        j = get(f"{SITE}/teams/{t['id']}/roster") or {}
        a = j.get("athletes") or []
        if a and isinstance(a[0], dict) and "items" in a[0]:
            a = [x for grp in a for x in grp["items"]]
        out = []
        for p in a:
            pos = (p.get("position") or {}).get("abbreviation", "")
            if pos not in SKILL:
                continue
            out.append({"id": str(p["id"]), "n": p.get("displayName", ""), "pos": SKILL[pos],
                        "inj": ((p.get("injuries") or [{}])[0] or {}).get("status", ""), "tid": t["id"]})
        return out

    players = [p for r in pmap(roster, teams, 6) for p in r]
    print("NFL skill players", len(players))
    logs = pmap(lambda p: parse_log(get(f"{LOG}{p['id']}/gamelog?season={season}")), players)
    for p, g in zip(players, logs):
        p["g"] = g

    label, games = slate()
    opp = {}
    for g in games:
        opp[g["h"]], opp[g["a"]] = g["a"], g["h"]
    past_cache = {}

    def past(pid, s):
        if (pid, s) not in past_cache:
            past_cache[(pid, s)] = parse_log(get(f"{LOG}{pid}/gamelog?season={s}"))
        return past_cache[(pid, s)]

    def meet(p):
        oid = opp[p["tid"]]
        m = [g for g in reversed(p["g"]) if g[1] == oid]
        for s in range(season - 1, season - 1 - SEASONS_BACK, -1):
            if len(m) >= H2H_MAX:
                break
            m += [g for g in reversed(past(p["id"], s)) if g[1] == oid]
        return p["id"], m[:H2H_MAX]

    todo = [p for p in players if p["tid"] in opp and len(p["g"]) >= 2]
    h2h = dict(pmap(meet, todo))
    print(label, len(games), "open games,", len(todo), "players with H2H")

    out = {"gen": datetime.now(TZ).isoformat(timespec="minutes"), "sport": "nfl", "season": season, "keys": KEYS,
           "teams": teams, "slate": {"label": label, "games": games}, "players": players, "h2h": h2h}
    os.makedirs("data", exist_ok=True)
    with open("data/nfl.json", "w") as f:
        json.dump(out, f, separators=(",", ":"))
    print("wrote data/nfl.json", os.path.getsize("data/nfl.json"), "bytes")


if __name__ == "__main__":
    main()
