"""Milk's Raiding Companion, the planner for WoW Forever.

A small desktop app. Reads your guild's latest Hyjal Summit, Barrow Deeps and
Onyxia's Lair logs from Warcraft Logs and works out the boss health % at which
to press Death Wish. Standard library only (Python 3.9+).
"""
import base64, bisect, calendar, csv, datetime, hashlib, json, os, queue, re, sys, threading, time, traceback, webbrowser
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
LOOK_BACK = 60 * 86400 * 1000
SHOWN = 5                   # logs listed for each raid, or more if its timings need more
HEALTHY_SPEED = 50          # a healthy kill was faster than half of all guilds' kills, and has few deaths: see healthy()

TIMING = {"calc": "latest",  # time each boss from its newest kill, or:
                             #   "last": the average of its last few
                             #   "since": the average of all its kills since a date
                             #   "perfect": its kill in the log marked as the perfect one
                             #   "pick": the average of its kills in the logs ticked in the list
          "count": 5,        # how many, for "last"
          "pick_count": 10,  # how many of the newest logs to tick from, for "pick"
          "since": "",       # the date, such as 2026-12-16, for "since"
          "healthy": False,  # only use healthy kills, where a boss has any
          "mine": True}      # only use logs with your character in
DEFAULTS = {"client_id": "", "client_secret": "", "guild_url": "", "character": "", "addons_dir": "",
            "timing": TIMING,
            "raid_timing": {},   # {raid: its own version of timing}, for raids that don't follow it
            "perfect": {},       # {raid: log code}, the log marked as the perfect one
            "ticks": {},     # {"log code|raid": True or False}, for "pick". Without one, a log is
                             # ticked unless it's from before a nerf
            "closed": ["unused"],        # the banners that are folded up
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

def patiently(do):
    """Windows won't replace a file while anything, such as a virus scanner, is reading it. That's soon over."""
    for _ in range(40):
        try:
            return do()
        except PermissionError:
            time.sleep(0.05)
    return do()


def read_json(path, default):
    def read():
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    try:
        return patiently(read)
    except (FileNotFoundError, ValueError):
        return default


def load_config():
    saved = read_json(CONFIG, {})
    cfg = {**json.loads(json.dumps(DEFAULTS)), **{k: v for k, v in saved.items() if k in DEFAULTS}}
    if "timing" not in saved:        # from before each raid could have its own options
        cfg["timing"].update(calc="last" if saved.get("calc") == "average" else "latest",
                             healthy=bool(saved.get("healthy")), mine=saved.get("view", "mine") == "mine")
    cfg["timing"] = {**TIMING, **cfg["timing"]}
    cfg["closed"] = ["unused" if x == "outdated" else x for x in cfg["closed"]]      # what that banner used to be
    return cfg


def timing(cfg, raid):
    """How a raid's bosses are timed: its own options if it has any, or else the ones for all raids."""
    return {**TIMING, **(cfg["raid_timing"].get(raid) or cfg["timing"])}


def since_ms(opts):
    """Midnight at the start of the chosen date, on this PC's clock."""
    return time.mktime(time.strptime(opts["since"], "%Y-%m-%d")) * 1000


def date_text(iso):
    return time.strftime("%d %b %Y", time.strptime(iso, "%Y-%m-%d")).lstrip("0")


def write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=2 if path == CONFIG else None)
    patiently(lambda: os.replace(tmp, path))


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

    Goes back as far as each raid's options need. -> [{code, title, start, end, when, mine, kills: [...]}]
    """
    if not cfg["guild_url"]:
        raise UserError("Add your guild page address in Settings first.")
    who = parse_guild(cfg["guild_url"])
    since = time.time() * 1000 - LOOK_BACK
    logs, page, any_logs = [], 1, False
    progress("Finding your guild's latest logs")

    wanted = set(cfg["perfect"].values())

    def finished(rep):         # every raid has enough logs, and the ones left are older than any it asks for
        if not wanted <= {x["code"] for x in logs}:
            return False
        kept = without_copies(logs)
        return all(sum(bool(kills_for(x, raid, timing(cfg, raid))) for x in kept) >= wanted_logs(timing(cfg, raid))
                   and rep["endTime"] < oldest_for(timing(cfg, raid)) for raid in RAIDS)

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
            logs.append(log)
        page += 1
        done = done or not r["has_more_pages"]
    if not any_logs:
        raise UserError("No logs found for that guild in the last 60 days. Check the guild page address in Settings.")
    if not logs:
        raise UserError("Logs found, but no Hyjal Summit, Barrow Deeps or Onyxia kills.")
    return without_copies(logs)


def wanted_logs(opts):
    """How many of a raid's logs to list. Healthy kills need some to spare."""
    if opts["calc"] == "pick":
        return opts["pick_count"]
    return max(SHOWN, opts["count"] * (2 if opts["healthy"] else 1)) if opts["calc"] == "last" else SHOWN


def oldest_for(opts):
    """Logs from before this (ms) aren't needed for their date."""
    return since_ms(opts) if opts["calc"] == "since" and opts["since"] else float("inf")


def kills_for(log, raid, opts):
    return [k for k in log["kills"] if k["raid"] == raid and (k["mine"] or not opts["mine"])]


def tick_key(code, raid):
    return f"{code}|{raid}"


