#!/usr/bin/env python3
"""TitouBet : récupère chaque matin les données du jour (lancé par GitHub Actions).

Usage : python3 scripts/fetch_feeds.py <dossier_de_sortie>   (ex. out/feeds/2026-11-30)

Écrit, sans jamais écrire ni afficher de clé :
  football-data/<code>.csv, football-data/fixtures.csv   CSV bruts de football-data.co.uk
  events.json            matchs du jour par compétition (The Odds API, appel gratuit)
  odds_h2h.csv           cotes 1N2 / vainqueur : Winamax + bookmakers de référence (The Odds API)
  odds/<sport_key>.json  réponses brutes de The Odds API (aucune clé dedans)
  espn_results.csv       scores d'hier et d'aujourd'hui (foot, NBA, rugby) via le tableau public ESPN
  nba_results.csv        résultats NBA des 10 derniers jours (Date,Visitor,VisitorPTS,Home,HomePTS, date US)
  meta.json              ce qui a marché ou échoué, crédits The Odds API utilisés
Seule la clé de lecture des cotes est utilisée, via la variable d'environnement ODDS_API_KEY (secret GitHub).
"""
import csv
import datetime as dt
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

PARIS = ZoneInfo("Europe/Paris")
ET = ZoneInfo("America/New_York")
UA = "Mozilla/5.0 (X11; Linux x86_64) TitouBet-feeds/1.0 (usage personnel)"
KEY = os.environ.get("ODDS_API_KEY", "").strip()
DAILY_CREDITS = int(os.environ.get("ODDS_DAILY_CREDITS", "15"))
FD_CODES = ["F1", "E0", "SP1", "I1", "D1", "P1", "T1", "G1"]
SOCCER_KEYS = ["soccer_france_ligue_one", "soccer_epl", "soccer_spain_la_liga", "soccer_italy_serie_a",
               "soccer_germany_bundesliga", "soccer_portugal_primeira_liga", "soccer_turkey_super_league",
               "soccer_greece_super_league", "soccer_saudi_arabia_pro_league", "soccer_uefa_champs_league",
               "soccer_uefa_europa_league", "soccer_uefa_europa_conference_league"]
# 10 bookmakers = 1 crédit : Winamax + des références pour le juste prix
BOOKS = "winamax_fr,pinnacle,betclic_fr,unibet_fr,parionssport_fr,marathonbet,onexbet,betsson,unibet_eu,williamhill"
ESPN = ["soccer/fra.1", "soccer/fra.coupe_de_france"]  # Ligue 1 + Coupe de France uniquement depuis le 15/12/2026
NBA_NAMES = {"LA Clippers": "Los Angeles Clippers"}

out = sys.argv[1]
os.makedirs(os.path.join(out, "football-data"), exist_ok=True)
os.makedirs(os.path.join(out, "odds"), exist_ok=True)
now = dt.datetime.now(PARIS)
today = dt.date.fromisoformat(os.environ.get("FEEDS_DATE") or now.date().isoformat())
meta = {"date": today.isoformat(), "generated_at": now.isoformat(timespec="seconds"), "ok": [], "errors": [],
        "odds_api": {"key_present": bool(KEY), "credits_used_today": 0, "calls": []}}


def clean(s):
    s = str(s)
    return s.replace(KEY, "***") if KEY else s


def get(url, timeout=45, tries=2, headers=None):
    """Renvoie (statut, octets, en-têtes). Ne lève jamais d'exception, n'affiche jamais l'URL complète."""
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers=dict({"User-Agent": UA, "Accept": "*/*"}, **(headers or {})))
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, r.read(), dict(r.headers)
        except urllib.error.HTTPError as e:
            body = e.read() if hasattr(e, "read") else b""
            if e.code in (429, 500, 502, 503, 504) and i + 1 < tries:
                time.sleep(5)
                continue
            return e.code, body, dict(e.headers or {})
        except Exception as e:  # réseau
            if i + 1 < tries:
                time.sleep(5)
                continue
            return 0, clean(e).encode(), {}
    return 0, b"", {}


