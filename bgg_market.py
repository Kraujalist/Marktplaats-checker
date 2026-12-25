#!/usr/bin/env python3
"""
BGG marketplace -> Discord, through BGG's official XML API.

Checks euro listings for two groups of games:
  - your wishlist (BGG wishlist + games.txt): price + assumed shipping at or under your max price,
    or at most 70% of the typical euro asking price on BGG + shipping
  - BGG's top 150 (minus games you own or wishlist): price + shipping at most 60% of the
    typical euro asking price on BGG + shipping
  - ranks 151-1000, once a day: the same, but at most 50% from rank 501

The API doesn't give the seller's country, so only euro listings are used and shipping is assumed.

Environment: BGG_USERNAME, BGG_TOKEN, DISCORD_WEBHOOK_URL (wishlist),
DISCORD_DEALS_WEBHOOK_URL (top 150; falls back to the first), DISCORD_USER_ID, DRY_RUN=1.
"""

from __future__ import annotations

import csv
import html
import os
import random
import re
import statistics
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

import deals
import watch

THING_URL = "https://boardgamegeek.com/xmlapi2/thing"
SEEN_FILE = Path(__file__).with_name("bgg_market_seen.json")
TOP_N = 150
WIDE_N = 1000          # ranks 151-1000: once a day, in the first run after BGG's daily update
WIDE_FROM_HOUR = 15    # Amsterdam time
STRICT_FROM_RANK = 501  # from this rank on, a deal must be stronger and better supported
STRICT_RATIO = 0.5
STRICT_COMPARABLES = 6
SHIPPING = 10.0        # assumed shipping in euros
DEAL_RATIO = 0.6       # top 150: at most 60% of the typical price, shipping included in both
WISH_RATIO = 0.7       # wishlist: also alert at 70% of the typical price, even above your max
OVER_MAX_LIMIT = 80.0  # ...but never above this price
TYPICAL_DAYS = 365     # typical price: only listings from the past year
MIN_COMPARABLES = 4    # other euro listings needed to know the typical price
MIN_PRICE = 4.0        # below this it's usually a part or a placeholder
MAX_AGE_DAYS = 60      # older listings are often long gone
AUDIT_SAMPLES = 40     # notes per group in a dry run's log
MAX_ALERTS = 20        # per group per run
BATCH = 20             # BGG's maximum ids per request
REQUEST_GAP = 5
SEEN_KEEP_DAYS = 90
CONDITIONS = {"new": "new", "likenew": "like new", "verygood": "very good",
              "good": "good", "acceptable": "acceptable"}
# Notes that suggest it isn't the complete base game.
NOT_THE_GAME = re.compile(
    r"\b(play(er)? ?mats?|inserts?|promos? only|only (the )?(promos?|expansions?)|expansions? only"
    r"|sleeves only|upgrade kit|tokens? only|missing|incomplete|empty box|box only|spare parts"
    r"|(cards?|coins|meeples|components|pieces) only"
    r"|nicht das (basis|grund)spiel|not the (base|core) ?game|(base|core) game (is )?not included"
    r"|(ü|ue)bersetzungskarten|separate[sn]? set|metal structures?"
    r"|nur (die )?(erweiterung|promos?)|unvollst(ä|ae)ndig|fehlt|fehlen)\b", re.I)
NOT_MISSING = re.compile(r"\b(nothing|not|no|none|without|isn't|aren't|nichts|kein|keine)\b[^.!?\n]{0,25}\b(missing|incomplete|fehlt|fehlen)\b", re.I)

# Shipping remarks in the seller's notes (the API has no seller country). Unclear = keep.
_COUNTRY = (r"(?:(?i:germany|deutschland|german|austria|(?:ö|oe)sterreich|switzerland|schweiz|france|m(?:é|e)tropolitaine"
            r"|italy|italia|italien|spain|espa(?:ñ|n)a|spanien|pen(?:í|i)nsula|portugal|poland|polska|polen|belgium"
            r"|belgi(?:ë|e|que)|denmark|danmark|sweden|sverige|norway|finland|suomi|greece|hungary|romania|bulgaria"
            r"|croatia|slovenia|slovakia|czech(?:ia| republic)?|lithuania|latvia|estonia|ireland|uk|united kingdom)"
            r"|DE|AT|CH|FR|IT|ES|PT|PL|DK|SE|FI|GR|CZ|HU|D)")
