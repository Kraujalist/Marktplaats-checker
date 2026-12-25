"""
Does the language of a copy matter? Shared by watch.py, deals.py and bgg_market.py.

The game comes first: BGG's language dependence poll says how much text it has. With little or no
text any copy works. Only if the text matters does it count which language the ad says the copy is in.
"""

from __future__ import annotations

import re
import time
import xml.etree.ElementTree as ET

import requests

THING_URL = "https://boardgamegeek.com/xmlapi2/thing"
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; bgg-marktplaats-watch/1.0; personal use)"}

# BGG's poll: 1 no text, 2 a little (easy to memorise), 3 moderate, 4 extensive,
# 5 unplayable in another language. 0 = too few votes.
LANG_OK = 2            # up to this level, copies in other languages are kept
LANG_MIN_VOTES = 5
LANG_TEXT = {1: "No text in the game", 2: "Very little text in the game", 3: "there's some text in the game",
             4: "there's a lot of text in the game", 5: "it's unplayable in the wrong language"}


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


def game_info(ids: list[str], token: str) -> dict[str, tuple[int, bool]]:
    """BGG id -> (text level, has a Dutch edition). Games BGG didn't answer for are left out."""
    out: dict[str, tuple[int, bool]] = {}
    ids = sorted(set(ids))
    for i in range(0, len(ids), 20):           # BGG's maximum per request
        for attempt in range(4):
            if i or attempt:
                time.sleep(5 * (attempt + 1))
            try:
                r = requests.get(THING_URL, params={"id": ",".join(ids[i : i + 20]), "versions": 1},
                                 headers={**HEADERS, "Authorization": f"Bearer {token}"}, timeout=90)
                if r.status_code != 200:
                    continue
                items = ET.fromstring(r.content).findall("item")
            except (requests.RequestException, ET.ParseError):
                continue
            for item in items:
                editions = item.findall("versions/item/link[@type='language']")
                out[item.get("id")] = (language_level(item), any(e.get("value") == "Dutch" for e in editions))
            break
    return out


# ------------------------------------------------------------ what a Marktplaats ad says

_EDITION = r"(?:versies?|edities?|uitgaven?|version|edition|copy|exemplaar|talige?)\b"
_NOT_COPY = (r"(?!\s+(?:(?:bord|gezelschaps)?(?:spel(?:len)?|speel\w*))?prij[sz]|\s+spel van het jaar"
             r"|\s+(?:spel)?(?:ontwerper|auteur|designer|winkel|webshop|kampioen|kwaliteit|adres))")
# Words in the title or description. The search results are in lower case, so two-letter codes only
# count between brackets or before "versie"; in the title (which keeps its capitals) also on their own.
_WORDS = {
    "English": rf"\b(?:engels(?:e|\s?talige?)?|english)\b|\b(?:eng|uk|us)[ .-]{{0,2}}{_EDITION}|\ben-{_EDITION}"
               r"|[(\[]\s*eng?\s*[)\]/,+-]",
    "Dutch": rf"\b(?:nederlands(?:e|\s?talige?)?|dutch)\b{_NOT_COPY}|\b(?:nl|ned)[ .-]{{0,3}}{_EDITION}|[(\[]\s*nl\s*[)\]/,+-]"
             # Dutch publishers
             r"|\b999[ -]?games\b|\bwhite[ -]?goblin\b|\bclipper games\b|(?:\b(?:door|van|uitgever)|[-–(])\s*clipper\b",
    "German": rf"\b(?:duits(?:e|\s?talige?)?|deutsche?\w?|german)\b{_NOT_COPY}",
    "French": rf"\bfrans(?:e|\s?talige?)\b{_NOT_COPY}|\bin het frans\b|[(/]\s*frans\b|\bfrans\s*[)/]|\bfrench\b",
    "Italian": r"\bitaliaans(?:e|\s?talige?)?\b|\bitalian\b",
    "Spanish": r"\bspaans(?:e|\s?talige?)?\b|\bspanish\b",
}
_TITLE_CODES = {
    # "EN" is also Dutch for "and": skip it before a word in capitals or a number ("NIEUW EN COMPLEET").
    "English": r"\bENG\b|\bEN\b(?!\s+(?!VERSI|EDITI)[A-ZÀ-Ý0-9]{2,}|\s+\d)",
    "Dutch": r"(?<!binnen )(?<!heel )\b(?:NL|NED)\b", "German": r"[(\[/]\s*DE\s*[)\]/,]", "French": r"\bFR\b",
}
WORDS = {lang: re.compile(p, re.I) for lang, p in _WORDS.items()}
TITLE_CODES = {lang: re.compile(p) for lang, p in _TITLE_CODES.items()}
_ANY = r"(?:nederlands|engels|duits|frans|english|dutch|german)"
_OTHER = r"(?:nederlands|duits|frans|dutch|german|nl)\w*"
_RULES = (r"(?:(?:spel)?(?:regels?|regelboek\w*|handleiding\w*|uitleg|beschrijving\w*|vertaling\w*)"
          r"|gebruiksaanwijzing|rule\w*|translation\w*)\b")
