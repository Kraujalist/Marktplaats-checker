# BGG wishlist → Marktplaats → Discord

Checks your BoardGameGeek wishlist on Marktplaats once a day and pings Discord
when a game shows up at or under your max price. Each listing is only sent once.

## Setup (about 10 minutes)

1. **BGG token**: register an app at <https://boardgamegeek.com/applications>
   (non-commercial, personal use) and copy the token.
2. **Discord webhook**: in your server, go to *Channel settings → Integrations → Webhooks →
   New Webhook → Copy Webhook URL*.
3. **Set prices on BGG**: edit each wishlist item and put this in the comment:
   - `max: 25`
   - with a custom search text: `max: 25 | q: splendor duel`
   
   Games without `max:` default to €15 (change `DEFAULT_MAX_PRICE` in watch.py).
4. **GitHub repo**: create a **private** repo and upload `watch.py`, `language.py` and
   `.github/workflows/daily.yml`.
5. **Secrets**: in the repo, go to *Settings → Secrets and variables → Actions → New repository secret*
   and add:
   - `BGG_USERNAME`
   - `BGG_TOKEN`
   - `DISCORD_WEBHOOK_URL`
6. **Test**: go to *Actions → Daily Marktplaats check → Run workflow*.

## No BGG token yet? Use games.txt

`games.txt` lists games to check, one per line, optionally with a price:

```
Splendor Duel, 20
Lost Cities
```

It works without BGG secrets, and alongside the BGG wishlist once you add them
(for the same game, games.txt wins).

## Testing locally

```bash
pip install requests
BGG_USERNAME=you BGG_TOKEN=xxx DRY_RUN=1 python watch.py
```

## Notes

- Matching works like this: every significant word of the game name (or your `q:`) must appear in
  the listing title. If a Dutch listing uses a different title, set `q:` to that title.
- Bid listings ("bieden") are included when they show a price, and are labelled.
- Marktplaats has no official API. The script uses the JSON endpoint their website uses,
  so it can break if they change it. If GitHub's servers get blocked, run it on your own
  machine with cron instead.
- First run: everything currently listed under your price gets sent once.

## Language check (Marktplaats alerts)

`language.py` checks the game first and the copy second, for the wishlist checker and the deal scanner:

- BGG's language dependence poll says the game has little or no text: any copy is fine.
- The text matters: copies the ad describes as Dutch, German, French etc. are skipped. "999 Games",
  "White Goblin" and "Clipper" count as Dutch, because those publishers make Dutch editions.
- The ad doesn't say: you still get the alert. It says "probably Dutch" if BGG lists a Dutch edition
  of the game, and "probably English" if not.
- Too few votes on BGG, or BGG doesn't answer: nothing is skipped, the alert says so.

## Deal scanner (games not on your wishlist)

`deals.py` runs right after every check (`.github/workflows/deals.yml`). It reads the newest
board/card game listings, recognises games from BGG's top 1000 (`bgg_top.csv`, refreshed
weekly from a public daily snapshot of BGG's rankings), and alerts when a listing is at least
40% below the usual Marktplaats asking price for that game. Cheap collections
("partij bordspellen") are flagged too.

- `skip.txt`: games it never alerts on (the ones you own). Wishlist games in `games.txt` are
  left to the wishlist checker.
- Settings (top N, discount, lots) are at the top of `deals.py`.
- Optional secret `DISCORD_DEALS_WEBHOOK_URL` sends deals to a separate channel; without it they
  go to the normal webhook.
- Test without posting: Actions → Deal scanner → Run workflow → tick "dry run".

## BGG marketplace

`bgg_market.py` runs after every Marktplaats check and reads euro listings from BGG's official
API, for your wishlist (max price minus €10 assumed shipping,
or at most 70% of the typical euro price) and BGG's top 150 (at most 60% of
the typical euro price on BGG, shipping included). Ranks 151-1000 are
checked once a day (from rank 501: at most 50%), with at most 20 alerts a day. Listings older than 60 days are ignored.
Settings are at the top of the file.
Language: BGG's language dependence poll comes first. If the game has little or no text, any copy is
fine and the note's language is ignored. Otherwise copies described as non-English are skipped, and so
are notes written in German, Italian, French, Spanish, Polish or Russian that don't mention English.
If the language is unclear, the alert says so.
