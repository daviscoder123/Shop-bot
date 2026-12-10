import os
import json
import time
import hashlib
import re
from collections import Counter
from datetime import datetime, timezone
from urllib.parse import urljoin
import requests
from bs4 import BeautifulSoup

STATE_FILE = "state.json"

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
EVENT_NAME = os.getenv("GITHUB_EVENT_NAME", "schedule").strip()

BULK_SELLER_THRESHOLD = 3

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "cs-CZ,cs;q=0.9,en;q=0.8",
}

EXCLUDE_KEYWORDS = [
    "obal",
    "pouzdro",
    "kryt",
    "nabíječka",
    "nabijecka",
    "magsafe kabel",
    "krabice",
    "na díly",
    "na dily",
    "rozbitý",
    "rozbity",
    "prasklý",
    "praskly",
    "poškozený",
    "poskozeny",
    "8gb",
    "8 gb",
    "13\"",
    "13 palc",
    "intel",
]


def load_state() -> dict:
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                data.setdefault("seen", {})
                data.setdefault("sellers", {})
                data.setdefault("coupons_hash", "")
                data.setdefault("last_heartbeat", "")
                return data
        except Exception:
            pass
    return {"seen": {}, "sellers": {}, "coupons_hash": "", "last_heartbeat": ""}


def save_state(state: dict) -> None:
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


def send_telegram(text: str) -> None:
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("[WARN] Chybí TELEGRAM_BOT_TOKEN nebo TELEGRAM_CHAT_ID.")
        print(text)
        return
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    try:
        resp = requests.post(url, json=payload, timeout=15)
        resp.raise_for_status()
    except Exception as e:
        print(f"[ERROR] Telegram send failed: {e}")


def parse_price(raw: str) -> int:
    digits = re.sub(r"[^\d]", "", raw or "")
    return int(digits) if digits else 0


def matches_macbook_criteria(title: str, desc: str = "", price: int = 0) -> bool:
    text = f"{title} {desc}".lower()
    if "macbook" not in text:
        return False
    for bad in EXCLUDE_KEYWORDS:
        if bad in text:
            return False
    has_chip = any(c in text for c in ["m1", "m2", "m3", "m4", "m5"])
    has_size = any(
        s in text
        for s in ["14", "15", "16", "pro 14", "pro 16", "air 15"]
    )
    has_ram = any(
        r in text
        for r in [
            "16gb", "16 gb", "18gb", "18 gb", "24gb", "24 gb",
            "32gb", "32 gb", "36gb", "36 gb", "48gb", "48 gb", "64gb", "64 gb",
        ]
    )
    if not (has_chip and has_size and has_ram):
        return False
    if price and (price < 12000 or price > 75000):
        return False
    return True


def _extract_next_data(html: str) -> dict | None:
    """Vytáhne JSON ze skriptu __NEXT_DATA__ (používá Sbazar.cz i moderní SPA portály)."""
    m = re.search(
        r'<script[^>]+id=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>',
        html,
        re.DOTALL | re.IGNORECASE,
    )
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except Exception:
        return None


def _walk_json_objects(obj):
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from _walk_json_objects(v)
    elif isinstance(obj, list):
        for item in obj:
            yield from _walk_json_objects(item)


