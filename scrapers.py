import re
import time
import json
import logging
from typing import List, Dict, Any
import requests
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "cs-CZ,cs;q=0.9,en;q=0.8",
}


def parse_price(text: str) -> int:
    """Extrahuje celočíselnou cenu v Kč z textu."""
    if not text:
        return 0
    cleaned = text.replace("\xa0", " ").replace(" ", "")
    match = re.search(r"(\d{4,6})", cleaned)
    return int(match.group(1)) if match else 0


class CouponHunter:
    """Stahuje aktivní bezplatné slevové kupony pro české elektro e-shopy."""

    SHOPS = {
        "alza": "https://www.kuponer.cz/slevove-kupony/alza-cz/",
        "datart": "https://www.kuponer.cz/slevove-kupony/datart-cz/",
        "mp": "https://www.kuponer.cz/slevove-kupony/mp-cz/",
        "smarty": "https://www.kuponer.cz/slevove-kupony/smarty-cz/",
        "planeo": "https://www.kuponer.cz/slevove-kupony/planeo-cz/",
        "allegro": "https://www.kuponer.cz/slevove-kupony/allegro-cz/",
    }

    def fetch_active_coupons(self) -> Dict[str, List[Dict[str, Any]]]:
        coupons_by_shop: Dict[str, List[Dict[str, Any]]] = {}
        for shop_key, url in self.SHOPS.items():
            found = []
            try:
                resp = requests.get(url, headers=HEADERS, timeout=12)
                if resp.status_code != 200:
                    continue
                soup = BeautifulSoup(resp.text, "lxml")
                for card in soup.select("[class*='coupon'], [class*='voucher'], article"):
                    text = " ".join(card.get_text(" ", strip=True).split())
                    if len(text) < 15 or len(text) > 500:
                        continue
                    czk_match = re.search(r"[Ss]leva\s*(\d[\d\s]{2,5})\s*Kč", text)
                    pct_match = re.search(r"[Ss]leva\s*(\d{1,2})\s*%", text)
                    code_match = re.search(r"\b([A-Z0-9]{4,16})\b", text)
                    min_order_match = re.search(r"nad\s*(\d[\d\s]{3,6})\s*Kč", text)

                    if (czk_match or pct_match) and code_match:
                        discount_czk = int(czk_match.group(1).replace(" ", "")) if czk_match else 0
                        discount_pct = int(pct_match.group(1)) if pct_match else 0
                        min_order = int(min_order_match.group(1).replace(" ", "")) if min_order_match else 0
                        code = code_match.group(1)
                        if code in {"SLEVA", "KUPON", "AKCE", "DETAIL", "ZDE", "KOD"}:
                            continue
                        found.append({
                            "code": code,
                            "discount_czk": discount_czk,
                            "discount_pct": discount_pct,
                            "min_order_czk": min_order,
                            "description": text[:160],
                        })
                coupons_by_shop[shop_key] = found
                time.sleep(0.8)
            except Exception as e:
                logger.warning(f"Chyba při stahování kuponů pro {shop_key}: {e}")
        return coupons_by_shop