def listed(logs, cfg, nerfs):
    """What the table shows, newest first -> [{"log", "raid", "kills", "outdated", "pick", "on", "perfect"}, ...].

    A log with two raids in it is there once for each. Only what's here can count. pick: its raid is timed from the
    logs ticked in the list, and on is whether this one is.
    """
    out = []
    for raid in RAIDS:
        opts = timing(cfg, raid)
        there = [(x, kills) for x in logs for kills in [kills_for(x, raid, opts)] if kills]
        for n, (log, kills) in enumerate(there):
            old, pick = all(is_outdated(k, nerfs) for k in kills), opts["calc"] == "pick"
            perfect, when = cfg["perfect"].get(raid) == log["code"], max(k["when"] for k in kills)
            if n < wanted_logs(opts) or perfect and not pick or oldest_for(opts) <= when < float("inf"):
                out.append({"log": log, "raid": raid, "kills": kills, "when": when, "outdated": old, "perfect": perfect,
                            "pick": pick, "on": pick and cfg["ticks"].get(tick_key(log["code"], raid), not old)})
    return sorted(out, key=lambda x: -x["when"])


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
    """The kills each boss is timed from, newest first -> [[kill, ...], ...], one list a boss.

    Each raid goes by its own options. A boss they leave with nothing gets its newest kill instead, and
    "note" says why.
    """
    by_boss, nerfs = {}, load_nerfs()
    for x in listed(logs, cfg, nerfs):
        if x["pick"] and not x["on"]:
            continue
        log, opts = x["log"], timing(cfg, x["raid"])
        stats = kill_stats(log, cfg) if opts["healthy"] else {}
        for k in kills_for({"kills": kills_in(read_report(wcl, log), log, cfg)}, x["raid"], opts):
            k["healthy"] = not opts["healthy"] or healthy(stats[k["fight"]["id"]], len(k["players"]))
            by_hand = x["pick"] and x["outdated"]        # someone ticked it, so its age is fine
            k["outdated"] = nerfs[k["boss"]][1] if is_outdated(k, nerfs) and not by_hand else ""
            k["perfect"], k["note"] = x["perfect"], ""
            by_boss.setdefault(k["boss"], []).append(k)
    chosen = []
    for kills in by_boss.values():
        opts = timing(cfg, kills[0]["raid"])
        kills.sort(key=lambda k: -k["when"])
        good, note = [], ""
        for k in kills:
            if k["healthy"] and not k["outdated"] and not any(same_kill(k, x) for x in good):      # one kill can be in two logs
                good.append(k)
        picked = good[:1]
        if opts["calc"] == "last":
            picked = good[:opts["count"]]
        elif opts["calc"] == "pick":
            picked = good
        elif opts["calc"] == "since":
            picked = [k for k in good if k["when"] >= since_ms(opts)]
            note = f"None since {date_text(opts['since'])[:-5]}, so from the newest"
        elif opts["calc"] == "perfect":
            picked = [{**k, "healthy": True, "outdated": ""} for k in kills if k["perfect"]][:1]
            note = f"{'Not in your' if cfg['perfect'].get(kills[0]['raid']) else 'No'} perfect log, so from the newest"
        if not picked:
            spare = [k for k in kills if not k["outdated"]] or kills       # so a boss never loses its timing
            picked = [{**(good or spare)[0], "note": note}]
        chosen.append(picked)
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


def plan(targets, fight=""):
    """When to press Death Wish in one kill. targets: every boss in the fight."""
    bosses = []
    for t in targets:
        pts, bar = trim(t["points"])
        bosses.append({"name": t["name"], "points": pts, "bar": bar, "times": [p[0] for p in pts],
                       "estimated": t["estimated"], "alive": hit_spans(pts), "spans": hit_spans(pts, EXECUTE)})
    end = max(b["times"][-1] for b in bosses)
    spans = union([s for b in bosses for s in b["spans"]])
    alive = union([s for b in bosses for s in b["alive"]])
    latest = max(0.0, end - DURATION)     # any later and the buff outlasts the boss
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
    fits = [t for t in range(COOLDOWN, int(end) + 1, COOLDOWN) if bar2 <= t <= end - MIN_LEFT]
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


def build(found):
    out = []
    for raid, (_, names) in RAIDS.items():
        got = found.get(raid)
        rows = []
        bosses = sorted(got["bosses"], key=lambda kills: kills[0]["when"]) if got else []
        if len({kills[0]["code"] for kills in bosses}) > 1:       # from several logs: the order they were killed in means little
            bosses.sort(key=lambda kills: names.index(kills[0]["boss"]) if kills[0]["boss"] in names else len(names))
        for kills in bosses:
            plans = [{"code": k["code"], "when": k["when"], **plan(k["targets"], k["boss"])}
                     for k in kills if k["targets"]]
            if plans:
                k = kills[0]
                rows.append({"boss": k["boss"], "id": k["fight"]["encounterID"], **average(plans), "healthy": k["healthy"],
                             "outdated": k["outdated"], "note": k["note"]})
        out.append({"raid": raid, "when": got["when"] if got else None, "rows": rows})
    return out


# ---------------------------------------------------------------- the in-game add-on

ADDON = "MilksRaidingCompanion"


def addons_folder(path):
    """A chosen folder, tidied up, or None if it isn't an AddOns folder."""
    path = os.path.normpath(path.strip().strip('"'))
    return path if os.path.basename(path).lower() == "addons" and os.path.isdir(path) else None


def find_addons_dir(cfg):
    """WoW Forever's AddOns folder: the one in Settings, or the usual places on each drive."""
    if cfg["addons_dir"]:
        return addons_folder(cfg["addons_dir"])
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
    """What the timings are based on, to follow "each from"."""
    def text(raid=None):
        opts = timing(cfg, raid)
        kind = "healthy kill" if opts["healthy"] else "kill"
        return {"latest": f"the newest {kind}", "last": f"the average of the last {opts['count']} {kind}s",
                "since": f"the average of all {kind}s since {date_text(opts['since'] or '2026-01-01')}",
                "perfect": "the perfect log", "pick": f"the average of the {kind}s in the logs you picked"}[opts["calc"]]
    own = [f"{raid}: {text(raid)}" for raid in RAIDS if text(raid) != text()]
    return text() + (f" ({'; '.join(own)})" if own else "")