# ---------------------------------------------------------------------------
# 1. BAZOŠ.CZ + KONTROLA PROFILU PRODEJCE (>= 3 inzeráty)
# ---------------------------------------------------------------------------
def inspect_bazos_seller(ad_url: str, session: requests.Session) -> dict:
    info = {"seller_id": "", "seller_name": "", "total_ads": 0, "profile_url": ""}
    try:
        r = session.get(ad_url, headers=HEADERS, timeout=12)
        if r.status_code != 200:
            return info
        soup = BeautifulSoup(r.text, "html.parser")

        seller_link = None
        for a in soup.select("a[href]"):
            href = a.get("href", "")
            if "hodnoceni.php" in href or "idphone=" in href or "/uzivatel/" in href:
                seller_link = a
                break

        if seller_link:
            href = seller_link.get("href", "")
            profile_url = urljoin("https://pc.bazos.cz/", href)
            info["profile_url"] = profile_url
            m_id = re.search(r"idphone=(\d+)", href)
            if m_id:
                info["seller_id"] = f"bazos_{m_id.group(1)}"
            else:
                info["seller_id"] = f"bazos_{hashlib.md5(profile_url.encode()).hexdigest()[:10]}"

            table = seller_link.find_parent("table")
            if table:
                bolds = [b.get_text(strip=True) for b in table.select("b") if b.get_text(strip=True)]
                if bolds:
                    info["seller_name"] = bolds[0]

            pr = session.get(profile_url, headers=HEADERS, timeout=12)
            if pr.status_code == 200:
                psoup = BeautifulSoup(pr.text, "html.parser")
                m_cnt = re.search(r"inzer[aá]t[uů]\s+z\s+(\d+)", pr.text, re.IGNORECASE)
                if m_cnt:
                    info["total_ads"] = int(m_cnt.group(1))
                else:
                    info["total_ads"] = len(psoup.select("div.inzeraty.inzeratyflex"))
    except Exception as e:
        print(f"[WARN] Bazoš seller check error ({ad_url}): {e}")
    return info


def fetch_bazos() -> list[dict]:
    items = []
    urls = [
        "https://pc.bazos.cz/apple/?hledat=MacBook+16GB&hlokalita=&humkreis=25&cenaod=12000&cenado=75000&Submit=Hledat&order=",
        "https://pc.bazos.cz/apple/?hledat=MacBook+Pro+14&hlokalita=&humkreis=25&cenaod=12000&cenado=75000&Submit=Hledat&order=",
        "https://pc.bazos.cz/apple/?hledat=MacBook+Pro+16&hlokalita=&humkreis=25&cenaod=12000&cenado=75000&Submit=Hledat&order=",
        "https://pc.bazos.cz/apple/?hledat=MacBook+Air+15&hlokalita=&humkreis=25&cenaod=12000&cenado=75000&Submit=Hledat&order=",
    ]
    for url in urls:
        try:
            r = requests.get(url, headers=HEADERS, timeout=15)
            r.raise_for_status()
            soup = BeautifulSoup(r.text, "html.parser")
            for box in soup.select("div.inzeraty.inzeratyflex"):
                a = box.select_one("h2.nadpis a")
                if not a:
                    continue
                title = a.get_text(strip=True)
                href = a.get("href", "")
                link = href if href.startswith("http") else f"https://pc.bazos.cz{href}"
                desc_el = box.select_one("div.popis")
                desc = desc_el.get_text(" ", strip=True) if desc_el else ""
                price_el = box.select_one("div.inzeratycena")
                price = parse_price(price_el.get_text() if price_el else "")
                loc_el = box.select_one("div.inzeratylok")
                loc = loc_el.get_text(" ", strip=True) if loc_el else ""
                if matches_macbook_criteria(title, desc, price):
                    ad_id = hashlib.md5(link.encode()).hexdigest()[:12]
                    items.append({
                        "id": f"bazos_{ad_id}",
                        "source": "Bazoš.cz",
                        "title": title,
                        "price": price,
                        "location": loc,
                        "url": link,
                        "seller_id": "",
                        "seller_name": "",
                        "seller_total_ads": 0,
                        "seller_url": "",
                    })
        except Exception as e:
            print(f"[WARN] Bazoš fetch error ({url}): {e}")
    return items


