#!/usr/bin/env python3
"""
Deal scanner: finds cheap listings of well-rated board games that are NOT on your wishlist.

Each run it:
  1. reads the newest listings in Marktplaats' board/card game categories,
  2. recognises the game by matching the title against BGG's top-ranked games,
  3. compares the price with what that game usually costs on Marktplaats,
  4. posts real bargains (and cheap game collections) to Discord.

Games in games.txt (wishlist, handled by watch.py) and skip.txt (games you own) are ignored.

Environment variables:
    DISCORD_DEALS_WEBHOOK_URL  webhook for deal alerts (falls back to DISCORD_WEBHOOK_URL)
    DISCORD_USER_ID            optional, who to ping (default @everyone)
    DRY_RUN=1                  print instead of posting, and don't save state
"""

from __future__ import annotations

import csv
import html
import io
import json
import os
import re
import statistics
import sys
import time
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

import requests

import watch  # shared Marktplaats search, matching and Discord helpers

HERE = Path(__file__).parent
BGG_TOP_FILE = HERE / "bgg_top.csv"
BGG_TOP_DATE_FILE = HERE / "bgg_top.date"
SKIP_FILE = HERE / "skip.txt"
SEEN_FILE = HERE / "deals_seen.json"
PRICE_CACHE_FILE = HERE / "price_cache.json"
MSRP_CACHE_FILE = HERE / "msrp_cache.json"
RANKS_URL = "https://raw.githubusercontent.com/beefsack/bgg-ranking-historicals/master/{day}.csv"

# ------------------------------------------------------------------ settings
TOP_N = 1000                # only games in BGG's top N
DEAL_RATIO = 0.6            # deal = at most 60% of the usual Marktplaats price (40% off)
MIN_COMPARABLES = 3         # need this many other ads to know the "usual" price
# With too few other ads: compare with the shop list price from TableTopFinder instead...
MSRP_RATIO = 0.5            # deal = at most 50% of the list price
MSRP_URL = "https://www.tabletopfinder.eu/en/boardgame/search"
MSRP_CACHE_DAYS = 30
MAX_MSRP_LOOKUPS = 0        # per run; 0 = off (TableTopFinder blocks automated requests)
MSRP_MAX_DISCOUNT = 60      # ignore discount badges above this (bad data)
FALLBACK_RANK = 300         # ...and without a list price either: only top-300 games...
FALLBACK_MAX_PRICE = 10.0   # ...at €10 or less
MIN_PRICE = 2.0             # ignore €0.01/€1 placeholder prices (free listings still count)
# Auctions with a starting bid ("bieden vanaf €X") count too: you can bid that amount right away.
# Auctions without an amount are skipped. Usual prices come from fixed-price ads only.
BID_TYPES = {"MIN_BID", "BID_FROM"}
JUDGED_TYPES = {"FIXED", "FREE"} | BID_TYPES
# Marktplaats ignores the category when there's no search term, so browse the newest listings
# with broad terms instead (each returns the newest 100 matches in the board game categories).
SCAN_QUERIES = ["bordspel", "spel", "kaartspel"]
SCAN_PAGE_SIZE = 100
SCAN_MAX_PAGES = 6          # per query; stops earlier once a page has nothing new
MAX_PRICE_LOOKUPS = 25      # max extra searches per run to learn usual prices
PRICE_CACHE_DAYS = 7        # reuse a learned usual price for this long
RANKS_REFRESH_DAYS = 7      # refresh the BGG top list weekly
SEEN_KEEP_DAYS = 21         # every judged listing (so the next run can stop paging early)
MATCHED_KEEP_DAYS = 60      # recognised games/collections, so they never alert twice

LOTS_ENABLED = True         # also alert on cheap collections that name a top game
LOT_WORDS = {"partij", "verzameling", "kavel", "collectie", "pakket", "lot", "bundel"}
LOT_MAX_PRICE = 60.0