_ONLY = r"(?i:only|nur|ausschlie(?:ß|ss)lich|solo|s(?:ó|o)lo|solamente|soltanto|seulement|uniquement|just)"
SHIP_WORD = re.compile(r"ship|send|sent|versand|versend|verschick|env[ií]|spedi|livraison|exp(é|e)di|postage|deliver", re.I)
ONE_COUNTRY = re.compile(rf"\b{_ONLY}\b[^.!?;,]{{0,25}}\b{_COUNTRY}\b|\b{_COUNTRY}\b[ -]{{0,3}}{_ONLY}\b")
NO_ABROAD = re.compile(r"\b(no|not|kein(en)?|don't|won't) [^.!?;,]{0,20}(international|abroad|ausland)"
                       r"|\b(international|abroad|ausland)\w* (shipping )?(not|nicht)\b", re.I)
PICKUP_ONLY = re.compile(
    r"\b((local )?pick[ -]?up only|only (for )?(local )?pick[ -]?up|local only|collection only|nur (selbst)?abhol\w*"
    r"|(selbst)?abholung only|no shipping(?! (cost|fee|charge|outside))|(won't|do not|don't|not) ship(ping)?(?! (outside|to))"
    r"|kein versand|solo (ritiro|en mano|recogida)|remise en main propre (uniquement|seulement))\b", re.I)
FROM_OUTSIDE = re.compile(
    r"(?i:\b(ships?|shipped|shipping|sent|located|based) (from|in) (the )?)"
    r"(US\b|USA\b|U\.S\.|(?i:united states|canada|australia|new zealand|japan|china|hong kong|singapore|brazil|israel)\b)")
DUTCH = re.compile(r"\b((?i:netherlands|nederland|holland|dutch|benelux|amsterdam|rotterdam|utrecht|den haag|the hague"
                   r"|eindhoven|groningen|leiden|haarlem|delft|tilburg|nijmegen|arnhem|breda|almere|spellenspektakel)|NL)\b")
REACHES_NL = re.compile(r"\b((?i:europ\w*|worldwide|weltweit|anywhere)|EU|UE)\b")

# Copies described as being in another language, unless English is mentioned too.
_LANG = (r"(?:german|italian|spanish|french|polish|czech|hungarian|portuguese|greek|russian|danish|swedish|finnish"
         r"|romanian|bulgarian|slovak|chinese|japanese|korean|deutsche?[rsn]?|italian[oa]|español[a]?|espanol|castellano"
         r"|français[e]?|francais[e]?|polski|polska|dutch|nederlands[e]?)")
_LANG_NOUN = (r"(?:edition|version|languages?|copy|print(?:ing)?|rules|rulebook|text|sprachen?|ausgabe|auflage|spiel"
              r"|edizione|versione|lingua|edici[oó]n|versi[oó]n|idioma|édition|langue|wersja|only)")
FOREIGN = re.compile(rf"\b{_LANG}\b[ -]{{0,2}}(?:\w+ )?{_LANG_NOUN}\b|\b{_LANG_NOUN}\b[ :(=-]{{0,4}}(?:(?:is|in|are|en|auf|ist) )?{_LANG}\b"
                     rf"|\b(?:in|auf|en) (?:italiano|deutsch|español|castellano|français|francais|german|italian|spanish|french|polish)\b"
                     rf"|^\W*{_LANG}\W*$", re.I)
ENGLISH = re.compile(r"\b(english|englisch\w*|ingles[ei]?|inglés|anglais\w*|engels\w*|multi-?\s?(language|lingual)"
                     r"|language[ -]?independent|sprach(neutral|unabhängig))\b|\b(?-i:EN|ENG)\b", re.I)


# BGG's language dependence poll: 1 no text, 2 a little (easy to memorise), 3 moderate,
# 4 extensive, 5 unplayable in another language. 0 = too few votes.
LANG_OK = 2            # up to this level, copies in other languages are kept
LANG_MIN_VOTES = 5
LANG_TEXT = {1: "no text in the game", 2: "very little text in the game", 3: "some text in the game",
             4: "a lot of text in the game", 5: "unplayable in another language"}