def save(rel, data):
    p = os.path.join(out, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb" if isinstance(data, bytes) else "w", **({} if isinstance(data, bytes) else {"encoding": "utf-8"})) as f:
        f.write(data)


def err(src, msg):
    meta["errors"].append({"source": src, "error": clean(msg)[:300]})
    print(f"ÉCHEC {src} : {clean(msg)[:200]}")


# ---------- 1. football-data.co.uk ----------
season = f"{today.year % 100:02d}{(today.year + 1) % 100:02d}" if today.month >= 7 else f"{(today.year - 1) % 100:02d}{today.year % 100:02d}"
for code in FD_CODES:
    st, body, _ = get(f"https://www.football-data.co.uk/mmz4281/{season}/{code}.csv")
    if st == 200 and body.lstrip(b"\xef\xbb\xbf")[:3] == b"Div":
        save(f"football-data/{code}.csv", body)
        n = body.count(b"\n") - 1
        meta["ok"].append(f"football-data {code} ({n} matchs)")
    else:
        err(f"football-data {code}", f"HTTP {st}")
st, body, _ = get("https://www.football-data.co.uk/fixtures.csv")
if st == 200 and b"HomeTeam" in body[:400]:
    save("football-data/fixtures.csv", body)
    meta["ok"].append("football-data fixtures")
else:
    err("football-data fixtures", f"HTTP {st}")

# ---------- 2. The Odds API (Winamax) ----------
start_utc = dt.datetime.combine(today, dt.time(0, 0), PARIS).astimezone(dt.timezone.utc)
end_utc = dt.datetime.combine(today + dt.timedelta(days=1), dt.time(6, 0), PARIS).astimezone(dt.timezone.utc)
fmt = lambda d: d.strftime("%Y-%m-%dT%H:%M:%SZ")
prev_meta = os.path.join(out, "meta.json.prev")
used_before = 0
if os.path.exists(prev_meta):
    try:
        pm = json.load(open(prev_meta, encoding="utf-8"))
        if pm.get("date") == today.isoformat():
            used_before = int(pm.get("odds_api", {}).get("credits_used_today", 0))
    except Exception:
        pass
budget = max(0, DAILY_CREDITS - used_before)
meta["odds_api"]["credits_used_today"] = used_before
events_all, rows = {}, []


def odds_api(path, params):
    q = dict(params, apiKey=KEY)
    st, body, h = get(f"https://api.the-odds-api.com/v4/{path}?{urllib.parse.urlencode(q)}")
    low = {k.lower(): v for k, v in h.items()}
    return st, body, low


if os.environ.get("ODDS_ENABLED") != "1":
    meta["odds_api"]["disabled"] = True  # plus de cotes Winamax depuis le 15/12/2026 (Ligue 1 + Coupe de France, sans API)
elif not KEY:
    err("The Odds API", "secret ODDS_API_KEY absent : pas de cotes Winamax aujourd'hui")
else:
    st, body, h = odds_api("sports", {})
    if st != 200:
        err("The Odds API /sports", f"HTTP {st} {body[:120]!r}")
        active = []
    else:
        active = [s["key"] for s in json.loads(body) if s.get("active") and not s.get("has_outrights")]
        meta["odds_api"]["remaining_month"] = h.get("x-requests-remaining")
    wanted = [k for k in SOCCER_KEYS if k in active]  # NBA retirée du Top le 01/12/2026 : plus de crédits dépensés pour elle
    wanted += sorted(k for k in active if k.startswith("rugbyunion_"))
    wanted += sorted(k for k in active if k.startswith(("tennis_atp_", "tennis_wta_")))
    todo = []
    for k in wanted:  # liste des matchs du jour : gratuit
        st, body, h = odds_api(f"sports/{k}/events", {"commenceTimeFrom": fmt(start_utc), "commenceTimeTo": fmt(end_utc), "dateFormat": "iso"})
        if st != 200:
            err(f"The Odds API events {k}", f"HTTP {st}")
            continue
        ev = json.loads(body)
        if ev:
            events_all[k] = [{"id": e["id"], "commence_time": e["commence_time"], "home_team": e.get("home_team"), "away_team": e.get("away_team")} for e in ev]
            todo.append(k)
    for k in todo:  # cotes : 1 crédit par compétition
        if budget <= 0:
            err("The Odds API", f"plafond de {DAILY_CREDITS} crédits/jour atteint : {k} non récupéré")
            continue
        base = {"markets": "h2h", "oddsFormat": "decimal", "dateFormat": "iso",
                "commenceTimeFrom": fmt(start_utc), "commenceTimeTo": fmt(end_utc)}
        st, body, h = odds_api(f"sports/{k}/odds", dict(base, bookmakers=BOOKS))
        if st == 422:  # un bookmaker de la liste inconnu : repli sur la région eu + fr
            st, body, h = odds_api(f"sports/{k}/odds", dict(base, regions="eu,fr"))
        cost = int(h.get("x-requests-last", "1") or 1) if st == 200 else int(h.get("x-requests-last", "0") or 0)
        budget -= cost
        meta["odds_api"]["credits_used_today"] += cost
        meta["odds_api"]["remaining_month"] = h.get("x-requests-remaining", meta["odds_api"].get("remaining_month"))
        meta["odds_api"]["calls"].append({"sport_key": k, "status": st, "cost": cost})
        if st != 200:
            err(f"The Odds API odds {k}", f"HTTP {st} {body[:120]!r}")
            continue
        data = json.loads(body)
        save(f"odds/{k}.json", json.dumps(data, ensure_ascii=False, indent=0))
        n_wmx = 0
        for e in data:
            ct = dt.datetime.fromisoformat(e["commence_time"].replace("Z", "+00:00"))
            for b in e.get("bookmakers", []):
                for m in b.get("markets", []):
                    if m.get("key") != "h2h":
                        continue
                    n_wmx += b["key"] == "winamax_fr"
                    for o in m.get("outcomes", []):
                        rows.append([k, e["id"], fmt(ct), ct.astimezone(PARIS).strftime("%Y-%m-%d %H:%M"), e.get("home_team"),
                                     e.get("away_team"), b["key"], o.get("name"), o.get("price")])
        meta["ok"].append(f"The Odds API {k} ({len(data)} matchs, {n_wmx} avec Winamax)")
save("events.json", json.dumps(events_all, ensure_ascii=False, indent=1))
buf = io.StringIO()
w = csv.writer(buf)
w.writerow(["sport_key", "event_id", "commence_utc", "commence_paris", "home_team", "away_team", "bookmaker", "outcome", "price"])
w.writerows(rows)
save("odds_h2h.csv", buf.getvalue())

# ---------- 3. ESPN : scores d'hier et d'aujourd'hui, résultats NBA ----------
def espn(slug, d):
    st, body, _ = get(f"https://site.api.espn.com/apis/site/v2/sports/{slug}/scoreboard?dates={d:%Y%m%d}", timeout=30)
    if st != 200:
        return None
    try:
        return json.loads(body)
    except Exception:
        return None


res, nba = [], {}
today_et = dt.datetime.now(ET).date()
for slug in ESPN:
    days = [today_et - dt.timedelta(days=i) for i in range(10)] if slug == "basketball/nba" else [today_et - dt.timedelta(days=1), today_et]
    okd = 0
    for d in days:
        js = espn(slug, d)
        if js is None:
            continue
        okd += 1
        for ev in js.get("events", []):
            c = (ev.get("competitions") or [{}])[0]
            comp = c.get("competitors") or []
            if len(comp) != 2:
                continue
            h = next((x for x in comp if x.get("homeAway") == "home"), comp[0])
            a = next((x for x in comp if x is not h), comp[1])
            ty = ((c.get("status") or ev.get("status") or {}).get("type")) or {}
            name = lambda x: (x.get("team") or {}).get("displayName", "")
            rec = [slug, d.isoformat(), ev.get("date", ""), name(h), name(a), h.get("score", ""), a.get("score", ""),
                   ty.get("state", ""), ty.get("name", ""), ty.get("shortDetail", "")]
            res.append(rec)
            if slug == "basketball/nba" and ty.get("state") == "post" and ty.get("completed"):
                hn, an = NBA_NAMES.get(name(h), name(h)), NBA_NAMES.get(name(a), name(a))
                nba[(d.isoformat(), an, hn)] = [d.isoformat(), an, a.get("score", ""), hn, h.get("score", "")]
    if okd:
        meta["ok"].append(f"ESPN {slug}")
    else:
        err(f"ESPN {slug}", "aucune réponse")
buf = io.StringIO()
w = csv.writer(buf)
w.writerow(["espn", "date_us", "start_utc", "home", "away", "home_score", "away_score", "state", "status", "detail"])
w.writerows(res)
save("espn_results.csv", buf.getvalue())
buf = io.StringIO()
w = csv.writer(buf)
w.writerow(["Date", "Visitor", "VisitorPTS", "Home", "HomePTS"])
w.writerows(sorted(nba.values()))
save("nba_results.csv", buf.getvalue())

# ---------- 4. basketball-reference : plus utilisé (NBA retirée) ----------
months = set()
if False:
    months.add((today_et.replace(day=1) - dt.timedelta(days=1)).strftime("%B").lower())
season_nba = today_et.year + 1 if today_et.month >= 8 else today_et.year
for mo in sorted(months):
    st, body, _ = get(f"https://www.basketball-reference.com/leagues/NBA_{season_nba}_games-{mo}.html", timeout=30, tries=1)
    if st != 200:
        err(f"basketball-reference {mo}", f"HTTP {st} (ESPN utilisé à la place)")
        continue
    html = body.decode("utf-8", "replace")
    out_rows = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S):
        cell = lambda stat: re.sub(r"<[^>]+>", "", (re.search(rf'data-stat="{stat}"[^>]*>(.*?)</t[dh]>', tr, re.S) or [None, ""])[1]).strip()
        dg, vt, vp, ht, hp = cell("date_game"), cell("visitor_team_name"), cell("visitor_pts"), cell("home_team_name"), cell("home_pts")
        if not (dg and vt and vp and hp):
            continue
        try:
            d = dt.datetime.strptime(dg, "%a, %b %d, %Y").date().isoformat()
        except ValueError:
            continue
        out_rows.append([d, vt, vp, ht, hp])
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Date", "Visitor", "VisitorPTS", "Home", "HomePTS"])
    w.writerows(out_rows)
    save(f"nba_bref_{mo}.csv", buf.getvalue())
    meta["ok"].append(f"basketball-reference {mo} ({len(out_rows)} matchs)")

