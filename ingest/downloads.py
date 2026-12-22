import os
import time

import requests

from common.cards import HEADERS, bulk_size, bulk_uri, read_bulk

BULK_URL = "https://api.scryfall.com/bulk-data"
PRICES_FILE = "default-cards.jsonl.gz"


def get_with_retries(url, tries=3):
    for attempt in range(tries):
        try:
            r = requests.get(url, headers=HEADERS, timeout=120)
            r.raise_for_status()
            return r
        except Exception as e:
            if attempt == tries - 1:
                raise
            wait = 5 * (attempt + 1)
            print("request failed (" + str(e) + "), retrying in " + str(wait) + "s...")
            time.sleep(wait)


def download_bulk(item, path):
    url = bulk_uri(item)
    print("downloading " + url)
    print("(its about " + str(bulk_size(item) // (1024 * 1024)) + "mb compressed so this can take a while)")
    for attempt in range(3):
        try:
            with requests.get(url, headers=HEADERS, timeout=300, stream=True) as r:
                r.raise_for_status()
                with open(path, "wb") as f:
                    for chunk in r.iter_content(chunk_size=1024 * 1024):
                        f.write(chunk)
            return
        except Exception as e:
            if attempt == 2:
                raise
            print("download failed (" + str(e) + "), retrying...")
            time.sleep(10)


def finish_price(prices, keys):
    #scryfall sends strings, or None for a finish that does not exist
    best = None
    for k in keys:
        p = prices.get(k)
        if p is not None:
            p = float(p)
            if best is None or p < best:
                best = p
    return best


def cheapest_prices(item):
    download_bulk(item, PRICES_FILE)
    print("scanning every printing for the cheapest price and first release...")
    best = {}
    debut = {}
    printings = 0
    for c in read_bulk(PRICES_FILE):
        printings += 1
        oid = c.get("oracle_id")
        if not oid and c.get("card_faces"):
            oid = c["card_faces"][0].get("oracle_id")  #reversible cards keep it per face
        if not oid:
            continue
        #digital printings count here, because a digital debut is still a debut
        rel = c.get("released_at")
        if rel and (oid not in debut or rel < debut[oid]):
            debut[oid] = rel
        #not the real paper card. gold bordered decks would underprice half the staples
        if c.get("digital") or c.get("oversized") or c.get("set_type") == "memorabilia":
            continue
        prices = c.get("prices", {})
        usd = finish_price(prices, ("usd", "usd_foil", "usd_etched"))
        eur = finish_price(prices, ("eur", "eur_foil", "eur_etched"))
        low = best.get(oid)
        if low is None:
            best[oid] = [usd, eur]
        else:
            if usd is not None and (low[0] is None or usd < low[0]):
                low[0] = usd
            if eur is not None and (low[1] is None or eur < low[1]):
                low[1] = eur
    os.remove(PRICES_FILE)
    print("checked " + str(printings) + " printings of " + str(len(best)) + " cards")
    return best, debut
