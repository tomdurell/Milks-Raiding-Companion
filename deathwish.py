"""Raiding Companion, the planner for WoW Forever.

A small desktop app. Reads your guild's latest Hyjal Summit, Barrow Deeps and
Onyxia's Lair logs from Warcraft Logs and works out the boss health % at which
to press Death Wish. Standard library only (Python 3.9+).
"""
import base64, bisect, calendar, csv, hashlib, json, os, queue, re, sys, threading, time, traceback, webbrowser
import urllib.error, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("DW_DATA", HERE)
CONFIG = os.path.join(DATA, "config.json")
RESULTS = os.path.join(DATA, "results.json")
CACHE = os.path.join(DATA, "cache")
SIM = os.path.join(DATA, "sim.json")
SITE = os.environ.get("DW_SITE", "https://forever.warcraftlogs.com")

DURATION, COOLDOWN, EXECUTE = 30, 180, 20    # Death Wish seconds, cooldown seconds, boss health %
MIN_LEFT = 15                                # don't hold Death Wish for less of the fight than this
SAME_NIGHT = 12 * 3600 * 1000                # a raid split over two logs counts as one night
LOOK_BACK = 60 * 86400 * 1000
SHOWN = 5                   # logs listed for each raid
AVERAGED = 5                # kills of a boss that go into an average
HEALTHY_SPEED = 50          # a healthy kill was faster than half of all guilds' kills, and has few deaths: see healthy()

DEFAULTS = {"client_id": "", "client_secret": "", "guild_url": "", "character": "",
            "end_early": 0, "addons_dir": "",
            "ticks": {},     # {log code: True or False}, for logs ticked or unticked by hand
            "calc": "latest",    # time each boss from its newest kill, or "average" for its last few
            "healthy": False,    # only use healthy kills, where a boss has any
            "outdated": False,   # also use kills from before a boss was last nerfed
            "view": "mine",  # list only the logs with your character in, or "guild" for all of them
            "min_dps": 3}    # where the add-on's own setting for this, in My BiS, starts from

# Only these bosses are ever shown. Bosses are matched by encounter, not by the zone written
# in the log, because some logs carry the wrong zone (Barrow Deeps labelled as Ahn'Qiraj).
RAIDS = {
    "Hyjal Summit": (range(3337, 3350), [
        "Bandalar, Summit Guardian", "Old Gloomlurker", "Gharalis the Abyssal", "Kathris the Haunted",
        "Ancient of Decay", "Time-Lost Battalion", "Sylvestris Dusksong", "Anara Chillwind",
        "Elder Minderel", "Tracker Stillwind", "Council of Thorns", "Nythus the Dreambound", "The Wild King"]),
    "The Barrow Deeps": (range(3483, 3492), [
        "Chillhowl", "Amethrax", "Elder Tangleclaw", "Khalith the Dreadspinner", "Well of Sorrow",
        "Ravus and Darlissa", "Del'lynar Songwood", "Sonya Darkhallow", "Umbrinoth"]),
    "Onyxia's Lair": ((251084, 301084), ["Onyxia"]),
}


class UserError(Exception):
    """A problem the user can fix; the message is shown in the app."""


# ---------------------------------------------------------------- settings

def read_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return default


def load_config():
    cfg = dict(DEFAULTS)
    cfg.update({k: v for k, v in read_json(CONFIG, {}).items() if k in DEFAULTS})
    return cfg


def write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=2 if path == CONFIG else None)
    os.replace(tmp, path)


def parse_guild(url):
    """Guild page address -> arguments for the reports query."""
    path = urllib.parse.unquote(urllib.parse.urlparse(url).path)
    m = re.search(r"/guild/(?:reports-list|id)/(\d+)", path)
    if m:
        return {"guildID": int(m.group(1))}
    m = re.search(r"/guild/([^/]+)/([^/]+)/([^/]+)", path)
    if m:
        return {"guildServerRegion": m.group(1), "guildServerSlug": m.group(2),
                "guildName": m.group(3).replace("-", " ").replace("+", " ")}
    raise UserError("That doesn't look like a guild page address. Open your guild on "
                    f"{SITE} and copy the address, e.g. {SITE}/guild/eu/normal/your-guild")


# ---------------------------------------------------------------- Warcraft Logs

class WCL:
    def __init__(self, cfg):
        self.cfg = cfg
        self.token = None

    def _send(self, req):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")
            if e.code == 429:
                raise UserError("Warcraft Logs says this key has used its hourly allowance. "
                                "Try again in an hour; finished downloads are kept.")
            if e.code == 401 and re.search(r"opted|rate limit", body, re.I):
                raise UserError(f"Your key needs one more click: open {SITE}/profile, find the "
                                "Web API section and press 'Use New Limits'. Then try again.")
            if e.code in (400, 401) and req.full_url.endswith("/oauth/token"):
                raise UserError("Warcraft Logs refused the client ID or secret. Check both.")
            if e.code == 401:
                raise UserError("Warcraft Logs refused the request (401). Check your key in Settings.")
            raise UserError(f"Warcraft Logs returned an error ({e.code}). {body[:200]}")
        except (urllib.error.URLError, TimeoutError) as e:
            raise UserError(f"Couldn't reach Warcraft Logs: {getattr(e, 'reason', e)}")
        except ValueError:
            raise UserError("Warcraft Logs sent back something that wasn't data. Try again shortly.")

    def token_request(self, form):
        if not (self.cfg["client_id"] and self.cfg["client_secret"]):
            raise UserError("Add your Warcraft Logs client ID and secret first.")
        cred = f"{self.cfg['client_id']}:{self.cfg['client_secret']}".encode()
        return self._send(urllib.request.Request(
            SITE + "/oauth/token", data=urllib.parse.urlencode(form).encode(),
            headers={"Authorization": "Basic " + base64.b64encode(cred).decode(),
                     "User-Agent": "DeathWishPlanner/2.0"}))

    def query(self, q, variables):
        if not self.token:
            self.token = self.token_request({"grant_type": "client_credentials"})["access_token"]
        out = self._send(urllib.request.Request(
            SITE + "/api/v2/client",
            data=json.dumps({"query": q, "variables": variables}).encode(),
            headers={"Authorization": "Bearer " + self.token,
                     "Content-Type": "application/json", "User-Agent": "DeathWishPlanner/2.0"}))
        if out.get("errors"):
            msg = out["errors"][0].get("message", "unknown error")
            raise UserError(f"Warcraft Logs: {msg}")
        return out["data"]


Q_REPORTS = """query($guildID:Int,$guildName:String,$guildServerSlug:String,$guildServerRegion:String,
 $startTime:Float,$page:Int){reportData{reports(guildID:$guildID,guildName:$guildName,
 guildServerSlug:$guildServerSlug,guildServerRegion:$guildServerRegion,startTime:$startTime,
 limit:25,page:$page){has_more_pages data{code title startTime endTime zone{id name}}}}}"""

Q_REPORT = """query($code:String!){reportData{report(code:$code){
 fights(killType:Kills){id name encounterID startTime endTime size gameZone{id name}
  friendlyPlayers enemyNPCs{id gameID}}
 masterData{actors{id name type subType gameID}}}}}"""

Q_EVENTS = """query($code:String!,$fight:[Int],$start:Float,$end:Float,$target:Int){
 reportData{report(code:$code){events(dataType:DamageDone,fightIDs:$fight,startTime:$start,
 endTime:$end,targetID:$target,includeResources:true,limit:10000){data nextPageTimestamp}}}}"""


Q_CLEAN = """query($code:String!,$end:Float!){reportData{report(code:$code){
 fights{id encounterID startTime kill}
 events(dataType:Deaths,killType:Kills,startTime:0,endTime:$end,limit:10000){data}}}}"""

Q_PARSES = """query($code:String!){reportData{report(code:$code){rankings(compare:Parses)}}}"""