# Listing-title words that mean it's not the full game (parts, or an expansion on its own).
PARTS_WORDS = {"onderdelen", "reserve", "losse", "alleen", "only", "kaartenset"}
EXTRA_WORDS = {
    "uitbreiding", "uitbreidingen", "expansion", "expansions", "promo", "promos", "sleeves",
    "playmat", "speelmat", "organizer", "upgrade", "upgrades", "insert", "stretch",
}
# ...unless it's clearly the base game plus extras ("Wingspan + uitbreiding", "met uitbreiding").
BUNDLE_WORDS = {"met", "incl", "inclusief", "plus", "inc", "including"}

# Spin-offs that share the big game's name ("Catan Het Dobbelspel", "Carcassonne Junior").
SPINOFF_WORDS = {
    "dobbelspel", "dice", "junior", "kids", "reisspel", "reiseditie", "travel", "pocket", "mini",
    "amsterdam", "newyork", "york", "london", "berlin", "paris", "francisco",  # Ticket to Ride cities
}

# Words allowed in a title besides the game's name. Any other word (an expansion name like
# "Waterwereld", an accessory like "speelstukken", a spin-off like "Duo") means it's probably
# a different product, so it's skipped. Words after "+"/"met" (bundled extras) are ignored.
FILLER_WORDS = set("""
bordspel bordspellen spel spellen spelletje game games board boardgame boardgames kaartspel kaartspellen
gezelschapsspel gezelschapsspellen familiespel strategisch strategie strategy cooperatief cooperative cooperatieve
partyspel edition editie versie version uitgave druk basisspel basis base core big box doos deluxe
nieuw nieuwe new sealed seal gesealed folie ongeopend ongespeeld compleet complete volledig zgan zga
goed goede prima staat perfecte perfect uitstekende uitstekend nette netjes mooie mooi zo als licht
gebruikt gespeeld nauwelijks weinig keer paar enkele 1x 2x nooit
nl nld nederlands nederlandse nederlandstalig dutch engels engelse engelstalig english en eng duits
duitse deutsch german frans franse french multilingual taalonafhankelijk
de het een van voor met en the of and for with a to in op uit by
speler spelers players player personen jaar years vanaf leeftijd
sinterklaas sint kerst kerstmis cadeau gift tip cadeautip ophalen verzenden afhalen mogelijk nog ook
white goblin 999 asmodee zman iello pegasus kosmos cmon stonemaier days wonder repos ravensburger
jumbo hasbro identity queen ystari qgw lookout feuerland capstone fantasy flight ffg rio grande
czech cge devir geronimo intrafin plan b next move hans im gluck haba
retail kickstarter ks all collector collectors originele original origineel
ned houten hout wooden kolonisten nieuwstaat gloednieuw gratis adv
1st 2nd 3rd 4th 5th first second third fourth fifth eerste tweede derde vierde vijfde
verpakking gesloten geseald verzegeld plastic leuk leuke alles kado kerstcadeau prachtig prachtige
spannend groot set bord kennerspel winnaar winner spiel des jahres award waar zit muziek muziekspel ultieme colonisten klassiek klassieke alea
""".split())

# Dutch titles of games whose BGG name is English ("Ticket to Ride Europa").
SYNONYMS = {
    "europa": "europe", "pandemie": "pandemic", "hoogspanning": "power grid",
    "bourgondie": "burgundy", "kastelen": "castles",
}

# Skip "deals" whose title or description says the game is incomplete or damaged
# (unless negated nearby, e.g. "er ontbreekt niets").
INCOMPLETE_WORDS = {
    "incompleet", "incomplete", "onvolledig", "ontbreekt", "ontbreken", "ontbrekende",
    "mist", "missen", "missende", "beschadigd", "beschadiging", "kapot", "defect", "waterschade",
}
NEGATIONS = {"niets", "niks", "geen", "nothing", "not"}
DAMAGE_WORDS = {"beschadigd", "beschadiging", "kapot", "defect", "waterschade"}
BOX_WORDS = {"doos", "box", "verpakking", "deksel"}  # a damaged box is fine

