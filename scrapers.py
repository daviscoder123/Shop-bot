import re
import time
import logging
from typing import List, Dict, Any, Optional
import requests
from bs4 import BeautifulSoup

try:
    from playwright.sync_api import sync_playwright, Page
    HAS_PLAYWRIGHT = True
except ImportError:
    HAS_PLAYWRIGHT = False
    Page = Any  # type: ignore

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
        if 9000 <= val <= 95000:
            return val
    return 0


def parse_net_price_hint(text: str) -> int:
    """Pokud text výslovně uvádí cenu 'bez DPH', vrátí ji."""
    if not text:
        return 0
    cleaned = text.replace("\xa0", " ")
    m = re.search(r"(\d[\d\s]{3,6})\s*Kč\s*bez\s*DPH", cleaned, re.IGNORECASE)
    if m:
        val = int(m.group(1).replace(" ", ""))
        if 8000 <= val <= 95000:
            return val
    return 0


class CouponHunter:
    """Stahuje aktivní bezplatné slevové kupony pro české elektro e-shopy (kuponer.cz/obchody/...)."""

    SHOPS = {
        "alza": "https://kuponer.cz/obchody/alza/",
        "datart": "https://kuponer.cz/obchody/datart/",
        "mp": "https://kuponer.cz/obchody/mp/",
        "smarty": "https://kuponer.cz/obchody/smarty/",
        "planeo": "https://kuponer.cz/obchody/planeo/",
        "allegro": "https://kuponer.cz/obchody/allegro/",
        "mironet": "https://kuponer.cz/obchody/mironet/",
        "tsbohemia": "https://kuponer.cz/obchody/tsbohemia/",
    }

    def fetch_active_coupons(self) -> Dict[str, List[Dict[str, Any]]]:
        coupons_by_shop: Dict[str, List[Dict[str, Any]]] = {}
        for shop_key, url in self.SHOPS.items():
            found = []
            try:
                resp = requests.get(url, headers=HEADERS, timeout=10)
                if resp.status_code != 200:
                    continue
                soup = BeautifulSoup(resp.text, "lxml")
                for card in soup.select("[class*='coupon'], [class*='voucher'], article, li"):
                    text = " ".join(card.get_text(" ", strip=True).split())
                    if len(text) < 20 or len(text) > 450:
                        continue
                    if "vypršela platnost" in text.lower():
                        continue

                    czk_match = re.search(r"(\d[\d\s]{2,5})\s*Kč\s*slev", text, re.IGNORECASE) or re.search(
                        r"[Ss]leva\s*(\d[\d\s]{2,5})\s*Kč", text
                    )
                    pct_match = re.search(r"(\d{1,2})\s*%\s*slev", text, re.IGNORECASE) or re.search(
                        r"[Ss]leva\s*(\d{1,2})\s*%", text
                    )
                    code_match = re.search(r"(?:kupón|kód)\s+([A-Z0-9]{3,16})\b", text)
                    min_order_match = re.search(r"nad\s*(\d[\d\s]{3,6})\s*Kč", text)

                    if czk_match or pct_match:
                        discount_czk = int(czk_match.group(1).replace(" ", "")) if czk_match else 0
                        discount_pct = int(pct_match.group(1)) if pct_match else 0
                        min_order = int(min_order_match.group(1).replace(" ", "")) if min_order_match else 0
                        code = code_match.group(1) if code_match else "AKCE_WEB"
                        if code in {"SLEVA", "KUPON", "AKCE", "DETAIL", "ZDE", "KOD", "EXTRA"}:
                            code = "AKCE_WEB"
                        found.append({
                            "code": code,
                            "discount_czk": discount_czk,
                            "discount_pct": discount_pct,
                            "min_order_czk": min_order,
                            "description": text[:150],
                        })
                unique_found = []
                seen_desc = set()
                for item in found:
                    key = item["description"][:60]
                    if key not in seen_desc:
                        seen_desc.add(key)
                        unique_found.append(item)
                if unique_found:
                    coupons_by_shop[shop_key] = unique_found
                time.sleep(0.25)
            except Exception as e:
                logger.warning(f"Chyba kuponů {shop_key}: {e}")
        return coupons_by_shop