def cached(key, make):
    path = os.path.join(CACHE, hashlib.sha1(key.encode()).hexdigest() + ".json")
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        val = make()
        if val:   # an empty answer may just mean the log is still being processed
            write_json(path, val)
        return val


def fetch_events(wcl, code, fight, target):
    events, start = [], fight["startTime"]
    while start is not None:
        page = wcl.query(Q_EVENTS, {"code": code, "fight": [fight["id"]], "start": start,
                                    "end": fight["endTime"], "target": target})
        page = page["reportData"]["report"]["events"]
        events += page["data"] or []
        nxt = page.get("nextPageTimestamp")
        start = nxt if nxt is not None and nxt > start else None
    return events


def health_series(events, fight_start):
    """Damage events on one enemy -> {'points': [[seconds, health %], ...], 'estimated': bool}.

    Uses the health logged with each hit. If the log lacks it, estimates health
    from the running total of damage taken (assumes no healing).
    """
    pts, total, running = [], 0, []
    for e in events:
        t = (e["timestamp"] - fight_start) / 1000
        total += (e.get("amount") or 0) + (e.get("absorbed") or 0)
        running.append((t, total))
        res = e.get("targetResources") or (e if e.get("resourceActor") == 2 else None)
        if res and res.get("maxHitPoints"):
            pts.append([t, 100 * (res.get("hitPoints") or 0) / res["maxHitPoints"]])
    if len(pts) >= 10:
        if running[-1][0] > pts[-1][0] and pts[-1][1] < 3:         # the killing blow may carry no health
            pts.append([running[-1][0], 0.0])
        return {"points": pts, "estimated": False}
    if not total:
        return None
    return {"points": [[t, 100 * (1 - d / total)] for t, d in running], "estimated": True}


def fetch_targets(wcl, code, fight, actors):
    """Health history of each boss in a kill (council fights have several)."""
    npcs = {n["id"]: n["gameID"] for n in fight.get("enemyNPCs") or []}
    info = {a["id"]: a for a in actors}
    ids = [i for i in npcs if info.get(i, {}).get("subType") == "Boss"]
    ids = ids or [i for i in npcs if info.get(i, {}).get("name") == fight["name"]]
    groups = {i: fetch_events(wcl, code, fight, i) for i in ids[:8]}
    groups = {i: ev for i, ev in groups.items() if ev}
    if not groups:   # boss not labelled: read everything, keep the enemy that took most damage
        by = {}
        for e in fetch_events(wcl, code, fight, None):
            if e.get("targetID") in npcs:
                by.setdefault(e["targetID"], []).append(e)
        if by:
            top = max(by, key=lambda i: sum(e.get("amount") or 0 for e in by[i]))
            groups = {top: by[top]}
    out = []
    for i, ev in groups.items():
        s = health_series(ev, fight["startTime"])
        if s:
            s.update(key=str(npcs.get(i, i)), name=info.get(i, {}).get("name", fight["name"]))
            out.append(s)
    return out


def fetch_finisher(wcl, code, fight, actors, end):
    """The enemy being fought after the listed bosses are beaten, if any.

    Some fights finish on something the log doesn't mark as a boss. Gharalis ends on
    Kathris's ghost, who leaves at 40%.
    """
    npcs = {n["id"]: n["gameID"] for n in fight.get("enemyNPCs") or []}
    info = {a["id"]: a for a in actors}
    by = {}
    for e in fetch_events(wcl, code, fight, None):
        i = e.get("targetID")
        if i in npcs and info.get(i, {}).get("subType") != "Boss":
            by.setdefault(i, []).append(e)
    late = {i: sum(1 for e in ev if (e["timestamp"] - fight["startTime"]) / 1000 > end) for i, ev in by.items()}
    top = max(late, key=late.get, default=None)
    if top is None or late[top] < 10:
        return []
    series = health_series(by[top], fight["startTime"])
    return [{**series, "key": str(npcs[top]), "name": info[top]["name"]}] if series else []


def raid_of(fight):
    for raid, (ids, names) in RAIDS.items():
        if fight.get("encounterID") in ids or (fight.get("encounterID") and fight["name"] in names):
            return raid
    return None


def overlap(a, b):
    return len(a & b) >= 0.5 * min(len(a), len(b)) if a and b else False


def read_report(wcl, log):
    return cached(f"report:{log['code']}:{log['end']}", lambda: wcl.query(
        Q_REPORT, {"code": log["code"]})["reportData"]["report"])


def kills_in(report, log, cfg):
    """The kills of the three raids' bosses in a log. mine: with the character in Settings there."""
    me = cfg["character"].casefold()
    actors = report["masterData"]["actors"]
    names = {a["id"]: a["name"].casefold() for a in actors if a["type"] == "Player"}
    kills = []
    for f in report["fights"] or []:
        raid = raid_of(f)
        there = {names[i] for i in f.get("friendlyPlayers") or [] if i in names}
        if not raid:
            continue             # dungeons and anything else
        mine = not me or any(p == me or p.split(" ")[0] == me for p in there)
        kills.append({"boss": f["name"], "raid": raid, "mine": mine, "when": log["start"] + f["startTime"], "players": there,
                      "length": (f["endTime"] - f["startTime"]) / 1000, "code": log["code"],
                      "fight": f, "actors": actors})
    return kills


def usual_logs(kills_by_log):
    """The logs to tick unless told otherwise -> [index, ...]: the newest of each raid.

    If that night was split over two logs, a second one counts when it has bosses the first lacks.
    """
    out = set()
    for raid in RAIDS:
        first, have = None, set()
        for n, kills in enumerate(kills_by_log):           # newest first
            kills = [k for k in kills if k["raid"] == raid and k["mine"]]
            if not kills:
                continue
            newest, bosses = max(kills, key=lambda k: k["when"]), {k["boss"] for k in kills}
            if first is None:
                first = newest
            elif not (bosses - have and abs(first["when"] - newest["when"]) < SAME_NIGHT
                      and overlap(first["players"], newest["players"])):
                continue
            have |= bosses
            out.add(n)
    return out


def same_kill(a, b):   # two people's clocks and recordings differ a little
    return a["boss"] == b["boss"] and abs(a["when"] - b["when"]) < 300000 and abs(a["length"] - b["length"]) < 3


def without_copies(logs):
    """Drop logs of a night someone else logged too: the one with more kills stays, or the newer if they match."""
    out = []
    for n, a in enumerate(logs):
        if not any(m != n and all(any(same_kill(x, y) for y in b["kills"]) for x in a["kills"])
                   and (len(b["kills"]), -m) > (len(a["kills"]), -n) for m, b in enumerate(logs)):
            out.append(a)
    return out


def find_logs(wcl, cfg, progress):
    """The guild's latest logs with kills of the three raids' bosses, newest first.

    Enough for both lists in listed(): the ones with your character in, and all of them.
    -> [{code, title, start, end, when, mine, usual: ticked by default, kills: [...]}]
    """
    if not cfg["guild_url"]:
        raise UserError("Add your guild page address in Settings first.")
    who = parse_guild(cfg["guild_url"])
    since = time.time() * 1000 - LOOK_BACK
    logs, all_kills, seen, page, any_logs = [], {}, {}, 1, False
    progress("Finding your guild's latest logs")

    wanted = {code for code, on in cfg["ticks"].items() if on}

    def finished(rep):   # enough logs, and this one is from an earlier night than the newest of every raid
        return (wanted <= {x["code"] for x in logs} and len(seen) == len(RAIDS)
                and all(sum(any(k["raid"] == raid and k["mine"] for k in x["kills"]) for x in without_copies(logs)) >= SHOWN
                        for raid in RAIDS)
                and rep["endTime"] < min(seen.values()) - SAME_NIGHT)

    done = False
    while not done and page <= 8:
        r = wcl.query(Q_REPORTS, {**who, "startTime": since, "page": page})["reportData"]["reports"]
        for rep in sorted(r["data"] or [], key=lambda x: -x["endTime"]):
            any_logs = True
            if finished(rep):
                done = True
                break
            progress(f"Checking log: {rep['title']}")
            log = {"code": rep["code"], "title": rep["title"], "start": rep["startTime"], "end": rep["endTime"]}
            kills = sorted(kills_in(read_report(wcl, log), log, cfg), key=lambda k: k["when"])
            if not kills:
                continue
            log.update(when=kills[-1]["when"], mine=any(k["mine"] for k in kills), kills=[
                {"fight": k["fight"]["id"], "size": len(k["players"]),
                 **{x: k[x] for x in ("boss", "raid", "mine", "length", "when")}} for k in kills])
            for k in kills:
                if k["mine"]:
                    seen.setdefault(k["raid"], k["when"])
            logs.append(log)
            all_kills[log["code"]] = kills
        page += 1
        done = done or not r["has_more_pages"]
    if not any_logs:
        raise UserError("No logs found for that guild in the last 60 days. Check the guild page address in Settings.")
    if not logs:
        raise UserError("Logs found, but no Hyjal Summit, Barrow Deeps or Onyxia kills.")
    logs = without_copies(logs)
    usual = usual_logs([all_kills[x["code"]] for x in logs])
    for n, log in enumerate(logs):
        log["usual"] = n in usual
    keep = {x["code"] for view in ("mine", "guild") for x in listed(logs, {**cfg, "view": view})}
    return [log for log in logs if log["code"] in keep]