def language_level(item) -> int:
    results = item.findall("poll[@name='language_dependence']/results/result")
    votes = [int(r.get("numvotes") or 0) for r in results]
    if len(votes) != 5 or sum(votes) < LANG_MIN_VOTES:
        return 0
    half, running = sum(votes) / 2, 0          # median vote; results are ordered from 1 to 5
    for level, v in enumerate(votes, 1):
        running += v
        if running >= half:
            return level
    return 0


# Words that give away the language a note is written in. Words English shares are left out.
NOTE_WORDS = {
    "German": """und der das ist nicht mit für von auf ein eine einen einem einer wurde wird werden sind auch nur noch
        aber oder bei aus zum zur vom beim ich mir wir sie es sich gespielt gespielte bespielt ungespielt unbespielt
        neuwertig neuwertiger neuwertigem zustand sehr guter guten gutem gute gut vollständig vollständiges komplett
        versand versandkosten abholung selbstabholer verkaufe verkauft verkauf originalverpackt originalverpackung
        ovp neu neues neue spiel spiele brettspiel karten gesleevt gesleeved leichte leicht gebrauchsspuren inkl
        inklusive erweiterung nichtraucherhaushalt tierfreier privatverkauf rücknahme garantie einmal zweimal
        mal alle alles keine kein käufer trägt zzgl schachtel deckel ungeöffnet eingeschweißt folie bitte""",
    "Italian": """il lo gli di che non con per una sono è della dello degli delle nuovo nuova usato usata gioco giochi
        completo completa condizioni ottime ottimo buone spedizione spese mai giocato giocata vendo perfette perfetto
        perfetta carte scatola imbustate imbustato sigillato sigillata espansione espansioni ancora solo volta volte
        qualche alcuni come edizione incluse incluso ritiro mano prezzo""",
    "French": """le les des est avec pour une dans pas très état jeu neuf neuve boîte boite joué jouée jouer jamais
        envoi frais livraison règles cartes extension extensions sous blister bon bonne comme fois quelques vends
        sont mais remise propre complet complète protégées et du""",
    "Spanish": """el los las con para una es del muy estado juego juegos nuevo nueva completo completa como caja envío
        envio gastos jugado jugada nunca precintado precintada enfundado enfundadas cartas perfecto vendo solo veces
        sin desprecintado destroquelado expansión buen y""",
    "Portuguese": """os uma não com para jogo novo nova como caixa envio portes jogado estado muito nunca selado
        cartas perfeito vendo vezes em""",
    "Polish": """nie jest stan gra gry nowa nowy używana karty koszulkach wysyłka odbiór raz razy pudełko idealny
        bardzo dobry po się w z""",
    "Dutch": """het een van niet met voor zijn ook maar spel gespeeld gespeelde nieuw nieuwe nieuwstaat compleet
        verzenden verzendkosten ophalen staat goede zeer eenmaal keer ongespeeld kaarten doos""",
}
NOTE_WORDS = {lang: set(words.split()) for lang, words in NOTE_WORDS.items()}
ENGLISH_WORDS = set("""the and is are with of for to in from not this that these played play once twice new condition like
    very good great excellent perfect box cards shipping ship ships shipped only game games all have has had will would can
    been some never opened unopened sealed sleeved unpunched punched complete includes included buyer seller price please
    contact edition version copy still few times but or as on at be it my i you your if no any used unplayed shrink
    shrinkwrapped wrap missing minor wear corner corners pick up pickup possible smoke free home pet pay pays paid
    expansion rules language original""".split())


def notes_language(notes: str) -> str | None:
    """The language a note is written in if that is clearly not English, else None (English, mixed, too short)."""
    words = re.findall(r"[^\W\d_]+", notes.lower())
    english = sum(w in ENGLISH_WORDS for w in words)
    hits, lang = max((sum(w in known for w in words), lang) for lang, known in NOTE_WORDS.items())
    clear = hits >= 2 and hits > 2 * english
    short = hits == 1 and english == 0 and len(words) <= 6
    return lang if clear or short else None