class OfferCollector:
    """Sbírá nabídky z českých bazarů, repas obchodů, srovnávačů i e-shopů."""

    def __init__(self, seen_offers: Optional[Dict[str, Any]] = None):
        self.seen_offers = seen_offers or {}
        self.source_stats: Dict[str, int] = {}

    def collect_all(self) -> List[Dict[str, Any]]:
        offers: List[Dict[str, Any]] = []
        seen_ids = set()

        def add_unique(items: List[Dict[str, Any]]) -> int:
            added = 0
            for it in items:
                if it["id"] not in seen_ids:
                    seen_ids.add(it["id"])
                    offers.append(it)
                    added += 1
            return added

        # 1. Bazoš.cz (stránky 1–3 pro klíčové dotazy + inzeráty Dohodou)
        bazos = self._scrape_bazos()
        self.source_stats["Bazoš.cz"] = add_unique(bazos)

        # 2. MacBookárna.cz (repasované 14", 15", 16" se zárukou)
        mb_arna = self._scrape_macbookarna()
        self.source_stats["MacBookárna.cz"] = add_unique(mb_arna)

        # 3. Zboží.cz (rychlý agregátor e-shopů vč. Datart, TS Bohemia, Mironet, Alza)
        zbozi = self._scrape_zbozi()
        self.source_stats["Zboží.cz (E-shopy)"] = add_unique(zbozi)

        # 4. Dynamické weby přes Playwright Chromium (s bezpečným fallbackem, pokud není nainstalován)
        if HAS_PLAYWRIGHT:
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
                    page.set_default_timeout(15000)

                    scrapers = [
                        ("Aukro.cz", self._scrape_aukro),
                        ("Sbazar.cz", self._scrape_sbazar),
                        ("Heureka.cz", self._scrape_heureka),
                        ("Mobil Pohotovost", self._scrape_mp_cz),
                        ("Alza.cz", self._scrape_alza),
                        ("Datart.cz", self._scrape_datart),
                        ("Smarty.cz", self._scrape_smarty),
                    ]

                    for label, fn in scrapers:
                        try:
                            items = fn(page)
                            self.source_stats[label] = add_unique(items)
                        except Exception as e:
                            self.source_stats[label] = 0
                            logger.warning(f"{label} selhal: {e}")

                    browser.close()
            except Exception as e:
                logger.warning(f"Playwright není dostupný ({e}), přepínám na HTTP režim.")
                self._collect_http_fallback(add_unique)
        else:
            logger.info("Playwright knihovna není nainstalována – běžím v rychlém HTTP režimu.")
            self._collect_http_fallback(add_unique)

        return offers

    def _collect_http_fallback(self, add_unique) -> None:
        """Záložní HTTP sběr pro případ, že v workflow ještě nebyl spuštěn playwright install."""
        http_scrapers = [
            ("Heureka.cz", self._scrape_heureka_http),
            ("Mobil Pohotovost", self._scrape_mp_http),
            ("Smarty.cz", self._scrape_smarty_http),
        ]
        for label, fn in http_scrapers:
            try:
                self.source_stats[label] = add_unique(fn())
            except Exception as e:
                self.source_stats[label] = 0
                logger.warning(f"{label} (HTTP) selhal: {e}")

    def _dismiss_cookies(self, page: Page) -> None:
        selectors = [
            "#didomi-notice-agree-button",
            "button[data-testid='cw-button-agree-with-personalization']",
            "button:has-text('Souhlasím')",
            "button:has-text('Přijmout vše')",
            "button:has-text('Přijmout')",
            "button:has-text('Rozumím')",
            "a:has-text('Rozumím')",
        ]
        for sel in selectors:
            try:
                loc = page.locator(sel).first
                if loc.is_visible(timeout=700):
                    loc.click(timeout=1200)
                    page.wait_for_timeout(500)
                    break
            except Exception:
                pass

    def _get_rendered_soup(self, page: Page, url: str, wait_ms: int = 2200, scroll: bool = True) -> BeautifulSoup:
        page.goto(url, wait_until="domcontentloaded", timeout=15000)
        page.wait_for_timeout(1000)
        self._dismiss_cookies(page)
        if scroll:
            try:
                page.evaluate("window.scrollBy(0, 1400)")
            except Exception:
                pass
        page.wait_for_timeout(wait_ms)
        return BeautifulSoup(page.content(), "lxml")

    # 1. BAZOŠ.CZ (stránky 1–3 pro klíčové dotazy)
    def _scrape_bazos(self) -> List[Dict[str, Any]]:
        query_pages = [
            ("MacBook Pro 14", [0, 20, 40]),
            ("MacBook Air 15", [0, 20, 40]),
            ("MacBook Pro 16", [0, 20]),
            ("MacBook 16GB", [0, 20, 40]),
            ("MacBook 32GB", [0, 20]),
            ("MacBook M1 Pro", [0, 20]),
            ("MacBook M2 Pro", [0, 20]),
            ("MacBook M3", [0, 20]),
            ("MacBook M4", [0, 20]),
        ]
        results = []
        seen_urls = set()

        for q, offsets in query_pages:
            for offset in offsets:
                try:
                    url = (
                        f"https://pc.bazos.cz/notebooky/?hledat={requests.utils.quote(q)}"
                        f"&hlokalita=&humkreis=25&cenaod=&cenado=31000&crp={offset}"
                    )
                    resp = requests.get(url, headers=HEADERS, timeout=12)
                    soup = BeautifulSoup(resp.text, "lxml")
                    cards = soup.select("div.inzeraty.inzeratyflex")
                    if not cards:
                        break

                    for item in cards:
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

                        quick_text = f"{title} {snippet}".lower()
                        if any(x in quick_text for x in ["13\"", "13”", "13,3", "13.3", "13,6", "13.6", "8gb", "8 gb", "intel"]):
                            continue

                        prev = self.seen_offers.get(offer_id)
                        if prev is None or (price > 0 and prev.get("price_czk", 0) > price):
                            full_desc = self._fetch_bazos_detail(full_url) or snippet
                            time.sleep(0.35)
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
                    logger.warning(f"Bazoš chyba ({q}, offset {offset}): {e}")

        return results

    def _fetch_bazos_detail(self, url: str) -> str:
        try:
            resp = requests.get(url, headers=HEADERS, timeout=10)
            soup = BeautifulSoup(resp.text, "lxml")
            desc_el = soup.select_one("div.popisdetail")
            return desc_el.get_text("\n", strip=True) if desc_el else ""
        except Exception:
            return ""

    # 2. MACBOOKÁRNA.CZ
    def _scrape_macbookarna(self) -> List[Dict[str, Any]]:
        results = []
        urls = [
            "https://www.macbookarna.cz/macbook-pro-14",
            "https://www.macbookarna.cz/macbook-pro-16",
            "https://www.macbookarna.cz/macbook-air-15",
        ]
        seen = set()
        for url in urls:
            try:
                resp = requests.get(url, headers=HEADERS, timeout=12)
                if resp.status_code != 200:
                    continue
                soup = BeautifulSoup(resp.text, "lxml")
                for card in soup.select("div.p, div.product, [class*='product-item'], article, li"):
                    link_el = card.select_one("a[href*='macbook-']")
                    if not link_el:
                        continue
                    href = link_el.get("href", "")
                    if not href or href.endswith("/macbook-pro-14") or href.endswith("/macbook-pro-16") or href.endswith("/macbook-air-15"):
                        continue
                    full_url = href if href.startswith("http") else f"https://www.macbookarna.cz{href}"
                    text_block = " ".join(card.get_text(" ", strip=True).split())
                    if "skladem" not in text_block.lower() or len(text_block) > 700:
                        continue

                    price = parse_price(text_block)
                    net_hint = parse_net_price_hint(text_block)
                    if price <= 0 or price > 36500:
                        continue

                    key = f"{full_url}_{price}"
                    if key in seen:
                        continue
                    seen.add(key)

                    title = link_el.get_text(" ", strip=True)
                    if len(title) < 10:
                        title = text_block[:90]

                    has_vat = net_hint > 0 and net_hint < price
                    stype = "eshop_open_box" if has_vat else "eshop_used_no_vat"

                    results.append({
                        "id": f"mbarna_{abs(hash(key))}",
                        "source": "MacBookárna.cz",
                        "shop_key": "macbookarna",
                        "source_type": stype,
                        "title": title,
                        "price_czk": price,
                        "net_price_hint": net_hint,
                        "url": full_url,
                        "location": "MacBookárna.cz (záruka 12 měs.)",
                        "description": text_block,
                    })
                time.sleep(0.3)
            except Exception as e:
                logger.warning(f"MacBookárna chyba ({url}): {e}")
        return results

    # 3. ZBOŽÍ.CZ (Pokrývá Datart, TS Bohemia, Mironet, Alza, Electro World...)
    def _scrape_zbozi(self) -> List[Dict[str, Any]]:
        results = []
        urls = [
            "https://www.zbozi.cz/hledej/?q=macbook%20air%2015%2016gb",
            "https://www.zbozi.cz/hledej/?q=macbook%20pro%2014%2016gb",
        ]
        seen = set()
        for url in urls:
            try:
                resp = requests.get(url, headers=HEADERS, timeout=10)
                if resp.status_code != 200:
                    continue
                soup = BeautifulSoup(resp.text, "lxml")
                for item in soup.select("article, [data-testid='product-card'], [class*='ProductCard']"):
                    link_el = item.select_one("a[href*='/vyrobek/'], h3 a")
                    if not link_el:
                        continue
                    href = link_el.get("href", "")
                    full_url = href if href.startswith("http") else f"https://www.zbozi.cz{href}"
                    if full_url in seen:
                        continue
                    text_block = " ".join(item.get_text(" ", strip=True).split())
                    price = parse_price(text_block)
                    if price <= 0 or price > 36500:
                        continue
                    seen.add(full_url)
                    results.append({
                        "id": f"zbozi_{abs(hash(full_url + str(price)))}",
                        "source": "Zboží.cz (E-shopy)",
                        "shop_key": "zbozi",
                        "source_type": "eshop_new",
                        "title": link_el.get_text(" ", strip=True),
                        "price_czk": price,
                        "url": full_url,
                        "location": "E-shopy ČR (Zboží.cz)",
                        "description": text_block[:450],
                    })
            except Exception as e:
                logger.warning(f"Zboží.cz chyba: {e}")
        return results

    # 4. AUKRO.CZ
    def _scrape_aukro(self, page: Page) -> List[Dict[str, Any]]:
        results = []
        urls = [
            "https://aukro.cz/vysledky-vyhledavani?text=MacBook%2016GB",
            "https://aukro.cz/vysledky-vyhledavani?text=MacBook%20Pro%2014",
            "https://aukro.cz/vysledky-vyhledavani?text=MacBook%20Air%2015",
        ]
        seen = set()
        for url in urls:
            soup = self._get_rendered_soup(page, url, wait_ms=2200)
            for link_el in soup.select("a[href]"):
                href = link_el.get("href", "")
                if not re.search(r"-[0-9]{8,12}$", href):
                    continue
                full_url = href if href.startswith("http") else f"https://aukro.cz{href}"
                if full_url in seen:
                    continue

                card = link_el.find_parent(["auk-list-card", "article", "div"])
                text_block = " ".join((card.get_text(" ", strip=True) if card else link_el.get_text(" ", strip=True)).split())
                if "macbook" not in text_block.lower():
                    continue
                price = parse_price(text_block)
                if price <= 0 or price > 31000:
                    continue

                seen.add(full_url)
                id_match = re.search(r"-(\d{8,12})$", full_url)
                offer_id = f"aukro_{id_match.group(1)}" if id_match else f"aukro_{abs(hash(full_url))}"
                title = link_el.get_text(" ", strip=True) or text_block[:80]

                results.append({
                    "id": offer_id,
                    "source": "Aukro.cz",
                    "shop_key": "aukro",
                    "source_type": "classified",
                    "title": title,
                    "price_czk": price,
                    "url": full_url,
                    "location": "Aukro.cz",
                    "description": text_block[:450],
                })
        return results

    # 5. SBAZAR.CZ
    def _scrape_sbazar(self, page: Page) -> List[Dict[str, Any]]:
        results = []
        url = "https://www.sbazar.cz/hledej/macbook/187-apple?cena-od=10000&cena-do=31000"
        soup = self._get_rendered_soup(page, url, wait_ms=2200)

        seen = set()
        for link_el in soup.select("a[href*='/detail/']"):
            href = link_el.get("href", "")
            full_url = href if href.startswith("http") else f"https://www.sbazar.cz{href}"
            if full_url in seen:
                continue

            item = link_el.find_parent(["li", "article", "div"])
            text_block = " ".join((item.get_text(" ", strip=True) if item else link_el.get_text(" ", strip=True)).split())
            price = parse_price(text_block)
            if price <= 0 or price > 31000:
                continue

            seen.add(full_url)
            id_match = re.search(r"/detail/(\d+)", full_url)
            offer_id = f"sbazar_{id_match.group(1)}" if id_match else f"sbazar_{abs(hash(full_url))}"

            results.append({
                "id": offer_id,
                "source": "Sbazar.cz",
                "shop_key": "sbazar",
                "source_type": "classified",
                "title": link_el.get_text(" ", strip=True) or text_block[:80],
                "price_czk": price,
                "url": full_url,
                "location": "Sbazar.cz",
                "description": text_block[:450],
            })
        return results

    # 6. HEUREKA.CZ
    def _parse_heureka_soup(self, soup: BeautifulSoup, seen: set) -> List[Dict[str, Any]]:
        results = []
        for prod in soup.select("li.c-product-list__item, section.c-product, [data-testid='product-card'], article"):
            link_el = prod.select_one("h3 a, a.c-product__link, a[href*='heureka.cz/apple-macbook']")
            if not link_el:
                continue
            href = link_el.get("href", "")
            full_url = href if href.startswith("http") else f"https://notebooky.heureka.cz{href}"
            if full_url in seen:
                continue
            seen.add(full_url)

            title = link_el.get_text(" ", strip=True)
            text_block = " ".join(prod.get_text(" ", strip=True).split())
            price = parse_price(text_block)
            if price <= 0 or price > 36500:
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
                "description": text_block[:450],
            })
        return results

    def _scrape_heureka(self, page: Page) -> List[Dict[str, Any]]:
        results = []
        seen = set()
        for url in [
            "https://notebooky.heureka.cz/?h%5Bfraze%5D=macbook+air+15+16gb",
            "https://notebooky.heureka.cz/?h%5Bfraze%5D=macbook+pro+14+16gb",
        ]:
            soup = self._get_rendered_soup(page, url, wait_ms=2000)
            results.extend(self._parse_heureka_soup(soup, seen))
        return results

    def _scrape_heureka_http(self) -> List[Dict[str, Any]]:
        results = []
        seen = set()
        for url in [
            "https://notebooky.heureka.cz/?h%5Bfraze%5D=macbook+air+15+16gb",
            "https://notebooky.heureka.cz/?h%5Bfraze%5D=macbook+pro+14+16gb",
        ]:
            resp = requests.get(url, headers=HEADERS, timeout=10)
            results.extend(self._parse_heureka_soup(BeautifulSoup(resp.text, "lxml"), seen))
        return results

    # 7. MOBIL POHOTOVOST
    def _parse_mp_soup(self, soup: BeautifulSoup, seen: set) -> List[Dict[str, Any]]:
        results = []
        for card in soup.select("[class*='product-item'], [class*='ProductCard'], article"):
            link_el = card.select_one("a[href*='/macbook-']")
            if not link_el:
                continue
            href = link_el.get("href", "")
            full_url = href if href.startswith("http") else f"https://www.mp.cz{href}"
            text_block = " ".join(card.get_text(" ", strip=True).split())
            if "není skladem" in text_block.lower():
                continue
            price = parse_price(text_block)
            if price <= 0 or price > 36500:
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
                "description": text_block[:450],
            })
        return results

    def _scrape_mp_cz(self, page: Page) -> List[Dict[str, Any]]:
        results = []
        seen = set()
        for url in [
            "https://www.mp.cz/notebooky-a-pc/apple/macbook-air/macbook-air-15",
            "https://www.mp.cz/notebooky-a-pc/apple/macbook-pro/macbook-pro-14",
        ]:
            soup = self._get_rendered_soup(page, url, wait_ms=2000)
            results.extend(self._parse_mp_soup(soup, seen))
        return results

    def _scrape_mp_http(self) -> List[Dict[str, Any]]:
        results = []
        seen = set()
        for url in [
            "https://www.mp.cz/notebooky-a-pc/apple/macbook-air/macbook-air-15",
            "https://www.mp.cz/notebooky-a-pc/apple/macbook-pro/macbook-pro-14",
        ]:
            resp = requests.get(url, headers=HEADERS, timeout=10)
            results.extend(self._parse_mp_soup(BeautifulSoup(resp.text, "lxml"), seen))
        return results

    # 8. ALZA.CZ
    def _scrape_alza(self, page: Page) -> List[Dict[str, Any]]:
        results = []
        seen = set()
        for url in [
            "https://www.alza.cz/search.htm?exps=macbook%20air%2015%2016gb",
            "https://www.alza.cz/search.htm?exps=macbook%20pro%2014%2016gb",
        ]:
            soup = self._get_rendered_soup(page, url, wait_ms=2200)
            for box in soup.select("div.box.browsingitem, [data-testid='box']"):
                link_el = box.select_one("a.name, a[data-testid='product-name']")
                if not link_el:
                    continue
                href = link_el.get("href", "")
                full_url = href if href.startswith("http") else f"https://www.alza.cz{href}"
                if full_url in seen:
                    continue
                seen.add(full_url)

                text_block = " ".join(box.get_text(" ", strip=True).split())
                if "prodej skončil" in text_block.lower() or "těšíme se" in text_block.lower():
                    continue
                price = parse_price(text_block)
                if price <= 0 or price > 36500:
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
                    "description": text_block[:450],
                })
        return results

    # 9. DATART.CZ
    def _scrape_datart(self, page: Page) -> List[Dict[str, Any]]:
        results = []
        seen = set()
        for url in [
            "https://www.datart.cz/macbook-air.html",
            "https://www.datart.cz/macbook-pro.html",
        ]:
            soup = self._get_rendered_soup(page, url, wait_ms=2000)
            for card in soup.select("div.product-box, [data-product-id]"):
                link_el = card.select_one("h3 a, a.product-box-title")
                if not link_el:
                    continue
                href = link_el.get("href", "")
                full_url = href if href.startswith("http") else f"https://www.datart.cz{href}"
                text_block = " ".join(card.get_text(" ", strip=True).split())
                if "skladem" not in text_block.lower() and "ihned" not in text_block.lower():
                    continue
                price = parse_price(text_block)
                if price <= 0 or price > 36500:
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
                    "description": text_block[:450],
                })
        return results

    # 10. SMARTY.CZ
    def _parse_smarty_soup(self, soup: BeautifulSoup, url: str, seen: set) -> List[Dict[str, Any]]:
        results = []
        for card in soup.select("[class*='product-box'], [class*='ProductBox'], article"):
            link_el = card.select_one("a[href*='MacBook'], a[href*='macbook']")
            if not link_el:
                continue
            href = link_el.get("href", "")
            full_url = href if href.startswith("http") else f"https://www.smarty.cz{href}"
            text_block = " ".join(card.get_text(" ", strip=True).split())
            if "skladem" not in text_block.lower():
                continue
            price = parse_price(text_block)
            if price <= 0 or price > 36500:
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
                "description": text_block[:450],
            })
        return results

    def _scrape_smarty(self, page: Page) -> List[Dict[str, Any]]:
        results = []
        seen = set()
        for url in [
            "https://www.smarty.cz/macbook-air-15-3-m5-2026-4c19392",
            "https://www.smarty.cz/pouzite-apple-mac-4c17185",
        ]:
            soup = self._get_rendered_soup(page, url, wait_ms=2000)
            results.extend(self._parse_smarty_soup(soup, url, seen))
        return results

    def _scrape_smarty_http(self) -> List[Dict[str, Any]]:
        results = []
        seen = set()
        for url in [
            "https://www.smarty.cz/macbook-air-15-3-m5-2026-4c19392",
            "https://www.smarty.cz/pouzite-apple-mac-4c17185",
        ]:
            resp = requests.get(url, headers=HEADERS, timeout=10)
            results.extend(self._parse_smarty_soup(BeautifulSoup(resp.text, "lxml"), url, seen))
        return results
