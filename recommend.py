#!/usr/bin/env python3
"""
Board game recommender, based on your own BGG ratings.

How it works (plain statistics, no machine-learning model is trained):
  1. Read your rated games from BGG. The ones you rated 8+ are your favourites.
  2. Find BGG users who also rated your favourites 8+ ("people with your taste").
  3. Read their rated collections and measure how closely their ratings match yours
     on the games you both rated.
  4. For every game you haven't got (owned, rated, wishlist, ...), predict your rating from
     how much the most similar users liked it compared with their own average.
  5. Add game details (weight, playtime, BGG rank, mechanics) and a reason
     ("fans of Inis and Kemet loved this").

Writes recommendations.csv and recommendations.md, and posts the top 10 to Discord.

Environment variables:
    BGG_USERNAME, BGG_TOKEN   required
    DISCORD_WEBHOOK_URL       optional, for the top-10 digest
    FORCE=1                   run even if the last run was less than RUN_EVERY_DAYS ago
    DRY_RUN=1                 don't post to Discord or save state
"""

from __future__ import annotations

import csv
import json
import math
import os
import sys
import time
import xml.etree.ElementTree as ET
from collections import defaultdict
from datetime import date
from pathlib import Path

import requests

import watch  # Discord helpers

HERE = Path(__file__).parent
STATE_FILE = HERE / "recommend_state.json"
CSV_FILE = HERE / "recommendations.csv"
MD_FILE = HERE / "recommendations.md"
API = "https://boardgamegeek.com/xmlapi2"

# ------------------------------------------------------------------ settings
RUN_EVERY_DAYS = 30        # when triggered automatically, refresh monthly
LIKED_MIN = 8.0            # your ratings at or above this are "favourites"
MAX_SEEDS = 15             # favourites used to find similar users
COMMENT_PAGES = 3          # pages of 100 ratings read per favourite
MAX_NEIGHBOURS = 150       # similar users whose collections are read
MIN_COMMON = 4             # games a user must have rated in common with you
MIN_FANS = 5               # similar users who must have rated a game for it to count
SHRINK = 5                 # pulls predictions with few ratings towards your average
TOP_N = 40                 # games written to the output files
REQUEST_GAP = 2.5          # seconds between BGG requests (be polite)


# ------------------------------------------------------------------ BGG access

_session = requests.Session()
_last_request = [0.0]


def bgg_get(path: str, params: dict) -> ET.Element:
    """GET an XML API2 endpoint with polite spacing, retrying 202 (queued) and rate limits."""
    token = os.environ["BGG_TOKEN"]
    headers = {"Authorization": f"Bearer {token}", "User-Agent": watch.USER_AGENT}
    for attempt in range(10):
        wait = REQUEST_GAP - (time.time() - _last_request[0])
        if wait > 0:
            time.sleep(wait)
        _last_request[0] = time.time()
        try:
            r = _session.get(f"{API}/{path}", params=params, headers=headers, timeout=60)
        except requests.RequestException:
            time.sleep(5 * (attempt + 1))
            continue
        if r.status_code == 200:
            root = ET.fromstring(r.content)
            if root.tag == "errors" or root.find("error") is not None:
                msg = root.findtext(".//message") or "unknown error"
                raise RuntimeError(f"BGG error for {path} {params}: {msg}")
            return root
        if r.status_code in (202, 429, 500, 502, 503, 504):
            time.sleep(min(60, 4 * (attempt + 1)))
            continue
        r.raise_for_status()
    raise RuntimeError(f"BGG kept refusing {path} {params}")


def fetch_collection(username: str, rated_only: bool) -> dict[str, dict]:
    """objectid -> {name, rating, status flags} (board games only, no expansions)."""
    params = {"username": username, "stats": 1, "excludesubtype": "boardgameexpansion"}
    if rated_only:
        params["rated"] = 1
    root = bgg_get("collection", params)
    games = {}
    for item in root.findall("item"):
        rating_el = item.find("stats/rating")
        raw = rating_el.get("value") if rating_el is not None else "N/A"
        try:
            rating = float(raw)
        except (TypeError, ValueError):
            rating = None
        status = item.find("status")
        games[item.get("objectid")] = {
            "name": item.findtext("name") or "",
            "rating": rating,
            "status": dict(status.attrib) if status is not None else {},
        }
    return games


def fetch_fans(game_id: str, pages: int) -> dict[str, float]:
    """username -> rating for the highest ratings of a game.
    BGG lists ratings lowest first, so read the last `pages` pages."""
    def read(page):
        root = bgg_get("thing", {"id": game_id, "ratingcomments": 1, "page": page, "pagesize": 100})
        box = root.find(".//comments")
        total = int(box.get("totalitems", 0)) if box is not None else 0
        out = {}
        for c in root.findall(".//comments/comment"):
            try:
                out[c.get("username")] = float(c.get("rating"))
            except (TypeError, ValueError):
                pass
        return out, total

    first, total = read(1)
    last = max(1, math.ceil(total / 100))
    fans = dict(first) if last <= pages else {}
    for page in range(last, max(1, last - pages + 1) - 1, -1):
        if page == 1:
            fans.update(first)
            continue
        got, _ = read(page)
        fans.update(got)
    return fans


