#!/usr/bin/env python3
"""Prijs- en voorraadalert. Prijsalert: een GitHub-issue als de schoen ergens onder de
doelprijs (alert_below in shops.json) op voorraad is. GitHub mailt de eigenaar
van de repository daarover, omdat die in het issue genoemd wordt.

- Eén open issue per alert (label 'prijsalert'). Zakt de prijs daarna nog
  verder, dan komt er een reactie bij (en dus weer een mail).
- Sluit het issue om de alert te resetten.

Draait in GitHub Actions; gebruikt GITHUB_TOKEN, GITHUB_REPOSITORY en
GITHUB_REPOSITORY_OWNER uit de omgeving. Met --test komt er één testmelding.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PRODUCTS = ROOT / "docs" / "products.json"
LABEL = "prijsalert"
STOCK_LABEL = "voorraadalert"


def api(method: str, path: str, body: dict | None = None):
    req = urllib.request.Request(
        f"https://api.github.com/repos/{os.environ['GITHUB_REPOSITORY']}{path}",
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={
            "Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}",
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read() or "null")


def eur(x: float) -> str:
    return f"€ {x:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def deals(prices: Path, threshold: float, max_age_days: int = 2) -> list[dict]:
    """Recente metingen per winkel die op voorraad zijn en onder de drempel zitten."""
    data = json.loads(prices.read_text())
    shops = {s["id"]: s for s in data["shops"]}
    latest: dict[str, dict] = {}
    for h in data["history"]:
        if h["shop"] in shops and (h["shop"] not in latest or h["date"] >= latest[h["shop"]]["date"]):
            latest[h["shop"]] = h
    cutoff = (dt.date.today() - dt.timedelta(days=max_age_days)).isoformat()
    # Met een ingestelde maat tellen alleen prijzen waarvan vaststaat dat ze voor jouw maat gelden.
    # Foot Locker toonde bv. € 130 "op voorraad" terwijl alleen maat 36 2/3 die prijs had.
    need_size = bool(data.get("product", {}).get("size"))
    out = [
        {**h, "name": shops[h["shop"]]["name"], "url": shops[h["shop"]]["url"]}
        for h in latest.values()
        if h.get("source") == "spider" and h["available"] and h["date"] >= cutoff and h["price"] < threshold
        and (not need_size or h.get("size") == "match")
    ]
    return sorted(out, key=lambda d: d["price"])


def body_for(found: list[dict], product: dict, threshold: float, owner: str, site: str) -> str:
    size = (product.get("size") or {})
    label = size.get("display") or size.get("label")

    def maat(d):
        if not label:
            return ""
        return f"{label} op voorraad"

    rows = "\n".join(f"| [{d['name']}]({d['url']}) | **{eur(d['price'])}** | {maat(d)} | {d['date']} |"
                     for d in found)
    in_size = f" in maat {label}" if label else ""
    return (
        f"@{owner} de {product['brand']} {product['name']} ({product['colour']}) is{in_size} onder je "
        f"doelprijs van {eur(threshold)}.\n\n| Winkel | Prijs | Jouw maat | Gemeten |\n|---|---|---|---|\n{rows}\n\n"
        f"Alle prijzen: {site}\n\n"
        "_Sluit dit issue om de alert te resetten. Zakt de prijs nog verder, dan krijg je een reactie op dit issue._"
    )


def back_in_stock(prices: Path, max_age_days: int = 2) -> list[dict]:
    """Winkels waar jouw maat nu op voorraad is en bij de vorige maatcontrole niet (of nog nooit gecontroleerd)."""
    data = json.loads(prices.read_text())
    shops = {s["id"]: s for s in data["shops"]}
    cutoff = (dt.date.today() - dt.timedelta(days=max_age_days)).isoformat()
    out = []
    for sid, shop in shops.items():
        checks = sorted((h for h in data["history"]
                         if h["shop"] == sid and h.get("source") == "spider" and h.get("size") in ("match", "missing")),
                        key=lambda h: h["date"])
        if not checks:
            continue
        now = checks[-1]
        was = checks[-2] if len(checks) > 1 else None
        fresh_in_stock = now["date"] >= cutoff and now["size"] == "match" and now["available"]
        if fresh_in_stock and (was is None or not (was["size"] == "match" and was["available"])):
            out.append({**now, "name": shop["name"], "url": shop["url"]})
    return sorted(out, key=lambda d: d["price"])


def post_alert(label: str, title: str, body: str, comment_prefix: str, dry_run: bool) -> None:
    """Nieuw issue (= mail), of een reactie op het open issue met hetzelfde label."""
    print(title)
    if dry_run:
        print(body)
        return
    open_alerts = api("GET", f"/issues?state=open&labels={label}&per_page=10") or []
    if open_alerts:
        issue = open_alerts[0]
        api("POST", f"/issues/{issue['number']}/comments", {"body": comment_prefix + body})
        api("PATCH", f"/issues/{issue['number']}", {"title": title})
        print(f"Gemeld op {issue['html_url']}")
    else:
        issue = api("POST", "/issues", {"title": title, "body": body, "labels": [label]})
        print(f"Nieuw alert-issue: {issue['html_url']}")


def stock_alert(product: dict, prices: Path, label_name: str, owner: str, site: str, dry_run: bool) -> None:
    size = product.get("size") or {}
    label = size.get("display") or size.get("label")
    if not label:
        return
    found = back_in_stock(prices)
    if not found:
        print(f"Maat {label} nergens opnieuw op voorraad; geen voorraadmail.")
        return
    names = ", ".join(d["name"] for d in found)
    title = f"{product['brand']} {product['name']} maat {label} op voorraad bij {names}"
    rows = "\n".join(f"| [{d['name']}]({d['url']}) | {eur(d['price'])} | {d['date']} |" for d in found)
    body = (f"@{owner} de {product['brand']} {product['name']} ({product['colour']}) is in maat {label} "
            f"weer op voorraad.\n\n| Winkel | Prijs | Gemeten |\n|---|---|---|\n{rows}\n\n"
            f"Alle prijzen: {site}\n\n"
            "_Winkels zonder maatinformatie (o.a. Foot Locker) kan de spider niet controleren; die staan hier niet bij. "
            "Sluit dit issue als je het gezien hebt; komt je maat later ergens anders terug, dan krijg je een nieuwe mail._")
    post_alert(label_name, title, body, "Ook op voorraad:\n\n", dry_run)


def price_alert(product: dict, prices: Path, label_name: str, owner: str, site: str, dry_run: bool) -> None:
    threshold = float(product.get("alert_below", 0))
    if not threshold:
        print("Geen alert_below ingesteld; geen prijsalert.")
        return
    found = deals(prices, threshold)
    if not found:
        print(f"Nergens onder {eur(threshold)}; geen prijsalert.")
        return
    best = found[0]
    title = f"{product['brand']} {product['name']} nu {eur(best['price'])} bij {best['name']}"
    body = body_for(found, product, threshold, owner, site)
    if not dry_run:
        open_alerts = api("GET", f"/issues?state=open&labels={label_name}&per_page=10") or []
        if open_alerts:
            m = re.search(r"€ ([\d.]+,\d{2})", open_alerts[0]["title"])
            last = float(m.group(1).replace(".", "").replace(",", ".")) if m else float("inf")
            if best["price"] >= last:
                print(f"Al gemeld in {open_alerts[0]['html_url']} (laatst {eur(last)}); geen nieuwe mail.")
                return
    post_alert(label_name, title, body, "Nog lager!\n\n", dry_run)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--test", action="store_true", help="stuur één testmelding")
    ap.add_argument("--dry-run", action="store_true", help="niets naar GitHub sturen")
    args = ap.parse_args()

    registry = json.loads(PRODUCTS.read_text())
    product = json.loads((ROOT / registry[0]["config"]).read_text())["product"]
    owner = os.environ.get("GITHUB_REPOSITORY_OWNER", "eigenaar")
    repo = os.environ.get("GITHUB_REPOSITORY", "eigenaar/repo")
    site = f"https://{owner.lower()}.github.io/{repo.split('/')[-1]}/"

    if args.test:
        title = f"[Test] Prijsalert {product['brand']} {product['name']}"
        body = (f"@{owner} dit is een testmelding. Werkt dit, dan krijg je een mail zodra de "
                f"{product['brand']} {product['name']} ergens onder {eur(float(product.get('alert_below', 0)))} "
                "op voorraad is, of zodra je maat ergens weer op voorraad komt.\n\n"
                "Dit testissue wordt meteen weer gesloten.")
        if args.dry_run:
            print(title, body, sep="\n\n")
            return 0
        issue = api("POST", "/issues", {"title": title, "body": body, "labels": [LABEL + "-test"]})
        api("PATCH", f"/issues/{issue['number']}", {"state": "closed", "state_reason": "completed"})
        print(f"Testmelding verstuurd: {issue['html_url']}")
        return 0

    for i, reg in enumerate(registry):
        product = json.loads((ROOT / reg["config"]).read_text())["product"]
        prices = ROOT / "docs" / reg["data"]
        if not prices.exists():
            continue
        # De eerste schoen houdt de oude labels (lopende issues blijven werken); de andere krijgen een eigen label.
        suffix = "" if i == 0 else f"-{reg['id']}"
        page = site if i == 0 else f"{site}?p={reg['id']}"
        print(f"== {product['brand']} {product['name']}")
        price_alert(product, prices, LABEL + suffix, owner, page, args.dry_run)
        stock_alert(product, prices, STOCK_LABEL + suffix, owner, page, args.dry_run)
    return 0


if __name__ == "__main__":
    sys.exit(main())