def language_check(level: int, notes: str) -> tuple[str | None, str]:
    """(why to skip or None, line for the alert).

    The game comes first: with little or no text in it any copy works, so the notes aren't checked.
    Only if the text matters (or BGG has too few votes) do the copy's and the note's language count.
    """
    text = LANG_TEXT.get(level)
    if 1 <= level <= LANG_OK:
        return None, f"🌐 {text.capitalize()}: any language works, only the rulebook may differ"
    if ENGLISH.search(notes):
        return None, ""
    if FOREIGN.search(notes):
        return "not an English copy", ""
    written = notes_language(notes)
    if written:
        return f"note is in {written}, so probably not an English copy", ""
    return None, f"⚠️ Language not stated and {text}: ask first" if text else "⚠️ Language not stated: ask first"


def key(name: str) -> str:
    return " ".join(watch.key_words(name))


def wishlist_games(bgg: list[dict], extra: list[dict], ranked: list[dict]) -> list[dict]:
    """Wishlist games with BGG ids; games.txt prices win. Ids come from the wishlist or ranking."""
    out = {g["id"]: dict(g) for g in bgg}
    by_name = {}
    for g in ranked[::-1] + bgg:       # better rank and wishlist win on equal names
        by_name[key(g["name"])] = g
    for g in extra:
        hit = by_name.get(key(g["name"]))
        if not hit:
            # "Eclipse Second Dawn" -> "Eclipse: Second Dawn for the Galaxy": wishlist only.
            want = set(watch.key_words(g["name"]))
            near = [b for b in bgg if want and want <= set(watch.key_words(b["name"]))]
            hit = near[0] if len(near) == 1 else None
        if not hit:
            print(f"  ! no BGG id found for games.txt entry: {g['name']}")
            continue
        out[hit["id"]] = {"id": hit["id"], "name": hit["name"], "max_price": g["max_price"]}
    return [g for g in out.values() if g["max_price"] is not None]


def fetch_listings(ids: list[str], token: str, levels: dict[str, int]) -> dict[str, list[dict]]:
    headers = {"Authorization": f"Bearer {token}", "User-Agent": watch.USER_AGENT}
    result: dict[str, list[dict]] = {}
    for i in range(0, len(ids), BATCH):
        batch = ids[i : i + BATCH]
        try:
            for attempt in range(5):
                r = requests.get(THING_URL, params={"id": ",".join(batch), "marketplace": 1},
                                 headers=headers, timeout=90)
                if r.status_code not in (202, 429, 500, 502, 503):
                    break
                time.sleep(REQUEST_GAP * (attempt + 2))
            r.raise_for_status()
            if r.status_code != 200:
                raise ValueError(f"status {r.status_code}")
            root = ET.fromstring(r.content)
        except (requests.RequestException, ET.ParseError, ValueError) as e:
            print(f"  ! batch {i // BATCH + 1} failed: {e}")
            time.sleep(REQUEST_GAP)
            continue
        for item in root.findall("item"):
            levels[item.get("id")] = language_level(item)
            result[item.get("id")] = [x for x in map(parse, item.findall("marketplacelistings/listing")) if x]
        time.sleep(REQUEST_GAP)
    return result


def parse(node) -> dict | None:
    """One euro listing, or None if it is unusable."""
    try:
        price = node.find("price")
        if price.get("currency") != "EUR":
            return None
        url = node.find("link").get("href")
        cond, notes = node.find("condition"), node.find("notes")
        text = html.unescape(notes.get("value") or "") if notes is not None else ""
        return {
            "id": url.rstrip("/").rsplit("/", 1)[-1],
            "url": url,
            "price": float(price.get("value")),
            "date": parsedate_to_datetime(node.find("listdate").get("value")),
            "condition": (cond.get("value") or "") if cond is not None else "",
            "notes": re.sub(r"\s+", " ", re.sub(r"\[/?[^\]]*\]", " ", text)).strip(),
        }
    except (AttributeError, TypeError, ValueError):
        return None


def is_whole_game(lst: dict) -> bool:
    return lst["price"] >= MIN_PRICE and not NOT_THE_GAME.search(NOT_MISSING.sub(" ", lst["notes"]))