def fetch_details(ids: list[str]) -> dict[str, dict]:
    details = {}
    for i in range(0, len(ids), 20):
        root = bgg_get("thing", {"id": ",".join(ids[i : i + 20]), "stats": 1})
        for item in root.findall("item"):
            def val(tag):
                el = item.find(tag)
                return el.get("value") if el is not None else None
            name = next((n.get("value") for n in item.findall("name") if n.get("type") == "primary"), "")
            rank = next(
                (r.get("value") for r in item.findall("statistics/ratings/ranks/rank") if r.get("name") == "boardgame"),
                None,
            )
            details[item.get("id")] = {
                "name": name,
                "year": val("yearpublished") or "",
                "minplayers": val("minplayers") or "",
                "maxplayers": val("maxplayers") or "",
                "playtime": val("playingtime") or "",
                "weight": float(val("statistics/ratings/averageweight") or 0),
                "average": float(val("statistics/ratings/average") or 0),
                "bgg_rank": rank if rank and rank.isdigit() else "",
                "mechanics": [l.get("value") for l in item.findall("link") if l.get("type") == "boardgamemechanic"],
                "categories": [l.get("value") for l in item.findall("link") if l.get("type") == "boardgamecategory"],
            }
    return details


# ------------------------------------------------------------------ scoring (plain statistics)

def mean(xs) -> float:
    xs = list(xs)
    return sum(xs) / len(xs) if xs else 0.0


def similarity(mine: dict[str, float], theirs: dict[str, float]) -> tuple[float, int]:
    """Cosine similarity of mean-centred ratings on games both rated, damped when overlap is small."""
    common = [g for g in mine if g in theirs]
    if len(common) < MIN_COMMON:
        return 0.0, len(common)
    mu_a, mu_b = mean(mine.values()), mean(theirs.values())
    a = [mine[g] - mu_a for g in common]
    b = [theirs[g] - mu_b for g in common]
    num = sum(x * y for x, y in zip(a, b))
    den = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    if den == 0:
        return 0.0, len(common)
    return (num / den) * min(len(common), 10) / 10, len(common)


def predict(mine: dict[str, float], neighbours: dict[str, dict], exclude: set[str]) -> list[dict]:
    """Predicted rating for every game the neighbours rated that you don't have."""
    my_mean = mean(mine.values())
    num, den, fans = defaultdict(float), defaultdict(float), defaultdict(list)
    for user, nb in neighbours.items():
        sim, ratings, mu = nb["sim"], nb["ratings"], nb["mean"]
        for g, r in ratings.items():
            if g in exclude:
                continue
            num[g] += sim * (r - mu)
            den[g] += sim
            fans[g].append(user)
    out = []
    for g in num:
        n = len(fans[g])
        if n < MIN_FANS or den[g] <= 0:
            continue
        deviation = num[g] / den[g]
        score = my_mean + deviation * n / (n + SHRINK)
        if score > my_mean:  # only games you'd probably like more than your average game
            out.append({"id": g, "score": score, "n": n, "fans": fans[g]})
    out.sort(key=lambda x: -x["score"])
    return out


def reasons(game_id: str, fans: list[str], neighbours: dict, favourites: dict[str, str]) -> list[str]:
    """Your favourites most often also loved (8+) by the users who loved this game."""
    counts = defaultdict(int)
    for u in fans:
        r = neighbours[u]["ratings"]
        if r.get(game_id, 0) >= LIKED_MIN:
            for fav in favourites:
                if r.get(fav, 0) >= LIKED_MIN:
                    counts[fav] += 1
    best = sorted(counts, key=lambda f: -counts[f])[:2]
    return [favourites[f] for f in best]


# ------------------------------------------------------------------ output

def write_outputs(rows: list[dict]) -> None:
    fields = ["rank", "name", "year", "predicted", "fans", "bgg_rank", "weight", "playtime",
              "players", "because_you_liked", "mechanics", "bgg_url"]
    with CSV_FILE.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for r in rows:
            w.writerow({k: r[k] for k in fields})
    lines = [
        f"# Board game recommendations for you ({date.today().isoformat()})",
        "",
        "Predicted rating = what you'd probably rate it, from users whose ratings match yours.",
        "",
        "| # | Game | Predicted | BGG # | Weight | Time | Players | Because you liked |",
        "|---|------|-----------|-------|--------|------|---------|-------------------|",
    ]
    for r in rows:
        lines.append(
            f"| {r['rank']} | [{r['name']}]({r['bgg_url']}) ({r['year']}) | {r['predicted']} | "
            f"{r['bgg_rank'] or '-'} | {r['weight']} | {r['playtime']} min | {r['players']} | "
            f"{r['because_you_liked']} |"
        )
    MD_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")


