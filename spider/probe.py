#!/usr/bin/env python3
"""Test of de spider een prijs uit een of meer productlinks haalt, zonder iets op te slaan.

    python3 spider/probe.py <url> [<url> ...]
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from spider import CONFIG, check_shop  # noqa: E402

cfg = json.loads(CONFIG.read_text())
product = cfg["product"]
# Een winkel met een eigen kleurfilter (zoals SVD: "Black") wordt met dat filter getest;
# "kleur=<woord>,<woord>@<url>" test een nieuwe winkel met dat kleurfilter.
shop_colours = {s["url"].split("?")[0]: s["colour_keywords"] for s in cfg["shops"] if "colour_keywords" in s}
for url in sys.argv[1:]:
    if url.startswith("dump:"):  # volledige debug-uitvoer voor een willekeurige link
        from spider import dump
        dump(url[5:])
        continue
    colours = shop_colours.get(url.split("?")[0], product.get("colour_keywords"))
    if url.startswith("kleur=") and "@" in url:
        spec, url = url[6:].split("@", 1)
        colours = [c.strip() for c in spec.split(",") if c.strip()]
    price, avail, how, sstat = check_shop(url, product.get("sku"), colours,
                                          product.get("price_range"), product.get("size"))
    status = f"€ {price:.2f} {'op voorraad' if avail else 'uitverkocht/onbekend'}" if price else "GEEN PRIJS"
    print(f"{status:<28} {url}\n{'':<28} {how} [maat: {sstat}]")