# Single-word game names too common to trust as a match on their own.
GENERIC_NAMES = {
    "bus", "coup", "planet", "chess", "go", "shogi", "heat", "oath", "rebirth", "downtown",
    "time", "space", "city", "war", "game", "spel", "dice", "cards", "kingdom", "empire",
    "empires", "europe", "century", "sky", "road", "forest", "island", "islands",
    "blood", "ark", "evolution", "fields", "harbour", "village",
    "nations", "tide", "glory", "sleeping", "trails", "unity", "origins",
    "summit", "flamme", "fog", "survive", "smallworld",
    "skull", "port", "railways", "spirit", "android",
}


# ------------------------------------------------------------------ state

def load_json(path: Path, default):
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save_json(path: Path, data) -> None:
    path.write_text(json.dumps(data, indent=0, sort_keys=True, ensure_ascii=False))


def norm(text: str) -> str:
    """watch.normalize plus Dutch-to-English game-name words."""
    out = []
    for w in watch.normalize(text).split():
        out += SYNONYMS.get(w, w).split()
    return " ".join(out)


def title_has(name: str, title: str) -> bool:
    """All significant words of the game name appear in the listing title."""
    words = set(norm(title).split())
    return all(w in words for w in watch.key_words(name))


# ------------------------------------------------------------------ BGG top list