def post_digest(webhook: str, rows: list[dict]) -> None:
    lines = []
    for r in rows[:10]:
        why = f" · fans of {r['because_you_liked']}" if r["because_you_liked"] else ""
        lines.append(
            f"**{r['rank']}. [{r['name']}]({r['bgg_url']})** ({r['year']}) · predicted {r['predicted']}/10 · "
            f"weight {r['weight']} · {r['playtime']} min{why}"
        )
    embed = {
        "title": "🎯 Board games you'd probably love",
        "description": "\n".join(lines),
        "color": watch.COLOR_GREAT,
        "footer": {"text": "Full list: recommendations.md in your repo"},
    }
    watch.send_discord(webhook, {"embeds": [embed]})


# ------------------------------------------------------------------ main

def main() -> int:
    username = os.environ.get("BGG_USERNAME")
    if not username or not os.environ.get("BGG_TOKEN"):
        print("Set BGG_USERNAME and BGG_TOKEN.", file=sys.stderr)
        return 2
    dry_run = os.environ.get("DRY_RUN") == "1"
    state = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}
    if os.environ.get("FORCE") != "1" and state.get("last_run"):
        days = (date.today() - date.fromisoformat(state["last_run"])).days
        if days < RUN_EVERY_DAYS:
            print(f"Last run {days} days ago; next refresh in {RUN_EVERY_DAYS - days} days.")
            return 0

    # 1. Your ratings and everything you already have.
    collection = fetch_collection(username, rated_only=False)
    mine = {g: v["rating"] for g, v in collection.items() if v["rating"] is not None}
    exclude = set(collection)
    favourites = dict(
        sorted(
            ((g, collection[g]["name"]) for g, r in mine.items() if r >= LIKED_MIN),
            key=lambda x: -mine[x[0]],
        )[:MAX_SEEDS]
    )
    print(f"You rated {len(mine)} games (average {mean(mine.values()):.1f}); "
          f"{len(favourites)} favourites: {', '.join(favourites.values())}")
    if len(mine) < MIN_COMMON + 1 or not favourites:
        print("Not enough rated games to work with.", file=sys.stderr)
        return 1

    # 2. Users who also loved your favourites.
    votes = defaultdict(float)
    for g, name in favourites.items():
        fans = fetch_fans(g, COMMENT_PAGES)
        loved = [u for u, r in fans.items() if r >= LIKED_MIN and u.lower() != username.lower()]
        for u in loved:
            votes[u] += 1
        print(f"  {name}: {len(fans)} ratings read, {len(loved)} users rated it {LIKED_MIN:.0f}+")
    candidates = sorted(votes, key=lambda u: -votes[u])[:MAX_NEIGHBOURS]
    print(f"{len(votes)} users share at least one favourite; reading the top {len(candidates)} collections.")

    # 3. Their collections and how well their taste matches yours.
    neighbours = {}
    for i, u in enumerate(candidates, 1):
        try:
            coll = fetch_collection(u, rated_only=True)
        except (RuntimeError, requests.RequestException, ET.ParseError) as e:
            print(f"  ! {u}: {e}")
            continue
        ratings = {g: v["rating"] for g, v in coll.items() if v["rating"] is not None}
        sim, common = similarity(mine, ratings)
        if sim > 0:
            neighbours[u] = {"sim": sim, "ratings": ratings, "mean": mean(ratings.values()), "common": common}
        if i % 25 == 0:
            print(f"  read {i}/{len(candidates)} collections, {len(neighbours)} with similar taste so far")
    print(f"{len(neighbours)} users with similar taste.")
    if not neighbours:
        print("No similar users found.", file=sys.stderr)
        return 1

    # 4. Predict, then 5. add details and reasons.
    preds = predict(mine, neighbours, exclude)[: TOP_N + 10]
    details = fetch_details([p["id"] for p in preds])
    rows = []
    for p in preds:
        d = details.get(p["id"])
        if not d:
            continue
        rows.append({
            "rank": len(rows) + 1,
            "name": d["name"],
            "year": d["year"],
            "predicted": f"{p['score']:.1f}",
            "fans": p["n"],
            "bgg_rank": d["bgg_rank"],
            "weight": f"{d['weight']:.1f}",
            "playtime": d["playtime"],
            "players": f"{d['minplayers']}-{d['maxplayers']}",
            "because_you_liked": " & ".join(reasons(p["id"], p["fans"], neighbours, favourites)),
            "mechanics": ", ".join(d["mechanics"][:4]),
            "bgg_url": f"https://boardgamegeek.com/boardgame/{p['id']}",
            "id": p["id"],
        })
        if len(rows) == TOP_N:
            break

    for r in rows[:15]:
        print(f"  {r['rank']:>2}. {r['name']} ({r['year']}) predicted {r['predicted']} "
              f"[{r['fans']} fans, weight {r['weight']}] because: {r['because_you_liked']}")
    write_outputs(rows)

    if not dry_run:
        webhook = os.environ.get("DISCORD_WEBHOOK_URL")
        if webhook and rows:
            post_digest(webhook, rows)
        STATE_FILE.write_text(json.dumps({"last_run": date.today().isoformat()}) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
