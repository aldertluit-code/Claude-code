# Prijsradar

Een kleine prijsvergelijker in pricewatch-stijl voor de **Salomon XT-6 Black/Black/Phantom** (L41086600)
en de **XT-6 GTX Black/Black/Ftw Silver** (L47450600), met een vergelijking tussen XT-6, Expanse en GTX.

- `docs/index.html` – de pagina (prijzen per winkel, prijshistorie, specificaties). Leest `docs/prices.json`.
- `spider/spider.py` – de spider. Haalt elke productpagina uit `spider/shops.json` op, leest prijs en voorraad
  uit schema.org JSON-LD (fallback: `product:price:amount`-meta) en schrijft één meting per winkel per dag naar `docs/prices.json`.
- `.github/workflows/spider.yml` – draait de spider dagelijks en commit de nieuwe prijzen.

## Lokaal draaien

```bash
python3 spider/spider.py          # prijzen ophalen (alleen standaardbibliotheek)
python3 -m http.server -d docs    # open http://localhost:8000
```

## Publiceren

Zet GitHub Pages aan op deze branch met map `/docs`. Elke spider-run werkt de grafiek dan automatisch bij.

## Meerdere schoenen

`docs/products.json` somt de gevolgde schoenen op. Elke schoen heeft een eigen instellingenbestand
(`spider/shops.json`, `spider/gtx.json`) en databestand (`docs/prices.json`, `docs/gtx.json`), en eigen alerts
(labels `prijsalert` en `prijsalert-gtx`).

## Kleur- en modelfilter

- `colour_keywords`: de hoofdkleur, dus het eerste deel van de kleurnaam, moet een van deze woorden bevatten.
  "Black/Black/Phantom" en "Zwart" tellen mee, "Vanilla Ice/Almond Milk/Black" niet.
- `model.exclude`: staat zo'n woord in de productnaam (bv. "expanse"), dan is het een andere schoen.
- Noemt een pagina nergens een kleur of artikelnummer, dan wordt de winkel afgewezen. Heb je de link zelf
  gecontroleerd, zet dan `"colour_checked": "<kleur>"` bij de winkel.

## Winkel toevoegen

Voeg een regel toe aan `spider/shops.json` (`id`, `name`, `country`, `shipping`, `url`). Werkt voor elke winkel
die schema.org-productdata in de pagina zet. Sommige grote winkels (o.a. Zalando) blokkeren bots soms; de spider
slaat zo'n winkel dan over en meldt dat in de log.

De eerste metingen (14–15 nov 2026) komen uit zoekresultaten; daarna neemt de spider het over.

## Prijsalert per mail

Staat de schoen bij een winkel onder `alert_below` (nu € 150 voor de XT-6 in `spider/shops.json`, € 175 voor de GTX in `spider/gtx.json`) op voorraad, dan maakt
`spider/alert.py` een issue met label `prijsalert` aan en noemt de eigenaar met @. GitHub mailt je daarover.
Zakt de prijs daarna nog verder, dan komt er een reactie bij. Sluit het issue om de alert te resetten.
Testen: Actions → Prijsradar spider → Run workflow → vink "Stuur een testmelding" aan.

## Een winkel testen voordat je hem toevoegt

Actions → Prijsradar spider → Run workflow → vul bij "Productlinks om te testen" een of meer links in
(gescheiden door spaties). De log laat per link de gevonden prijs zien, of waarom het niet lukte. Er wordt niets opgeslagen.
Lokaal: `python3 spider/probe.py <link> [<link> ...]`.

Let op: GitHub draait in de VS. Sommige winkels (o.a. Naked Copenhagen, Ecru) tonen daar dollars; de spider
slaat zulke prijzen over in plaats van ze als euro's op te slaan. Soms helpt een andere taalversie van de
winkel: bij SVD geeft `/en/` dollars, `/es/` euro's.

Een winkel kan ook een eigen `"colour_keywords"` krijgen. Testen met een eigen kleurfilter: `kleur=black,negro@<link>`.
Testen tegen de GTX: zet `product=gtx` voor de links.

## Jouw maat

Rondt een winkel maten af (EMPR: "47" voor 47⅓), zet dan `"size_label": "47"` bij die winkel.

`spider/shops.json` → `product.size` (nu EU 47⅓, EAN 193128591274). Winkels die maten in hun productdata zetten
(Zalando, Sneaker District, Rezet, AFEW) worden op die maat gecontroleerd: prijs en voorraad gelden dan voor jouw maat.
De spider herkent de maat eerst aan de EAN-code (die is bij elke winkel gelijk) en anders aan het label "47 1/3".
Winkels zonder maatinformatie (o.a. Foot Locker, Ultimate) tonen "maat niet te controleren".

## Voorraadmail

Komt jouw maat bij een winkel (weer) op voorraad, dan maakt `spider/alert.py` een issue met label `voorraadalert`
en krijg je een mail. Dit werkt bij winkels die voorraad per maat tonen: Zalando, Sneaker District, Rezet, AFEW en
Ultimate (WooCommerce). Foot Locker zet geen maatinformatie in zijn pagina's; die kan de spider niet controleren.