def basis_text(row, cfg, raid):
    """What a timing is based on, when that isn't simply the newest kill."""
    if row.get("outdated"):
        return f"From before the {row['outdated']} nerf"
    if row.get("note"):
        return row["note"]
    if not row.get("healthy", True):
        return "No healthy kill, so from the newest"
    calc, n = timing(cfg, raid)["calc"], len(row.get("used") or [1])
    if n > 1:
        return f"Average of {n} kills"
    if calc == "pick" and not row.get("left_out"):
        return "From the log you picked"
    if calc in ("last", "since", "pick"):
        return "Newest only, others too different" if row.get("left_out") else "Only 1 kill to go on"
    return "From your perfect log" if calc == "perfect" else ""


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
                         ends=ends_text(x), basis=basis_text(x, cfg, r["raid"]),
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
            path = os.path.join(folder, ADDON, n)
            if n != "Data.lua" and keep and (installed != mine or os.path.exists(path)):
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
    """Work out the timings from the logs that count and send them to the add-on -> (results, news).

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
    for x in listed(logs, cfg, load_nerfs()):       # deaths and speed decide which kills are healthy, so they're needed first
        if timing(cfg, x["raid"])["healthy"] and (x["on"] or not x["pick"]):
            progress(f"Reading deaths and speed: {x['log']['title']}")
            try:
                fetch_stats(wcl, x["log"])
            except UserError:            # its kills count as healthy; work() tries again and reports it
                pass
    results = {"raids": build(collect(wcl, cfg, logs, progress)), "logs": logs, "grabbed": grabbed}
    write_json(RESULTS, results)
    sent = update_addon(results["raids"], cfg)
    return results, news + (sent or "The add-on is up to date.")


BG, PANEL, LINE, TEXT, DIM, RED = "#16181c", "#1e2126", "#32363e", "#eceae6", "#a3a7af", "#b93c29"
GOLD = "#f2c14e"
VERDICTS = {"Perfect": GOLD, "Clean": "#7ccf7c", "Nearly clean": TEXT, "Messy": "#f0917f"}


def parse_colour(x):
    """Warcraft Logs' own colour for a percentile."""
    for least, colour in ((100, "#e5cc80"), (99, "#e268a8"), (95, "#ff8000"), (75, "#a335ee"), (50, "#0070ff"),
                          (25, "#1eff00")):
        if x >= least:
            return colour
    return "#8c8c8c"            # their grey, a little lighter to read on this background


