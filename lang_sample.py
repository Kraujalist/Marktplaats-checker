"""Temporary: sample real ads to see how Marktplaats sellers state the language. Read-only, posts nothing."""
import csv, json, os, random, re, time
import requests
import xml.etree.ElementTree as ET
import bgg_market as bm, deals, watch

token, user = os.environ["BGG_TOKEN"], os.environ["BGG_USERNAME"]
s = requests.Session(); s.headers.update({"User-Agent": watch.USER_AGENT, "Accept": "application/json"})
mask = lambda t: re.sub(r"\S+@\S+", "<mail>", re.sub(r"\+?\d[\d \-]{6,}\d", "<nr>", t))

def levels_for(ids):
    out = {}
    for i in range(0, len(ids), 20):
        r = None
        for a in range(5):
            r = requests.get(bm.THING_URL, params={"id": ",".join(ids[i:i+20])}, timeout=90,
                             headers={"Authorization": f"Bearer {token}", "User-Agent": watch.USER_AGENT})
            if r.status_code == 200: break
            time.sleep(6 * (a + 1))
        for item in ET.fromstring(r.content).findall("item"):
            out[item.get("id")] = bm.language_level(item)
        time.sleep(5)
    return out

games = deals.load_games()
aliases, by_word = deals.build_index(games)
with deals.BGG_TOP_FILE.open(encoding="utf-8") as f:
    ranked = [{"id": r["id"], "name": r["name"], "rank": int(r["rank"])} for r in csv.DictReader(f)]
wish_all = watch.merge_games(watch.fetch_wishlist(user, token), watch.load_games_file())
by_key = {bm.key(g["name"]): g["id"] for g in ranked[::-1]}
for g in wish_all:
    g["id"] = g["id"] or by_key.get(bm.key(g["name"]))
print("wishlist without id:", [g["name"] for g in wish_all if not g["id"]])

rows = []   # (source, game name, id, ad)
# (a) newest ads, as the deal scanner sees them
newest = {}
for q in deals.SCAN_QUERIES:
    for page in range(6):
        ads = watch.search_marktplaats(q, s, limit=100, offset=page * 100, verbose=False)
        newest.update({a["id"]: a for a in ads}); time.sleep(2)
print("newest ads:", len(newest))
for a in newest.values():
    hit = deals.identify(a["title"], aliases, by_word)
    if hit and not deals.is_spinoff(a["title"], hit[1]) and not deals.extra_words(a["title"], hit[1]) and not deals.not_the_game(a["title"]):
        rows.append(("new", hit[0]["name"], hit[0]["id"], a))
# (b) wishlist games
for g in wish_all:
    try: ads = watch.search_marktplaats(g["query"], s, verbose=False)
    except Exception as e: print("  !", g["name"], e); continue
    for a in ads:
        if watch.title_matches(g["query"], a["title"]) and not watch.is_excluded(a["title"]):
            rows.append(("wish", g["name"], g["id"], a))
    time.sleep(2)
lv = levels_for(sorted({r[2] for r in rows if r[2]} | {g["id"] for g in games[:300]}))
# (c) games in the top 300 where the text matters
heavy = [g for g in games[:300] if lv.get(g["id"], 0) >= 3]
print("top-300 games by level:", [sum(1 for g in games[:300] if lv.get(g["id"]) == i) for i in range(6)])
random.Random(1).shuffle(heavy)
for g in heavy[:90]:
    text = deals.search_text(g["name"])
    try: ads = watch.search_marktplaats(text, s, verbose=False)
    except Exception as e: print("  !", text, e); continue
    for a in ads:
        if deals.title_has(text, a["title"]) and not watch.is_excluded(a["title"]) and not deals.not_the_game(a["title"]):
            rows.append(("heavy", g["name"], g["id"], a))
    time.sleep(2)
# raw data of one search, to look for a language attribute
raw = s.get(watch.MP_SEARCH_URL, params={"l1CategoryId": 1099, "l2CategoryId": 1233, "limit": 5, "query": "arkham horror"}, timeout=30).json()
for l in raw.get("listings", [])[:4]:
    print("RAW", json.dumps({k: l.get(k) for k in ("title", "attributes", "extendedAttributes", "traits", "verticals")}, ensure_ascii=False)[:900])
print("FACETS", json.dumps([{k: f.get(k) for k in ("key", "label", "type")} for f in raw.get("facets", [])], ensure_ascii=False)[:1500])

done, full_left = set(), 260
order = {"wish": 0, "heavy": 1, "new": 2}
rows.sort(key=lambda r: order[r[0]])
page_attr = 0
for src, name, gid, a in rows:
    if (a["id"], gid) in done: continue
    done.add((a["id"], gid))
    level = lv.get(gid, 0)
    full, how = "", ""
    if level not in (1, 2) and full_left > 0:
        full_left -= 1
        full, how = deals.full_description(a, s); time.sleep(1)
    print("S|" + json.dumps({"src": src, "game": name, "id": gid, "level": level, "price": a["price"], "type": a["price_type"],
        "title": a["title"], "short": mask(a["description"]), "full": mask(re.sub(r"\s+", " ", full))[:3000], "how": how}, ensure_ascii=False))
print("rows:", len(done), "pages read:", 260 - full_left)