# ---------------------------------------------------------------------------
# 2. SBAZAR.CZ + KONTROLA PROFILU PRODEJCE (>= 3 inzeráty)
# ---------------------------------------------------------------------------
def inspect_sbazar_seller(ad: dict, session: requests.Session) -> dict:
    """Načte detail inzerátu na Sbazaru a z __NEXT_DATA__ nebo profilu zjistí počet aktivních nabídek."""
    info = {
        "seller_id": ad.get("seller_id", ""),
        "seller_name": ad.get("seller_name", ""),
        "total_ads": ad.get("seller_total_ads", 0),
        "profile_url": ad.get("seller_url", ""),
    }
    try:
        r = session.get(ad["url"], headers=HEADERS, timeout=12)
        if r.status_code == 200:
            nd = _extract_next_data(r.text)
            if nd:
                for node in _walk_json_objects(nd):
                    if isinstance(node.get("user"), dict):
                        u = node["user"]
                        uid = u.get("id") or u.get("userId")
                        uname = u.get("name") or u.get("userName") or u.get("nick")
                        cnt = (
                            u.get("advertCount")
                            or u.get("advertsCount")
                            or u.get("activeAdvertsCount")
                            or u.get("itemsCount")
                        )
                        if uid:
                            info["seller_id"] = f"sbazar_{uid}"
                            info["profile_url"] = f"https://www.sbazar.cz/uzivatel/{uid}"
                        if uname:
                            info["seller_name"] = str(uname)
                        if isinstance(cnt, int) and cnt > info["total_ads"]:
                            info["total_ads"] = cnt

            if not info["profile_url"]:
                soup = BeautifulSoup(r.text, "html.parser")
                u_link = soup.select_one("a[href*='/uzivatel/']")
                if u_link:
                    href = u_link.get("href", "")
                    info["profile_url"] = urljoin("https://www.sbazar.cz/", href)
                    info["seller_name"] = info["seller_name"] or u_link.get_text(strip=True)
                    info["seller_id"] = info["seller_id"] or f"sbazar_{hashlib.md5(info['profile_url'].encode()).hexdigest()[:10]}"

        # Pokud máme URL profilu, ale ještě ne celkový počet inzerátů, ověříme stránku profilu
        if info["profile_url"] and info["total_ads"] == 0:
            pr = session.get(info["profile_url"], headers=HEADERS, timeout=12)
            if pr.status_code == 200:
                m_cnt = re.search(r"(\d+)\s+(?:aktivn[ií]ch\s+)?inzer[aá]t", pr.text, re.IGNORECASE)
                if m_cnt:
                    info["total_ads"] = int(m_cnt.group(1))
                else:
                    psoup = BeautifulSoup(pr.text, "html.parser")
                    ad_links = {
                        a.get("href", "").split("?")[0]
                        for a in psoup.select("a[href*='/inzerat/']")
                        if a.get("href")
                    }
                    info["total_ads"] = len(ad_links)
    except Exception as e:
        print(f"[WARN] Sbazar seller check error ({ad['url']}): {e}")
    return info


def fetch_sbazar() -> list[dict]:
    items = []
    queries = ["MacBook Pro 14", "MacBook Pro 16", "MacBook Air 15"]
    for q in queries:
        url = f"https://www.sbazar.cz/hledej/{requests.utils.quote(q)}"
        try:
            r = requests.get(url, headers=HEADERS, timeout=15)
            r.raise_for_status()

            # Primárně čteme strukturovaný JSON (__NEXT_DATA__)
            nd = _extract_next_data(r.text)
            if nd:
                for node in _walk_json_objects(nd):
                    title = node.get("name") or node.get("title")
                    seo_name = node.get("seoName") or node.get("slug")
                    ad_num = node.get("id")
                    if not (isinstance(title, str) and ad_num and seo_name):
                        continue
                    price_val = node.get("price")
                    if isinstance(price_val, dict):
                        price = int(price_val.get("value") or price_val.get("amount") or 0)
                    elif isinstance(price_val, (int, float)):
                        price = int(price_val)
                    else:
                        price = 0
                    desc = str(node.get("description") or node.get("perex") or "")
                    if not matches_macbook_criteria(title, desc, price):
                        continue

                    ad_url = f"https://www.sbazar.cz/inzerat/{ad_num}-{seo_name}"
                    user = node.get("user") if isinstance(node.get("user"), dict) else {}
                    uid = user.get("id") or user.get("userId")
                    uname = user.get("name") or user.get("nick") or ""
                    cnt = (
                        user.get("advertCount")
                        or user.get("advertsCount")
                        or user.get("activeAdvertsCount")
                        or 0
                    )
                    loc_obj = node.get("locality") if isinstance(node.get("locality"), dict) else {}
                    loc = loc_obj.get("municipality") or loc_obj.get("district") or ""

                    items.append({
                        "id": f"sbazar_{ad_num}",
                        "source": "Sbazar.cz",
                        "title": title,
                        "price": price,
                        "location": str(loc),
                        "url": ad_url,
                        "seller_id": f"sbazar_{uid}" if uid else "",
                        "seller_name": str(uname),
                        "seller_total_ads": int(cnt) if isinstance(cnt, int) else 0,
                        "seller_url": f"https://www.sbazar.cz/uzivatel/{uid}" if uid else "",
                    })

            # Fallback přes HTML odkazy, pokud by __NEXT_DATA__ nevrátilo položky
            soup = BeautifulSoup(r.text, "html.parser")
            for link_el in soup.select("a[href*='/inzerat/']"):
                href = link_el.get("href", "")
                if not href:
                    continue
                full_url = href if href.startswith("http") else f"https://www.sbazar.cz{href}"
                clean_url = full_url.split("?")[0]
                text = link_el.get_text(" ", strip=True)
                price_match = re.search(r"(\d[\d\s]{2,8})\s*Kč", text)
                price = parse_price(price_match.group(1)) if price_match else 0
                if matches_macbook_criteria(text, "", price):
                    m_id = re.search(r"/inzerat/(\d+)", clean_url)
                    ad_key = f"sbazar_{m_id.group(1)}" if m_id else f"sbazar_{hashlib.md5(clean_url.encode()).hexdigest()[:12]}"
                    items.append({
                        "id": ad_key,
                        "source": "Sbazar.cz",
                        "title": text[:110],
                        "price": price,
                        "location": "",
                        "url": clean_url,
                        "seller_id": "",
                        "seller_name": "",
                        "seller_total_ads": 0,
                        "seller_url": "",
                    })
        except Exception as e:
            print(f"[WARN] Sbazar fetch error ({q}): {e}")
    return items