# ---------- 5. Ligue 1 : joueurs (Understat), classement et calendrier (ESPN) ----------
def understat(season):
    """Joueurs de Ligue 1 : buts, xG, minutes, matchs, postes, équipe. Deux formats possibles selon le site."""
    st, body, _ = get(f"https://understat.com/getLeagueData/Ligue_1/{season}", timeout=40,
                      headers={"X-Requested-With": "XMLHttpRequest", "Referer": f"https://understat.com/league/Ligue_1/{season}"})
    first = f"getLeagueData HTTP {st}, {len(body)} octets"
    save("debug_understat_getLeagueData.txt", body[:4000])
    if st == 200 and body[:1] in (b"{", b"["):
        try:
            js = json.loads(body)
            if js.get("players"):
                return js["players"], js.get("teams"), js.get("dates"), "getLeagueData"
        except Exception:
            pass
    st, body, _ = get(f"https://understat.com/league/Ligue_1/{season}", timeout=40)
    if st != 200:
        return None, None, None, f"{first} ; page HTTP {st}"
    html = body.decode("utf-8", "replace")
    out = {}
    for var in ("playersData", "teamsData", "datesData"):
        mm = re.search(var + r"\s*=\s*JSON\.parse\('(.*?)'\)", html, re.S)
        if mm:
            out[var] = json.loads(mm.group(1).encode().decode("unicode_escape"))
    return out.get("playersData"), out.get("teamsData"), out.get("datesData"), f"{first} ; page sans données" if not out else "page"