def shipping_problem(notes: str) -> str | None:
    """Why this seller probably won't ship to the Netherlands, or None if unclear or fine."""
    if DUTCH.search(notes):
        return None
    if FROM_OUTSIDE.search(notes):
        return "outside Europe"
    if REACHES_NL.search(notes):
        return None
    if NO_ABROAD.search(notes):
        return "no international shipping"
    if PICKUP_ONLY.search(notes):
        return "pickup only"
    if any(SHIP_WORD.search(part) and ONE_COUNTRY.search(part) for part in re.split(r"[.!?;](?:\s|$)", notes)):
        return "one country only"
    return None


def find_matches(games: list[dict], listings: dict, seen: dict, now: datetime, levels: dict) -> list[dict]:
    """Games with max_price use that; the others are compared with BGG's typical euro price."""
    out = []
    for g in games:
        strict = g.get("max_price") is None and g.get("rank", 0) >= STRICT_FROM_RANK
        ratio, need = (STRICT_RATIO, STRICT_COMPARABLES) if strict else (DEAL_RATIO, MIN_COMPARABLES)
        usable = [x for x in listings.get(g["id"], []) if is_whole_game(x)]
        for x in usable:
            total = x["price"] + SHIPPING
            others = [o["price"] for o in usable
                      if o["id"] != x["id"] and (now - o["date"]).days <= TYPICAL_DAYS]
            typical = statistics.median(others) if len(others) >= need else None
            if g.get("max_price") is not None:
                ok = total <= g["max_price"] or (
                    typical is not None and x["price"] <= OVER_MAX_LIMIT and total <= WISH_RATIO * (typical + SHIPPING))
            else:
                ok = typical is not None and total <= ratio * (typical + SHIPPING)
            if not ok or (now - x["date"]).days > MAX_AGE_DAYS:
                continue
            old = seen.get(x["id"])
            if old and x["price"] >= old[0]:   # alert again only if the price drops
                continue
            level = levels.get(g["id"], 0)
            why, language = language_check(level, x["notes"])
            why = why or shipping_problem(x["notes"])
            if why:
                print(f"  skipped ({why}): €{x['price']:.2f} {g['name']} | {x['notes'][:160]}")
                continue
            out.append({**x, "game": g, "typical": typical, "level": level, "language": language})
    return sorted(out, key=lambda m: m["price"])


def post(webhook: str, matches: list[dict], label: str) -> None:
    n = len(matches)
    watch.send_discord(webhook, {"content": f"{watch.discord_mention()} 🎲 **BGG marketplace · {label}: "
                                            f"{n} new listing{'s' if n != 1 else ''}**"})
    embeds = []
    for m in matches:
        g = m["game"]
        line = f"**€{m['price']:.2f}** + shipping"
        if g.get("max_price") is not None:
            line += f" · max €{g['max_price']:.0f}"
            if m["price"] + SHIPPING > g["max_price"]:
                line += " (over your max with shipping, but cheap for BGG)"
        if m["typical"]:
            line += f" · typically ~€{m['typical']:.0f} on BGG"
        cond = CONDITIONS.get(m["condition"], m["condition"] or "condition unknown")
        desc = f"{line}\n{cond} · listed {m['date']:%d %b %Y}"
        if m["language"]:
            desc += f"\n{m['language']}"
        if m["notes"]:
            desc += f"\n> {m['notes'][:300]}"
        embeds.append({"title": g["name"][:256], "url": m["url"], "description": desc,
                       "color": watch.COLOR_GOOD, "footer": {"text": "Powered by BGG"}})
    for i in range(0, len(embeds), 10):
        watch.send_discord(webhook, {"embeds": embeds[i : i + 10]})