# Text that names a language but not the copy's: "Nederlandse spelregels", "handleiding in het Duits",
# "geen Nederlandse versie", "🇳🇱 Nederlands" or "English below" above one half of a bilingual ad.
NOT_ABOUT_COPY = re.compile(
    rf"\b{_OTHER}[ -]{{1,2}}(?:talige? )?{_RULES}"
    rf"|\b{_RULES}[ :(-]{{1,3}}(?:(?:is|zijn|in|het|de|\d talen|waaronder) ){{0,4}}{_OTHER}\b"
    rf"|\b(?:geen|niet|not)\b (?:(?:een|de|in|het|the|a) ){{0,2}}{_ANY}\w*"
    rf"|[\U0001F1E6-\U0001F1FF]{{2}}\s*{_ANY}\b(?!\s*{_EDITION})"
    rf"|\b{_ANY}\b(?: (?:text|tekst|version|versie|description|beschrijving|is|see|zie)){{0,2}} (?:below|hieronder|onderaan)\b"
    r"|\bfor english\b", re.I)


LANGUAGE_FREE = re.compile(r"(?<!niet )(?<!not )\b(?:taal[ -]?onafhankelijk|language[ -]independent)", re.I)


def ad_languages(title: str, description: str) -> list[str]:
    """Languages the ad says the copy is in (English first)."""
    text = NOT_ABOUT_COPY.sub(" ", f"{title} | {description}")
    title = NOT_ABOUT_COPY.sub(" ", title)
    return [lang for lang, p in WORDS.items()
            if p.search(text) or (lang in TITLE_CODES and TITLE_CODES[lang].search(title))]


def check_ad(info: tuple[int, bool] | None, title: str, description: str) -> tuple[str | None, str]:
    """(why to skip or None, line for the alert) for a Marktplaats ad; info comes from game_info."""
    if info and 1 <= info[0] <= LANG_OK:
        return None, f"🌐 {LANG_TEXT[info[0]]}: any language works, only the rulebook may differ"
    if LANGUAGE_FREE.search(f"{title} | {description}"):
        return None, "🌐 Language independent, according to the ad"
    found = ad_languages(title, description)
    if "English" in found:
        if len(found) > 1:
            return None, f"⚠️ Ad mentions {' and '.join(found)}: check which copy it is"
        return None, "🌐 English copy, according to the ad"
    stated = f"{'/'.join(found)} copy" if found else "Language not stated"
    if not info:
        return None, f"⚠️ {stated}; couldn't check on BGG how much text the game has"
    level, dutch_edition = info
    if not level:
        return None, f"⚠️ {stated}; BGG doesn't know yet how much text the game has"
    if found:
        return f"{stated}, and {LANG_TEXT[level]}", ""
    # From 443 real ads (Dec 2026): if the language was known, it was English in 14 of 14 ads for games
    # without a Dutch edition on BGG, and Dutch in about 80% of the ads for the others.
    if dutch_edition:
        return None, f"⚠️ {stated}, probably Dutch, and {LANG_TEXT[level]}: check the photos or ask"
    return None, f"🌐 {stated}, probably English: BGG lists no Dutch edition"


def check_ads(ads: list[dict], token: str | None) -> list[dict]:
    """Drop ads for copies in another language of games where the text matters, and give the others a
    "language" line for the alert. Each ad needs a title, description, price and bgg_id (or None)."""
    if not token:
        print("No BGG_TOKEN: the language isn't checked.")
    if not ads or not token:
        return ads
    info = game_info([a["bgg_id"] for a in ads if a["bgg_id"]], token)
    kept = []
    for a in ads:
        why, line = check_ad(info.get(a["bgg_id"]), a["title"], a.get("description", ""))
        if why:
            print(f"  skipped ({why}): €{a['price']:.2f} {a['title'][:70]}")
        else:
            kept.append({**a, "language": line})
    return kept