us_season = today.year if today.month >= 7 else today.year - 1
players, teams, dates, how = understat(us_season)
if players:
    save("understat_players.json", json.dumps(players, ensure_ascii=False))
    if teams:
        save("understat_teams.json", json.dumps(teams, ensure_ascii=False))
    if dates:
        save("understat_matches.json", json.dumps(dates, ensure_ascii=False))
    meta["ok"].append(f"Understat Ligue 1 {us_season} ({len(players)} joueurs, via {how})")
else:
    err("Understat", f"joueurs indisponibles ({how})")

st, body, _ = get("https://site.api.espn.com/apis/v2/sports/soccer/fra.1/standings", timeout=30)
if st == 200:
    save("espn_standings_fra1.json", body)
    meta["ok"].append("ESPN classement Ligue 1")
else:
    err("ESPN classement", f"HTTP {st}")

# calendrier : Ligue 1 (14 prochains jours) et Coupe de France (toutes les dates de la saison, pour le tableau)
for slug, horizon in (("soccer/fra.1", 21), ("soccer/fra.coupe_de_france", None)):
    js = espn(slug, today_et)
    cal = []
    try:
        for c in (js or {}).get("leagues", [{}])[0].get("calendar", []):
            cal.append(dt.date.fromisoformat(str(c if isinstance(c, str) else c.get("startDate", c.get("value", "")))[:10]))
    except Exception:
        pass
    if horizon:
        days = [today_et + dt.timedelta(days=i) for i in range(horizon)]
    else:
        days = sorted(set(d for d in cal if d >= today_et - dt.timedelta(days=200)))
    evs, fails = {}, 0
    for d in days:
        j = espn(slug, d)
        if j is None:
            fails += 1
            continue
        for e in j.get("events", []):
            evs[e["id"]] = e
    save(f"espn_season_{slug.split('/')[1]}.json", json.dumps({"calendar": [d.isoformat() for d in cal], "events": sorted(evs.values(), key=lambda e: e.get("date", ""))}, ensure_ascii=False))
    meta["ok"].append(f"ESPN calendrier {slug} ({len(evs)} matchs sur {len(days)} jours, {fails} échecs, {len(cal)} dates au calendrier)")

