#!/usr/bin/env python3
"""Prijsradar-spider.

Haalt voor elke winkel in shops.json de productpagina op, leest de prijs en
voorraad uit schema.org JSON-LD (of uit og/product-meta-tags als fallback)
en voegt per winkel één meting per dag toe aan docs/prices.json.

Gebruik:
    python3 spider/spider.py            # alle winkels
    python3 spider/spider.py --dry-run  # alleen tonen, niets wegschrijven

Alleen de standaardbibliotheek; geen pip install nodig.
"""
from __future__ import annotations

import argparse
import html as htmllib
from collections import Counter
import datetime as dt
import gzip
import json
import re
import sys
import time
import urllib.error
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "spider" / "shops.json"
OUTPUT = ROOT / "docs" / "prices.json"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/130.0 Safari/537.36 Prijsradar/1.0",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Upgrade-Insecure-Requests": "1",
    "Accept-Language": "nl-NL,nl;q=0.9,en;q=0.8",
    "Accept-Encoding": "gzip",
}


class _PageParser(HTMLParser):
    """Verzamelt JSON-LD-blokken en relevante meta-tags."""

    def __init__(self) -> None:
        super().__init__()
        self.jsonld: list[str] = []
        self.meta: dict[str, str] = {}
        self._in_ld = False
        self._buf: list[str] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "script" and (a.get("type") or "").lower() == "application/ld+json":
            self._in_ld, self._buf = True, []
        elif tag == "meta":
            key = a.get("property") or a.get("name") or a.get("itemprop")
            if key and a.get("content"):
                self.meta.setdefault(key.lower(), a["content"])
        elif a.get("itemprop") in ("price", "availability", "priceCurrency") and (a.get("content") or a.get("href")):
            self.meta.setdefault("itemprop:" + a["itemprop"].lower(), a.get("content") or a.get("href"))

    def handle_data(self, data):
        if self._in_ld:
            self._buf.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self._in_ld:
            self.jsonld.append("".join(self._buf))
            self._in_ld = False


def _walk(node):
    if isinstance(node, dict):
        yield node
        for v in node.values():
            yield from _walk(v)
    elif isinstance(node, list):
        for v in node:
            yield from _walk(v)


def _to_float(value) -> float | None:
    if value is None:
        return None
    s = str(value).strip().replace("€", "").replace(" ", "")
    if "," in s and "." in s:          # 1.234,56
        s = s.replace(".", "").replace(",", ".")
    elif "," in s:                      # 174,95
        s = s.replace(",", ".")
    m = re.search(r"\d+(\.\d+)?", s)
    return float(m.group()) if m else None


def representative(prices: list[float], stock: list[bool]) -> tuple[float, bool, str]:
    """Kies de prijs die voor de meeste maten geldt, niet die van één afwijkende maat.

    Winkels als Asphaltgold geven elke maat een eigen prijs; een uitschieter in
    maat 35 1/3 is geen prijs waar je de schoen voor kunt kopen."""
    pool = [p for p, s in zip(prices, stock) if s] or prices
    counts = Counter(round(p, 2) for p in pool)
    top = max(counts.values())
    price = min(p for p, c in counts.items() if c == top)
    note = ""
    if len(counts) > 1 and min(pool) < price:
        note = f"; sommige maten vanaf € {min(pool):.2f}"
    return price, any(stock), note


GTIN_KEYS = ("gtin", "gtin13", "gtin12", "gtin14", "gtin8", "ean", "barcode", "sku", "mpn")