def main() -> int:
    token, user = os.environ.get("BGG_TOKEN"), os.environ.get("BGG_USERNAME")
    webhook = os.environ.get("DISCORD_WEBHOOK_URL")
    dry_run = os.environ.get("DRY_RUN") == "1"
    if not token or not user or not (webhook or dry_run):
        print("Set BGG_TOKEN, BGG_USERNAME and DISCORD_WEBHOOK_URL (or DRY_RUN=1).", file=sys.stderr)
        return 2

    with deals.BGG_TOP_FILE.open(encoding="utf-8") as f:
        ranked = [{"id": r["id"], "name": r["name"], "rank": int(r["rank"])} for r in csv.DictReader(f)]
    wish = wishlist_games(watch.fetch_wishlist(user, token), watch.load_games_file(), ranked)
    owned = {key(n) for n in deals.load_name_list(watch.GAMES_FILE.with_name("skip.txt"))}
    wish_ids = {g["id"] for g in wish}
    rest = [g for g in ranked if g["rank"] <= WIDE_N and g["id"] not in wish_ids and key(g["name"]) not in owned]
    top = [g for g in rest if g["rank"] <= TOP_N]
    seen = deals.load_json(SEEN_FILE, {})
    today = datetime.now(ZoneInfo("Europe/Amsterdam"))
    marker = f"wide:{today:%Y-%m-%d}"
    wide_due = dry_run or (today.hour >= WIDE_FROM_HOUR and marker not in seen)
    wide = [g for g in rest if g["rank"] > TOP_N] if wide_due else []
    print(f"{len(wish)} wishlist games, {len(top)} other top-{TOP_N} games, {len(wide)} games ranked {TOP_N + 1}-{WIDE_N}.")

    levels: dict[str, int] = {}
    listings = fetch_listings([g["id"] for g in wish + top + wide], token, levels)
    counts = [sum(1 for v in levels.values() if v == i) for i in range(6)]
    print("language levels (unknown, 1-5):", counts)
    print(f"{sum(map(len, listings.values()))} euro listings for {len(listings)} games.")
    if not listings:
        print("BGG returned nothing.", file=sys.stderr)
        return 1

    if os.environ.get("AUDIT") == "1":   # dry runs: how the filters judge all listings, with samples
        groups: dict[str, set] = {}
        for gid, ls in listings.items():
            for n in {x["notes"] for x in ls if x["notes"]}:
                why, line = language_check(levels.get(gid, 0), n)
                groups.setdefault(why or shipping_problem(n) or f"KEEP {line[:2]}", set()).add(n[:140])
        for why, notes in sorted(groups.items()):
            print(f"AUDIT {len(notes)} x {why}")
            for n in random.Random(1).sample(sorted(notes), min(AUDIT_SAMPLES, len(notes))):
                print(f"AUDIT   {why} | {n}")

    now = datetime.now(timezone.utc)
    deals_hook = os.environ.get("DISCORD_DEALS_WEBHOOK_URL") or webhook
    for games, hook, label in ((wish, webhook, "wishlist"), (top, deals_hook, f"top {TOP_N}"),
                               (wide, deals_hook, f"rank {TOP_N + 1}-{WIDE_N}")):
        matches = find_matches(games, listings, seen, now, levels)
        print(f"{label}: {len(matches)} new")
        for m in matches:
            typ = f"~€{m['typical']:.0f}" if m["typical"] else "?"
            print(f"  €{m['price']:.2f} (max {m['game'].get('max_price')}, typical {typ}) "
                  f"#{m['game'].get('rank', '-')} {m['game']['name']} | text {m['level'] or '?'} | {m['condition']} | {m['date']:%Y-%m-%d} | {m['notes'][:120]}")
        if label == "wishlist":
            print("  closest recent listings (price minus what you'd pay after shipping):")
            near = [(x["price"] + SHIPPING - g["max_price"], x["price"], g) for g in games
                    for x in listings.get(g["id"], []) if is_whole_game(x) and (now - x["date"]).days <= MAX_AGE_DAYS]
            for over, price, g in sorted(near, key=lambda n: n[0])[:8]:
                print(f"    {over:+.0f} | €{price:.0f} (max €{g['max_price']:.0f}) {g['name']}")
        matches = matches[:MAX_ALERTS]      # the rest follow in the next run
        if matches and not dry_run:
            post(hook, matches, label)
            for m in matches:
                seen[m["id"]] = [m["price"], int(now.timestamp())]
            deals.save_json(SEEN_FILE, seen)
    # Done for today only if BGG answered for most of the games.
    if wide and sum(g["id"] in listings for g in wide) >= 0.8 * len(wide):
        seen[marker] = [0, int(now.timestamp())]
    if not dry_run:
        cutoff = now.timestamp() - SEEN_KEEP_DAYS * 86400
        deals.save_json(SEEN_FILE, {k: v for k, v in seen.items() if v[1] >= cutoff})
    return 0


if __name__ == "__main__":
    sys.exit(main())