def listed(logs, cfg):
    """The logs on screen, which are the only ones that can count: the newest few for each raid, of the kind chosen.

    Older ones stay listed if they were ticked or unticked by hand.
    """
    logs = [x for x in logs if x["mine"] or cfg["view"] == "guild"]
    keep = set()
    for raid in RAIDS:
        there = [x["code"] for x in logs if any(
            k["raid"] == raid and (k["mine"] or cfg["view"] == "guild") for k in x["kills"])]
        keep.update(there[:SHOWN])
    return [x for x in logs if x["code"] in keep or x["usual"] or x["code"] in cfg["ticks"]]


def is_ticked(log, cfg):
    return cfg["ticks"].get(log["code"], log["usual"])


def load_nerfs():
    """nerfs.json -> {boss: (when it was last nerfed in ms, what that nerf is called)}"""
    path, newest = os.path.join(HERE, "nerfs.json"), {}
    if not os.path.exists(path):
        return newest
    try:
        with open(path, encoding="utf-8") as f:
            for x in json.load(f)["nerfs"]:
                when = calendar.timegm(time.strptime(x["when"], "%Y-%m-%d %H:%M")) * 1000
                for raid, (_, names) in RAIDS.items():
                    for boss in names:
                        if (raid in x["who"] or boss in x["who"]) and boss not in x.get("except", []):
                            newest[boss] = max(newest.get(boss, (0, "")), (when, x["name"]))
    except (ValueError, KeyError, TypeError) as e:
        raise UserError(f"nerfs.json can't be read ({e}). Undo the last change to it.")
    return newest


def is_outdated(kill, nerfs):
    return kill["when"] < nerfs.get(kill["boss"], (0, ""))[0]


def nerf_dates(nerfs):
    """'16 Dec (Hyjal Summit, The Barrow Deeps), 21 Dec (Sonya Darkhallow)'"""
    by_nerf = {}
    for raid, (_, names) in RAIDS.items():
        dates = [nerfs[b] for b in names if b in nerfs]
        if dates:
            usual = max(set(dates), key=dates.count)
            by_nerf.setdefault(usual, []).append(raid)
            for boss in names:
                if nerfs.get(boss, usual) != usual:
                    by_nerf.setdefault(nerfs[boss], []).append(boss)
    return ", ".join(f"{name} ({', '.join(who)})" for (_, name), who in sorted(by_nerf.items()))


def choose_kills(wcl, cfg, logs):
    """The ticked kills each boss is timed from, newest first -> [[kill, ...], ...], one list a boss."""
    by_boss, nerfs = {}, load_nerfs()
    for log in listed(logs, cfg):
        if is_ticked(log, cfg):
            stats = kill_stats(log, cfg) if cfg["healthy"] else {}
            for k in kills_in(read_report(wcl, log), log, cfg):
                if log["mine"] and not k["mine"]:
                    continue
                k["healthy"] = not cfg["healthy"] or healthy(stats[k["fight"]["id"]], len(k["players"]))
                k["outdated"] = "" if cfg["outdated"] or not is_outdated(k, nerfs) else nerfs[k["boss"]][1]
                by_boss.setdefault(k["boss"], []).append(k)
    chosen = []
    for kills in by_boss.values():
        kills.sort(key=lambda k: -k["when"])
        good = []
        for k in kills:
            if k["healthy"] and not k["outdated"] and not any(same_kill(k, x) for x in good):      # one kill can be in two logs
                good.append(k)
        spare = [k for k in kills if not k["outdated"]] or kills       # so a boss never loses its timing
        chosen.append((good or spare[:1])[:AVERAGED if cfg["calc"] == "average" else 1])
    return chosen


def collect(wcl, cfg, logs, progress):
    """The kills to time each boss from, with their health history -> {raid: {"when", "bosses": [[kill, ...], ...]}}."""
    chosen, found, n = choose_kills(wcl, cfg, logs), {}, 0
    for kills in chosen:
        for k in kills:
            n += 1
            progress(f"Reading boss health {n} of {sum(map(len, chosen))}: {k['boss']}")
            k["targets"] = cached(f"kill1:{k['code']}:{k['fight']['id']}:{k['length']}",
                                  lambda: fetch_targets(wcl, k["code"], k["fight"], k["actors"]))
            end = max((trim(t["points"])[0][-1][0] for t in k["targets"]), default=k["length"])
            if k["length"] - end > 5:     # the fight went on after the bosses were beaten
                k["targets"] += cached(f"finisher:{k['code']}:{k['fight']['id']}:{k['length']}",
                                       lambda: fetch_finisher(wcl, k["code"], k["fight"], k["actors"], end))
        have = found.setdefault(kills[0]["raid"], {"when": 0, "bosses": []})
        have["bosses"].append(kills)
        have["when"] = max(have["when"], kills[0]["when"])
    return found


# ---------------------------------------------------------------- how each kill went

STATS_AGE = 12 * 3600       # parses move as other guilds log their kills, so look again after this long


def stats_path(log):
    return os.path.join(CACHE, f"stats-{log['code']}.json")


def fetch_stats(wcl, log):
    """Download a log's deaths, wipes and parses, unless they were read lately."""
    old = read_json(stats_path(log), {})
    if old.get("end") == log["end"] and time.time() - old["at"] < STATS_AGE and old.get("parses"):
        return
    clean = wcl.query(Q_CLEAN, {"code": log["code"], "end": log["end"] - log["start"]})["reportData"]["report"]
    players = [a["id"] for a in read_report(wcl, log)["masterData"]["actors"] if a["type"] == "Player"]
    out = {"end": log["end"], "at": time.time(), "fights": clean["fights"] or [], "players": players,
           "deaths": clean["events"]["data"] or [], "parses": old.get("parses")}
    write_json(stats_path(log), out)          # worth having even if the parses can't be read
    parses = wcl.query(Q_PARSES, {"code": log["code"]})["reportData"]["report"]["rankings"]
    if isinstance(parses, str):
        parses = json.loads(parses)
    out["parses"] = (parses or {}).get("data") or out["parses"]
    write_json(stats_path(log), out)


def percent(x):
    x = x.get("rankPercent") if isinstance(x, dict) else None
    return x if isinstance(x, (int, float)) else None


