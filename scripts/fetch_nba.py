"""Pull NBA game logs, rosters, slates and head-to-head history from ESPN
and save them to data/nba.json for the alt line scanner page.
Runs in GitHub Actions; uses only the Python standard library."""
import json, os, time, urllib.request, concurrent.futures as cf
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

SITE = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"
LOG = "https://site.web.api.espn.com/apis/common/v3/sports/basketball/nba/athletes/"
TZ = ZoneInfo("America/Chicago")
H2H_MAX = 8          # meetings kept per player
SEASONS_BACK = 5     # how far back to look for meetings
KEYS = ["d", "oid", "min", "pts", "reb", "ast", "tpm", "tpa", "fgm", "fga", "fta", "stl", "blk"]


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
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def pair(v):
    a = str(v if v is not None else "0-0").split("-")
    return num(a[0]), num(a[1] if len(a) > 1 else 0)


def parse_log(j):
    if not j:
        return []
    names = j.get("names") or []
    ix = {n: i for i, n in enumerate(names)}
    ev = j.get("events") or {}
    out, seen = [], set()
    for st in j.get("seasonTypes") or []:
        dn = (st.get("displayName") or "").lower()
        if "pre" in dn or "all-star" in dn:
            continue
        for c in st.get("categories") or []:
            for e in c.get("events") or []:
                eid, s = e.get("eventId"), e.get("stats")
                if not eid or not isinstance(s, list) or eid in seen:
                    continue
                seen.add(eid)
                m = ev.get(eid) or {}
                at = lambda k: s[ix[k]] if k in ix and ix[k] < len(s) else None  # noqa: E731
                mins = num(at("minutes"))
                if mins <= 0:
                    continue
                fgm, fga = pair(at("fieldGoalsMade-fieldGoalsAttempted"))
                tpm, tpa = pair(at("threePointFieldGoalsMade-threePointFieldGoalsAttempted"))
                _, fta = pair(at("freeThrowsMade-freeThrowsAttempted"))
                out.append([m.get("gameDate", ""), str((m.get("opponent") or {}).get("id", "")), mins,
                            num(at("points")), num(at("totalRebounds")), num(at("assists")),
                            tpm, tpa, fgm, fga, fta, num(at("steals")), num(at("blocks"))])
    out.sort(key=lambda g: g[0])
    return out


def pmap(fn, items, workers=8):
    with cf.ThreadPoolExecutor(workers) as ex:
        return list(ex.map(fn, items))


def main():
    now = datetime.now(TZ)
    season = now.year + 1 if now.month >= 9 else now.year
    dates = [now.date(), now.date() + timedelta(days=1)]

    tj = get(f"{SITE}/teams") or {}
    teams = [{"id": str(t["team"]["id"]), "ab": t["team"]["abbreviation"]}
             for t in (((tj.get("sports") or [{}])[0].get("leagues") or [{}])[0].get("teams") or [])]
    if len(teams) < 30:
        raise SystemExit(f"Only {len(teams)} teams returned; not overwriting data.")
    ab = {t["id"]: t["ab"] for t in teams}

    def roster(t):
        j = get(f"{SITE}/teams/{t['id']}/roster") or {}
        a = j.get("athletes") or []
        if a and isinstance(a[0], dict) and "items" in a[0]:
            a = [x for grp in a for x in grp["items"]]
        return [{"id": str(p["id"]), "n": p.get("displayName", ""), "pos": (p.get("position") or {}).get("abbreviation", ""),
                 "inj": ((p.get("injuries") or [{}])[0] or {}).get("status", ""), "tid": t["id"]} for p in a]

    players = [p for r in pmap(roster, teams, 6) for p in r]
    print("players", len(players))
    logs = pmap(lambda p: parse_log(get(f"{LOG}{p['id']}/gamelog?season={season}")), players)
    for p, g in zip(players, logs):
        p["g"] = g

    slates, h2h = {}, {}
    past_cache = {}

    def past(pid, s):
        k = (pid, s)
        if k not in past_cache:
            past_cache[k] = parse_log(get(f"{LOG}{pid}/gamelog?season={s}"))
        return past_cache[k]

    for d in dates:
        dk = d.isoformat()
        sj = get(f"{SITE}/scoreboard?dates={d.strftime('%Y%m%d')}") or {}
        games, opp = [], {}
        for e in sj.get("events") or []:
            comp = (e.get("competitions") or [{}])[0]
            cs = comp.get("competitors") or []
            if len(cs) != 2:
                continue
            home = cs[0] if cs[0].get("homeAway") == "home" else cs[1]
            away = cs[1] if home is cs[0] else cs[0]
            h, a = str(home["team"]["id"]), str(away["team"]["id"])
            games.append({"h": h, "a": a, "ha": home["team"].get("abbreviation", ab.get(h, "")),
                          "aa": away["team"].get("abbreviation", ab.get(a, "")),
                          "t": ((comp.get("status") or {}).get("type") or {}).get("shortDetail", "")})
            opp[h], opp[a] = a, h
        slates[dk] = games
        todo = [p for p in players if p["tid"] in opp and len(p["g"]) >= 3]

        def meet(p):
            oid = opp[p["tid"]]
            m = [g for g in reversed(p["g"]) if g[1] == oid]
            for s in range(season - 1, season - 1 - SEASONS_BACK, -1):
                if len(m) >= H2H_MAX:
                    break
                m += [g for g in reversed(past(p["id"], s)) if g[1] == oid]
            return p["id"], m[:H2H_MAX]

        h2h[dk] = dict(pmap(meet, todo))
        print(dk, len(games), "games,", len(todo), "players with H2H")

    out = {"gen": datetime.now(TZ).isoformat(timespec="minutes"), "season": season, "keys": KEYS,
           "teams": teams, "slates": slates, "players": players, "h2h": h2h}
    os.makedirs("data", exist_ok=True)
    with open("data/nba.json", "w") as f:
        json.dump(out, f, separators=(",", ":"))
    print("wrote data/nba.json", os.path.getsize("data/nba.json"), "bytes")


if __name__ == "__main__":
    main()