class OfferCollector:
    """Sbírá nabídky z e-shopů, srovnávačů i bazarů."""

    def collect_all(self) -> List[Dict[str, Any]]:
        offers: List[Dict[str, Any]] = []
        offers.extend(self._scrape_bazos())
        offers.extend(self._scrape_aukro())
        offers.extend(self._scrape_sbazar())
        offers.extend(self._scrape_heureka())
        offers.extend(self._scrape_mp_cz())
        offers.extend(self._scrape_datart())
        return offers

    def _scrape_bazos(self) -> List[Dict[str, Any]]:
        queries = [
            "MacBook Air 15",
            "MacBook Pro 14",
            "MacBook Pro 16",
        ]
        results = []
        seen_urls = set()

        for q in queries:
            try:
                url = f"https://pc.bazos.cz/notebooky/?hledat={requests.utils.quote(q)}&hlokalita=&humkreis=25&cenaod=12000&cenado=29000"
                resp = requests.get(url, headers=HEADERS, timeout=15)
                soup = BeautifulSoup(resp.text, "lxml")

                for item in soup.select("div.inzeraty.inzeratyflex"):
                    link_el = item.select_one("h2.nadpis a")
                    price_el = item.select_one("div.inzeratycena b")
                    loc_el = item.select_one("div.inzeratylok")
                    if not link_el:
                        continue

                    href = link_el.get("href", "")
                    full_url = href if href.startswith("http") else f"https://pc.bazos.cz{href}"
                    if full_url in seen_urls:
                        continue
                    seen_urls.add(full_url)

                    id_match = re.search(r"/inzerat/(\d+)/", full_url)
                    offer_id = f"bazos_{id_match.group(1)}" if id_match else f"bazos_{hash(full_url)}"
                    title = link_el.get_text(strip=True)
                    price = parse_price(price_el.get_text(strip=True) if price_el else "")
                    location = loc_el.get_text(" ", strip=True) if loc_el else "ČR"

                    full_desc = self._fetch_bazos_detail(full_url)
                    time.sleep(1.0)

                    results.append({
                        "id": offer_id,
                        "source": "Bazoš.cz",
                        "shop_key": "bazos",
                        "source_type": "classified",
                        "title": title,
                        "price_czk": price,
                        "url": full_url,
                        "location": location,
                        "description": full_desc,
                    })
            except Exception as e:
                logger.warning(f"Bazoš chyba pro dotaz '{q}': {e}")

        return results

    def _fetch_bazos_detail(self, url: str) -> str:
        try:
            resp = requests.get(url, headers=HEADERS, timeout=12)
            soup = BeautifulSoup(resp.text, "lxml")
            desc_el = soup.select_one("div.popisdetail")
            return desc_el.get_text("\n", strip=True) if desc_el else ""
        except Exception:
            return ""

    def _scrape_aukro(self) -> List[Dict[str, Any]]:
        results = []
        urls = [
            "https://aukro.cz/notebooky-apple?priceTo=29000&sort=startingTime:DESC",
        ]
        for url in urls:
            try:
                resp = requests.get(url, headers=HEADERS, timeout=15)
                soup = BeautifulSoup(resp.text, "lxml")
                for card in soup.select("auk-list-card, [data-testid='offer-card'], article"):
                    link_el = card.select_one("a[href*='/']")
                    if not link_el:
                        continue
                    href = link_el.get("href", "")
                    if not re.search(r"-\d{8,12}$", href):
                        continue
                    full_url = href if href.startswith("http") else f"https://aukro.cz{href}"
                    title = link_el.get_text(" ", strip=True)
                    text_block = card.get_text(" ", strip=True)
                    price = parse_price(text_block)
                    id_match = re.search(r"-(\d{8,12})$", full_url)
                    offer_id = f"aukro_{id_match.group(1)}" if id_match else f"aukro_{hash(full_url)}"

                    results.append({
                        "id": offer_id,
                        "source": "Aukro.cz",
                        "shop_key": "aukro",
                        "source_type": "classified",
                        "title": title,
                        "price_czk": price,
                        "url": full_url,
                        "location": "Aukro",
                        "description": text_block,
                    })
            except Exception as e:
                logger.warning(f"Aukro chyba: {e}")
        return results

    def _scrape_sbazar(self) -> List[Dict[str, Any]]:
        results = []
        try:
            url = "https://www.sbazar.cz/hledej/macbook%2016gb/187-apple?cena-od=12000&cena-do=29000"
            resp = requests.get(url, headers=HEADERS, timeout=15)
            soup = BeautifulSoup(resp.text, "lxml")
            for item in soup.select("li.c-item, [data-testid='item']"):
                link_el = item.select_one("a[href*='/detail/']")
                if not link_el:
                    continue
                href = link_el.get("href", "")
                full_url = href if href.startswith("http") else f"https://www.sbazar.cz{href}"
                text_block = item.get_text(" ", strip=True)
                price = parse_price(text_block)
                id_match = re.search(r"/detail/(\d+)", full_url)
                offer_id = f"sbazar_{id_match.group(1)}" if id_match else f"sbazar_{hash(full_url)}"

                results.append({
                    "id": offer_id,
                    "source": "Sbazar.cz",
                    "shop_key": "sbazar",
                    "source_type": "classified",
                    "title": link_el.get_text(" ", strip=True),
                    "price_czk": price,
                    "url": full_url,
                    "location": "Sbazar",
                    "description": text_block,
                })
        except Exception as e:
            logger.warning(f"Sbazar chyba: {e}")
        return results

    def _scrape_heureka(self) -> List[Dict[str, Any]]:
        results = []
        search_urls = [
            "https://notebooky.heureka.cz/f:1671:42969;p:20000-34000/?q=macbook%20air%2015%2016gb",
            "https://notebooky.heureka.cz/f:1671:42969;p:20000-34000/?q=macbook%20pro%2014%2016gb",
        ]
        for url in search_urls:
            try:
                resp = requests.get(url, headers=HEADERS, timeout=15)
                soup = BeautifulSoup(resp.text, "lxml")
                for prod in soup.select("li.c-product-list__item, section.c-product"):
                    link_el = prod.select_one("h3 a, a.c-product__link")
                    price_el = prod.select_one("[class*='price']")
                    if not link_el:
                        continue
                    href = link_el.get("href", "")
                    full_url = href if href.startswith("http") else f"https://notebooky.heureka.cz{href}"
                    title = link_el.get_text(" ", strip=True)
                    price = parse_price(price_el.get_text(" ", strip=True) if price_el else "")
                    if price <= 0:
                        continue

                    results.append({
                        "id": f"heureka_{abs(hash(full_url))}",
                        "source": "Heureka.cz (E-shopy)",
                        "shop_key": "heureka",
                        "source_type": "eshop_new",
                        "title": title,
                        "price_czk": price,
                        "url": full_url,
                        "location": "Online e-shopy ČR",
                        "description": prod.get_text(" ", strip=True),
                    })
            except Exception as e:
                logger.warning(f"Heureka chyba: {e}")
        return results

    def _scrape_mp_cz(self) -> List[Dict[str, Any]]:
        results = []
        urls = [
            "https://www.mp.cz/notebooky-a-pc/apple/macbook-air/macbook-air-15",
            "https://www.mp.cz/notebooky-a-pc/apple/macbook-pro/macbook-pro-14",
        ]
        for url in urls:
            try:
                resp = requests.get(url, headers=HEADERS, timeout=15)
                soup = BeautifulSoup(resp.text, "lxml")
                for card in soup.select("[class*='product-item'], [class*='ProductCard'], article"):
                    link_el = card.select_one("a[href*='/macbook-']")
                    if not link_el:
                        continue
                    href = link_el.get("href", "")
                    full_url = href if href.startswith("http") else f"https://www.mp.cz{href}"
                    text_block = card.get_text(" ", strip=True)
                    if "není skladem" in text_block.lower():
                        continue
                    price = parse_price(text_block)
                    if price <= 0:
                        continue

                    is_used = "použitý" in text_block.lower()
                    is_open_box = "zánovní" in text_block.lower() or "rozbaleno" in text_block.lower()
                    stype = "eshop_used_no_vat" if is_used else ("eshop_open_box" if is_open_box else "eshop_new")

                    results.append({
                        "id": f"mp_{abs(hash(full_url + str(price)))}",
                        "source": "Mobil Pohotovost (MP.cz)",
                        "shop_key": "mp",
                        "source_type": stype,
                        "title": link_el.get_text(" ", strip=True) or text_block[:80],
                        "price_czk": price,
                        "url": full_url,
                        "location": "MP.cz (skladem)",
                        "description": text_block,
                    })
            except Exception as e:
                logger.warning(f"MP.cz chyba: {e}")
        return results

    def _scrape_datart(self) -> List[Dict[str, Any]]:
        results = []
        urls = [
            "https://www.datart.cz/macbook-air.html",
            "https://www.datart.cz/macbook-pro.html",
        ]
        for url in urls:
            try:
                resp = requests.get(url, headers=HEADERS, timeout=15)
                soup = BeautifulSoup(resp.text, "lxml")
                for card in soup.select("div.product-box, [data-product-id]"):
                    link_el = card.select_one("h3 a, a.product-box-title")
                    if not link_el:
                        continue
                    href = link_el.get("href", "")
                    full_url = href if href.startswith("http") else f"https://www.datart.cz{href}"
                    text_block = card.get_text(" ", strip=True)
                    if "skladem" not in text_block.lower() and "ihned" not in text_block.lower():
                        continue
                    price = parse_price(text_block)
                    if price <= 0:
                        continue

                    is_open_box = any(w in text_block.lower() for w in ["rozbaleno", "zánovní", "bazar"])
                    stype = "eshop_open_box" if is_open_box else "eshop_new"

                    results.append({
                        "id": f"datart_{abs(hash(full_url + str(price)))}",
                        "source": "Datart.cz",
                        "shop_key": "datart",
                        "source_type": stype,
                        "title": link_el.get_text(" ", strip=True),
                        "price_czk": price,
                        "url": full_url,
                        "location": "Datart.cz (skladem)",
                        "description": text_block,
                    })
            except Exception as e:
                logger.warning(f"Datart chyba: {e}")
        return results