# ---------------------------------------------------------------------------
# 3. AUKRO.CZ (REST API + HTML FALLBACK + KONTROLA PRODEJCE >= 3 inzeráty)
# ---------------------------------------------------------------------------
def inspect_aukro_seller(ad: dict, session: requests.Session) -> dict:
    """Zjistí prodejce a celkový počet jeho aktivních nabídek na Aukru přes API nebo profil."""
    info = {
        "seller_id": ad.get("seller_id", ""),
        "seller_name": ad.get("seller_name", ""),
        "total_ads": ad.get("seller_total_ads", 0),
        "profile_url": ad.get("seller_url", ""),
    }
    try:
        # Pokud ještě neznáme prodejce, vytáhneme ho z detailu nabídky přes Aukro REST API
        num_id = ad.get("raw_id")
        if not num_id:
            m_id = re.search(r"-(\d{6,})$", ad["url"])
            if m_id:
                num_id = m_id.group(1)

        if num_id and (not info["seller_id"] or not info["seller_name"]):
            api_item = f"https://aukro.cz/backend/api/offers/{num_id}"
            r = session.get(
                api_item,
                headers={**HEADERS, "Accept": "application/json"},
                timeout=12,
            )
            if r.status_code == 200:
                data = r.json()
                seller = data.get("seller") or data.get("user") or {}
                sid = seller.get("id") or seller.get("userId")
                sname = seller.get("login") or seller.get("userName") or seller.get("name")
                if sid:
                    info["seller_id"] = f"aukro_{sid}"
                if sname:
                    info["seller_name"] = str(sname)
                    info["profile_url"] = f"https://aukro.cz/uzivatel/{sname}/nabidky"

        # Zjištění celkového počtu aktivních nabídek prodejce na Aukru
        if info["seller_name"] and info["total_ads"] == 0:
            search_api = "https://aukro.cz/backend/api/offers/search"
            params = {
                "userLogin": info["seller_name"],
                "page": 0,
                "size": 1,
            }
            sr = session.get(
                search_api,
                params=params,
                headers={**HEADERS, "Accept": "application/json"},
                timeout=12,
            )
            if sr.status_code == 200:
                sdata = sr.json()
                total = (
                    sdata.get("totalElements")
                    or (sdata.get("page") or {}).get("totalElements")
                    or sdata.get("totalCount")
                )
                if isinstance(total, int):
                    info["total_ads"] = total

        if info["profile_url"] and info["total_ads"] == 0:
            pr = session.get(info["profile_url"], headers=HEADERS, timeout=12)
            if pr.status_code == 200:
                m_cnt = re.search(r"(\d+)\s+(?:aktivn[ií]ch\s+)?nab[ií]d", pr.text, re.IGNORECASE)
                if m_cnt:
                    info["total_ads"] = int(m_cnt.group(1))
    except Exception as e:
        print(f"[WARN] Aukro seller check error ({ad['url']}): {e}")
    return info