# ---------- 6. Joueurs de Ligue 1 : feuilles de match ESPN (buteurs, titulaires, remplacements, tirs) ----------
cache = os.path.join(os.path.dirname(os.path.dirname(out.rstrip("/"))), "cache", "espn_l1")
os.makedirs(cache, exist_ok=True)
js = espn("soccer/fra.1", today_et) or {}
cal = []
for c in js.get("leagues", [{}])[0].get("calendar", []):
    try:
        cal.append(dt.date.fromisoformat(str(c if isinstance(c, str) else c.get("startDate", ""))[:10]))
    except ValueError:
        pass
new = 0
for d in sorted(x for x in cal if x <= today_et):
    marker = os.path.join(cache, f"day-{d.isoformat()}.done")
    if os.path.exists(marker):
        continue
    j = espn("soccer/fra.1", d)
    if j is None:
        continue
    all_done = True
    for e in j.get("events", []):
        st_ = (((e.get("competitions") or [{}])[0].get("status") or {}).get("type") or {})
        if not st_.get("completed"):
            all_done = False
            continue
        fp = os.path.join(cache, f"{e['id']}.json")
        if os.path.exists(fp):
            continue
        st, body, _ = get(f"https://site.api.espn.com/apis/site/v2/sports/soccer/fra.1/summary?event={e['id']}", timeout=30)
        if st != 200:
            all_done = False
            continue
        sm = json.loads(body)
        comp = (sm.get("header", {}).get("competitions") or [{}])[0]
        slim = {"id": e["id"], "date": comp.get("date") or e.get("date"),
                "teams": [{"name": (c.get("team") or {}).get("displayName"), "homeAway": c.get("homeAway"), "score": c.get("score")} for c in comp.get("competitors", [])],
                "keyEvents": [{"type": (k.get("type") or {}).get("text"), "clock": (k.get("clock") or {}).get("displayValue"),
                               "team": (k.get("team") or {}).get("displayName"),
                               "players": [(p.get("athlete") or {}).get("displayName") for p in k.get("participants", [])],
                               "text": k.get("text", "")[:160]} for k in sm.get("keyEvents", [])],
                "rosters": [{"team": (r.get("team") or {}).get("displayName"),
                             "players": [{"name": (x.get("athlete") or {}).get("displayName"), "id": (x.get("athlete") or {}).get("id"),
                                          "pos": (x.get("position") or {}).get("abbreviation"), "starter": x.get("starter"),
                                          "subIn": x.get("subbedIn"), "subOut": x.get("subbedOut"),
                                          "stats": {t.get("name"): t.get("value") for t in x.get("stats", [])}}
                                         for x in r.get("roster", [])]} for r in sm.get("rosters", [])]}
        with open(fp, "w", encoding="utf-8") as f:
            json.dump(slim, f, ensure_ascii=False)
        new += 1
    if all_done:
        open(marker, "w").close()
