#!/usr/bin/env python3
"""Test of de spider een prijs uit een of meer productlinks haalt, zonder iets op te slaan.

    python3 spider/probe.py <url> [<url> ...]
    python3 spider/probe.py product=gtx <url>              # test tegen de XT-6 GTX
    python3 spider/probe.py kleur=black,negro@<url>       # eigen kleurfilter
    python3 spider/probe.py dump:<url>                    # volledige debug-uitvoer

Een link die al in een productbestand staat, wordt met de instellingen van die winkel getest.
Zonder product= wordt een nieuwe link tegen de gewone XT-6 getest.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from spider import check_shop, load_products, shop_size  # noqa: E402

products = {p["id"]: p for p in load_products()}
known = {s["url"].split("?")[0]: (pid, s) for pid, p in products.items() for s in p["cfg"]["shops"]}
current = next(iter(products))

for arg in sys.argv[1:]:
    if arg.startswith("dump:"):
        from spider import dump
        try:
            dump(arg[5:])
        except OSError as e:
            print(f"== {arg[5:]}: {e}")
        continue
    if arg.startswith("product="):
        current = arg.split("=", 1)[1]
        if current not in products:
            sys.exit(f"Onbekend product '{current}'; kies uit {', '.join(products)}")
        continue
    url, colours, pid, shop = arg, None, current, {}
    if arg.startswith("kleur=") and "@" in arg:
        spec, url = arg[6:].split("@", 1)
        colours = [c.strip() for c in spec.split(",") if c.strip()]
    if url.split("?")[0] in known:
        pid, shop = known[url.split("?")[0]]
    p = products[pid]["cfg"]["product"]
    if colours is None:
        colours = None if shop.get("colour_checked") else shop.get("colour_keywords", p.get("colour_keywords"))
    price, avail, how, sstat = check_shop(url, p.get("sku"), colours, p.get("price_range"),
                                          shop_size(p.get("size"), shop), p.get("model"))
    status = f"€ {price:.2f} {'op voorraad' if avail else 'uitverkocht/onbekend'}" if price else "GEEN PRIJS"
    print(f"{status:<28} [{pid}] {url}\n{'':<28} {how} [maat: {sstat}]")