def fetch_aukro() -> list[dict]:
    """V8: Primárně volá veřejné JSON API Aukro (/backend/api/offers/search) + záloha přes HTML."""
    items = []
    session = requests.Session()
    session.headers.update(HEADERS)

    queries = ["MacBook Pro 14", "MacBook Pro 16", "MacBook Air 15", "MacBook 16GB"]
    api_url = "https://aukro.cz/backend/api/offers/search"

    for q in queries:
        try:
            params = {
                "text": q,
                "page": 0,
                "size": 40,
                "priceFrom": 12000,
                "priceTo": 75000,
                "sort": "startingTime:DESC",
            }
            r = session.get(
                api_url,
                params=params,
                headers={**HEADERS, "Accept": "application/json"},
                timeout=15,
            )
            if r.status_code == 200:
                data = r.json()
                offers = data.get("content") or data.get("offers") or data.get("items") or []
                for off in offers:
                    title = off.get("name") or off.get("title") or ""
                    oid = off.get("id") or off.get("offerId")
                    seo_url = off.get("seoUrl") or off.get("url") or ""
                    price_obj = off.get("price") or off.get("buyNowPrice") or off.get("currentPrice")
                    if isinstance(price_obj, dict):
                        price = int(float(price_obj.get("amount") or price_obj.get("value") or 0))
                    elif isinstance(price_obj, (int, float)):
                        price = int(float(price_obj))
                    else:
                        price = 0

                    if not matches_macbook_criteria(title, "", price):
                        continue

                    if seo_url.startswith("http"):
                        full_url = seo_url
                    elif seo_url:
                        full_url = f"https://aukro.cz/{seo_url.lstrip('/')}"
                    elif oid:
                        full_url = f"https://aukro.cz/nabidka-{oid}"
                    else:
                        continue

                    seller = off.get("seller") or off.get("user") or {}
                    sid = seller.get("id") or seller.get("userId")
                    sname = seller.get("login") or seller.get("userName") or ""

                    items.append({
                        "id": f"aukro_{oid}" if oid else f"aukro_{hashlib.md5(full_url.encode()).hexdigest()[:12]}",
                        "raw_id": str(oid) if oid else "",
                        "source": "Aukro.cz",
                        "title": title,
                        "price": price,
                        "location": str(off.get("location") or off.get("city") or ""),
                        "url": full_url.split("?")[0],
                        "seller_id": f"aukro_{sid}" if sid else (f"aukro_{sname}" if sname else ""),
                        "seller_name": str(sname),
                        "seller_total_ads": 0,
                        "seller_url": f"https://aukro.cz/uzivatel/{sname}/nabidky" if sname else "",
                    })
        except Exception as e:
            print(f"[WARN] Aukro API error ({q}): {e}")

    # HTML fallback, pokud by API vrátilo 0 výsledků
    if not items:
        try:
            url = "https://aukro.cz/vysledky-vyhledavani?text=MacBook%2016GB"
            r = session.get(url, timeout=15)
            if r.status_code == 200:
                soup = BeautifulSoup(r.text, "html.parser")
                for a in soup.select("a[href]"):
                    href = a.get("href", "")
                    if not re.search(r"-[0-9]{7,}$", href.split("?")[0]):
                        continue
                    full_url = href if href.startswith("http") else f"https://aukro.cz{href}"
                    clean_url = full_url.split("?")[0]
                    title = a.get_text(" ", strip=True)
                    if len(title) < 10:
                        continue
                    card = a.find_parent(["article", "div"])
                    card_text = card.get_text(" ", strip=True) if card else title
                    pm = re.search(r"(\d[\d\s]{2,8})\s*Kč", card_text)
                    price = parse_price(pm.group(1)) if pm else 0
                    if matches_macbook_criteria(title, card_text, price):
                        m_id = re.search(r"-(\d{7,})$", clean_url)
                        raw_id = m_id.group(1) if m_id else ""
                        items.append({
                            "id": f"aukro_{raw_id}" if raw_id else f"aukro_{hashlib.md5(clean_url.encode()).hexdigest()[:12]}",
                            "raw_id": raw_id,
                            "source": "Aukro.cz",
                            "title": title[:110],
                            "price": price,
                            "location": "",
                            "url": clean_url,
                            "seller_id": "",
                            "seller_name": "",
                            "seller_total_ads": 0,
                            "seller_url": "",
                        })
        except Exception as e:
            print(f"[WARN] Aukro HTML fallback error: {e}")

    return items