n_cache = len([x for x in os.listdir(cache) if x.endswith(".json")])
meta["ok"].append(f"ESPN feuilles de match Ligue 1 : {n_cache} en cache (+{new})")

# ---------- 7. Coupe de France : page Wikipedia de l'édition (tirage, résultats, tableau) ----------
y0 = today.year if today.month >= 7 else today.year - 1
cdf_title = f"Coupe_de_France_de_football_{y0}-{y0 + 1}"
st, body, _ = get("https://fr.wikipedia.org/w/api.php?" + urllib.parse.urlencode(
    {"action": "parse", "page": cdf_title, "prop": "wikitext", "format": "json", "formatversion": "2"}), timeout=40)
try:
    wt = json.loads(body)["parse"]["wikitext"] if st == 200 else None
except Exception:
    wt = None
if wt:
    save("cdf_wikipedia.wikitext", wt)
    meta["ok"].append(f"Wikipedia {cdf_title} ({len(wt)} caractères)")
else:
    err("Wikipedia Coupe de France", f"HTTP {st}")

# Ligue 2 (pour les matchs de Coupe de France contre des clubs de L2)
st, body, _ = get(f"https://www.football-data.co.uk/mmz4281/{season}/F2.csv")
if st == 200 and body.lstrip(b"\xef\xbb\xbf")[:3] == b"Div":
    save("football-data/F2.csv", body)
    meta["ok"].append("football-data F2 (Ligue 2)")
else:
    err("football-data F2", f"HTTP {st}")

save("meta.json", json.dumps(meta, ensure_ascii=False, indent=1))
print(f"OK : {len(meta['ok'])} sources · échecs : {len(meta['errors'])} · crédits The Odds API utilisés aujourd'hui : {meta['odds_api']['credits_used_today']}")
for e in meta["errors"]:
    print(" -", e["source"], ":", e["error"][:160])
