"""Temporary: BGG player-count polls for the owned games in one public collection."""
import os, re, sys, time
import xml.etree.ElementTree as ET
import requests

API = "https://boardgamegeek.com/xmlapi2/thing"

auth = {"Authorization": "Bearer " + os.environ["BGG_TOKEN"]}
for attempt in range(8):
    r = requests.get("https://boardgamegeek.com/xmlapi2/collection",
                     params={"username": "GameInn", "own": 1, "excludesubtype": "boardgameexpansion"},
                     headers=auth, timeout=60)
    if r.status_code == 200:
        break
    time.sleep(10 * (attempt + 1))
else:
    sys.exit(f"collection request failed with status {r.status_code}")
root = ET.fromstring(r.content)
if root.tag != "items":
    sys.exit("BGG returned no collection: " + " ".join(root.itertext()).strip()[:200])
ids = list(dict.fromkeys(i.get("objectid") for i in root.findall("item")))
print("owned games:", len(ids))
items = []
for i in range(0, len(ids), 20):
    for attempt in range(5):
        r = requests.get(API, params={"id": ",".join(ids[i:i + 20]), "stats": 1}, headers=auth, timeout=60)
        if r.status_code == 200:
            items += ET.fromstring(r.content).findall("item")
            break
        time.sleep(10 * (attempt + 1))
    else:
        sys.exit(f"BGG API failed with status {r.status_code}")
    time.sleep(5)
print("games read:", len(items))

def val(item, path):
    node = item.find(path)
    return node.get("value") if node is not None else "?"

rows = []
for it in items:
    votes = {"Best": 0, "Recommended": 0, "Not Recommended": 0}
    for res in it.findall("poll[@name='suggested_numplayers']/results[@numplayers='3']/result"):
        votes[res.get("value")] = int(res.get("numvotes"))
    total = sum(votes.values())
    mech = [l.get("value") for l in it.findall("link[@type='boardgamemechanic']")]
    cats = [l.get("value") for l in it.findall("link[@type='boardgamecategory']")]
    conflict = [c for c in cats if c in ("Wargame", "Fighting", "Territory Building")]
    conflict += [m for m in mech if m.startswith(("Area Majority", "King of"))]
    rating = float(val(it, "statistics/ratings/average"))
    ok = round(100 * (votes["Best"] + votes["Recommended"]) / total) if total else 0
    if not conflict or total < 20 or ok < 70 or rating < 7.0:
        continue
    best = val(it, "poll-summary[@name='suggested_numplayers']/result[@name='bestwith']")
    rows.append((rating, it.find("name").get("value"), round(100 * votes["Best"] / total), ok, total, best,
                 float(val(it, "statistics/ratings/averageweight")), val(it, "playingtime"), "; ".join(conflict)))

print("conflict games that work at 3:", len(rows))
for r in sorted(rows, reverse=True):
    print("ROW|{1}|rating {0:.1f}|best3 {2}%|ok3 {3}% of {4}|{5}|weight {6:.1f}|{7} min|{8}".format(*r))
