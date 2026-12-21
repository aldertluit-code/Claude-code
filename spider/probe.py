#!/usr/bin/env python3
"""Test of de spider een prijs uit een of meer productlinks haalt, zonder iets op te slaan.

    python3 spider/probe.py <url> [<url> ...]
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from spider import CONFIG, check_shop  # noqa: E402

product = json.loads(CONFIG.read_text())["product"]
for url in sys.argv[1:]:
    if url.startswith("dump:"):  # volledige debug-uitvoer voor een willekeurige link
        from spider import dump
        dump(url[5:])
        continue
    price, avail, how, sstat = check_shop(url, product.get("sku"), product.get("colour_keywords"),
                                          product.get("price_range"), product.get("size"))
    status = f"€ {price:.2f} {'op voorraad' if avail else 'uitverkocht/onbekend'}" if price else "GEEN PRIJS"
    print(f"{status:<28} {url}\n{'':<28} {how} [maat: {sstat}]")
