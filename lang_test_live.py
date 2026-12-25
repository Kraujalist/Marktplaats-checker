"""Temporary: dry run of all three scripts with the new language check. Posts nothing, saves nothing."""
import os, sys
import bgg_market as bm, deals, language, watch
assert os.environ["DRY_RUN"] == "1"
real = language.check_ad
def shown(info, title, desc):
    why, line = real(info, title, desc)
    print(f"CHECK|{info}|{why or line}|{title[:70]}|{desc[:110]!r}")
    return why, line
language.check_ad = shown

if sys.argv[1] == "wish":
    watch.load_seen = lambda: set()            # judge everything that is for sale now
    code = watch.main()
elif sys.argv[1] == "deals":
    deals.SEEN_FILE = deals.HERE / "none.json"
    deals.SCAN_MAX_PAGES, deals.MAX_PRICE_LOOKUPS = 4, 15
    code = deals.main()
else:
    def old(bgg, extra, ranked):               # the code before the change, to compare
        out = {g["id"]: dict(g) for g in bgg}
        by_name = {}
        for g in ranked[::-1] + bgg:
            by_name[bm.key(g["name"])] = g
        for g in extra:
            hit = by_name.get(bm.key(g["name"]))
            if not hit:
                want = set(watch.key_words(g["name"]))
                near = [b for b in bgg if want and want <= set(watch.key_words(b["name"]))]
                hit = near[0] if len(near) == 1 else None
            if hit:
                out[hit["id"]] = {"id": hit["id"], "name": hit["name"], "max_price": g["max_price"]}
        return [g for g in out.values() if g["max_price"] is not None]
    new = bm.wishlist_games
    def both(bgg, extra, ranked):
        a, b = old(bgg, extra, ranked), new(bgg, extra, ranked)
        print("wishlist mapping unchanged:", a == b, len(a), len(b))
        return b
    bm.wishlist_games, bm.WIDE_N = both, bm.TOP_N   # wishlist and top 150 only
    code = bm.main()
sys.exit(code)