def kill_stats(log, cfg):
    """{fight id: {you, raid, speed: percentiles or None; deaths, wipes: counts or None}}"""
    got, me = read_json(stats_path(log), {}), cfg["character"].casefold()
    ranked = {x.get("fightID"): x for x in got.get("parses") or []}
    fights = {f["id"]: f for f in got.get("fights") or []}
    dead = [e for e in got.get("deaths") or [] if e.get("targetID") in got["players"] and not e.get("feign")]
    out = {}
    for k in log["kills"]:
        rank, f = ranked.get(k["fight"], {}), fights.get(k["fight"])
        who = {c["name"].casefold(): percent(c) for role in (rank.get("roles") or {}).values()
               for c in role.get("characters") or [] if c.get("name") and percent(c) is not None}
        out[k["fight"]] = {
            "you": next((v for name, v in who.items() if me and me in (name, name.split("-")[0])), None),
            "raid": sum(who.values()) / len(who) if who else None,
            "speed": percent(rank.get("speed")),
            "deaths": sum(e.get("fight") == k["fight"] for e in dead) if f else None,
            "wipes": sum(1 for x in fights.values() if x["encounterID"] == f["encounterID"] and x["kill"] is False
                         and x["startTime"] < f["startTime"]) if f else None}
    return out


def few_deaths(x, size):
    return x["deaths"] <= max(1, size / 10)


def healthy(x, size):
    """A kill worth timing from: few deaths, and not slower than most. What isn't known doesn't count against it."""
    return ((x["deaths"] is None or few_deaths(x, size))
            and (x["speed"] is None or x["speed"] >= HEALTHY_SPEED))


def verdict(x, size):
    """One word or two for how clean a kill was."""
    if x["deaths"] is None:
        return ""
    if x["deaths"]:
        return "Nearly clean" if few_deaths(x, size) else "Messy"
    return "Perfect" if (x["raid"] or 0) >= 75 else "Clean"


# ---------------------------------------------------------------- the maths

BEATEN = 0.15   # health % at which a boss counts as dead
GAP = 3.0     # seconds without a hit before a boss counts as out of reach


def trim(points):
    """Cut everything after the boss is really beaten.

    Logs can carry on for a while: hits on a corpse, or on a boss that has given up at 10%.
    The end is when health first gets to its final value (within 0.15%) on its last health bar.
    """
    start = 0
    for i in range(1, len(points)):
        if points[i][1] - points[i - 1][1] > 50:      # back to full: a new health bar
            start = i
    floor = points[-1][1] + 0.15
    end = next(i for i in range(start, len(points)) if points[i][1] <= floor)
    return points[:end + 1], start


def health_at(points, t):
    times = [p[0] for p in points]
    i = bisect.bisect_right(times, t)
    if i == 0:
        return points[0][1]
    if i == len(points):
        return points[-1][1]
    (t0, h0), (t1, h1) = points[i - 1], points[i]
    if h1 > h0 + 50:
        return h1
    return h1 if t1 == t0 else h0 + (h1 - h0) * (t - t0) / (t1 - t0)


def hit_spans(points, below=100):
    """Stretches where the boss is alive, at or under this health %, and actually being hit."""
    spans = []
    for (t0, h0), (t1, h1) in zip(points, points[1:]):
        if BEATEN < h0 and h1 <= below and t1 - t0 <= GAP:
            if spans and t0 - spans[-1][1] < 0.01:
                spans[-1][1] = t1
            else:
                spans.append([t0, t1])
    return spans


def union(spans):
    out = []
    for a, b in sorted(spans):
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def covered(spans, t):
    return sum(max(0.0, min(b, t + DURATION) - max(a, t)) for a, b in spans)


