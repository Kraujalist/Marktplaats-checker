"""Temporary: sample real ads to see how Marktplaats sellers state the language. Read-only, posts nothing.
Light on purpose: about as many requests as one normal check, 4 s apart, and it stops at the first refusal."""
import csv, json, os, re, sys, time
import requests
import xml.etree.ElementTree as ET
import bgg_market as bm, deals, watch

token, user = os.environ["BGG_TOKEN"], os.environ["BGG_USERNAME"]
s = requests.Session(); s.headers.update({"User-Agent": watch.USER_AGENT, "Accept": "application/json"})
mask = lambda t: re.sub(r"\S+@\S+", "<mail>", re.sub(r"\+?\d[\d \-]{6,}\d", "<nr>", t))
asked = 0

def search(q, **kw):
    global asked
    asked += 1
    try:
        ads = watch.search_marktplaats(q, s, verbose=False, **kw)
    except requests.HTTPError as e:
        print(f"REFUSED after {asked} requests: {e.response.status_code}; stopping"); sys.exit(0)
    time.sleep(4)
    return ads

games = deals.load_games()
aliases, by_word = deals.build_index(games)
with deals.BGG_TOP_FILE.open(encoding="utf-8") as f:
    ranked = [{"id": r["id"], "name": r["name"], "rank": int(r["rank"])} for r in csv.DictReader(f)]
wish = bm.wishlist_games(watch.fetch_wishlist(user, token), watch.load_games_file(), ranked)
HEAVY = ["Arkham Horror", "Pandemic Legacy", "Gloomhaven", "Dune: Imperium", "Everdell", "Mansions of Madness", "Descent",
         "Eldritch Horror", "Robinson Crusoe", "Dominion", "Agricola", "Root", "Villainous", "Scythe", "Viticulture", "Codenames"]
info = {}
ids = sorted({g["id"] for g in wish} | {g["id"] for g in games[:300]})
for i in range(0, len(ids), 20):
    for a in range(5):
        r = requests.get(bm.THING_URL, params={"id": ",".join(ids[i:i+20]), "versions": 1}, timeout=90,
                         headers={"Authorization": f"Bearer {token}", "User-Agent": watch.USER_AGENT})
        if r.status_code == 200: break
        time.sleep(6 * (a + 1))
    for item in ET.fromstring(r.content).findall("item"):
        langs = {l.get("value") for l in item.findall("versions/item/link[@type='language']")}
        nl = [v.find("canonicalname").get("value") for v in item.findall("versions/item")
              if any(l.get("value") == "Dutch" for l in v.findall("link[@type='language']")) and v.find("canonicalname") is not None]
        info[item.get("id")] = {"name": item.find("name").get("value"), "level": bm.language_level(item),
                                "langs": sorted(langs), "nl": sorted(set(nl))[:4]}
    time.sleep(5)
print("INFO|" + json.dumps(info, ensure_ascii=False))
print("wish levels:", {g["name"]: info.get(g["id"], {}).get("level") for g in wish})

shown = set()
def show(src, a, name="", gid=""):
    if a["id"] in shown: return
    shown.add(a["id"])
    print("S|" + json.dumps({"src": src, "game": name, "id": gid, "level": info.get(gid, {}).get("level"), "price": a["price"],
        "type": a["price_type"], "title": a["title"], "short": mask(a["description"]), "ad": a["id"]}, ensure_ascii=False))

pages = []
for g in [g for g in wish if info.get(g["id"], {}).get("level", 0) not in (1, 2)]:
    for a in search(g["name"].split(":")[0]):
        if watch.title_matches(g["name"].split(":")[0], a["title"]) and not watch.is_excluded(a["title"]):
            show("wish", a, g["name"], g["id"]); pages.append(a)
for name in HEAVY:
    for a in search(name):
        if watch.title_matches(name, a["title"]) and not watch.is_excluded(a["title"]):
            show("heavy", a, name); pages.append(a)
for q in deals.SCAN_QUERIES:
    for page in range(3):
        for a in search(q, limit=100, offset=page * 100):
            hit = deals.identify(a["title"], aliases, by_word)
            show("new", a, hit[0]["name"] if hit else "", hit[0]["id"] if hit else "")
# Full text of some ads that were cut off, spread over the games
cut = [a for a in pages if len(a["description"]) >= 180]
for a in cut[:: max(1, len(cut) // 22)][:22]:
    asked += 1
    full, how = deals.full_description(a, s)
    print("F|" + json.dumps({"title": a["title"], "short": mask(a["description"]), "how": how,
                             "full": mask(re.sub(r"\s+", " ", full))[:4000]}, ensure_ascii=False))
    time.sleep(4)
print("requests to Marktplaats:", asked, "ads:", len(shown))
