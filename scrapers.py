import re
import time
import logging
from typing import List, Dict, Any, Optional
import requests
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright, Browser, Page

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
    matches = re.findall(r"(\d{4,6})\s*(?:Kč|,-)?", cleaned)
    for m in matches:
        val = int(m)
        if 8000 <= val <= 95000:
            return val
    return 0


class CouponHunter:
    """Stahuje aktivní bezplatné slevové kupony pro české elektro e-shopy."""

    SHOPS = {
        "alza": "https://www.kuponer.cz/slevove-kupony/alza-cz/",
        "datart": "https://www.kuponer.cz/slevove-kupony/datart-cz/",
        "mp": "https://www.kuponer.cz/slevove-kupony/mp-cz/",
        "smarty": "https://www.kuponer.cz/slevove-kupony/smarty-cz/",
        "planeo": "https://www.kuponer.cz/slevove-kupony/planeo-cz/",
        "allegro": "https://www.kuponer.cz/slevove-kupony/allegro-cz/",
        "mironet": "https://www.kuponer.cz/slevove-kupony/mironet-cz/",
        "tsbohemia": "https://www.kuponer.cz/slevove-kupony/tsbohemia-cz/",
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
                        if code in {"SLEVA", "KUPON", "AKCE", "DETAIL", "ZDE", "KOD", "EXTRA"}:
                            continue
                        found.append({
                            "code": code,
                            "discount_czk": discount_czk,
                            "discount_pct": discount_pct,
                            "min_order_czk": min_order,
                            "description": text[:160],
                        })
                if found:
                    coupons_by_shop[shop_key] = found
                time.sleep(0.4)
            except Exception as e:
                logger.warning(f"Chyba při stahování kuponů pro {shop_key}: {e}")
        return coupons_by_shop


class OfferCollector:
    """Sbírá nabídky z e-shopů, srovnávačů i bazarů pomocí reálného prohlížeče Playwright."""

    def __init__(self, seen_offers: Optional[Dict[str, Any]] = None):
        self.seen_offers = seen_offers or {}
        self.source_stats: Dict[str, int] = {}

    def collect_all(self) -> List[Dict[str, Any]]:
        offers: List[Dict[str, Any]] = []

        # 1. Rychlý Bazoš přes HTTP (detail stahuje jen u neznámých nebo zlevněných ID)
        bazos = self._scrape_bazos()
        self.source_stats["Bazoš.cz"] = len(bazos)
        offers.extend(bazos)

        # 2. Dynamické weby a e-shopy přes reálný Chromium prohlížeč (Playwright)
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(
                    headless=True,
                    args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
                )
                context = browser.new_context(
                    user_agent=HEADERS["User-Agent"],
                    locale="cs-CZ",
                    viewport={"width": 1366, "height": 900},
                )
                page = context.new_page()
                page.set_default_timeout(20000)

                scrapers = [
                    ("Aukro.cz", self._scrape_aukro),
                    ("Sbazar.cz", self._scrape_sbazar),
                    ("Heureka.cz", self._scrape_heureka),
                    ("Alza.cz", self._scrape_alza),
                    ("Mobil Pohotovost", self._scrape_mp_cz),
                    ("Datart.cz", self._scrape_datart),
                    ("Smarty.cz", self._scrape_smarty),
                ]

                for label, fn in scrapers:
                    try:
                        items = fn(page)
                        self.source_stats[label] = len(items)
                        offers.extend(items)
                    except Exception as e:
                        self.source_stats[label] = 0
                        logger.warning(f"{label} selhal: {e}")

                browser.close()
        except Exception as e:
            logger.error(f"Playwright selhal při startu: {e}")

        return offers

    def _get_rendered_soup(self, page: Page, url: str, wait_ms: int = 2500) -> BeautifulSoup:
        page.goto(url, wait_until="domcontentloaded", timeout=20000)
        page.wait_for_timeout(wait_ms)
        return BeautifulSoup(page.content(), "lxml")

    # 1. BAZOŠ.CZ (včetně "Dohodou" a do 31 000 Kč, detail jen u nových ID)
    def _scrape_bazos(self) -> List[Dict[str, Any]]:
        queries = [
            "MacBook Air 15",
            "MacBook Pro 14",
            "MacBook Pro 16",
            "MacBook 16GB",
        ]
        results = []
        seen_urls = set()

        for q in queries:
            try:
                # Bez spodního limitu cenaod -> zachytí i inzeráty "Dohodou"
                url = (
                    f"https://pc.bazos.cz/notebooky/?hledat={requests.utils.quote(q)}"
                    f"&hlokalita=&humkreis=25&cenaod=&cenado=31000"
                )
                resp = requests.get(url, headers=HEADERS, timeout=15)
                soup = BeautifulSoup(resp.text, "lxml")

                for item in soup.select("div.inzeraty.inzeratyflex"):
                    link_el = item.select_one("h2.nadpis a")
                    price_el = item.select_one("div.inzeratycena b")
                    loc_el = item.select_one("div.inzeratylok")
                    snippet_el = item.select_one("div.popis")
                    if not link_el:
                        continue

                    href = link_el.get("href", "")
                    full_url = href if href.startswith("http") else f"https://pc.bazos.cz{href}"
                    if full_url in seen_urls:
                        continue
                    seen_urls.add(full_url)

                    id_match = re.search(r"/inzerat/(\d+)/", full_url)
                    offer_id = f"bazos_{id_match.group(1)}" if id_match else f"bazos_{abs(hash(full_url))}"
                    title = link_el.get_text(strip=True)
                    price_text = price_el.get_text(strip=True) if price_el else ""
                    is_negotiable = "dohodou" in price_text.lower()
                    price = 0 if is_negotiable else parse_price(price_text)

                    if not is_negotiable and (price < 10000 or price > 31000):
                        continue

                    location = loc_el.get_text(" ", strip=True) if loc_el else "ČR"
                    snippet = snippet_el.get_text(" ", strip=True) if snippet_el else ""

                    # 10x zrychlení: detail otevíráme jen pokud ID ještě neznáme nebo klesla cena
                    prev = self.seen_offers.get(offer_id)
                    if prev is None or (price > 0 and prev.get("price_czk", 0) > price):
                        full_desc = self._fetch_bazos_detail(full_url) or snippet
                        time.sleep(0.6)
                    else:
                        full_desc = snippet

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

    # 2. AUKRO.CZ
    def _scrape_aukro(self, page: Page) -> List[Dict[str, Any]]:
        results = []
        url = "https://aukro.cz/notebooky-apple?priceTo=31000&sort=startingTime:DESC"
        soup = self._get_rendered_soup(page, url, wait_ms=3000)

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
            if price <= 0 or price > 31000:
                continue

            id_match = re.search(r"-(\d{8,12})$", full_url)
            offer_id = f"aukro_{id_match.group(1)}" if id_match else f"aukro_{abs(hash(full_url))}"

            results.append({
                "id": offer_id,
                "source": "Aukro.cz",
                "shop_key": "aukro",
                "source_type": "classified",
                "title": title,
                "price_czk": price,
                "url": full_url,
                "location": "Aukro.cz",
                "description": text_block,
            })
        return results

    # 3. SBAZAR.CZ
    def _scrape_sbazar(self, page: Page) -> List[Dict[str, Any]]:
        results = []
        url = "https://www.sbazar.cz/hledej/macbook/187-apple?cena-od=10000&cena-do=31000"
        soup = self._get_rendered_soup(page, url, wait_ms=2500)

        for item in soup.select("li.c-item, [data-testid='item'], article"):
            link_el = item.select_one("a[href*='/detail/']")
            if not link_el:
                continue
            href = link_el.get("href", "")
            full_url = href if href.startswith("http") else f"https://www.sbazar.cz{href}"
            text_block = item.get_text(" ", strip=True)
            price = parse_price(text_block)
            if price <= 0 or price > 31000:
                continue

            id_match = re.search(r"/detail/(\d+)", full_url)
            offer_id = f"sbazar_{id_match.group(1)}" if id_match else f"sbazar_{abs(hash(full_url))}"

            results.append({
                "id": offer_id,
                "source": "Sbazar.cz",
                "shop_key": "sbazar",
                "source_type": "classified",
                "title": link_el.get_text(" ", strip=True) or text_block[:70],
                "price_czk": price,
                "url": full_url,
                "location": "Sbazar.cz",
                "description": text_block,
            })
        return results

    # 4. HEUREKA.CZ (Pokrytí tisíců českých e-shopů)
    def _scrape_heureka(self, page: Page) -> List[Dict[str, Any]]:
        results = []
        search_urls = [
            "https://notebooky.heureka.cz/f:1671:42969;p:18000-35000/?q=macbook%20air%2015%2016gb",
            "https://notebooky.heureka.cz/f:1671:42969;p:18000-35000/?q=macbook%20pro%2014%2016gb",
        ]
        seen = set()
        for url in search_urls:
            soup = self._get_rendered_soup(page, url, wait_ms=2500)
            for prod in soup.select("li.c-product-list__item, section.c-product, [data-testid='product-card']"):
                link_el = prod.select_one("h3 a, a.c-product__link, a[href*='heureka.cz/apple-macbook']")
                if not link_el:
                    continue
                href = link_el.get("href", "")
                full_url = href if href.startswith("http") else f"https://notebooky.heureka.cz{href}"
                if full_url in seen:
                    continue
                seen.add(full_url)

                title = link_el.get_text(" ", strip=True)
                text_block = prod.get_text(" ", strip=True)
                price = parse_price(text_block)
                if price <= 0 or price > 36000:
                    continue

                results.append({
                    "id": f"heureka_{abs(hash(full_url + str(price)))}",
                    "source": "Heureka.cz (E-shopy)",
                    "shop_key": "heureka",
                    "source_type": "eshop_new",
                    "title": title,
                    "price_czk": price,
                    "url": full_url,
                    "location": "E-shopy ČR",
                    "description": text_block,
                })
        return results

    # 5. ALZA.CZ (Nové, rozbalené i zánovní kusy)
    def _scrape_alza(self, page: Page) -> List[Dict[str, Any]]:
        results = []
        urls = [
            "https://www.alza.cz/search.htm?exps=macbook%20air%2015%2016gb",
            "https://www.alza.cz/search.htm?exps=macbook%20pro%2014%2016gb",
        ]
        seen = set()
        for url in urls:
            soup = self._get_rendered_soup(page, url, wait_ms=3000)
            for box in soup.select("div.box.browsingitem, [data-testid='box']"):
                link_el = box.select_one("a.name, a[data-testid='product-name']")
                if not link_el:
                    continue
                href = link_el.get("href", "")
                full_url = href if href.startswith("http") else f"https://www.alza.cz{href}"
                if full_url in seen:
                    continue
                seen.add(full_url)

                text_block = box.get_text(" ", strip=True)
                if "prodej skončil" in text_block.lower() or "těšíme se" in text_block.lower():
                    continue
                price = parse_price(text_block)
                if price <= 0 or price > 36000:
                    continue

                is_open_box = any(w in text_block.lower() for w in ["rozbaleno", "zánovní", "použité"])
                stype = "eshop_open_box" if is_open_box else "eshop_new"

                results.append({
                    "id": f"alza_{abs(hash(full_url + str(price)))}",
                    "source": "Alza.cz",
                    "shop_key": "alza",
                    "source_type": stype,
                    "title": link_el.get_text(" ", strip=True),
                    "price_czk": price,
                    "url": full_url,
                    "location": "Alza.cz (skladem)",
                    "description": text_block,
                })
        return results

    # 6. MOBIL POHOTOVOST (Nové výprodeje i použité/zánovní kusy)
    def _scrape_mp_cz(self, page: Page) -> List[Dict[str, Any]]:
        results = []
        urls = [
            "https://www.mp.cz/notebooky-a-pc/apple/macbook-air/macbook-air-15",
            "https://www.mp.cz/notebooky-a-pc/apple/macbook-pro/macbook-pro-14",
        ]
        seen = set()
        for url in urls:
            soup = self._get_rendered_soup(page, url, wait_ms=2500)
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
                if price <= 0 or price > 36000:
                    continue

                key = f"{full_url}_{price}"
                if key in seen:
                    continue
                seen.add(key)

                is_used = "použitý" in text_block.lower()
                is_open_box = "zánovní" in text_block.lower() or "rozbaleno" in text_block.lower()
                stype = "eshop_used_no_vat" if is_used else ("eshop_open_box" if is_open_box else "eshop_new")

                results.append({
                    "id": f"mp_{abs(hash(key))}",
                    "source": "Mobil Pohotovost (MP.cz)",
                    "shop_key": "mp",
                    "source_type": stype,
                    "title": link_el.get_text(" ", strip=True) or text_block[:80],
                    "price_czk": price,
                    "url": full_url,
                    "location": "MP.cz (skladem)",
                    "description": text_block,
                })
        return results

    # 7. DATART.CZ (Nové akce + Bazar rozbaleno/zánovní)
    def _scrape_datart(self, page: Page) -> List[Dict[str, Any]]:
        results = []
        urls = [
            "https://www.datart.cz/macbook-air.html",
            "https://www.datart.cz/macbook-pro.html",
        ]
        seen = set()
        for url in urls:
            soup = self._get_rendered_soup(page, url, wait_ms=2500)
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
                if price <= 0 or price > 36000:
                    continue

                key = f"{full_url}_{price}"
                if key in seen:
                    continue
                seen.add(key)

                is_open_box = any(w in text_block.lower() for w in ["rozbaleno", "zánovní", "bazar"])
                stype = "eshop_open_box" if is_open_box else "eshop_new"

                results.append({
                    "id": f"datart_{abs(hash(key))}",
                    "source": "Datart.cz",
                    "shop_key": "datart",
                    "source_type": stype,
                    "title": link_el.get_text(" ", strip=True),
                    "price_czk": price,
                    "url": full_url,
                    "location": "Datart.cz (skladem)",
                    "description": text_block,
                })
        return results

    # 8. SMARTY.CZ (Nové + Použité Apple Mac)
    def _scrape_smarty(self, page: Page) -> List[Dict[str, Any]]:
        results = []
        urls = [
            "https://www.smarty.cz/macbook-air-15-3-m5-2026-4c19392",
            "https://www.smarty.cz/pouzite-apple-mac-4c17185",
        ]
        seen = set()
        for url in urls:
            soup = self._get_rendered_soup(page, url, wait_ms=2500)
            for card in soup.select("[class*='product-box'], [class*='ProductBox'], article"):
                link_el = card.select_one("a[href*='MacBook'], a[href*='macbook']")
                if not link_el:
                    continue
                href = link_el.get("href", "")
                full_url = href if href.startswith("http") else f"https://www.smarty.cz{href}"
                text_block = card.get_text(" ", strip=True)
                if "skladem" not in text_block.lower():
                    continue
                price = parse_price(text_block)
                if price <= 0 or price > 36000:
                    continue

                key = f"{full_url}_{price}"
                if key in seen:
                    continue
                seen.add(key)

                is_used = "použité" in url or "použitý" in text_block.lower()
                stype = "eshop_used_no_vat" if is_used else "eshop_new"

                results.append({
                    "id": f"smarty_{abs(hash(key))}",
                    "source": "Smarty.cz",
                    "shop_key": "smarty",
                    "source_type": stype,
                    "title": link_el.get_text(" ", strip=True) or text_block[:80],
                    "price_czk": price,
                    "url": full_url,
                    "location": "Smarty.cz (skladem)",
                    "description": text_block,
                })
        return results