def norm_size(text) -> str:
    """'Schoenmaat 47⅓', 'EU 47 1/3' en '47 1/3' worden allemaal '47 1/3'."""
    t = str(text or "").lower().replace("⅓", " 1/3").replace("⅔", " 2/3")
    t = re.sub(r"\b(schoenmaat|maat|size|eu)\b\s*:?", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def size_matches(node: dict, size: dict) -> bool:
    """Hoort dit product/deze offer/variant bij de gezochte maat? Eerst op EAN, dan op label."""
    gtins = {g.lstrip("0") for g in size.get("gtin", [])}
    for k in GTIN_KEYS:
        v = str(node.get(k) or "").strip()
        if v.isdigit() and v.lstrip("0") in gtins:
            return True
    label = norm_size(size["label"])
    if norm_size(node.get("size")) == label or norm_size(node.get("title")) == label:
        return True
    name = norm_size(node.get("name"))
    return bool(re.search(r"(^|[\s\-/])" + re.escape(label) + r"($|[\s/])", name))


def size_aware(node: dict) -> bool:
    """Geeft dit product/deze offer maatinformatie (een maat of een EAN)?"""
    return bool(node.get("size")) or any(
        str(node.get(k) or "").isdigit() for k in ("gtin", "gtin13", "gtin12", "gtin14", "gtin8", "ean", "barcode"))


def extract(html: str, sku: str | None = None, colours: list[str] | None = None,
            size: dict | None = None) -> tuple[float | None, bool | None, str, str]:
    """Geeft (prijs in EUR, op voorraad, uitleg, maatstatus) terug.

    maatstatus: 'match' (prijs/voorraad van jouw maat), 'missing' (winkel toont maten,
    maar niet die van jou), 'unknown' (pagina zegt niets over maten)."""
    p = _PageParser()
    p.feed(html)

    products, loose_offers, types_seen = [], [], set()
    for raw in p.jsonld:
        try:
            data = json.loads(raw.strip())
        except json.JSONDecodeError:
            continue
        for node in _walk(data):
            t = node.get("@type")
            types = t if isinstance(t, list) else [t]
            types_seen.update(x for x in types if isinstance(x, str))
            if "Product" in types or "ProductGroup" in types:
                products.append(node)
            elif ("Offer" in types or "AggregateOffer" in types) and not products:
                loose_offers.append(node)

    def matches(prod) -> bool:
        blob = " ".join(str(prod.get(k, "")) for k in ("sku", "mpn", "productID", "name", "model")).lower()
        blob += " " + json.dumps(prod.get("hasVariant", ""))[:5000].lower()
        return bool((sku and sku.lower() in blob) or re.search(r"xt[\s-]?6(?!\d)", blob))

    # Alleen offers van het juiste product, niet van "ook bekeken"-blokken.
    chosen = [pr for pr in products if matches(pr)]

    # Winkels als Foot Locker zetten alle kleuren als los product op de pagina.
    # Staat er een kleur bij, dan tellen alleen varianten in de gezochte kleur.
    with_colour = [pr for pr in chosen if pr.get("color")]
    if colours and with_colour:
        chosen = [pr for pr in with_colour
                  if any(c.lower() in str(pr["color"]).lower() for c in colours)]
        if not chosen:
            seen = sorted({str(pr["color"]) for pr in with_colour})
            return None, None, f"geen variant in kleur {colours}; wel: {seen}", "unknown"
    product_name = (min((pr.get("name", "?") for pr in chosen), key=len) if chosen else None)
    offers = [n for pr in chosen for n in _walk(pr)
              if isinstance(n, dict) and n.get("@type") in ("Offer", "AggregateOffer")]
    if not products:
        offers = loose_offers

    size_status = "unknown"
    if size and products:
        # Ook de maatvarianten onder een ProductGroup (Zalando: hasVariant).
        nodes = [n for pr in chosen for n in _walk(pr)
                 if isinstance(n, dict) and n.get("@type") in ("Product", "ProductGroup")]
        pairs = [(pr, o) for pr in nodes for o in _walk(pr.get("offers", {}))
                 if isinstance(o, dict) and o.get("price") is not None]
        hits = [o for pr, o in pairs if size_matches(pr, size) or size_matches(o, size)]
        if hits:
            offers, size_status = hits, "match"
        elif any(size_aware(pr) or size_aware(o) for pr, o in pairs):
            size_status = "missing"

    def collect(only_sku: bool):
        prices, stock = [], []
        for o in offers:
            cur = (o.get("priceCurrency") or "EUR").upper()
            if cur != "EUR":
                continue
            if only_sku and sku and sku.lower() not in str(o.get("sku", "")).lower():
                continue
            price = _to_float(o.get("price") or o.get("lowPrice"))
            if price:
                prices.append(price)
                avail = str(o.get("availability", ""))
                stock.append("InStock" in avail or "LimitedAvailability" in avail)
        return prices, stock

    # Eerst offers met ons artikelnummer; zet de winkel EAN's als SKU, dan alle offers.
    prices, stock = collect(True)
    if not prices:
        prices, stock = collect(False)
    if prices:
        price, avail, note = representative(prices, stock)
        if size_status == "match":
            note = f"; maat {size['label']}"
        elif size_status == "missing":
            avail, note = False, f"; maat {size['label']} staat er niet bij"
        return price, avail, f"json-ld: {product_name or 'losse offers'}{note}", size_status

    # Fallback: Open Graph / product-meta / microdata
    meta_cur = (p.meta.get("product:price:currency") or p.meta.get("og:price:currency")
                or p.meta.get("itemprop:pricecurrency") or p.meta.get("pricecurrency") or "").upper()
    if meta_cur and meta_cur != "EUR":
        return None, None, f"meta-prijs is in {meta_cur}", "unknown"
    for key in ("product:price:amount", "og:price:amount", "itemprop:price", "price"):
        if key in p.meta and _to_float(p.meta[key]):
            avail = (p.meta.get("product:availability", "") + p.meta.get("og:availability", "")
                     + p.meta.get("itemprop:availability", "")).lower()
            return _to_float(p.meta[key]), ("instock" in avail or "in stock" in avail), key, "unknown"

    other = sorted({str(o.get("priceCurrency")).upper() for o in offers
                    if o.get("priceCurrency") and str(o.get("priceCurrency")).upper() != "EUR"})
    if other:
        return None, None, f"json-ld-prijs is in {', '.join(other)}", "unknown"

    price_keys = sorted(k for k in p.meta if "price" in k)
    why = (f"{len(p.jsonld)} JSON-LD-blok(ken), {len(products)} product(en), types={sorted(types_seen) or '-'}, "
           f"prijs-meta={price_keys or '-'}, html={len(html)} tekens")
    return None, None, why, "unknown"


def shopify(url: str, sku: str | None = None, colours: list[str] | None = None,
            html: str | None = None, size: dict | None = None) -> tuple[float | None, bool | None, str, str]:
    """Shopify-winkels geven productdata als JSON op <product-url>.js.

    Controleert dat het om de juiste schoen en kleur gaat en dat de winkel in
    euro's rekent (Shopify.currency in de pagina)."""
    if "/products/" not in url:
        return None, None, "geen Shopify-productlink", "unknown"
    try:
        data = json.loads(fetch(url.split("?")[0].rstrip("/") + ".js"))
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as e:
        return None, None, f"shopify .js: {e}", "unknown"

    if html is None:
        try:
            html = fetch(url)
        except (urllib.error.URLError, TimeoutError, OSError):
            html = ""
    m = re.search(r'Shopify\.currency\s*=\s*\{\s*"active"\s*:\s*"(\w+)"', html or "")
    currency = m.group(1).upper() if m else None
    if currency and currency != "EUR":
        return None, None, f"shopify: winkel rekent in {currency}", "unknown"

    variants = data.get("variants") or []
    blob = " ".join([str(data.get(k, "")) for k in ("title", "handle", "vendor")]
                    + [str(t) for t in data.get("tags", [])]
                    + [f"{v.get('title', '')} {v.get('sku', '')}" for v in variants]).lower()
    if not ((sku and sku.lower() in blob) or (colours and any(c.lower() in blob for c in colours))):
        return None, None, f"shopify: '{data.get('title')}' lijkt een ander product of andere kleur", "unknown"

    # Hebben de varianten zelf een kleur, houd dan alleen de gezochte kleur over.
    if colours:
        coloured = [v for v in variants if any(c.lower() in f"{v.get('title', '')} {v.get('sku', '')}".lower()
                                               for c in colours)]
        variants = coloured or variants

    size_status, size_note = "unknown", ""
    if size:
        hits = [v for v in variants if size_matches(v, size)]
        eu_like = any(re.search(r"1/3|2/3|\b(3[5-9]|4\d)\b", str(v.get("title", ""))) for v in variants)
        if hits:
            variants, size_status, size_note = hits, "match", f"; maat {size['label']}"
        elif eu_like or any(size_aware(v) for v in variants):
            size_status, size_note = "missing", f"; maat {size['label']} staat er niet bij"

    priced = [v for v in variants if v.get("price")]
    if not priced:
        return None, None, "shopify: geen prijs", "unknown"
    price, live, extra = representative([v["price"] / 100 for v in priced],
                                        [bool(v.get("available")) for v in priced])
    note = "shopify" + ("" if currency else " (valuta niet gevonden, EUR aangenomen)")
    if size_status == "missing":
        live = False
    return price, live, f"{note}: {data.get('title')}{size_note or extra}", size_status


def woocommerce(html: str, size: dict | None) -> tuple[float | None, bool | None, str, str]:
    """WooCommerce-winkels (o.a. Ultimate Sneaker Store) zetten voorraad en prijs per maat
    in data-product_variations op het bestelformulier."""
    m = re.search(r'data-product_variations="([^"]*)"', html or "")
    if not m:
        return None, None, "geen WooCommerce-varianten", "unknown"
    try:
        variations = json.loads(htmllib.unescape(m.group(1)))
    except json.JSONDecodeError:
        return None, None, "WooCommerce-varianten niet leesbaar (laadt via ajax)", "unknown"
    if not isinstance(variations, list) or not variations:
        return None, None, "WooCommerce-varianten leeg (laadt via ajax)", "unknown"

    def vsize(v):
        attrs = v.get("attributes") or {}
        val = next((str(x) for k, x in attrs.items() if "size" in k or "maat" in k), "")
        return norm_size(val.replace("-1-3", " 1/3").replace("-2-3", " 2/3").replace("-", " "))

    rows = [(vsize(v), float(v.get("display_price") or 0), bool(v.get("is_in_stock")), str(v.get("sku") or ""))
            for v in variations]
    rows = [r for r in rows if r[1]]
    if not rows:
        return None, None, "WooCommerce: geen prijzen", "unknown"
    if size:
        label = norm_size(size["label"])
        gtins = {g.lstrip("0") for g in size.get("gtin", [])}
        hit = [r for r in rows if r[0] == label or (r[3].isdigit() and r[3].lstrip("0") in gtins)]
        if hit:
            return hit[0][1], hit[0][2], f"woocommerce; maat {size['label']}", "match"
        price, _, _ = representative([r[1] for r in rows], [r[2] for r in rows])
        return price, False, f"woocommerce; maat {size['label']} staat er niet bij", "missing"
    price, avail, note = representative([r[1] for r in rows], [r[2] for r in rows])
    return price, avail, f"woocommerce{note}", "unknown"


def fetch(url: str, timeout: int = 20) -> str:
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read()
        if r.headers.get("Content-Encoding") == "gzip":
            body = gzip.decompress(body)
        charset = r.headers.get_content_charset() or "utf-8"
        return body.decode(charset, errors="replace")


def check_shop(url: str, sku, colours, price_range=None,
               size: dict | None = None) -> tuple[float | None, bool | None, str, str]:
    """Probeer JSON-LD/meta, daarna Shopify. Prijzen buiten price_range worden genegeerd."""
    html = None
    try:
        html = fetch(url)
        price, avail, how, sstat = extract(html, sku, colours, size)
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        price, avail, how, sstat = None, None, f"fout: {e}", "unknown"
    # Shopify-data is beter dan een losse meta-tag (voorraad per maat, kleur- en valutacheck),
    # en vult JSON-LD aan als die niets over maten zegt.
    from_jsonld = price is not None and how.startswith("json-ld")
    if "/products/" in url and (not from_jsonld or (size and sstat == "unknown")):
        sp, sa, show, sst = shopify(url, sku, colours, html, size)
        if sp is not None and (not from_jsonld or sst != "unknown"):
            price, avail, how, sstat = sp, sa, show, sst
        elif price is not None and not from_jsonld:
            return None, None, f"meta-prijs € {price:.2f} niet bevestigd ({show})", "unknown"
        elif price is None:
            how = f"{how}; {show}"
    if html and size and sstat == "unknown":
        wp, wa, wh, ws = woocommerce(html, size)
        if wp is not None and ws != "unknown":
            price, avail, how, sstat = wp, wa, f"{how.split(';')[0]}; {wh}", ws
    if price is not None and price_range and not (price_range[0] <= price <= price_range[1]):
        return None, None, f"€ {price:.2f} valt buiten {price_range} ({how}); genegeerd", "unknown"
    return price, avail, how, sstat


def dump(url: str) -> None:
    """Print JSON-LD en prijs/kleur-achtige meta van een pagina, om een winkel te debuggen."""
    html = fetch(url)
    p = _PageParser()
    p.feed(html)
    print(f"== {url}  ({len(html)} tekens, {len(p.jsonld)} JSON-LD-blokken)")
    # Compact overzicht: per product/offer de velden waar een maat in kan staan.
    for raw in p.jsonld:
        try:
            data = json.loads(raw.strip())
        except json.JSONDecodeError:
            continue
        for node in _walk(data):
            t = node.get("@type")
            if t in ("Product", "ProductGroup"):
                offers = [n for n in _walk(node.get("offers", {})) if isinstance(n, dict) and "price" in n][:3]
                print(f"   {t}: name={node.get('name')!r} color={node.get('color')!r} size={node.get('size')!r} "
                      f"sku={node.get('sku')!r} gtin={node.get('gtin13') or node.get('gtin')!r} "
                      f"offers={[(o.get('price'), o.get('priceCurrency'), str(o.get('availability', ''))[-12:], o.get('sku')) for o in offers]}")
    # Cache-headers: krijgt de spider een gecachte (mogelijk verouderde) pagina?
    try:
        req = urllib.request.Request(url, headers=HEADERS, method="HEAD")
        with urllib.request.urlopen(req, timeout=20) as r:
            hdr = {k.lower(): v for k, v in r.headers.items()}
        print("   headers:", {k: v for k, v in hdr.items() if any(w in k for w in
              ("cache", "age", "date", "last-modified", "expires", "cf-", "x-", "server"))})
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        print("   headers:", e)
    am = re.search(r"var mmAvailabilityData\s*=\s*(\{.*?\});", html)
    if am:
        print("   winkelvoorraad per variant-id:", am.group(1)[:1500])
    wm = re.search(r'data-product_variations="([^"]*)"', html)
    if wm:
        try:
            for v in json.loads(htmllib.unescape(wm.group(1))) or []:
                avail = re.sub(r"<[^>]+>", "", str(v.get("availability_html", ""))).strip()
                print(f"   woo variant: {v.get('attributes')} in_stock={v.get('is_in_stock')} "
                      f"max_qty={v.get('max_qty')!r} purchasable={v.get('is_purchasable')} "
                      f"active={v.get('variation_is_active')} prijs={v.get('display_price')} "
                      f"tekst={avail!r} sku={v.get('sku')!r} id={v.get('variation_id')}")
        except (json.JSONDecodeError, TypeError) as e:
            print("   woo varianten niet leesbaar:", e)
    # Maatknoppen zoals de site ze toont (WooCommerce-swatches): uitgeschakelde maten
    for m in re.finditer(r'<(?:input|span|li|div|a)[^>]*(?:pa_size|attribute_pa_size|data-value|swatch)[^>]*>', html):
        tag = m.group(0)
        if "47" in tag or "disabled" in tag or "out" in tag:
            print("   maatknop:", tag[:240])
    if "/products/" in url:
        try:
            js = json.loads(fetch(url.split("?")[0].rstrip("/") + ".js"))
            print("   shopify options:", js.get("options"))
            for v in js.get("variants", [])[:40]:
                print(f"   shopify variant: {v.get('title')!r} sku={v.get('sku')!r} barcode={v.get('barcode')!r} prijs={v.get('price')} beschikbaar={v.get('available')}")
        except Exception as e:  # noqa: BLE001 - alleen debug
            print("   shopify .js:", e)
    for m in sorted(set(re.findall(r"(?i)(?:EU|maat|size)[^<>{}]{0,12}4[5-9](?:[ .,]\d+|\s?[⅓⅔]|\s1/3|\s2/3)?", html)))[:25]:
        print("   maattekst:", m)
    # Context rond maat-achtige tekst (47 1/3, 47⅓, 47.5, UK 11.5 ...) om maatdata buiten JSON-LD te vinden.
    shown = 0
    for m in re.finditer(r"47 ?(?:1/3|1\\u002F3|⅓|-1-3)|193128591274", html):
        ctx = html[max(0, m.start() - 260):m.end() + 260].replace("\n", " ")
        if "sizeChart" in ctx or "Grootte EU" in ctx:
            continue
        print(f"   context: …{ctx}…")
        shown += 1
        if shown >= 12:
            break
    for i, raw in enumerate(p.jsonld):
        print(f"-- JSON-LD {i} (ingekort):")
        print(raw.strip()[:2500])
    print("-- meta:", {k: v for k, v in p.meta.items() if any(w in k for w in ("price", "color", "colour", "sku", "title"))})
    for m in sorted(set(re.findall(r"(?i)(vanill\w*|black[^\"<]{0,30}|zwart[^\"<]{0,30})", html)))[:40]:
        print("   kleurtekst:", m)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--only", help="alleen deze winkel-id")
    ap.add_argument("--dump", action="store_true", help="toon de JSON-LD van de pagina (debug)")
    args = ap.parse_args()

    cfg = json.loads(CONFIG.read_text())
    out = json.loads(OUTPUT.read_text()) if OUTPUT.exists() else {"history": []}
    out["product"], out["shops"] = cfg["product"], cfg["shops"]
    today = dt.date.today().isoformat()
    sku = cfg["product"].get("sku")
    colours = cfg["product"].get("colour_keywords")
    price_range = cfg["product"].get("price_range")
    size = cfg["product"].get("size")

    ok = 0
    for shop in cfg["shops"]:
        if args.only and args.only != "all" and shop["id"] not in args.only.split(","):
            continue
        if args.dump:
            try:
                dump(shop["url"])
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                print(f"== {shop['url']}: {e}")
            continue
        price, avail, how, sstat = check_shop(shop["url"], sku, shop.get("colour_keywords", colours), price_range, size)
        if price is None:
            print(f"  {shop['name']:<18} geen prijs ({how})")
            continue
        ok += 1
        print(f"  {shop['name']:<18} € {price:>7.2f}  {'op voorraad' if avail else 'uitverkocht/onbekend'}  [{how}]")
        # Eén meting per winkel per dag: vervang een eerdere van vandaag.
        out["history"] = [h for h in out["history"]
                          if not (h["date"] == today and h["shop"] == shop["id"])]
        entry = {"date": today, "shop": shop["id"], "price": price,
                 "available": bool(avail), "source": "spider"}
        if size:
            entry["size"] = sstat
        out["history"].append(entry)
        time.sleep(1.5)  # netjes blijven tegenover de winkels

    out["history"].sort(key=lambda h: (h["date"], h["shop"]))
    out["updated"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes")
    if not args.dry_run and ok:
        OUTPUT.write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n")
    if args.dump:
        return 0
    print(f"{ok}/{len(cfg['shops'])} winkels bijgewerkt")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