# ---------------------------------------------------------------------------
# 4. VINTED.CZ (ROBUSTNÍ SESSION + CSRF / COOKIE + MULTI-ENDPOINT + PRODEJCE)
# ---------------------------------------------------------------------------
def fetch_vinted() -> list[dict]:
    """V8: Získá session cookies z hlavní stránky Vinted a dotazuje se na katalog i detail prodejce."""
    items = []
    session = requests.Session()
    vinted_headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "cs-CZ,cs;q=0.9,en;q=0.8",
        "Referer": "https://www.vinted.cz/catalog?search_text=MacBook",
        "Origin": "https://www.vinted.cz",
    }

    try:
        # 1. Krok: Inicializace cookies (_vinted_fr_session / anon_id)
        home = session.get(
            "https://www.vinted.cz/catalog?search_text=MacBook",
            headers={**HEADERS, "Referer": "https://www.vinted.cz/"},
            timeout=15,
        )
        csrf_match = re.search(r'name="csrf-token"\s+content="([^"]+)"', home.text)
        if csrf_match:
            vinted_headers["X-CSRF-Token"] = csrf_match.group(1)

        endpoints = [
            "https://www.vinted.cz/api/v2/catalog/items",
            "https://api.vinted.cz/svc-catalogue/items",
        ]
        queries = ["MacBook Pro 14", "MacBook Pro 16", "MacBook Air 15", "MacBook"]

        for q in queries:
            params = {
                "search_text": q,
                "order": "newest_first",
                "per_page": 40,
                "price_from": 12000,
                "price_to": 75000,
            }
            data = None
            for ep in endpoints:
                try:
                    resp = session.get(ep, params=params, headers=vinted_headers, timeout=15)
                    if resp.status_code == 200:
                        data = resp.json()
                        if isinstance(data.get("items"), list):
                            break
                except Exception:
                    continue

            if not (data and isinstance(data.get("items"), list)):
                continue

            for it in data["items"]:
                title = it.get("title", "")
                price_info = it.get("price") or {}
                if isinstance(price_info, dict):
                    raw_price = price_info.get("amount") or price_info.get("value")
                else:
                    raw_price = it.get("price_numeric") or price_info
                price = int(float(raw_price)) if raw_price else 0

                item_id = it.get("id")
                item_url = it.get("url") or f"https://www.vinted.cz/items/{item_id}"
                if not item_url.startswith("http"):
                    item_url = f"https://www.vinted.cz{item_url}"

                user_obj = it.get("user") or {}
                uid = user_obj.get("id")
                uname = user_obj.get("login", "")
                item_count = user_obj.get("item_count") or 0

                if matches_macbook_criteria(title, "", price):
                    items.append({
                        "id": f"vinted_{item_id}",
                        "source": "Vinted.cz",
                        "title": title,
                        "price": price,
                        "location": it.get("city", ""),
                        "url": item_url.split("?")[0],
                        "seller_id": f"vinted_{uid}" if uid else "",
                        "seller_name": uname,
                        "seller_total_ads": int(item_count) if isinstance(item_count, int) else 0,
                        "seller_url": f"https://www.vinted.cz/member/{uid}" if uid else "",
                    })
            time.sleep(0.6)
    except Exception as e:
        print(f"[WARN] Vinted fetch error: {e}")

    return items


def check_coupons() -> list[str]:
    coupons = []
    url = "https://www.kuponer.cz/slevove-kupony/alza-cz/"
    try:
        r = requests.get(url, headers=HEADERS, timeout=15)
        if r.status_code == 200:
            soup = BeautifulSoup(r.text, "html.parser")
            for el in soup.select("h2, h3"):
                txt = el.get_text(" ", strip=True)
                if any(k in txt.lower() for k in ["apple", "macbook", "notebook", "sleva", "kč", "%"]):
                    if 8 <= len(txt) <= 100 and txt not in coupons:
                        coupons.append(txt)
    except Exception as e:
        print(f"[WARN] Kuponer fetch error: {e}")
    return coupons[:6]


