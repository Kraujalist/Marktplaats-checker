#!/usr/bin/env python3
"""
BGG wishlist -> Marktplaats price watcher -> Discord.

Reads your BoardGameGeek wishlist, searches Marktplaats for each game,
and posts new listings at or under your max price to a Discord webhook.

Set your max price per game in the BGG wishlist comment (or regular comment):
    max: 25
Optionally override the search text:
    max: 25 | q: splendor duel
Games without a "max:" use DEFAULT_MAX_PRICE (EUR 15).

Extra games (or all games, if you have no BGG token yet) can go in games.txt,
one per line, optionally with a max price:
    Splendor Duel, 20
    Lost Cities
Lines starting with # are ignored. games.txt entries override BGG for the same name.

Environment variables:
    BGG_USERNAME         your BGG username (optional if games.txt is used)
    BGG_TOKEN            BGG XML API token (optional if games.txt is used)
    DISCORD_WEBHOOK_URL  Discord channel webhook URL (required unless DRY_RUN=1)
    DRY_RUN=1            print matches instead of posting to Discord
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import unicodedata
import xml.etree.ElementTree as ET
from urllib.parse import urlencode
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
import statistics
from pathlib import Path

import requests

BGG_COLLECTION_URL = "https://boardgamegeek.com/xmlapi2/collection"
MP_SEARCH_URL = "https://www.marktplaats.nl/lrp/api/search"
MP_BASE = "https://www.marktplaats.nl"
SEEN_FILE = Path(__file__).with_name("seen.json")
GAMES_FILE = Path(__file__).with_name("games.txt")

# Marktplaats category: Hobby en Vrije tijd (1099) > Gezelschapsspellen | Bordspellen (1233).
L1_CATEGORY_ID = 1099
L2_CATEGORY_ID = 1233
# The search parameter above is not a strict filter: Marktplaats mixes in listings from other
# categories. Each listing's own categoryId uses finer-grained numbers, so keep only these:
# 2743 = board/card games, 2744 = board/dice games (seen in real results, Nov 2026).
ALLOWED_CATEGORY_IDS = {1233, 2743, 2744}

# Listings whose title contains any of these (anywhere, case-insensitive) are skipped.
# Substring match, so "puzzel" also catches "legpuzzel" and "puzzels".
EXCLUDE_WORDS = [
    "puzzel", "puzzle", "jigsaw", "insert",
    "hot wheels", "hotwheels", "matchbox", "buggy",  # Dune Buggy toy cars
    "volkswagen", "miniatuur",  # model VW buses matching "Bus"
]

# On runs with nothing new, only the evening run posts "No new deals" (a daily sign of life).
# Set to False to never post when there's nothing new.
SEND_EMPTY_SUMMARY = True
EMPTY_SUMMARY_FROM_HOUR = 20  # Amsterdam time; the 21:00 run

# Card colours by how good the deal is.
# Once a day (with the evening run): links to Vinted searches for the wishlist games.
# Only links are posted; the script never contacts Vinted (its terms forbid bots and scraping).
VINTED_LINKS = True
VINTED_CATALOG_URL = "https://www.vinted.nl/catalog"
VINTED_BOARD_GAMES = 4881   # Vinted's "Board games" category
COLOR_VINTED = 0x09B1BA     # Vinted teal

COLOR_GREAT = 0x2ECC71  # green
COLOR_GOOD = 0xF1C40F   # yellow
COLOR_OK = 0x95A5A6     # grey
USER_AGENT = "Mozilla/5.0 (compatible; bgg-marktplaats-watch/1.0; personal use)"

# Max price (EUR) for wishlist games without a "max:" comment. Set to None to skip those games.
DEFAULT_MAX_PRICE: float | None = 15.0

# Price types that carry a usable asking price.
PRICED_TYPES = {"FIXED", "MIN_BID", "FAST_BID", "BID_FROM"}

MAX_RE = re.compile(r"max\s*[:=]\s*€?\s*(\d+(?:[.,]\d{1,2})?)", re.I)
QUERY_RE = re.compile(r"q\s*[:=]\s*([^|\n]+)", re.I)
STOPWORDS = {"the", "of", "a", "an", "and", "for", "to", "in", "de", "het", "een", "en", "edition", "editie"}


# ---------------------------------------------------------------- helpers

def normalize(text: str) -> str:
    text = re.sub(r"['\u2019`]", "", text)  # King's -> Kings
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9 ]+", " ", text.lower()).strip()


def key_words(name: str) -> list[str]:
    words = [w for w in normalize(name).split() if w not in STOPWORDS]
    return words or normalize(name).split()


def is_excluded(listing_title: str) -> bool:
    title = normalize(listing_title)
    return any(w in title for w in EXCLUDE_WORDS)


def title_matches(game_query: str, listing_title: str) -> bool:
    """All significant words of the game name must appear in the listing title."""
    title_words = set(normalize(listing_title).split())
    return all(w in title_words for w in key_words(game_query))


def parse_comment(comment: str) -> tuple[float | None, str | None]:
    m = MAX_RE.search(comment or "")
    max_price = float(m.group(1).replace(",", ".")) if m else None
    q = QUERY_RE.search(comment or "")
    query = q.group(1).strip() if q else None
    return max_price, query


def load_seen() -> set[str]:
    if SEEN_FILE.exists():
        try:
            return set(json.loads(SEEN_FILE.read_text()))
        except (json.JSONDecodeError, TypeError):
            pass
    return set()


def save_seen(seen: set[str]) -> None:
    SEEN_FILE.write_text(json.dumps(sorted(seen), indent=0))


# ---------------------------------------------------------------- BGG

def fetch_wishlist(username: str, token: str) -> list[dict]:
    params = {"username": username, "wishlist": 1}
    headers = {"Authorization": f"Bearer {token}", "User-Agent": USER_AGENT}
    # BGG answers 202 while it builds the collection; retry until 200.
    for attempt in range(8):
        r = requests.get(BGG_COLLECTION_URL, params=params, headers=headers, timeout=30)
        if r.status_code == 200:
            break
        if r.status_code in (202, 429, 500, 503):
            time.sleep(5 * (attempt + 1))
            continue
        r.raise_for_status()
    else:
        raise RuntimeError("BGG kept returning 202/errors; try again later.")

    root = ET.fromstring(r.content)
    if root.tag == "errors":
        msg = root.findtext(".//message") or "unknown error"
        raise RuntimeError(f"BGG error: {msg}")

    games = []
    for item in root.findall("item"):
        name = item.findtext("name") or ""
        comment = " ".join(
            filter(None, [item.findtext("wishlistcomment"), item.findtext("comment")])
        )
        max_price, query = parse_comment(comment)
        if max_price is None:
            max_price = DEFAULT_MAX_PRICE
        games.append(
            {
                "id": item.get("objectid"),
                "name": name,
                "max_price": max_price,
                "query": query or name,
            }
        )
    return games


def load_games_file(path: Path = GAMES_FILE) -> list[dict]:
    if not path.exists():
        return []
    games = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        m = re.fullmatch(r"(.+?)\s*,\s*€?\s*(\d+(?:[.,]\d{1,2})?)", line)
        if m:
            name, max_price = m.group(1), float(m.group(2).replace(",", "."))
        else:
            name, max_price = line, DEFAULT_MAX_PRICE
        name = name.strip()
        games.append({"id": None, "name": name, "max_price": max_price, "query": name})
    return games


def merge_games(bgg: list[dict], extra: list[dict]) -> list[dict]:
    """games.txt entries override BGG entries with the same (normalized) name."""
    merged = {normalize(g["name"]): g for g in bgg}
    for g in extra:
        merged[normalize(g["name"])] = g
    return list(merged.values())


# ---------------------------------------------------------------- Marktplaats

def search_marktplaats(
    query: str,
    session: requests.Session,
    limit: int = 50,
    offset: int = 0,
    verbose: bool = True,
) -> list[dict]:
    """Search the board game categories. An empty query lists the newest listings."""
    params = {
        "l1CategoryId": L1_CATEGORY_ID,
        "l2CategoryId": L2_CATEGORY_ID,
        "limit": limit,
        "offset": offset,
        "sortBy": "SORT_INDEX",
        "sortOrder": "DECREASING",
    }
    if query:
        params["query"] = query
    r = session.get(MP_SEARCH_URL, params=params, timeout=30)
    r.raise_for_status()
    data = r.json()
    results = []
    for lst in data.get("listings", []):
        cat = lst.get("categoryId")
        if cat is not None and int(cat) not in ALLOWED_CATEGORY_IDS:
            # Marktplaats mixes in (promoted) listings from other categories; drop them.
            if verbose:
                print(f"    skip other category {cat}: {(lst.get('title') or '')[:60]}")
            continue
        price_info = lst.get("priceInfo") or {}
        cents = price_info.get("priceCents") or 0
        ptype = price_info.get("priceType") or ""
        if ptype == "FREE":
            price = 0.0
        elif ptype in PRICED_TYPES and cents > 0:
            price = cents / 100
        else:
            continue  # "zie omschrijving", "ruilen", etc.
        vip = lst.get("vipUrl") or ""
        results.append(
            {
                "id": str(lst.get("itemId")),
                "title": lst.get("title") or "",
                "price": price,
                "price_type": ptype,
                "url": vip if vip.startswith("http") else MP_BASE + vip,
                "city": (lst.get("location") or {}).get("cityName") or "",
                "date": lst.get("date") or "",
                "category": cat,
                # Paid "dagtopper"/"topadvertentie" ads are bumped back to the top every day.
                "promoted": (lst.get("priorityProduct") or "NONE") != "NONE",
                # categorySpecificDescription is often ~50 characters longer than description.
                "description": max(
                    [lst.get("description") or "", lst.get("categorySpecificDescription") or ""], key=len
                ).rstrip(".").rstrip(),
                "image": ((lst.get("pictures") or [{}])[0] or {}).get("largeUrl")
                or ((lst.get("pictures") or [{}])[0] or {}).get("mediumUrl")
                or (lst.get("imageUrls") or [None])[0],
            }
        )
    return results


# ---------------------------------------------------------------- Discord

def amsterdam_hour() -> int:
    return datetime.now(ZoneInfo("Europe/Amsterdam")).hour


def amsterdam_date() -> str:
    return datetime.now(ZoneInfo("Europe/Amsterdam")).date().isoformat()


def format_listing_date(raw: str) -> str:
    """Marktplaats gives either an ISO timestamp or a display string like 'Vandaag'."""
    if not raw:
        return ""
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return f"<t:{int(dt.timestamp())}:R>"  # Discord renders e.g. "3 hours ago"
    except ValueError:
        return raw


def discord_mention() -> str:
    """Ping a specific user if DISCORD_USER_ID is set, otherwise @everyone."""
    uid = (os.environ.get("DISCORD_USER_ID") or "").strip()
    return f"<@{uid}>" if uid else "@everyone"


def send_discord(webhook: str, payload: dict) -> None:
    payload = {
        "username": "Marktplaats Watch",
        "allowed_mentions": {"parse": ["everyone", "users"]},
        **payload,
    }
    r = requests.post(webhook, json=payload, timeout=30)
    if r.status_code == 429:
        time.sleep(float(r.json().get("retry_after", 2)))
        r = requests.post(webhook, json=payload, timeout=30)
    r.raise_for_status()
    time.sleep(1)


def vinted_url(query: str, max_price: float) -> str:
    params = {"search_text": query, "catalog[]": VINTED_BOARD_GAMES,
              "price_to": f"{max_price:g}", "currency": "EUR"}
    return f"{VINTED_CATALOG_URL}?{urlencode(params)}"


def vinted_links(games: list[dict]) -> list[str]:
    """One link per game; the same game from BGG and games.txt counts once (highest max)."""
    best: dict[frozenset, dict] = {}
    for g in games:
        key = frozenset(key_words(g["query"])) or frozenset([normalize(g["name"])])
        if key not in best or g["max_price"] > best[key]["max_price"]:
            best[key] = g
    out = []
    for g in sorted(best.values(), key=lambda g: normalize(g["name"])):
        name = g["name"].replace("[", "(").replace("]", ")")
        out.append(f"[{name} ≤ €{g['max_price']:.0f}]({vinted_url(g['query'], g['max_price'])})")
    return out


def post_vinted_links(webhook: str, links: list[str]) -> None:
    """Discord allows 4096 characters per embed and 10 embeds (6000 characters) per message."""
    embeds, lines, size = [], [], 0
    for link in links:
        if size + len(link) + 1 > 3900:
            embeds.append(lines)
            lines, size = [], 0
        lines.append(link)
        size += len(link) + 1
    if lines:
        embeds.append(lines)
    for i, chunk in enumerate(embeds):
        embed = {"description": "\n".join(chunk), "color": COLOR_VINTED}
        if i == 0:
            embed["title"] = f"🧸 Vinted check · {len(links)} wishlist games"
            embed["url"] = VINTED_CATALOG_URL + f"?catalog[]={VINTED_BOARD_GAMES}"
        if i == len(embeds) - 1:
            embed["footer"] = {"text": "Links only: tap to see Vinted's own results, capped at your max price"}
        send_discord(webhook, {"embeds": [embed]})


def build_summary(n_matches: int, n_games_hit: int, n_checked: int, n_failed: int) -> str:
    now = int(time.time())
    if n_matches:
        deals = f"**{n_matches} new deal{'s' if n_matches != 1 else ''}**"
        line = f"{deals} for {n_games_hit} game{'s' if n_games_hit != 1 else ''}"
    else:
        line = "No new deals"
    text = f"🎲 **Marktplaats check** · <t:{now}:f>\n{line} · {n_checked} games checked"
    if n_failed:
        text += f" · ⚠️ {n_failed} searches failed"
    return text


def post_to_discord(webhook: str, matches: list[dict], summary: str) -> None:
    # Only ping when there's something to look at; the daily "no new deals" stays silent.
    content = f"{discord_mention()} {summary}" if matches else summary
    send_discord(webhook, {"content": content})

    run_time = datetime.now(timezone.utc).isoformat()
    embeds = []
    for m in matches:
        bid = " (bieden)" if m["price_type"] in {"FAST_BID", "MIN_BID", "BID_FROM"} else ""
        under = round(100 * (1 - m["price"] / m["max_price"])) if m["max_price"] else 0
        price_line = f"**€{m['price']:.2f}**{bid} · max €{m['max_price']:.0f}"
        if under > 0:
            price_line += f" ({under}% under)"
        usual = m.get("usual")
        if usual:
            price_line += f" · usually ~€{usual:.0f} here"
        # Colour: compare with the usual price if known, otherwise with your max.
        ref = usual or m["max_price"]
        ratio = m["price"] / ref if ref else 1
        color = COLOR_GREAT if ratio <= 0.6 else COLOR_GOOD if ratio <= 0.85 else COLOR_OK

        details = [f"Wishlist: {m['game']}"]
        if m["city"]:
            details.append(m["city"])
        posted = format_listing_date(m.get("date", ""))
        if posted:
            details.append(f"posted {posted}")
        embed = {
            "title": m["title"][:256],
            "url": m["url"],
            "description": price_line + "\n" + " · ".join(details),
            "color": color,
            "timestamp": run_time,  # shown in each card's footer, in your local time
        }
        img = m.get("image")
        if img:
            embed["image"] = {"url": img if img.startswith("http") else "https:" + img}
        embeds.append(embed)

    # Discord allows max 10 embeds per message.
    for i in range(0, len(embeds), 10):
        send_discord(webhook, {"embeds": embeds[i : i + 10]})


# ---------------------------------------------------------------- main

def main() -> int:
    username = os.environ.get("BGG_USERNAME")
    token = os.environ.get("BGG_TOKEN")
    webhook = os.environ.get("DISCORD_WEBHOOK_URL")
    dry_run = os.environ.get("DRY_RUN") == "1"

    if not webhook and not dry_run:
        print("Set DISCORD_WEBHOOK_URL (or DRY_RUN=1).", file=sys.stderr)
        return 2

    bgg_games: list[dict] = []
    if username and token:
        bgg_games = fetch_wishlist(username, token)
        print(f"BGG wishlist: {len(bgg_games)} games.")
    else:
        print("No BGG_USERNAME/BGG_TOKEN set; skipping BGG.")
    file_games = load_games_file()
    print(f"games.txt: {len(file_games)} games.")
    games = merge_games(bgg_games, file_games)
    if not games:
        print("No games to check: add a BGG token or put games in games.txt.", file=sys.stderr)
        return 2

    watched = [g for g in games if g["max_price"] is not None]
    print(f"Checking {len(watched)} games.")

    seen = load_seen()
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT, "Accept": "application/json"})

    new_matches = []
    n_failed = 0
    for g in watched:
        try:
            listings = search_marktplaats(g["query"], session)
        except (requests.RequestException, ValueError) as e:
            print(f"  ! {g['name']}: search failed ({e})")
            n_failed += 1
            continue
        comparable = [
            l["price"] for l in listings
            if l["price_type"] == "FIXED" and l["price"] >= 2
            and title_matches(g["query"], l["title"]) and not is_excluded(l["title"])
        ]
        usual = statistics.median(comparable) if len(comparable) >= 3 else None
        for lst in listings:
            if lst["id"] in seen:
                continue
            if lst["price"] > g["max_price"]:
                continue
            if not title_matches(g["query"], lst["title"]):
                continue
            if is_excluded(lst["title"]):
                continue
            new_matches.append({**lst, "game": g["name"], "max_price": g["max_price"], "usual": usual})
            print(f"    match: €{lst['price']:.2f} [cat {lst.get('category')}] {lst['title'][:60]}")
            seen.add(lst["id"])
        print(f"  {g['name']} (≤ €{g['max_price']:.0f}): {len(listings)} listings checked")
        time.sleep(2)  # be polite

    n_games_hit = len({m["game"] for m in new_matches})
    summary = build_summary(len(new_matches), n_games_hit, len(watched), n_failed)
    print(f"New matches: {len(new_matches)}")
    if dry_run:
        print(summary)
        for m in new_matches:
            print(f"  €{m['price']:.2f}  {m['title']}  {m['url']}")
    elif new_matches or (SEND_EMPTY_SUMMARY and amsterdam_hour() >= EMPTY_SUMMARY_FROM_HOUR):
        post_to_discord(webhook, new_matches, summary)

    # Daily Vinted links (once per Amsterdam day, with the evening run).
    marker = f"vinted-links:{amsterdam_date()}"
    if VINTED_LINKS and watched and amsterdam_hour() >= EMPTY_SUMMARY_FROM_HOUR and marker not in seen:
        links = vinted_links(watched)
        if dry_run:
            print(f"Vinted links ({len(links)}):", *links[:3], sep="\n  ")
        else:
            try:
                post_vinted_links(webhook, links)
                seen.add(marker)
            except requests.RequestException as e:
                print(f"  ! Vinted links not posted: {e}")

    if not dry_run:
        save_seen(seen)
    if watched and n_failed == len(watched):
        print("Every search failed; Marktplaats may be blocking requests.", file=sys.stderr)
        return 1  # makes the GitHub run fail, which triggers the Discord failure alert
    return 0


if __name__ == "__main__":
    sys.exit(main())