def plan(targets, end_early=0, fight=""):
    """When to press Death Wish in one kill. targets: every boss in the fight."""
    bosses = []
    for t in targets:
        pts, bar = trim(t["points"])
        bosses.append({"name": t["name"], "points": pts, "bar": bar, "times": [p[0] for p in pts],
                       "estimated": t["estimated"], "alive": hit_spans(pts), "spans": hit_spans(pts, EXECUTE)})
    end = max(b["times"][-1] for b in bosses)
    spans = union([s for b in bosses for s in b["spans"]])
    alive = union([s for b in bosses for s in b["alive"]])
    latest = max(0.0, end - end_early - DURATION)     # any later and the buff outlasts the boss
    # A boss that dies and gets back up: only plan for its last health bar.
    bar2 = max((b["times"][b["bar"]] for b in bosses if b["bar"]), default=0)
    # Score each cast: a second of execute counts double, a second of ordinary damage counts
    # once, and a second with nothing to hit counts for nothing.
    def worth(t):
        return covered(spans, t) + covered(alive, t)

    def total(press):
        """This press and every earlier cast it leaves room for, each at its best moment."""
        casts = int(press // COOLDOWN)
        slack = int(press - casts * COOLDOWN)
        return worth(press) + sum(max(worth(i * COOLDOWN + s) for s in range(slack + 1)) for i in range(casts))

    # Holding the press until the cooldown allows one more cast before it is often worth it.
    fits = [t for t in range(COOLDOWN, int(end) + 1, COOLDOWN) if bar2 <= t <= end - end_early - MIN_LEFT]
    starts = [latest] + [a for a, _ in spans if bar2 <= a < latest] + fits
    score = {t: total(t) for t in starts}
    press = min(t for t in starts if score[t] >= max(score.values()) - 1)

    def call(t):
        """What the health bar says at time t, for the boss being fought then."""
        def hits(b):
            return bisect.bisect_right(b["times"], t + 3) - bisect.bisect_left(b["times"], t - 3)
        b = max(bosses, key=hits)
        pct = 100 if t <= 0 else round(health_at(b["points"], t))
        level = all(abs(health_at(o["points"], t) - pct) < 3 for o in bosses)   # shared health
        return {"pct": pct, "boss": "" if level or b["name"] == fight else b["name"],
                "second_bar": bool(b["bar"]) and t >= b["times"][b["bar"]], "t": t}

    counted = [x for x in spans if x[0] >= bar2] if press >= bar2 else spans

    last = max(bosses, key=lambda b: b["times"][-1])       # who the fight ends on, which isn't always at 0%
    extras = []
    t = press - COOLDOWN
    while t >= 0:
        extras.insert(0, call(t))
        t -= COOLDOWN
    return {"press": call(press), "extras": extras, "length": end,
            "execute": sum(b - a for a, b in counted), "covered": covered(spans, press),
            "ends_pct": last["points"][-1][1], "ends_on": "" if last["name"] == fight else last["name"],
            "estimated": any(b["estimated"] for b in bosses)}


def average(plans):
    """One plan from several kills' plans, newest first.

    A percentage only means something among kills that call for the same casts. A 2:30 kill has one Death Wish
    in it and a 3:40 kill has two, and halfway between those is wrong for both. So only the kills with the same
    casts as the newest one count, since the next kill is most likely to be like that.
    """
    def casts(p):
        return [(c["boss"], c["second_bar"]) for c in p["extras"] + [p["press"]]]

    def mean(values):
        return sum(values) / len(values)
    same = [p for p in plans if casts(p) == casts(plans[0])]

    def call(calls):
        return {**calls[0], "pct": round(mean([c["pct"] for c in calls])), "t": mean([c["t"] for c in calls])}
    return {**plans[0], "press": call([p["press"] for p in same]),
            "extras": [call(calls) for calls in zip(*(p["extras"] for p in same))],
            **{key: mean([p[key] for p in same]) for key in ("length", "execute", "covered", "ends_pct")},
            "estimated": any(p["estimated"] for p in same), "used": [p["code"] for p in same],
            "left_out": [p["code"] for p in plans if p not in same]}


def build(found, cfg):
    out = []
    for raid, (_, names) in RAIDS.items():
        got = found.get(raid)
        rows = []
        bosses = sorted(got["bosses"], key=lambda kills: kills[0]["when"]) if got else []
        if len({kills[0]["code"] for kills in bosses}) > 1:       # from several logs: the order they were killed in means little
            bosses.sort(key=lambda kills: names.index(kills[0]["boss"]) if kills[0]["boss"] in names else len(names))
        for kills in bosses:
            plans = [{"code": k["code"], "when": k["when"], **plan(k["targets"], cfg["end_early"], k["boss"])}
                     for k in kills if k["targets"]]
            if plans:
                k = kills[0]
                rows.append({"boss": k["boss"], "id": k["fight"]["encounterID"], **average(plans), "healthy": k["healthy"],
                             "outdated": k["outdated"]})
        out.append({"raid": raid, "when": got["when"] if got else None, "rows": rows})
    return out


# ---------------------------------------------------------------- the in-game add-on

ADDON = "RaidingCompanion"
# Its names before 3.1. The files with these names hand over what was saved under them.
OLD = ("RaidingCompanionWarrior", "DeathWishPlanner")


def find_addons_dir(cfg):
    """WoW Forever's AddOns folder: the one in Settings, or the usual places on each drive."""
    if cfg["addons_dir"]:
        return cfg["addons_dir"] if os.path.isdir(cfg["addons_dir"]) else None
    tail = os.path.join("World of Warcraft", "_forever_", "Interface")
    for drive in "CDEFGHIJ":
        for base in ("Program Files (x86)", "Program Files", "Games", ""):
            folder = os.path.join(f"{drive}:\\", base, tail)
            if os.path.isdir(folder):
                return os.path.join(folder, "AddOns")
    return None


class Ids(dict):
    """A dict whose keys aren't plain Lua names, such as item numbers."""


def lua(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, Ids):
        return "{" + ", ".join(f"[{lua(k)}] = {lua(v)}" for k, v in value.items()) + "}"
    if isinstance(value, dict):
        return "{" + ", ".join(f"{k} = {lua(v)}" for k, v in value.items()) + "}"
    if isinstance(value, (list, tuple)):
        return "{" + "".join(f"\n{lua(v)}," for v in value) + "}"
    if isinstance(value, (int, float)):
        return str(value)
    text = str(value).replace("\\", "\\\\").replace('"', '\\"').replace("|", "||")
    return '"' + re.sub(r"[\r\n]+", " ", text) + '"'


def day(ms):
    return time.strftime("%d %b %Y", time.localtime(ms / 1000)).lstrip("0")


ZONES = {"Hyjal Summit": 2981, "The Barrow Deeps": 3052, "Onyxia's Lair": 249}    # the game's zone numbers


def load_sim(path):
    """Read a WoWSims upgrades CSV into sim.json -> how many items it covers.

    Every row is your current gear with one item swapped, and "diff" is the DPS that swap adds.
    """
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        slots = [k[:-len(" item id")] for k in (rows[0] if rows else {}) if k.endswith(" item id")]
        current = [r for r in rows if r.get("current_gear") == "yes"]
        if not slots or len(current) != 1:
            raise UserError("That doesn't look like one WoWSims upgrades export. Export the results as CSV and try again.")
        worn = {current[0][s + " item id"] for s in slots}
        items = {}
        for r in rows:
            new = [s for s in slots if r[s + " item id"] not in worn and r[s + " item id"]]
            if len(new) != 1:         # the current gear itself, or several items changed at once
                continue
            slot, gain = new[0], round(float(r["diff"]), 1)
            key = r[slot + " item id"]
            name = re.sub(r" \d$", "", slot).capitalize()
            other = {"Main hand": "Off Hand", "Off hand": "Main Hand"}.get(name)
            if name == "Main hand" and not r["Off Hand item id"] and current[0]["Off Hand item id"]:
                name, other = "Two-hand", None
            item = items.setdefault(key, {"dps": gain, "slot": name})
            if gain > item["dps"]:                  # rings and weapons: the better slot
                item.update(dps=gain, slot=name)
            if other:                               # weapons: the best result in each hand
                hands = item.setdefault("hands", {})
                if name not in hands or gain > hands[name]["dps"]:
                    hands[name] = {"dps": gain, "with": re.sub(r" \([^()]*\)$", "", r[other])}
    except (OSError, UnicodeDecodeError, csv.Error, KeyError, TypeError, ValueError) as e:
        raise UserError(f"Couldn't read that CSV ({type(e).__name__}: {e}).")
    if not items:
        raise UserError("That CSV has no single-item upgrades in it.")
    write_json(SIM, {"items": items, "worn": sorted(int(i) for i in worn if i), "loaded": time.time(),
                     "dps": round(float(current[0]["dps"]), 2)})
    return len(items)


def addon_sim():
    """sim.json the way the add-on's Sim.lua keeps a sim, or None."""
    sim = read_json(SIM, None)
    if not sim:
        return None
    items = Ids()
    for key, got in sim["items"].items():
        if got["slot"] == "Two-hand":        # the add-on treats these as main hand weapons
            got = {**got, "slot": "Main hand", "hands": {"Main hand": {"dps": got["dps"], "with": ""}}}
        if "hands" in got:
            got["hands"] = Ids(got["hands"])
        items[int(key)] = got
    loaded = sim.get("loaded", 0)
    return {"dps": sim.get("dps", 0), "at": int(loaded), "date": time.strftime("%d %b", time.localtime(loaded)).lstrip("0"),
            "worn": Ids((i, True) for i in sim["worn"]), "items": items}


def method(cfg):
    kind = " healthy" if cfg["healthy"] else ""
    return f"the average of the last {AVERAGED}{kind} kills" if cfg["calc"] == "average" else f"the newest{kind} kill"


def basis_text(row, cfg):
    """What a timing is based on, when that isn't simply the newest kill."""
    if row.get("outdated"):
        return f"From before the {row['outdated']} nerf"
    if not row.get("healthy", True):
        return "No healthy kill, so from the newest"
    n = len(row.get("used") or [1])
    if n > 1 or cfg["calc"] != "average":
        return f"Average of {n} kills" if n > 1 else ""
    return "Newest only, others too different" if row.get("left_out") else "Only 1 kill to go on"


def addon_data(raids, cfg):
    """The add-on's Data.lua: each boss's timing, and what its loot section starts from.

    The add-on ranks the loot itself. It copies the BiS list once, then keeps its own.
    """
    out = []
    for r in raids:
        killed = {x["boss"]: x for x in r["rows"]}
        bosses = []
        for name in list(killed) + [b for b in RAIDS[r["raid"]][1] if b not in killed]:
            b, x = {"name": name}, killed.get(name)
            if x:
                b.update(id=x["id"] % 50000,      # Warcraft Logs adds 250000 to Onyxia's game number
                         pct=x["press"]["pct"], press=call_text(x["press"]),
                         at=clock(x["press"]["t"]), length=clock(x["length"]), extra=extra_text(x["extras"]),
                         ends=ends_text(x), basis=basis_text(x, cfg),
                         date=day(x.get("when") or r["when"]))
            bosses.append(b)
        out.append({"name": r["raid"], "zone": ZONES[r["raid"]], "ready": len(killed), "bosses": bosses})
    singles = [{**x, "gain": round(x["dps"] - x["gear_dps"], 1)}
               for x in read_json(os.path.join(HERE, "single_sims.json"), [])]
    data = {"raids": out, "bis": read_json(os.path.join(HERE, "bis.json"), []), "singles": singles,
            "min_dps": cfg["min_dps"], "method": method(cfg)}
    sim = addon_sim()
    if sim:
        data["sim"] = sim
    return ("-- Written by the planner on your PC. Changes here are overwritten.\n"
            "local _, ns = ...\nns.data = " + lua(data) + "\n")


def addon_version(path):
    """The version in a .toc file, such as (3, 4), or None if there isn't one to read."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            m = re.search(r"^##\s*Version:\s*v?(\d+(?:\.\d+)*)", f.read(), re.M | re.I)
    except OSError:
        return None
    if not m:
        return None
    parts = [int(n) for n in m.group(1).split(".")]
    while parts and not parts[-1]:           # 3.4.0 is 3.4
        parts.pop()
    return tuple(parts)


def update_addon(raids, cfg):
    """Install or refresh the add-on -> a sentence for the status line, or ''.

    The timings are always sent. The add-on's own files are only replaced by a newer version, because the
    one that's installed may have come from somewhere else, such as CurseForge.
    """
    folder = find_addons_dir(cfg)
    if not folder:
        return "Add-on not updated: WoW Forever's AddOns folder wasn't found. Add it in Settings."
    source = os.path.join(HERE, "addon")
    files = {"Data.lua": addon_data(raids, cfg)}
    code_changed = data_changed = new_files = False
    first_time = not os.path.exists(os.path.join(folder, ADDON, ADDON + ".toc"))
    mine = addon_version(os.path.join(source, ADDON + ".toc"))
    installed = addon_version(os.path.join(folder, ADDON, ADDON + ".toc"))
    keep = installed is not None and (mine is None or installed >= mine)
    try:
        for n in os.listdir(source):
            with open(os.path.join(source, n), encoding="utf-8") as f:
                files[n] = f.read()
        os.makedirs(os.path.join(folder, ADDON), exist_ok=True)
        for n, text in files.items():
            stem = os.path.splitext(n)[0]
            home = stem if stem in OLD else ADDON
            if not os.path.isdir(os.path.join(folder, home)):
                continue                       # never had the old one, or it's been deleted since
            path = os.path.join(folder, home, n)
            if home == ADDON and n != "Data.lua" and keep and (installed != mine or os.path.exists(path)):
                continue                       # the same or a newer version is there; only fill in lost files
            try:
                with open(path, encoding="utf-8") as f:
                    same = f.read() == text
            except FileNotFoundError:
                same, new_files = False, True
            except UnicodeDecodeError:
                same = False
            if not same:
                with open(path, "w", encoding="utf-8", newline="\n") as f:
                    f.write(text)
                if n == "Data.lua":
                    data_changed = True
                else:
                    code_changed = True
    except OSError as e:
        return f"Add-on not updated: {e.strerror or e}."
    if first_time or new_files:              # the game only finds new files when it starts
        return f"Add-on {'installed' if first_time else 'updated'}. Restart WoW to load it."
    return "Sent to the add-on. Type /reload in game to see it." if code_changed or data_changed else ""


# ---------------------------------------------------------------- the window

def clock(s):
    s = round(s)
    return f"{s // 60}:{s % 60:02d}"


def call_text(c):
    s = f"{c['pct']}%"
    if c["boss"]:
        s += f" on {c['boss']}"
    return s + (" (2nd health bar)" if c["second_bar"] else "")


def ends_text(row):
    """'10%' for a fight that's over with the boss still at 10%, or '' for an ordinary kill."""
    if row["ends_pct"] < 5:
        return ""
    return f"{row['ends_pct']:.0f}%" + (f" on {row['ends_on']}" if row.get("ends_on") else "")


def extra_text(extras):
    if not extras:
        return "None"
    texts = [f"Pull, or by {call_text(c)}" if i == 0 else f"then by {call_text(c)}" for i, c in enumerate(extras)]
    if extras[0]["pct"] >= 98:
        texts[0] = "On pull"
    return ", ".join(texts)


def load_results():
    """What was last sent to the add-on, the logs last listed, and when a new one was last found (seconds)."""
    saved = read_json(RESULTS, None)
    if isinstance(saved, list):      # saved by an earlier version
        saved = {"raids": saved, "grabbed": os.path.getmtime(RESULTS)}
    return {"raids": [], "logs": [], "grabbed": None, **(saved or {})}


def stamp(t):
    return time.strftime("%d %b at %H:%M", time.localtime(t)).lstrip("0")


def process(cfg, progress, look=True):
    """Work out the timings from the ticked logs and send them to the add-on -> (results, news).

    look: check Warcraft Logs for newer logs first, rather than using the ones already listed.
    """
    load_nerfs()                         # says so first if someone broke the file
    wcl, old, now, news = WCL(cfg), load_results(), time.time(), ""
    logs, grabbed = old["logs"], old["grabbed"]
    if look or not logs:                 # with nothing listed yet, there's nothing to work from
        logs = find_logs(wcl, cfg, progress)
        new = [x["title"] for x in logs if x["code"] not in {o["code"] for o in old["logs"]}]
        if new:
            grabbed = now
            news = f"New: {', '.join(new)}. " if old["logs"] else ""
        else:
            news = f"No new logs since {stamp(grabbed)}. "
    if cfg["healthy"]:                   # deaths and speed decide which kills count, so they're needed first
        for log in listed(logs, cfg):
            if is_ticked(log, cfg):
                progress(f"Reading deaths and speed: {log['title']}")
                try:
                    fetch_stats(wcl, log)
                except UserError:        # its kills count as healthy; work() tries again and reports it
                    pass
    results = {"raids": build(collect(wcl, cfg, logs, progress), cfg), "logs": logs, "grabbed": grabbed}
    write_json(RESULTS, results)
    sent = update_addon(results["raids"], cfg)
    return results, news + (sent or "The add-on is up to date.")


BG, PANEL, LINE, TEXT, DIM, RED = "#16181c", "#1e2126", "#32363e", "#eceae6", "#a3a7af", "#b93c29"


def main():
    import tkinter as tk
    from tkinter import ttk
    if sys.platform == "win32":
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)    # sharp text on scaled displays
        except (AttributeError, OSError):
            pass

    root = tk.Tk()
    root.title("Raiding Companion planner")
    scale = root.winfo_fpixels("1i") / 96
    px = lambda n: int(n * scale)
    root.geometry(f"{px(1260)}x{px(640)}")
    root.minsize(px(900), px(360))
    root.configure(bg=BG)
    face = "Segoe UI" if sys.platform == "win32" else "DejaVu Sans"
    style = ttk.Style()
    style.theme_use("clam")
    style.configure(".", background=BG, foreground=TEXT, font=(face, 10), bordercolor=LINE,
                    lightcolor=LINE, darkcolor=LINE, focuscolor=TEXT)
    style.configure("Dim.TLabel", foreground=DIM)
    style.configure("Title.TLabel", font=(face, 15, "bold"))
    style.configure("TButton", background="#272b32", padding=(px(12), px(6)))
    style.map("TButton", background=[("active", "#343943")], foreground=[("disabled", "#777")])
    style.configure("Go.TButton", background=RED)
    style.map("Go.TButton", background=[("disabled", "#5a3029"), ("active", "#a53423")])
    for name in ("TRadiobutton", "TCheckbutton"):
        style.configure(name, indicatorbackground="#272b32", indicatorforeground=TEXT, padding=px(2))
        style.map(name, background=[("active", BG)], indicatorbackground=[("selected", RED)])
    style.configure("TEntry", fieldbackground="#272b32", insertcolor=TEXT, padding=px(5))
    style.configure("Treeview", background=PANEL, fieldbackground=PANEL, rowheight=px(30), borderwidth=0,
                    font=(face, 11))
    style.map("Treeview", background=[("selected", "#343943")], foreground=[("selected", TEXT)])
    style.configure("Treeview.Heading", background=BG, foreground=DIM, relief="flat", padding=px(6))
    style.map("Treeview.Heading", background=[("active", BG)])
    style.configure("Vertical.TScrollbar", background="#343943", troughcolor=BG, arrowcolor=DIM)
    style.map("Vertical.TScrollbar", background=[("disabled", BG)], arrowcolor=[("disabled", BG)])

    top = ttk.Frame(root, padding=(px(18), px(14), px(18), px(8)))
    top.pack(fill="x")
    ttk.Label(top, text="Raiding Companion planner", style="Title.TLabel").pack(side="left")
    update_btn = ttk.Button(top, text="Get latest logs", style="Go.TButton")
    update_btn.pack(side="right")
    settings_btn = ttk.Button(top, text="Settings")
    settings_btn.pack(side="right", padx=px(8))
    sim_btn = ttk.Button(top, text="Load sim CSV")
    sim_btn.pack(side="right")
    status = tk.StringVar()
    foot = ttk.Label(root, textvariable=status, style="Dim.TLabel", padding=(px(18), px(8), px(18), px(12)))
    foot.pack(side="bottom", fill="x")
    root.bind("<Configure>", lambda e: (foot.configure(wraplength=root.winfo_width() - px(40)),
                                          intro.configure(wraplength=root.winfo_width() - px(40))))

    intro = ttk.Label(root, style="Dim.TLabel", padding=(px(18), 0, px(18), px(8)))
    intro.pack(fill="x")
    views = ttk.Frame(root, padding=(px(18), 0, px(18), px(8)))
    views.pack(fill="x")
    view_btns = {}
    for view, text in (("mine", "Logs with me in"), ("guild", "All guild logs")):
        view_btns[view] = ttk.Button(views, text=text, command=lambda v=view: choose_view(v))
        view_btns[view].pack(side="left", padx=(0, px(6)))
    covered_by = tk.StringVar()                  # which bosses the add-on has timings for
    ttk.Label(root, textvariable=covered_by, padding=(px(18), px(10), px(18), 0)).pack(side="bottom", fill="x")
    body = ttk.Frame(root, padding=(px(18), 0))
    body.pack(fill="both", expand=True)
    cols = [("you", "Your parse", 90), ("raid", "Raid average", 105), ("deaths", "Deaths", 70), ("wipes", "Wipes", 65),
            ("length", "Kill time", 80), ("speed", "Speed", 65), ("how", "How it went", 125),
            ("used", "In the add-on", 140), ("open", "", 80)]
    tree = ttk.Treeview(body, columns=[c[0] for c in cols], selectmode="browse")
    tree.heading("#0", text="Log", anchor="w")
    tree.column("#0", width=px(380), minwidth=px(220))
    for key, name, width in cols:
        tree.heading(key, text=name, anchor="w")
        tree.column(key, width=px(width), minwidth=px(50), stretch=False)
    bar = ttk.Scrollbar(body, command=tree.yview)
    tree.configure(yscrollcommand=bar.set)
    bar.pack(side="right", fill="y")
    tree.pack(side="left", fill="both", expand=True)
    tree.tag_configure("off", foreground=DIM)
    tree.tag_configure("old", foreground="#7fa8d9")
    for how, colour in (("Perfect", "#f2c14e"), ("Clean", "#7ccf7c"), ("Messy", "#f0917f")):
        tree.tag_configure(how, foreground=colour)

    def box(ticked):
        """A tick box picture, since the table has none of its own."""
        n = px(18)
        img = tk.PhotoImage(master=root, width=n + px(8), height=n)      # the extra width is a gap before the title
        img.put(RED if ticked else DIM, to=(0, 0, n, n))
        if not ticked:
            edge = max(1, px(1.5))
            img.put(PANEL, to=(edge, edge, n - edge, n - edge))
        else:
            thick = max(2, px(2.5))
            for i in range(n):                   # down to the right, then up
                x, y = i, (i + 0.28 * n if i < 0.42 * n else 1.12 * n - i)
                if 0.2 * n <= x <= 0.8 * n:
                    img.put(TEXT, to=(x, int(y), x + 1, int(y) + thick))
        return img
    boxes = {True: box(True), False: box(False)}

    def draw(results):
        cfg, chosen = load_config(), tree.selection()
        unfolded = {i for i in tree.get_children() if tree.item(i, "open")}
        tree.delete(*tree.get_children())
        for view, b in view_btns.items():
            b.configure(style="Go.TButton" if view == cfg["view"] else "TButton",
                        state="normal" if cfg["character"] else "disabled")
        try:
            nerfs = load_nerfs()
        except UserError:                # shown when the timings are next worked out
            nerfs = {}
        intro.configure(text=f"Tick the logs your timings should come from. Each boss uses {method(cfg)}, which you can "
                             "change in Settings. Click a log to see how each boss went. "
                             + ("Blue logs are from before a nerf" + (". They count too." if cfg["outdated"] else
                                " and are only used for a boss with nothing newer.") if nerfs else ""))
        used = {(code, row["boss"]): row for r in results["raids"] for row in r["rows"]
                for code in row.get("used") or [row.get("code")]}
        show = lambda x: "-" if x is None else f"{x:.0f}"

        def mean(values):
            values = [v for v in values if v is not None]
            return sum(values) / len(values) if values else None

        left_out = {(code, row["boss"]) for r in results["raids"] for row in r["rows"] for code in row.get("left_out", [])}

        def added(key, on, x, size, old):
            row = used.get(key)
            if old and not cfg["outdated"]:
                return "Yes, outdated" if row else "Outdated"
            if key in left_out:          # see average()
                return "Too different"
            if not row:
                return "Not healthy" if on and cfg["healthy"] and not healthy(x, size) else ""
            return f"Yes, ends at {row['ends_pct']:.0f}%" if ends_text(row) else "Yes"

        def total(values):
            return None if None in values else sum(values)
        for log in listed(results["logs"], cfg):
            on, stats, kills = is_ticked(log, cfg), kill_stats(log, cfg), log["kills"]
            n = sum((log["code"], k["boss"]) in used for k in kills)
            old = all(is_outdated(k, nerfs) for k in kills)
            hows = [verdict(stats[k["fight"]], k["size"]) for k in kills]
            raids = ", ".join(f"{raid} {len({k['boss'] for k in kills if k['raid'] == raid})}"
                              for raid in RAIDS if any(k["raid"] == raid for k in kills))
            tree.insert("", "end", iid=log["code"], image=boxes[on], open=log["code"] in unfolded, tags=("old",) if old else () if on else ("off",),
                        text=f"{time.strftime('%a', time.localtime(log['when'] / 1000))} "
                             f"{day(log['when'])[:-5]}:  {raids}  ({log['title']})",
                        values=(*(show(sum_up([x[key] for x in stats.values()])) for key, sum_up in (
                                    ("you", mean), ("raid", mean), ("deaths", total), ("wipes", total))),
                                "", show(mean([x["speed"] for x in stats.values()])),
                                f"{sum(h in ('Perfect', 'Clean') for h in hows)} of {len(kills)} clean" if all(hows) else "",
                                "Outdated" if old and not (on and n) else "Not ticked" if not on else f"{n} boss{'' if n == 1 else 'es'}" if n else "Not used",
                                "Open log"))
            for k, how in zip(kills, hows):
                x = stats[k["fight"]]
                tree.insert(log["code"], "end", iid=f"{log['code']}#fight={k['fight']}", text=k["boss"], values=(
                    show(x["you"]) if k["mine"] else "Not there", show(x["raid"]), show(x["deaths"]), show(x["wipes"]),
                    clock(k["length"]), show(x["speed"]), how, added((log["code"], k["boss"]), on, x, k["size"], is_outdated(k, nerfs)), "Open"),
                    tags=("old",) if is_outdated(k, nerfs) else (how,) if how else ())
        tree.selection_set([c for c in chosen if tree.exists(c)])
        parts = [f"{r['raid']} {len(r['rows'])} of {len(RAIDS[r['raid']][1])}" for r in results["raids"]]
        covered_by.set("Bosses with timings in the add-on:  " + ",  ".join(parts) if parts else "")

    inbox = queue.Queue()
    busy = again = False                         # again: a tick changed while the last change was being sent

    def work(look):
        try:
            cfg, say = load_config(), lambda m: inbox.put(("status", m))
            results, news = process(cfg, say, look)
            inbox.put(("sent", results))
            wcl, trouble = WCL(cfg), ""          # the timings are safe by now, so parses can fail quietly
            for log in listed(results["logs"], cfg):
                say(f"Reading parses: {log['title']}")
                try:
                    fetch_stats(wcl, log)
                except UserError as e:
                    trouble = f" Some parses or deaths couldn't be read. {e}"
            inbox.put(("done", (results, news + trouble)))
        except UserError as e:
            inbox.put(("error", str(e)))
        except Exception as e:
            with open(os.path.join(DATA, "error.log"), "w", encoding="utf-8") as f:
                f.write(traceback.format_exc())
            inbox.put(("error", f"Something went wrong ({type(e).__name__}: {e}). Details are in error.log."))

    def run(look):
        nonlocal busy, again
        if busy:
            again = again or not look
            return
        busy = True
        update_btn.configure(state="disabled")
        foot.configure(foreground=DIM)
        threading.Thread(target=work, args=(look,), daemon=True).start()

    def update():
        logs, cfg = load_results()["logs"], load_config()
        if logs:                                 # forget ticks that match the default, or whose log is gone
            usual = {x["code"]: x["usual"] for x in logs}
            cfg["ticks"] = {c: on for c, on in cfg["ticks"].items() if c in usual and on != usual[c]}
            write_json(CONFIG, cfg)
        run(True)

    def toggle(code):
        log = next(x for x in load_results()["logs"] if x["code"] == code)
        cfg = load_config()
        cfg["ticks"] = {**cfg["ticks"], code: not is_ticked(log, cfg)}
        write_json(CONFIG, cfg)
        draw(load_results())
        run(False)

    def choose_view(view):
        cfg = load_config()
        if view != cfg["view"]:
            write_json(CONFIG, {**cfg, "view": view})
            draw(load_results())
            run(False)

    def click(e):
        item, part = tree.identify_row(e.y), tree.identify_element(e.x, e.y)
        if not item or "indicator" in part:          # the arrow already folds by itself
            return
        if tree.identify_column(e.x) == f"#{len(cols)}":
            webbrowser.open(f"{SITE}/reports/{item}")
        elif "#" not in item and "image" in part:
            toggle(item)
        else:
            tree.item(item, open=not tree.item(item, "open"))
    tree.bind("<ButtonRelease-1>", click)
    tree.bind("<Double-1>", lambda e: "break")       # it would fold what the click just opened
    tree.bind("<space>", lambda e: tree.focus() and toggle(tree.focus().split("#")[0]))

    def poll():
        nonlocal busy, again
        while not inbox.empty():
            kind, val = inbox.get()
            if kind == "status":
                status.set(val + "...")
                continue
            if kind == "sent":
                draw(val)
                continue
            busy = False
            update_btn.configure(state="normal")
            if kind == "done":
                results, news = val
                draw(results)
                foot.configure(foreground=TEXT)
                status.set(news)
            else:
                foot.configure(foreground="#f0917f")
                status.set(val)
            if again:
                again = False
                run(False)
        root.after(120, poll)

    def settings():
        cfg = load_config()
        win = tk.Toplevel(root, bg=BG)
        win.title("Settings")
        win.transient(root)
        win.resizable(False, False)
        page = ttk.Frame(win, padding=px(18))
        page.pack()
        both = ttk.Frame(page)                    # side by side, or it's too tall for a small screen
        both.pack()
        f, times = ttk.Frame(both), ttk.Frame(both, padding=(px(28), 0, 0, 0))
        f.pack(side="left", anchor="n")
        times.pack(side="left", anchor="n")
        entries = {}

        def link(text, url):
            b = ttk.Button(f, text=text, command=lambda: webbrowser.open(url))
            b.pack(anchor="w", pady=(0, px(6)))
        ttk.Label(f, text="You need a free Warcraft Logs key, once.", style="Dim.TLabel").pack(anchor="w", pady=(0, px(6)))
        link("1. Create a client", SITE + "/api/clients/")
        link("2. Press 'Use New Limits' on your profile", SITE + "/profile")
        for key, label in (("client_id", "Client ID"), ("client_secret", "Client secret"),
                           ("guild_url", "Guild page address"),
                           ("character", "Your character (for your parses, and to tell which logs you were in)"),
                           ("end_early", "End this many seconds before the kill (0 to 20)"),
                           ("addons_dir", "WoW Forever AddOns folder (leave blank to find it automatically)")):
            ttk.Label(f, text=label, style="Dim.TLabel").pack(anchor="w", pady=(px(8), px(2)))
            e = ttk.Entry(f, width=62, show="*" if key == "client_secret" else "")
            e.insert(0, str(cfg[key]))
            e.pack(anchor="w")
            entries[key] = e
        ttk.Label(times, text="Work out the timings from", style="Dim.TLabel").pack(anchor="w", pady=(0, px(6)))
        calc, only = tk.StringVar(win, cfg["calc"]), tk.BooleanVar(win, cfg["healthy"])
        for value, text in (("latest", "Latest: each boss's newest ticked kill"),
                            ("average", f"Average last {AVERAGED}: up to {AVERAGED} newest ticked kills of each boss")):
            ttk.Radiobutton(times, text=text, value=value, variable=calc).pack(anchor="w")
        ttk.Checkbutton(times, text="Only healthy kills", variable=only).pack(anchor="w", pady=(px(6), 0))
        ttk.Label(times, style="Dim.TLabel", wraplength=px(360),
                  text=f"Up to 1 death per 10 players, and a speed of {HEALTHY_SPEED} or better on Warcraft Logs. "
                       "A boss with no healthy kill uses its newest one.").pack(anchor="w")
        old = tk.BooleanVar(win, cfg["outdated"])
        ttk.Checkbutton(times, text="Include outdated logs", variable=old).pack(anchor="w", pady=(px(12), 0))
        try:
            dates = nerf_dates(load_nerfs())
        except UserError as err:
            dates = str(err)
        ttk.Label(times, style="Dim.TLabel", wraplength=px(360),
                  text="Kills from before a boss was last nerfed. Without this, they're only used for a boss with nothing "
                       f"newer. Latest nerfs: {dates or 'none listed'}. To add one, edit nerfs.json in the planner's "
                       "folder.").pack(anchor="w")
        note = ttk.Label(page, foreground="#f0917f", wraplength=px(440))
        note.pack(anchor="w", pady=(px(8), 0))

        def save(_=None):
            new = {k: e.get().strip() for k, e in entries.items()}
            try:
                try:
                    early = float(new["end_early"] or 0)
                except ValueError:
                    raise UserError("The number of seconds must be a number.")
                if not 0 <= early <= 20:
                    raise UserError("The number of seconds must be from 0 to 20.")
                if new["addons_dir"] and not os.path.isdir(new["addons_dir"]):
                    raise UserError("That AddOns folder doesn't exist. Leave it blank to find it automatically.")
                if new["guild_url"]:
                    parse_guild(new["guild_url"])
            except UserError as err:
                return note.configure(text=str(err))
            new["end_early"] = int(early) if early == int(early) else early
            write_json(CONFIG, {**load_config(), **new, "calc": calc.get(), "healthy": only.get(), "outdated": old.get()})
            win.destroy()
            update()
        row = ttk.Frame(page)
        row.pack(anchor="e", pady=(px(10), 0))
        ttk.Button(row, text="Cancel", command=win.destroy).pack(side="left", padx=px(8))
        ttk.Button(row, text="Save and update", style="Go.TButton", command=save).pack(side="left")
        win.bind("<Return>", save)
        win.bind("<Escape>", lambda e: win.destroy())
        win.grab_set()
        entries["client_id"].focus()

    def pick_sim():
        from tkinter import filedialog
        path = filedialog.askopenfilename(parent=root, title="Choose your WoWSims upgrades CSV",
                                          filetypes=[("CSV files", "*.csv"), ("All files", "*.*")])
        if not path:
            return
        try:
            n = load_sim(path)
        except UserError as e:
            foot.configure(foreground="#f0917f")
            return status.set(str(e))
        foot.configure(foreground=TEXT)
        saved = load_results()["raids"]
        news = update_addon(saved, load_config()) if saved else "Press Get latest logs to send them to the add-on."
        status.set(f"Loaded sim results for {n} items. {news}")

    sim_btn.configure(command=pick_sim)
    update_btn.configure(command=update)
    settings_btn.configure(command=settings)
    draw(load_results())
    poll()
    cfg = load_config()
    if cfg["client_id"] and cfg["client_secret"] and cfg["guild_url"]:
        update()
    else:
        status.set("Add your Warcraft Logs key and guild to get started.")
        root.after(200, settings)
    root.mainloop()


if __name__ == "__main__":
    main()