def main() -> None:
    state = load_state()
    seen = state["seen"]
    sellers_mem = state["sellers"]

    all_items = []
    source_counts = {"Bazoš.cz": 0, "Sbazar.cz": 0, "Aukro.cz": 0, "Vinted.cz": 0}
    for fetcher in (fetch_bazos, fetch_sbazar, fetch_aukro, fetch_vinted):
        res = fetcher()
        all_items.extend(res)
        time.sleep(1)

    deduped = {}
    for item in all_items:
        deduped[item["id"]] = item

    for item in deduped.values():
        source_counts[item["source"]] = source_counts.get(item["source"], 0) + 1

    new_ads = []
    price_drops = []

    for ad_id, ad in deduped.items():
        price = ad["price"]
        if ad_id not in seen:
            new_ads.append(ad)
        else:
            old_price = seen[ad_id].get("price", 0)
            if price > 0 and old_price > 0 and price < old_price:
                ad["old_price"] = old_price
                seen[ad_id]["price"] = price
                price_drops.append(ad)

    # Kontrola profilu prodejce u nových inzerátů na Bazoši, Sbazaru i Aukru
    check_session = requests.Session()
    for ad in new_ads:
        if ad["source"] == "Bazoš.cz":
            s_info = inspect_bazos_seller(ad["url"], check_session)
        elif ad["source"] == "Sbazar.cz":
            s_info = inspect_sbazar_seller(ad, check_session)
        elif ad["source"] == "Aukro.cz":
            s_info = inspect_aukro_seller(ad, check_session)
        else:
            s_info = {}

        if s_info:
            if s_info.get("seller_id"):
                ad["seller_id"] = s_info["seller_id"]
            if s_info.get("seller_name"):
                ad["seller_name"] = s_info["seller_name"]
            if s_info.get("total_ads", 0) > ad.get("seller_total_ads", 0):
                ad["seller_total_ads"] = s_info["total_ads"]
            if s_info.get("profile_url"):
                ad["seller_url"] = s_info["profile_url"]
        time.sleep(0.35)

    # Počty aktivních MacBooků od stejného prodejce v aktuálním běhu
    batch_seller_counts = Counter(
        ad["seller_id"] for ad in deduped.values() if ad.get("seller_id")
    )

    # Aktualizace paměti prodejců v state.json
    for ad in deduped.values():
        sid = ad.get("seller_id")
        if not sid:
            continue
        rec = sellers_mem.setdefault(
            sid,
            {
                "name": ad.get("seller_name", ""),
                "source": ad["source"],
                "url": ad.get("seller_url", ""),
                "ad_ids": [],
                "reported_total_ads": 0,
            },
        )
        if ad.get("seller_name"):
            rec["name"] = ad["seller_name"]
        if ad.get("seller_url"):
            rec["url"] = ad["seller_url"]
        if ad["id"] not in rec["ad_ids"]:
            rec["ad_ids"].append(ad["id"])
        if ad.get("seller_total_ads", 0) > rec.get("reported_total_ads", 0):
            rec["reported_total_ads"] = ad["seller_total_ads"]

    # Uložení nových inzerátů do seen
    for ad in new_ads:
        seen[ad["id"]] = {
            "title": ad["title"],
            "price": ad["price"],
            "url": ad["url"],
            "seller_id": ad.get("seller_id", ""),
            "first_seen": datetime.now(timezone.utc).isoformat(),
        }

    # Odeslání upozornění na nové inzeráty (prahová hodnota >= 3 aktivní inzeráty / MacBooky)
    for ad in new_ads:
        price_str = f"{ad['price']:,} Kč".replace(",", " ") if ad["price"] else "Neuvedena"
        loc_str = f" | 📍 {ad['location']}" if ad.get("location") else ""

        sid = ad.get("seller_id", "")
        s_rec = sellers_mem.get(sid, {}) if sid else {}
        known_macbooks = max(
            len(s_rec.get("ad_ids", [])),
            batch_seller_counts.get(sid, 0),
        )
        total_active = max(
            ad.get("seller_total_ads", 0),
            s_rec.get("reported_total_ads", 0),
        )

        seller_warning = ""
        if total_active >= BULK_SELLER_THRESHOLD or known_macbooks >= BULK_SELLER_THRESHOLD:
            s_name = ad.get("seller_name") or s_rec.get("name") or "Neznámý prodejce"
            details = []
            if total_active >= BULK_SELLER_THRESHOLD:
                details.append(f"celkem <b>{total_active} aktivních inzerátů</b> na profilu")
            if known_macbooks >= BULK_SELLER_THRESHOLD:
                details.append(f"evidováno <b>{known_macbooks} MacBooků</b> od tohoto prodejce")
            detail_txt = " (" + ", ".join(details) + ")" if details else ""
            profile_link = (
                f" — <a href=\"{ad['seller_url']}\">Profil prodejce</a>"
                if ad.get("seller_url")
                else ""
            )
            seller_warning = (
                f"\n⚠️ <b>Pozor, velkoprodejce / překupník:</b> {s_name}{detail_txt}{profile_link}"
            )

        msg = (
            f"🆕 <b>Nový MacBook ({ad['source']})</b>\n"
            f"💻 {ad['title']}\n"
            f"💰 <b>{price_str}</b>{loc_str}"
            f"{seller_warning}\n"
            f"🔗 <a href=\"{ad['url']}\">Otevřít inzerát</a>"
        )
        send_telegram(msg)
        time.sleep(0.5)

    for ad in price_drops:
        old_str = f"{ad['old_price']:,} Kč".replace(",", " ")
        new_str = f"{ad['price']:,} Kč".replace(",", " ")
        msg = (
            f"📉 <b>Sleva u uloženého MacBooku ({ad['source']})</b>\n"
            f"💻 {ad['title']}\n"
            f"💰 {old_str} ➡️ <b>{new_str}</b>\n"
            f"🔗 <a href=\"{ad['url']}\">Otevřít inzerát</a>"
        )
        send_telegram(msg)
        time.sleep(0.5)

    coupons = check_coupons()
    if coupons:
        c_hash = hashlib.md5("|".join(coupons).encode()).hexdigest()
        if c_hash != state.get("coupons_hash"):
            state["coupons_hash"] = c_hash
            lines = "\n".join(f"• {c}" for c in coupons)
            send_telegram(f"🎟️ <b>Aktualizace kuponů (Kuponer / Alza):</b>\n{lines}")

    now_utc = datetime.now(timezone.utc)
    today_str = now_utc.strftime("%Y-%m-%d")

    bulk_count = sum(
        1
        for s in sellers_mem.values()
        if s.get("reported_total_ads", 0) >= BULK_SELLER_THRESHOLD
        or len(s.get("ad_ids", [])) >= BULK_SELLER_THRESHOLD
    )

    if EVENT_NAME == "workflow_dispatch":
        breakdown = ", ".join(f"{k}: {v}" for k, v in source_counts.items())
        send_telegram(
            f"✅ <b>Souhrn ručního běhu (v8)</b>\n"
            f"• Nalezeno celkem: <b>{len(deduped)}</b> ({breakdown})\n"
            f"• Nově odesláno: <b>{len(new_ads)}</b> | Slevy: <b>{len(price_drops)}</b>\n"
            f"• Celkem v paměti: <b>{len(seen)}</b> (velkoprodejců ≥ 3: <b>{bulk_count}</b>)"
        )
    elif now_utc.hour == 7 and state.get("last_heartbeat") != today_str:
        state["last_heartbeat"] = today_str
        send_telegram(
            f"☀️ <b>Denní kontrola stavu – MacBook Hunter v8 běží</b>\n"
            f"• Sledovaných nabídek v paměti: <b>{len(seen)}</b>\n"
            f"• Evidovaných velkoprodejců (≥ 3): <b>{bulk_count}</b>\n"
            f"• Nových za poslední cyklus: <b>{len(new_ads)}</b>"
        )

    save_state(state)
    print(
        f"Hotovo (v8). Nalezeno: {len(deduped)} {source_counts}, nových: {len(new_ads)}, "
        f"slev: {len(price_drops)}, velkoprodejců: {bulk_count}."
    )


if __name__ == "__main__":
    main()
