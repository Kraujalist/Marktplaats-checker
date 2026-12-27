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
    best = val(it, "poll-summary[@name='suggested_numplayers']/result[@name='bestwith']")
    nums = best.split("with", 1)[-1].split("player")[0]
    listed = set()
    for lo, hi in re.findall(r"(\d+)(?:\s*[\u2013-]\s*(\d+))?", nums):
        listed.update(range(int(lo), int(hi or lo) + 1))
    if 3 not in listed:
        continue
    votes = {"Best": 0, "Recommended": 0, "Not Recommended": 0}
    for res in it.findall("poll[@name='suggested_numplayers']/results[@numplayers='3']/result"):
        votes[res.get("value")] = int(res.get("numvotes"))
    total = sum(votes.values()) or 1
    mech = [l.get("value") for l in it.findall("link[@type='boardgamemechanic']")]
    tags = [m for m in mech if m.startswith(("Area", "Take That", "Variable Player", "Negotiation", "King of"))]
    rows.append((float(val(it, "statistics/ratings/average")), it.find("name").get("value"), it.get("id"),
                 round(100 * votes["Best"] / total), total, best,
                 float(val(it, "statistics/ratings/averageweight")), val(it, "playingtime"), "; ".join(tags)))

print("best at 3:", len(rows))
for r in sorted(rows, reverse=True):
    print("ROW|{1}|id {2}|rating {0:.1f}|best3 {3}% of {4}|{5}|weight {6:.1f}|{7} min|{8}".format(*r))