class Table:
    """The list of logs: raid banners that fold, logs inside them, and bosses inside those.

    Drawn by hand, because ttk's own table can't colour one cell or run a banner across every column.
    A row is {id, kind: "banner", "log" or "boss", open, text: [(words, colour), ...], cells: {column: (words, colour)}},
    with tick (True or False) on a log, and tips on a banner, the lines that show when the mouse is on its
    filter symbol. A banner without tips has no symbol.
    """
    INDENT = {"banner": 12, "log": 30, "boss": 78}

    def __init__(self, parent, px, face, cols, on_fold, on_tick, on_open, on_menu, on_filter):
        import tkinter as tk
        from tkinter import font, ttk
        self.px, self.cols, self.rows, self.top, self.at, self.hover = px, cols, [], 0, None, None
        self.on_fold, self.on_tick, self.on_open, self.on_menu = on_fold, on_tick, on_open, on_menu
        self.on_filter, self.filters, self.tip = on_filter, {}, None       # where each symbol is, and whose tips are showing
        self.fonts = {"plain": font.Font(parent, family=face, size=11), "bold": font.Font(parent, family=face, size=11, weight="bold"),
                      "head": font.Font(parent, family=face, size=10)}
        self.high = max(px(30), self.fonts["plain"].metrics("linespace") + px(8))
        self.head = tk.Canvas(parent, bg=BG, height=self.high, highlightthickness=0)
        self.head.pack(fill="x")
        self.canvas = tk.Canvas(parent, bg=PANEL, highlightthickness=1, highlightbackground=LINE, highlightcolor="#4a505b",
                                takefocus=True)
        self.bar = ttk.Scrollbar(parent, command=self.scroll)
        self.bar.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        c = self.canvas
        c.bind("<Configure>", lambda e: self.draw())
        c.bind("<Button-1>", self.click)
        c.bind("<Button-3>", self.menu)
        c.bind("<Motion>", lambda e: self.point(self.row_at(e.y), e.x))
        c.bind("<Leave>", lambda e: self.point(None))
        c.bind("<MouseWheel>", lambda e: self.move(-e.delta / 120 * 3 * self.high))
        c.bind("<Button-4>", lambda e: self.move(-3 * self.high))
        c.bind("<Button-5>", lambda e: self.move(3 * self.high))
        for key, step in (("<Up>", -1), ("<Down>", 1), ("<Prior>", -10), ("<Next>", 10)):
            c.bind(key, lambda e, step=step: self.step(step))
        c.bind("<Return>", lambda e: self.current() and on_fold(self.current()))
        c.bind("<space>", lambda e: self.current() and "tick" in self.current() and on_tick(self.current()))

    def show(self, rows):
        self.rows = rows
        if self.at not in [r["id"] for r in rows]:
            self.at = None
        self.draw()

    def current(self):
        return next((r for r in self.rows if r["id"] == self.at), None)

    def row_at(self, y):
        n = int((y + self.top) // self.high)
        return self.rows[n] if 0 <= n < len(self.rows) else None

    def on_symbol(self, row, x):
        left, right = self.filters.get(row["id"], (0, -1)) if row else (0, -1)
        return left <= x <= right

    def point(self, row, x=-1):
        name = row and row["id"]
        tip = name if self.on_symbol(row, x) else None
        self.canvas.configure(cursor="hand2" if row and row["kind"] != "boss" else "")
        if (name, tip) != (self.hover, self.tip):
            self.hover, self.tip = name, tip
            self.draw()

    def step(self, by):
        names = [r["id"] for r in self.rows]
        if not names:
            return
        n = names.index(self.at) + by if self.at in names else 0
        n = min(max(n, 0), len(names) - 1)
        self.at = names[n]
        y = n * self.high
        self.top = min(max(self.top, y + self.high - self.canvas.winfo_height()), y)
        self.draw()

    def move(self, by):
        self.top += by
        self.draw()

    def scroll(self, how, amount, unit=None):
        if how == "moveto":
            self.top = float(amount) * len(self.rows) * self.high
            self.draw()
        else:
            self.move(int(amount) * (self.high if unit == "units" else self.canvas.winfo_height() - self.high))

    def places(self):
        """Where each column starts, from the right-hand side. The first one gets the rest."""
        x, out = self.canvas.winfo_width(), {}
        for key, _, width in reversed(self.cols):
            x -= self.px(width)
            out[key] = x
        return out

    def fit(self, words, font, room):
        if font.measure(words) <= room:
            return words
        while words and font.measure(words + "\u2026") > room:
            words = words[:-1]
        return words.rstrip() + "\u2026" if words else ""

    def tick_at(self):
        """The left and right edges of a log's tick box, with a little room around it."""
        x = self.px(self.INDENT["log"] + 20)
        return x - self.px(5), x + self.px(23)

    def draw(self):
        c, px, high, places = self.canvas, self.px, self.high, self.places()
        wide, tall, whole = c.winfo_width(), c.winfo_height(), len(self.rows) * high
        self.top = int(min(max(self.top, 0), max(whole - tall, 0)))
        self.bar.set(self.top / whole if whole else 0, min((self.top + tall) / whole, 1) if whole else 1)
        self.head.delete("all")
        for key, name, _ in self.cols:
            self.head.create_text(places[key], high // 2, text=name, anchor="w", fill=DIM, font=self.fonts["head"])
        self.head.create_text(px(12), high // 2, text="Log", anchor="w", fill=DIM, font=self.fonts["head"])
        c.delete("all")
        self.filters, tip = {}, None
        first = self.top // high
        for n in range(first, min(first + tall // high + 2, len(self.rows))):
            row, y = self.rows[n], n * high - self.top
            mid, banner = y + high // 2, row["kind"] == "banner"
            back = ("#343943" if row["id"] == self.at else "#3a414d" if banner and row["id"] == self.hover else "#2d333d" if banner
                    else "#262a31" if row["id"] == self.hover else None)
            if back:
                c.create_rectangle(0, y + (1 if banner else 0), wide, y + high - (1 if banner else 0), fill=back, width=0)
            x = px(self.INDENT[row["kind"]])
            if row["kind"] != "boss":                   # the arrow
                a, m = px(4), x + px(5)
                points = ((m - a, mid - a // 2), (m + a, mid - a // 2), (m, mid + a)) if row["open"] else (
                    (m - a // 2, mid - a), (m - a // 2, mid + a), (m + a, mid))
                c.create_polygon(*[v for point in points for v in point], fill=TEXT if banner else DIM)
                x += px(20)
            if "tick" in row:
                size = px(18)
                c.create_rectangle(x, mid - size // 2, x + size, mid + size // 2, outline=RED if row["tick"] else DIM,
                                   fill=RED if row["tick"] else PANEL)
                if row["tick"]:
                    at = [(.22, .52), (.42, .72), (.78, .3)]
                    c.create_line(*[v for a, b in at for v in (x + a * size, mid - size // 2 + b * size)], fill=TEXT, width=max(2, px(2)))
                x += size + px(10)
            font = self.fonts["bold" if banner else "plain"]
            end = places[self.cols[0][0]] - px(12)
            if banner:
                end = wide - px(12)
            for words, colour in row["text"]:
                words = self.fit(words, font, end - x)
                c.create_text(x, mid, text=words, anchor="w", fill=colour, font=font)
                x += font.measure(words)
            if row.get("tips"):                         # the filter symbol, a funnel
                a, left = px(6), x + px(12)
                m = left + a
                self.filters[row["id"]] = (left - px(6), left + 2 * a + px(6))
                points = ((m - a, mid - a), (m + a, mid - a), (m + a // 3, mid), (m + a // 3, mid + a), (m - a // 3, mid + a // 2),
                          (m - a // 3, mid))
                if row["id"] == self.tip:
                    c.create_rectangle(left - px(6), y + px(3), left + 2 * a + px(6), y + high - px(3), fill="#4a505b", width=0)
                c.create_polygon(*[v for point in points for v in point], fill=TEXT if row["id"] == self.tip else DIM)
                if row["id"] == self.tip:
                    tip = (row["tips"], left - px(6), y)
            for key, (words, colour) in row.get("cells", {}).items():
                c.create_text(places[key], mid, text=words, anchor="w", fill=colour,
                              font=self.fonts["bold" if key in ("you", "raid") else "plain"])
        if tip:                                         # last, so it's on top
            lines, left, y = tip
            line, edge = self.fonts["head"].metrics("linespace") + px(4), px(10)
            size = len(lines) * line + 2 * edge
            y = y + high if y + high + size <= tall else max(y - size, 0)
            c.create_rectangle(left, y, left + max(map(self.fonts["head"].measure, lines)) + 2 * edge, y + size, fill="#14161a",
                               outline="#4a505b")
            for n, words in enumerate(lines):
                c.create_text(left + edge, y + edge + n * line, text=words, anchor="nw", fill=DIM if n == len(lines) - 1 else TEXT,
                              font=self.fonts["head"])

    def click(self, e):
        self.canvas.focus_set()
        row = self.row_at(e.y)
        if not row:
            return
        self.at = row["id"]
        left, right = self.tick_at()
        if self.on_symbol(row, e.x):
            self.on_filter(row)
        elif row["kind"] != "banner" and e.x >= self.places()["open"]:
            self.on_open(row)
        elif "tick" in row and left <= e.x <= right:
            self.on_tick(row)
        elif row["kind"] != "boss":
            self.on_fold(row)
        self.draw()

    def menu(self, e):
        row = self.row_at(e.y)
        if row and row["kind"] != "banner":
            self.at = row["id"]
            self.draw()
            self.on_menu(row, e.x_root, e.y_root)


def pick_date(under, chosen, on_pick, px, face):
    """A small calendar under a button. chosen and what on_pick gets are dates like '2026-12-16'.

    Goes from as far back as logs are looked for until today.
    """
    import tkinter as tk
    day_one = datetime.date.fromisoformat
    today, one = datetime.date.today(), datetime.timedelta(days=1)
    first = today - datetime.timedelta(milliseconds=LOOK_BACK)
    win = under.winfo_toplevel()
    pop = tk.Toplevel(win, bg="#4a505b")
    pop.withdraw()
    pop.overrideredirect(True)
    pop.transient(win)
    box = tk.Frame(pop, bg=PANEL, padx=px(8), pady=px(8))
    box.pack(padx=1, pady=1)
    at = min(max(day_one(chosen), first), today)          # the day the keyboard is on

    def close(_=None):
        pop.grab_release()
        pop.destroy()
        win.grab_set()
        under.focus_set()

    def pick(d):
        close()
        on_pick(d.isoformat())

    def go(d):
        nonlocal at
        at = min(max(d, first), today)
        draw()

    def month(by):
        n = at.year * 12 + at.month - 1 + by
        y, m = n // 12, n % 12 + 1
        go(datetime.date(y, m, min(at.day, calendar.monthrange(y, m)[1])))

    def cell(text, row, column, command=None, back=PANEL, fore=TEXT, **more):
        w = tk.Label(box, text=text, bg=back, fg=fore, font=(face, 10), width=3, pady=px(4))
        w.grid(row=row, column=column, padx=1, pady=1, sticky="nsew", **more)
        if command:
            w.configure(cursor="hand2")
            w.bind("<Button-1>", lambda e: command())
            w.bind("<Enter>", lambda e: back == PANEL and w.configure(bg="#3a414d"))
            w.bind("<Leave>", lambda e: w.configure(bg=back))

    def draw():
        for w in box.winfo_children():
            w.destroy()
        start = at.replace(day=1)
        back, on = start > first, (at.year, at.month) < (today.year, today.month)
        cell("\u2039", 0, 0, (lambda: month(-1)) if back else None, fore=TEXT if back else "#555b66")
        cell(f"{calendar.month_name[at.month]} {at.year}", 0, 1, columnspan=5)
        cell("\u203a", 0, 6, (lambda: month(1)) if on else None, fore=TEXT if on else "#555b66")
        for n, name in enumerate(("Mo", "Tu", "We", "Th", "Fr", "Sa", "Su")):
            cell(name, 1, n, fore=DIM)
        d = start - one * start.weekday()
        for n in range(42):                     # always six weeks, so it doesn't change size
            if d.month != at.month:
                cell("", 2 + n // 7, n % 7)
            elif first <= d <= today:
                cell(d.day, 2 + n // 7, n % 7, lambda d=d: pick(d),
                     back=RED if d.isoformat() == chosen else "#343943" if d == at else PANEL)
            else:
                cell(d.day, 2 + n // 7, n % 7, fore="#555b66")
            d += one
    draw()
    for key, step in (("<Left>", -1), ("<Right>", 1), ("<Up>", -7), ("<Down>", 7)):
        pop.bind(key, lambda e, step=step: go(at + one * step))
    pop.bind("<Prior>", lambda e: month(-1))
    pop.bind("<Next>", lambda e: month(1))
    pop.bind("<Return>", lambda e: pick(at))
    pop.bind("<Escape>", close)

    def outside(e):
        if not (pop.winfo_rootx() <= e.x_root < pop.winfo_rootx() + pop.winfo_width()
                and pop.winfo_rooty() <= e.y_root < pop.winfo_rooty() + pop.winfo_height()):
            close()
    pop.bind("<Button-1>", outside, add="+")
    pop.update_idletasks()
    x, y, tall = under.winfo_rootx(), under.winfo_rooty() + under.winfo_height() + px(2), pop.winfo_reqheight()
    if y + tall > pop.winfo_screenheight() - px(40):          # no room below, so above
        y = under.winfo_rooty() - tall - px(2)
    pop.geometry(f"+{x}+{y}")
    pop.deiconify()
    pop.lift()
    pop.grab_set()
    pop.focus_force()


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
    root.title("Milk's Raiding Companion planner")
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
    style.configure("TMenubutton", background="#272b32", padding=(px(10), px(5)), arrowcolor=DIM)
    style.map("TMenubutton", background=[("disabled", PANEL), ("active", "#343943")], foreground=[("disabled", "#777")])
    style.configure("TNotebook", background=BG, borderwidth=0)
    style.configure("TNotebook.Tab", background="#272b32", foreground=DIM, padding=(px(12), px(6)))
    style.map("TNotebook.Tab", background=[("selected", "#3a414d")], foreground=[("selected", TEXT)],
              padding=[("selected", (px(12), px(6)))], expand=[("selected", (0, 0, 0, 0))])
    style.configure("Big.TNotebook", background=BG, borderwidth=0)
    style.configure("Big.TNotebook.Tab", font=(face, 11, "bold"), padding=(px(18), px(8)))
    style.map("Big.TNotebook.Tab", background=[("selected", "#3a414d")], foreground=[("selected", TEXT)],
              padding=[("selected", (px(18), px(8)))])
    style.map("TEntry", foreground=[("disabled", "#777")], fieldbackground=[("disabled", PANEL)])
    for name in ("TRadiobutton", "TCheckbutton"):
        style.map(name, foreground=[("disabled", "#777")])
    style.configure("Vertical.TScrollbar", background="#343943", troughcolor=BG, arrowcolor=DIM)
    style.map("Vertical.TScrollbar", background=[("disabled", BG)], arrowcolor=[("disabled", BG)])

    top = ttk.Frame(root, padding=(px(18), px(14), px(18), px(8)))
    top.pack(fill="x")
    ttk.Label(top, text="Milk's Raiding Companion planner", style="Title.TLabel").pack(side="left")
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
    filters = ttk.Frame(root, padding=(px(18), 0, px(18), px(4)))
    filters.pack(fill="x")
    picks = {}
    ANY = "Any"

    def menu(parent, *items):
        m = tk.Menu(parent, tearoff=False, bg="#272b32", fg=TEXT, activebackground="#3a414d", activeforeground=TEXT,
                    selectcolor=TEXT, bd=0)
        for label, command in items:
            m.add_command(label=label, command=command)
        return m
    picks["how"] = tk.StringVar(root, ANY)
    ttk.Label(filters, text="How it went", style="Dim.TLabel").pack(side="left", padx=(0, px(6)))
    how_btn = ttk.Menubutton(filters, textvariable=picks["how"], width=12)
    how_menu = menu(how_btn)
    for choice in [ANY, *VERDICTS]:
        how_menu.add_radiobutton(label=choice, value=choice, variable=picks["how"], command=lambda: draw(load_results()))
    how_btn.configure(menu=how_menu)
    how_btn.pack(side="left", padx=(0, px(16)))
    clear_btn = ttk.Button(filters, text="Clear filter", command=lambda: ([v.set(ANY) for v in picks.values()], draw(load_results())))
    body = ttk.Frame(root, padding=(px(18), 0))
    body.pack(fill="both", expand=True)
    table = Table(body, px, face, [
        ("you", "Your parse", 95), ("raid", "Raid average", 110), ("deaths", "Deaths", 70), ("wipes", "Wipes", 65),
        ("length", "Kill time", 80), ("speed", "Speed", 65), ("how", "How it went", 125), ("open", "", 85)],
        on_fold=lambda row: fold(row), on_tick=lambda row: toggle(row),
        on_open=lambda row: webbrowser.open(f"{SITE}/reports/{row['page']}"), on_menu=lambda *a: log_menu(*a),
        on_filter=lambda row: settings(row["id"]))
    unfolded = set()                             # the logs showing their bosses

    def tips(raid, cfg):
        """What the filter symbol next to a raid shows: its timing options, and whether they're its own."""
        opts, own = timing(cfg, raid), cfg["raid_timing"].get(raid)
        words = {"latest": "Latest kill", "last": f"Average of the last {opts['count']} raids", "perfect": "Perfect log",
                 "pick": f"Your pick of the last {opts['pick_count']} raids",
                 "since": f"Average of every raid since {date_text(opts['since'])}" if opts["since"] else ""}[opts["calc"]]
        lost = opts["calc"] == "perfect" and not cfg["perfect"].get(raid)
        return [words] + ["None marked yet, so the latest kill is used"] * lost + [
            "Only healthy kills"] * (opts["healthy"] and opts["calc"] != "perfect") + [
            "Only logs with you in" if opts["mine"] else "The whole guild's logs",
            f"Set for {raid} only" if own else "Global: the same as All raids", "Click to change them in Settings"]

    def draw(results):
        cfg = load_config()
        try:
            nerfs = load_nerfs()
        except UserError:                # shown when the timings are next worked out
            nerfs = {}
        there = listed(results["logs"], cfg, nerfs)
        intro.configure(text="Logs listed under a raid are included in the calculation"
                             + (", unless you untick them" if any(timing(cfg, raid)["calc"] == "pick" for raid in RAIDS) else "")
                             + ". A boss in grey isn't timed from that log. Right-click a log to mark it as your perfect log.")
        filtering = any(v.get() != ANY for v in picks.values())
        if filtering:
            clear_btn.pack(side="left")
        else:
            clear_btn.pack_forget()
        used = {(code, row["boss"]) for r in results["raids"] for row in r["rows"]
                for code in row.get("used") or [row.get("code")]}

        def in_use(x):
            return any((x["log"]["code"], k["boss"]) in used for k in x["kills"])

        def mean(values):
            values = [v for v in values if v is not None]
            return sum(values) / len(values) if values else None

        def total(values):
            return None if None in values else sum(values)

        def plain(x):
            return ("-", DIM) if x is None else (f"{x:.0f}", TEXT)

        def parse(x):                    # rounded down, like Warcraft Logs, so the number and the colour agree
            return ("-", DIM) if x is None else (str(int(x)), parse_colour(int(x)))

        def log_rows(x):
            log, kills, stats = x["log"], x["kills"], kill_stats(x["log"], cfg)
            hows = {k["fight"]: verdict(stats[k["fight"]], k["size"]) for k in kills}
            seen = [k for k in kills if picks["how"].get() in (ANY, hows[k["fight"]])]
            if not seen:
                return []
            key, counts = tick_key(log["code"], x["raid"]), x["on"] if x["pick"] else in_use(x)
            st, main = [stats[k["fight"]] for k in kills], TEXT if counts else DIM
            words = [(f"{time.strftime('%a', time.localtime(x['when'] / 1000))} {day(x['when'])[:-5]}   ", main)]
            if not x["pick"] and not counts:
                words.append((f"{x['raid']}   ", main))
            if x["outdated"]:
                words.append(("Before the nerf   ", main))
            if x["perfect"]:
                words.append(("\u2605 Perfect log   ", GOLD))
            words.append((log["title"], DIM))
            clean = sum(h in ("Perfect", "Clean") for h in hows.values())
            out = [{"id": key, "kind": "log", "open": key in unfolded, "text": words, "page": log["code"], "x": x,
                    **({"tick": x["on"]} if x["pick"] else {}),
                    "cells": {"you": parse(mean([s["you"] for s in st])), "raid": parse(mean([s["raid"] for s in st])),
                              "deaths": plain(total([s["deaths"] for s in st])), "wipes": plain(total([s["wipes"] for s in st])),
                              "speed": plain(mean([s["speed"] for s in st])),
                              "how": (f"{clean} of {len(kills)} clean" if all(hows.values()) else "", TEXT),
                              "open": ("Open log", DIM)}}]
            for k in seen if key in unfolded else []:
                s, how, main = stats[k["fight"]], hows[k["fight"]], TEXT if counts and (log["code"], k["boss"]) in used else DIM
                out.append({"id": f"{key}#{k['fight']}", "kind": "boss", "text": [(k["boss"], main)], "x": x,
                            "page": f"{log['code']}#fight={k['fight']}",
                            "cells": {"you": parse(s["you"]) if k["mine"] else ("Not there", DIM), "raid": parse(s["raid"]),
                                      "deaths": plain(s["deaths"]), "wipes": plain(s["wipes"]), "length": (clock(k["length"]), TEXT),
                                      "speed": plain(s["speed"]), "how": (how, VERDICTS.get(how, TEXT)),
                                      "open": ("Open", DIM)}})
            return out

        rows = []
        for name in [*RAIDS, "unused"]:              # a raid lists what its timings use, or what there is to pick from
            mine = [x for x in there if name == (x["raid"] if x["pick"] or in_use(x) else "unused")]
            groups = [g for g in map(log_rows, mine) if g]
            if name == "unused" and not mine:
                continue
            rows.append({"id": name, "kind": "banner", "open": name not in cfg["closed"],
                         "text": [("Logs not included" if name == "unused" else name, TEXT)],
                         "tips": tips(name, cfg) if name in RAIDS else None})
            if name not in cfg["closed"]:
                rows += [row for g in groups for row in g]
        table.show(rows)

    inbox = queue.Queue()
    busy = again = False                         # again: a tick changed while the last change was being sent

    def work(look):
        try:
            cfg, say = load_config(), lambda m: inbox.put(("status", m))
            results, news = process(cfg, say, look)
            inbox.put(("sent", results))
            wcl, trouble = WCL(cfg), ""          # the timings are safe by now, so parses can fail quietly
            for log in {x["log"]["code"]: x["log"] for x in listed(results["logs"], cfg, load_nerfs())}.values():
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
        run(True)

    def fold(row):
        if row["kind"] == "banner":
            cfg = load_config()
            cfg["closed"] = [x for x in cfg["closed"] if x != row["id"]] + ([row["id"]] if row["open"] else [])
            write_json(CONFIG, cfg)
        elif row["kind"] == "log":
            unfolded.symmetric_difference_update({row["id"]})
        draw(load_results())

    def toggle(row):
        cfg, x = load_config(), row["x"]
        cfg["ticks"][tick_key(x["log"]["code"], x["raid"])] = not x["on"]
        write_json(CONFIG, cfg)
        draw(load_results())
        run(False)

    def mark(x):
        """Make a log its raid's perfect one, or stop it being that."""
        cfg, raid, code = load_config(), x["raid"], x["log"]["code"]
        if x["perfect"]:
            del cfg["perfect"][raid]
        else:
            cfg["perfect"][raid] = code
        write_json(CONFIG, cfg)
        draw(load_results())
        if timing(cfg, raid)["calc"] == "perfect":
            run(False)
        elif not x["perfect"]:
            status.set(f"Marked as your perfect log for {raid}. To time bosses from it, choose Perfect log in Settings.")

    def log_menu(row, left, top):
        x = row["x"]
        items = [("Unmark as perfect log" if x["perfect"] else f"Mark as perfect log for {x['raid']}", lambda: mark(x)),
                 ("Open on Warcraft Logs", lambda: webbrowser.open(f"{SITE}/reports/{row['page']}"))]
        if x["pick"]:
            items.insert(1, ("Untick" if x["on"] else "Tick", lambda: toggle(row)))
        m = menu(root, *items)
        m.tk_popup(left, top)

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

    def settings(raid=None):
        """raid: whose boss timings to open on."""
        cfg = load_config()
        win = tk.Toplevel(root, bg=BG)
        win.title("Settings")
        win.transient(root)
        win.resizable(False, False)
        page = ttk.Frame(win, padding=px(14))
        page.pack()
        parts = ttk.Notebook(page, style="Big.TNotebook")
        parts.pack()
        f, times = (ttk.Frame(parts, padding=(px(16), px(12))) for _ in range(2))
        parts.add(f, text="Setup")
        parts.add(times, text="Boss timings")
        ready = cfg["client_id"] and cfg["client_secret"] and cfg["guild_url"]
        parts.select(times if ready or raid else f)
        entries = {}
        found = find_addons_dir({"addons_dir": ""}) or ""

        def link(text, url):
            b = ttk.Button(f, text=text, command=lambda: webbrowser.open(url))
            b.pack(anchor="w", pady=(0, px(6)))
        ttk.Label(f, text="You need a free Warcraft Logs key, once.", style="Dim.TLabel").pack(anchor="w", pady=(0, px(6)))
        link("1. Create a client", SITE + "/api/clients/")
        link("2. Press 'Use New Limits' on your profile", SITE + "/profile")
        for key, label in (("client_id", "Client ID"), ("client_secret", "Client secret"),
                           ("guild_url", "Guild page address"),
                           ("character", "Your character (for your parses, and to tell which logs you were in)"),
                           ("addons_dir", "WoW Forever AddOns folder (found automatically, or press Browse)")):
            ttk.Label(f, text=label, style="Dim.TLabel").pack(anchor="w", pady=(px(8), px(2)))
            line = ttk.Frame(f)
            line.pack(anchor="w", fill="x")
            if key == "addons_dir":
                ttk.Button(line, text="Browse", command=lambda: browse()).pack(side="right", padx=(px(8), 0))
            e = ttk.Entry(line, width=62 if key != "addons_dir" else 20, show="*" if key == "client_secret" else "")
            e.insert(0, str(cfg[key]) or (found if key == "addons_dir" else ""))
            e.pack(side="left", fill="x", expand=True)
            entries[key] = e
        ttk.Label(times, text="Which kills your Death Wish timings come from", style="Dim.TLabel").pack(anchor="w", pady=(0, px(6)))
        book = ttk.Notebook(times)
        book.pack(fill="x")
        forms, a_while_ago = {}, time.strftime("%Y-%m-%d", time.localtime(time.time() - 14 * 86400))

        def form(raid):
            """One tab of options. raid: None for the ones every raid follows unless it has its own."""
            tab = ttk.Frame(book, padding=(px(14), px(8)))
            book.add(tab, text=(raid or "All raids").replace("The ", "").replace("Onyxia's Lair", "Onyxia"))
            opts, own = timing(cfg, raid), tk.BooleanVar(win, raid is None or bool(cfg["raid_timing"].get(raid)))
            v = {"own": own, "calc": tk.StringVar(win, opts["calc"]), "count": tk.StringVar(win, opts["count"]),
                 "pick_count": tk.StringVar(win, opts["pick_count"]),
                 "since": tk.StringVar(win, opts["since"] or a_while_ago),
                 "healthy": tk.BooleanVar(win, opts["healthy"]), "mine": tk.BooleanVar(win, opts["mine"])}
            controls = []

            def able():
                for w in controls:
                    w.state(["!disabled" if own.get() else "disabled"])
            if raid:
                ttk.Checkbutton(tab, text=f"Give {raid} its own options", variable=own, command=able).pack(anchor="w", pady=(0, px(10)))
            for value, before, box, after in (
                    ("latest", "Latest kill", None, ""), ("last", "Average of the last", "count", "raids"),
                    ("since", "Average of every raid since", "since", ""), ("perfect", "Perfect log", None, ""),
                    ("pick", "Pick from the last", "pick_count", "raids")):
                line = ttk.Frame(tab)
                line.pack(anchor="w", fill="x")
                b = ttk.Radiobutton(line, text=before, value=value, variable=v["calc"])
                b.pack(side="left")
                controls.append(b)
                if box in ("count", "pick_count"):
                    e = ttk.Entry(line, textvariable=v[box], width=4)
                    e.bind("<FocusIn>", lambda _, value=value: own.get() and v["calc"].set(value))
                elif box:
                    e = ttk.Menubutton(line, text=date_text(v[box].get()), width=11)

                    def chosen(date, e=e):
                        v["since"].set(date)
                        v["calc"].set("since")
                        e.configure(text=date_text(date))

                    def drop(_, e=e):
                        if own.get():
                            pick_date(e, v["since"].get(), chosen, px, face)
                        return "break"
                    for key in ("<Button-1>", "<space>", "<Return>", "<Down>"):
                        e.bind(key, drop)
                if box:
                    e.pack(side="left", padx=px(6), pady=px(2))
                    controls.append(e)
                    ttk.Label(line, text=after).pack(side="left")
                tip = {"pick": "Shows tick boxes in the list, so you choose which of them to average."}.get(value)
                if value == "perfect":
                    marked = [r.replace("The ", "") for r in ([raid] if raid else RAIDS) if cfg["perfect"].get(r)]
                    tip = f"Marked for {', '.join(marked)}." if marked else "None marked yet."
                    tip += " Right-click a log in the list to mark it."
                if tip:
                    ttk.Label(tab, style="Dim.TLabel", wraplength=px(530), text=tip).pack(anchor="w", padx=(px(22), 0))
            for key, text, tip in (
                    ("healthy", "Only healthy kills",
                     f"Up to 1 death per 10 players, and a Warcraft Logs speed of {HEALTHY_SPEED} or better."),
                    ("mine", "Only logs with me in", "Turn it off to use and list the whole guild's logs.")):
                b = ttk.Checkbutton(tab, text=text, variable=v[key])
                b.pack(anchor="w", pady=(px(10), 0))
                controls.append(b)
                ttk.Label(tab, style="Dim.TLabel", wraplength=px(530), text=tip).pack(anchor="w", padx=(px(22), 0))
            able()
            forms[raid] = v
        for name in (None, *RAIDS):
            form(name)
        book.select([None, *RAIDS].index(raid))
        try:
            dates = nerf_dates(load_nerfs())
        except UserError as err:
            dates = str(err)
        ttk.Label(times, style="Dim.TLabel", wraplength=px(560),
                  text=f"Logs from before a nerf are left out. Latest nerfs: "
                       f"{dates or 'none listed'}. To add one, edit nerfs.json in the planner's folder.").pack(
            anchor="w", pady=(px(10), 0))
        note = ttk.Label(page, foreground="#f0917f", wraplength=px(440))
        note.pack(anchor="w", pady=(px(8), 0))

        wrong = ("That isn't WoW Forever's AddOns folder. Choose the one called AddOns, inside _forever_ and then "
                 "Interface, or leave it blank to find it automatically.")

        def browse():
            from tkinter import filedialog
            box = entries["addons_dir"]
            start = addons_folder(box.get()) or found
            path = filedialog.askdirectory(parent=win, title="Choose WoW Forever's AddOns folder", mustexist=True,
                                           **({"initialdir": start} if start else {}))
            if not path:
                return
            folder = addons_folder(path)
            note.configure(text="" if folder else wrong)
            if folder:
                box.delete(0, "end")
                box.insert(0, folder)

        def save(_=None):
            new = {k: e.get().strip() for k, e in entries.items()}
            try:
                where = f
                if new["addons_dir"] == found:
                    new["addons_dir"] = ""         # keep finding it automatically
                if new["addons_dir"]:
                    new["addons_dir"] = addons_folder(new["addons_dir"])
                    if not new["addons_dir"]:
                        raise UserError(wrong)
                if new["guild_url"]:
                    parse_guild(new["guild_url"])
                where = times
                chosen = {}
                for raid, v in forms.items():
                    if not v["own"].get():
                        continue
                    opts = {key: v[key].get() for key in ("calc", "healthy", "mine")}
                    old = timing(cfg, raid)          # a box that isn't in use keeps what it had
                    opts.update({key: old[key] for key in ("count", "pick_count", "since")})
                    box = {"last": "count", "pick": "pick_count"}.get(opts["calc"])
                    if box:
                        if not re.fullmatch(r"[1-9]\d?", v[box].get().strip()):
                            raise UserError(f"{raid or 'All raids'}: the number of raids must be from 1 to 99.")
                        opts[box] = int(v[box].get())
                    if opts["calc"] == "since":
                        opts["since"] = v["since"].get()
                    chosen[raid] = opts
            except UserError as err:
                parts.select(where)              # so what's wrong is on screen
                return note.configure(text=str(err))
            write_json(CONFIG, {**load_config(), **new, "timing": chosen.pop(None), "raid_timing": chosen})
            win.destroy()
            update()
        row = ttk.Frame(page)
        row.pack(anchor="e", pady=(px(10), 0))
        ttk.Button(row, text="Cancel", command=win.destroy).pack(side="left", padx=px(8))
        ttk.Button(row, text="Save and update", style="Go.TButton", command=save).pack(side="left")
        win.bind("<Return>", save)
        win.bind("<Escape>", lambda e: win.destroy())
        win.grab_set()
        if not ready and not raid:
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