def refresh_rankings() -> None:
    """Download a fresh BGG ranking snapshot at most once a week (keeps the old one on failure)."""
    try:
        last = date.fromisoformat(BGG_TOP_DATE_FILE.read_text().strip())
        if (date.today() - last).days < RANKS_REFRESH_DAYS:
            return
    except (FileNotFoundError, ValueError):
        pass
    for back in range(0, 5):
        day = date.today() - timedelta(days=back)
        try:
            r = requests.get(RANKS_URL.format(day=day.isoformat()), timeout=60)
        except requests.RequestException:
            continue
        if r.status_code != 200:
            continue
        rows = [
            x for x in csv.DictReader(io.StringIO(r.text))
            if (x.get("Rank") or "0").isdigit() and 0 < int(x["Rank"]) <= 3000
        ]
        if len(rows) < 1000:
            continue
        rows.sort(key=lambda x: int(x["Rank"]))
        with BGG_TOP_FILE.open("w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["id", "name", "year", "rank", "average", "users_rated"])
            for x in rows:
                w.writerow([x["ID"], x["Name"], x["Year"], x["Rank"], x["Average"], x["Users rated"]])
        BGG_TOP_DATE_FILE.write_text(day.isoformat() + "\n")
        print(f"Refreshed BGG rankings ({day}).")
        return
    print("Could not refresh BGG rankings; using the saved list.")


def load_games() -> list[dict]:
    games = []
    with BGG_TOP_FILE.open(encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if int(row["rank"]) <= TOP_N:
                games.append(
                    {
                        "id": row["id"],
                        "name": row["name"],
                        "year": row["year"],
                        "rank": int(row["rank"]),
                        "average": float(row["average"] or 0),
                    }
                )
    return games


def alias_names(name: str) -> list[tuple[str, bool]]:
    """(text, is_shortened) forms of a name: the full name, without '(Second Edition)',
    and the part before ':' or a dash, which is how sellers often write it."""
    out = [(name, False)]
    no_paren = re.sub(r"\s*\([^)]*\)", "", name).strip()
    if no_paren and no_paren != name:
        out.append((no_paren, False))
    for sep in (":", " – ", " - "):
        if sep in no_paren:
            out.append((no_paren.split(sep, 1)[0].strip(), True))
    return out


def search_text(name: str) -> str:
    """How sellers usually write a name: shortened form if it still has 2+ words."""
    forms = alias_names(name)
    for text, shortened in reversed(forms):
        if not shortened or len(set(watch.key_words(text))) >= 2:
            return text
    return name


def build_index(games: list[dict]) -> tuple[dict, dict]:
    """alias key (sorted keywords) -> (game, alias text); word -> alias keys containing it."""
    aliases: dict[tuple, tuple[dict, str]] = {}
    # Full names claim their key first (in rank order), then shorter forms fill gaps.
    for level in range(4):
        for g in games:
            names = alias_names(g["name"])
            if level >= len(names):
                continue
            text, shortened = names[level]
            words = sorted(set(watch.key_words(text)))
            if not words:
                continue
            if len(words) == 1 and (len(words[0]) < 4 or words[0] in GENERIC_NAMES):
                continue
            if shortened and len(words) < 2:
                continue  # "Labyrinth" from "Labyrinth: The War on Terror" is too vague
            aliases.setdefault(tuple(words), (g, text))
    by_word: dict[str, list[tuple]] = {}
    for key in aliases:
        for w in key:
            by_word.setdefault(w, []).append(key)
    return aliases, by_word


def identify(title: str, aliases: dict, by_word: dict) -> tuple[dict, str] | None:
    """Most specific top game whose every keyword appears in the listing title."""
    words = set(norm(title).split())
    candidates = {k for w in words for k in by_word.get(w, [])}
    hits = [k for k in candidates if set(k) <= words]
    if not hits:
        return None
    best = max(hits, key=lambda k: (len(k), -aliases[k][0]["rank"]))
    return aliases[best]


# ------------------------------------------------------------------ helpers

def load_name_list(path: Path) -> list[str]:
    if not path.exists():
        return []
    names = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if line:
            names.append(re.sub(r"\s*,\s*€?\s*\d+(?:[.,]\d{1,2})?$", "", line))
    return names


def is_ignored(title: str, names: list[str]) -> bool:
    return any(watch.title_matches(n, title) for n in names)


def is_lot(title: str) -> bool:
    words = set(norm(title).split())
    return bool(words & LOT_WORDS)


def not_the_game(title: str) -> bool:
    words = set(norm(title).split())
    if words & PARTS_WORDS:
        return True
    if words & EXTRA_WORDS or any(w.startswith(("uitbreiding", "expansion", "promo")) for w in words):
        return not ("+" in title or words & BUNDLE_WORDS)
    return False


def extra_words(title: str, alias: str) -> set[str]:
    """Title words that are neither the game's name nor filler (bundled extras ignored)."""
    words = norm(title.split("+", 1)[0]).split()
    for i, w in enumerate(words):
        if w in BUNDLE_WORDS:
            words = words[:i]
            break
    name = set(norm(alias).split())
    return {w for w in words if w not in name and w not in FILLER_WORDS and not w.isdigit() and len(w) > 2}


def is_spinoff(title: str, alias: str) -> bool:
    """Title has a spin-off word that isn't part of the matched game's own name."""
    extra = set(norm(title).split()) & SPINOFF_WORDS
    return bool(extra - set(norm(alias).split()))


def is_incomplete(text: str) -> bool:
    words = norm(text).split()
    for i, w in enumerate(words):
        if w not in INCOMPLETE_WORDS:
            continue
        near = set(words[max(0, i - 3) : i + 4])
        if near & NEGATIONS or (w in DAMAGE_WORDS and near & BOX_WORDS):
            continue
        return True
    return False


def games_in(text: str, aliases: dict, by_word: dict) -> list[dict]:
    """All top games named in a text (most specific name wins), best-ranked first."""
    words = set(norm(text).split())
    candidates = {k for w in words for k in by_word.get(w, [])}
    hits = [k for k in candidates if set(k) <= words]
    hits = [k for k in hits if not any(set(k) < set(o) for o in hits)]
    found = {aliases[k][0]["id"]: aliases[k][0] for k in hits}
    return sorted(found.values(), key=lambda g: g["rank"])


def full_description(lst: dict, session) -> tuple[str, str]:
    """The ad's whole description from its own page (search results cut it at ~250 characters).
    Returns (text, how it was found); falls back to the short description."""
    short = lst.get("description", "")
    try:
        r = session.get(lst["url"], timeout=30, headers={"Accept": "text/html"})
        r.raise_for_status()
        page = r.text
    except requests.RequestException:
        return short, "short (page failed)"
    found: list[tuple[str, str]] = []
    m = re.search(r'<div[^>]*data-collapsable="description"[^>]*>(.*?)</div>', page, re.S)
    if m:
        found.append((m.group(1), "html"))
    for m in re.finditer(r'"description"\s*:\s*"((?:[^"\\]|\\.)*)"', page):
        try:
            found.append((json.loads(f'"{m.group(1)}"'), "json"))
        except ValueError:
            pass
    # Keep only text that is this ad's description (it starts like the short one).
    start = norm(short)[:40]
    best, how = short, "short"
    for raw, kind in found:
        text = html.unescape(re.sub(r"<[^>]+>", " ", raw)).strip()
        if len(text) > len(best) and (not start or norm(text).startswith(start)):
            best, how = text, kind
    return best, how


def parse_ttf_results(page: str) -> list[dict]:
    """Result cards on a TableTopFinder search page: title, lowest price, discount badge."""
    cards = []
    for m in re.finditer(r'<a[^>]+href="[^"]*/boardgame/(\d+)/[^"]*"[^>]*>(.*?)</a>', page, re.S):
        inner = m.group(2)
        h = re.search(r"<h\d[^>]*>(.*?)</h\d>", inner, re.S)
        if not h:
            continue
        title = html.unescape(re.sub(r"<[^>]+>", "", h.group(1))).strip()
        text = html.unescape(re.sub(r"<[^>]+>", " ", inner))
        price = re.search(r"€\s*([\d.,]+)", text)
        disc = re.search(r"-\s*([\d.]+)\s*%", text)
        cards.append({
            "id": m.group(1), "title": title,
            "price": float(price.group(1).replace(",", "")) if price else None,
            "discount": float(disc.group(1)) if disc else 0.0,
        })
    return cards


def list_price(game: dict, session, cache: dict, budget: list[int]) -> float | None:
    """Shop list price (MSRP) from TableTopFinder: lowest price undone by its discount badge.
    Only looked up when needed, and remembered for a month."""
    entry = cache.get(game["id"])
    if entry and time.time() - entry["t"] < MSRP_CACHE_DAYS * 86400:
        return entry["msrp"]
    if budget[0] <= 0:
        return None
    budget[0] -= 1
    msrp, url = None, None
    try:
        r = session.get(MSRP_URL, params={"query": game["name"]}, timeout=30, headers={"Accept": "text/html"})
        r.raise_for_status()
        cards = parse_ttf_results(r.text)
    except requests.RequestException:
        return None
    finally:
        time.sleep(2)
    names = {norm(t) for t, _ in alias_names(game["name"]) if t}
    for c in cards:
        if norm(c["title"]) in names and c["price"]:
            if c["discount"] <= MSRP_MAX_DISCOUNT:
                msrp = round(c["price"] / (1 - c["discount"] / 100), 2)
                url = f"https://www.tabletopfinder.eu/en/boardgame/{c['id']}"
            break
    cache[game["id"]] = {"msrp": msrp, "url": url, "t": int(time.time()), "name": game["name"]}
    return msrp


PREFETCHED: dict[str, list[dict]] = {}  # game id -> search results already fetched (deep scan)


def usual_price(game: dict, alias: str, session, cache: dict, budget: list[int]) -> tuple[float | None, int]:
    """Median asking price of other ads for this game (cached for a week)."""
    entry = cache.get(game["id"])
    if entry and time.time() - entry["t"] < PRICE_CACHE_DAYS * 86400:
        return entry["median"], entry["n"]
    ads = PREFETCHED.get(game["id"])
    if ads is None:
        if budget[0] <= 0:
            return None, 0
        budget[0] -= 1
        try:
            ads = watch.search_marktplaats(alias, session, limit=50, verbose=False)
        except (requests.RequestException, ValueError):
            return None, 0
        time.sleep(2)
    prices = [
        a["price"] for a in ads
        if a["price_type"] == "FIXED"
        and a["price"] >= MIN_PRICE
        and title_has(alias, a["title"])
        and not watch.is_excluded(a["title"])
        and not not_the_game(a["title"])
        and not is_lot(a["title"])
    ]
    median = statistics.median(prices) if prices else None
    cache[game["id"]] = {"median": median, "n": len(prices), "t": int(time.time()), "name": game["name"]}
    return median, len(prices)


# ------------------------------------------------------------------ Discord

def post_deals(webhook: str, deals: list[dict]) -> None:
    n_games = sum(1 for d in deals if d["kind"] == "game")
    n_lots = len(deals) - n_games
    parts = []
    if n_games:
        parts.append(f"**{n_games} deal{'s' if n_games != 1 else ''}** on top-rated games")
    if n_lots:
        parts.append(f"**{n_lots} cheap collection{'s' if n_lots != 1 else ''}**")
    header = f"{watch.discord_mention()} 🔥 " + " · ".join(parts)
    watch.send_discord(webhook, {"content": header})

    embeds = []
    for d in deals:
        if d["price"] == 0:
            price = "**Gratis**"
        elif d.get("price_type") in BID_TYPES:
            price = f"**bids from €{d['price']:.2f}**"
        else:
            price = f"**€{d['price']:.2f}**"
        lines = []
        if d["kind"] == "game":
            g = d["game"]
            if d.get("msrp"):
                pct = round(100 * (1 - d["price"] / d["msrp"]))
                lines.append(f"{price} · list price ~€{d['msrp']:.0f} in shops (few ads here) · **−{pct}%**")
                color = watch.COLOR_GREAT if pct >= 70 else watch.COLOR_GOOD
            elif d.get("median"):
                pct = round(100 * (1 - d["price"] / d["median"]))
                lines.append(f"{price} · usually ~€{d['median']:.0f} here ({d['n']} ads) · **−{pct}%**")
                color = watch.COLOR_GREAT if pct >= 60 else watch.COLOR_GOOD
            else:
                lines.append(f"{price} · few other ads to compare")
                color = watch.COLOR_GREAT if d["price"] == 0 else watch.COLOR_OK
            lines.append(
                f"[{g['name']}](https://boardgamegeek.com/boardgame/{g['id']}) ({g['year']}) · "
                f"BGG #{g['rank']} · ★{g['average']:.1f}"
            )
        else:
            contents = d.get("contents") or []
            if contents:
                shown = ", ".join(f"{g['name']} (#{g['rank']})" for g in contents[:6])
                more = f" +{len(contents) - 6} more" if len(contents) > 6 else ""
                lines.append(f"{price} · 📦 collection with {shown}{more}")
            else:
                lines.append(f"{price} · 📦 collection, check what's in it")
            color = 0x3498DB
        extra = [x for x in [d["city"], watch.format_listing_date(d.get("date", ""))] if x]
        if extra:
            lines.append(" · ".join(extra))
        embed = {"title": d["title"][:256], "url": d["url"], "description": "\n".join(lines), "color": color}
        img = d.get("image")
        if img:
            embed["image"] = {"url": img if img.startswith("http") else "https:" + img}
        embeds.append(embed)
    for i in range(0, len(embeds), 10):
        watch.send_discord(webhook, {"embeds": embeds[i : i + 10]})



# ------------------------------------------------------------------ main

def main() -> int:
    dry_run = os.environ.get("DRY_RUN") == "1"
    webhook = os.environ.get("DISCORD_DEALS_WEBHOOK_URL") or os.environ.get("DISCORD_WEBHOOK_URL")
    if not webhook and not dry_run:
        print("Set DISCORD_DEALS_WEBHOOK_URL or DISCORD_WEBHOOK_URL (or DRY_RUN=1).", file=sys.stderr)
        return 2

    refresh_rankings()
    games = load_games()
    aliases, by_word = build_index(games)
    ignore_names = load_name_list(watch.GAMES_FILE) + load_name_list(SKIP_FILE)
    # Map each wishlist/owned name to its exact BGG game, so owning "Pandemic"
    # doesn't also hide "Pandemic Legacy".
    ignore_ids = set()
    for n in ignore_names:
        hit = identify(n, aliases, by_word)
        if hit and set(watch.key_words(n)) == set(watch.key_words(hit[1])):
            ignore_ids.add(hit[0]["id"])
    print(f"Top {TOP_N} games loaded ({len(aliases)} name forms); "
          f"ignoring {len(ignore_ids)} wishlist/owned top games.")

    seen: dict = load_json(SEEN_FILE, {})
    cache: dict = load_json(PRICE_CACHE_FILE, {})
    msrp_cache: dict = load_json(MSRP_CACHE_FILE, {})
    msrp_budget = [MAX_MSRP_LOOKUPS]
    session = requests.Session()
    session.headers.update({"User-Agent": watch.USER_AGENT, "Accept": "application/json"})

    if os.environ.get("TEST_LOTS") == "1":
        ads = watch.search_marktplaats("partij bordspellen", session, limit=10, verbose=False)
        for a in ads[:8]:
            desc, how = full_description(a, session)
            names = ", ".join(g["name"] for g in games_in(f"{a['title']} {desc}", aliases, by_word)) or "-"
            print(f"  {len(a['description']):4d} -> {len(desc):4d} chars ({how}) | {a['title'][:50]} | {names}")
            time.sleep(1)
        test_cache, test_budget = {}, [10]
        for name in ["Endless Winter: Paleoamericans", "Catan", "Ark Nova", "Just One", "Ticket to Ride: Europe",
                     "Great Western Trail: Second Edition", "Seasons"]:
            g = next((x for x in games if x["name"] == name), None)
            if not g:
                print(f"  (not in top {TOP_N}: {name})")
                continue
            msrp = list_price(g, session, test_cache, test_budget)
            print(f"  list price {name}: {msrp} {test_cache[g['id']].get('url') if g['id'] in test_cache else ''}")
        if not test_cache or all(v["msrp"] is None for v in test_cache.values()):
            r = session.get(MSRP_URL, params={"query": "Catan"}, timeout=30, headers={"Accept": "text/html"})
            i = r.text.find("/boardgame/56/")
            print("TTF debug:", r.status_code, len(r.text), repr(r.text[max(0, i - 300): i + 900]))
        return 0

    max_lookups = int(os.environ.get("MAX_LOOKUPS") or MAX_PRICE_LOOKUPS)
    deep_games = int(os.environ.get("DEEP_GAMES") or 0)

    listings, failed, attempts = [], 0, 0
    if deep_games:
        # One-off deep scan: search each top game by name, which also finds older ads.
        for g in games[:deep_games]:
            if g["id"] in ignore_ids:
                continue
            text = search_text(g["name"])
            attempts += 1
            try:
                found_ads = watch.search_marktplaats(text, session, limit=50, verbose=False)
            except (requests.RequestException, ValueError):
                failed += 1
                continue
            PREFETCHED[g["id"]] = found_ads
            listings += found_ads
            time.sleep(1.5)
        print(f"Deep scan: searched {attempts} top games by name.")
    else:
        # Page back through the newest ads until a page holds nothing we judged before.
        # Paid "dagtopper" ads sit on top every day, so the first page alone mostly repeats.
        for q in SCAN_QUERIES:
            pages = 0
            for page in range(SCAN_MAX_PAGES):
                attempts += 1
                try:
                    found_ads = watch.search_marktplaats(
                        q, session, limit=SCAN_PAGE_SIZE, offset=page * SCAN_PAGE_SIZE, verbose=False
                    )
                except (requests.RequestException, ValueError) as e:
                    print(f"  ! '{q}' page {page + 1}: {e}")
                    failed += 1
                    break
                pages += 1
                listings += found_ads
                time.sleep(2)
                organic = [a for a in found_ads if not a.get("promoted")]
                if not organic or all(a["id"] in seen for a in organic):
                    break
            print(f"  '{q}': {pages} page(s)")
    if failed == attempts:
        print("Could not read any Marktplaats listings.", file=sys.stderr)
        return 1
    listings = list({l["id"]: l for l in listings}.values())
    n_promoted = sum(1 for l in listings if l.get("promoted"))
    types = Counter(l["price_type"] for l in listings)
    print(f"Scanned {len(listings)} listings ({n_promoted} paid/promoted); price types {dict(types)}.")

    budget = [max_lookups]
    deals, n_matched, n_new = [], 0, 0
    now = int(time.time())
    for lst in listings:
        title, price = lst["title"], lst["price"]
        prev = seen.get(lst["id"])
        if prev and price >= prev[0]:
            continue  # already judged at this price (re-judged if the price drops)
        seen[lst["id"]] = [price, now]  # looked at; overwritten with a "matched" flag below
        if watch.is_excluded(title) or lst["price_type"] not in JUDGED_TYPES:
            continue
        if price < MIN_PRICE and lst["price_type"] != "FREE":
            continue

        full_text = f"{title} {lst.get('description', '')}"
        n_new += 1
        found = identify(title, aliases, by_word)
        if found and is_spinoff(title, found[1]):
            print(f"       spin-off, skipped | {title[:60]}")
            found = None
        if found and extra_words(title, found[1]):
            print(f"       other product? {sorted(extra_words(title, found[1]))} | {title[:60]}")
            found = None
        if found and not not_the_game(title) and found[0]["id"] not in ignore_ids:
            if is_incomplete(full_text):
                print(f"       incomplete/damaged, skipped | {title[:60]}")
                seen[lst["id"]] = [price, now, 1]
                continue
            game, alias = found
            n_matched += 1
            median, n = usual_price(game, alias, session, cache, budget)
            msrp = None
            if lst["price_type"] == "FREE":
                ok = True
            elif median and n >= MIN_COMPARABLES:
                ok = price <= DEAL_RATIO * median
            else:
                msrp = list_price(game, session, msrp_cache, msrp_budget)
                if msrp:
                    ok = price <= MSRP_RATIO * msrp
                else:
                    ok = game["rank"] <= FALLBACK_RANK and price <= FALLBACK_MAX_PRICE
            usual = f"~€{median:.0f} ({n} ads)" if median else "unknown"
            if msrp:
                usual += f", list price €{msrp:.0f}"
            bid = " bid" if lst["price_type"] in BID_TYPES else ""
            print(f"  {'DEAL' if ok else '    '} €{price:.2f}{bid} vs {usual} | #{game['rank']} {game['name']} | {title[:60]}")
            if ok:
                deals.append({**lst, "kind": "game", "game": game, "median": median, "n": n, "msrp": msrp})
            seen[lst["id"]] = [price, now, 1]
        elif LOTS_ENABLED and is_lot(title) and price <= LOT_MAX_PRICE:
            desc, _ = full_description(lst, session)
            time.sleep(1)
            contents = games_in(f"{title} {desc}", aliases, by_word)
            if not contents:
                print(f"       collection without a top-{TOP_N} game, skipped | {title[:60]}")
                continue
            names = ", ".join(g["name"] for g in contents[:6])
            print(f"  LOT  €{price:.2f} | {title[:60]} | {names}")
            deals.append({**lst, "kind": "lot", "contents": contents})
            seen[lst["id"]] = [price, now, 1]

    print(f"{n_new} new listings judged (the rest were judged before, had no price, or were excluded). "
          f"Recognised {n_matched} top-{TOP_N} games; {len(deals)} alerts; "
          f"{max_lookups - budget[0]} price lookups; {MAX_MSRP_LOOKUPS - msrp_budget[0]} list-price lookups.")

    if deals and not dry_run:
        post_deals(webhook, deals)
    if not dry_run:
        def keep(v):
            days = MATCHED_KEEP_DAYS if len(v) > 2 else SEEN_KEEP_DAYS
            return v[1] >= now - days * 86400
        save_json(SEEN_FILE, {k: v for k, v in seen.items() if keep(v)})
        save_json(PRICE_CACHE_FILE, cache)
        save_json(MSRP_CACHE_FILE, msrp_cache)
    return 0


if __name__ == "__main__":
    sys.exit(main())
