import os
import json
import time
import hashlib
import re
from datetime import datetime, timezone
import requests
from bs4 import BeautifulSoup

STATE_FILE = "state.json"

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
EVENT_NAME = os.getenv("GITHUB_EVENT_NAME", "schedule").strip()

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "cs-CZ,cs;q=0.9,en;q=0.8",
}

INCLUDE_KEYWORDS = [
    "macbook",
    "m1",
    "m2",
    "m3",
    "m4",
    "m5",
    "pro 14",
    "pro 16",
    "air 15",
    "14\"",
    "15\"",
    "16\"",
    "14 palc",
    "15 palc",
    "16 palc",
]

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
                data.setdefault("coupons_hash", "")
                data.setdefault("last_heartbeat", "")
                return data
        except Exception:
            pass
    return {"seen": {}, "coupons_hash": "", "last_heartbeat": ""}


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
        for r in ["16gb", "16 gb", "18gb", "18 gb", "24gb", "24 gb", "32gb", "32 gb", "36gb", "36 gb", "48gb", "48 gb", "64gb", "64 gb"]
    )
    if not (has_chip and has_size and has_ram):
        return False
    if price and (price < 12000 or price > 75000):
        return False
    return True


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
                    })
        except Exception as e:
            print(f"[WARN] Bazoš fetch error ({url}): {e}")
    return items


def fetch_sbazar() -> list[dict]:
    items = []
    queries = ["MacBook Pro 14", "MacBook Pro 16", "MacBook Air 15"]
    for q in queries:
        url = f"https://www.sbazar.cz/hledej/{requests.utils.quote(q)}"
        try:
            r = requests.get(url, headers=HEADERS, timeout=15)
            r.raise_for_status()
            soup = BeautifulSoup(r.text, "html.parser")
            for link_el in soup.select("a[href*='/inzerat/']"):
                href = link_el.get("href", "")
                if not href:
                    continue
                full_url = href if href.startswith("http") else f"https://www.sbazar.cz{href}"
                text = link_el.get_text(" ", strip=True)
                price_match = re.search(r"(\d[\d\s]{2,8})\s*Kč", text)
                price = parse_price(price_match.group(1)) if price_match else 0
                if matches_macbook_criteria(text, "", price):
                    ad_id = hashlib.md5(full_url.split("?")[0].encode()).hexdigest()[:12]
                    items.append({
                        "id": f"sbazar_{ad_id}",
                        "source": "Sbazar.cz",
                        "title": text[:110],
                        "price": price,
                        "location": "",
                        "url": full_url.split("?")[0],
                    })
        except Exception as e:
            print(f"[WARN] Sbazar fetch error ({q}): {e}")
    return items


def fetch_aukro() -> list[dict]:
    items = []
    url = "https://aukro.cz/vysledky-vyhledavani?text=MacBook%2016GB"
    try:
        r = requests.get(url, headers=HEADERS, timeout=15)
        r.raise_for_status()
        soup = BeautifulSoup(r.text, "html.parser")
        for a in soup.select("a[href*='/macbook-']"):
            href = a.get("href", "")
            full_url = href if href.startswith("http") else f"https://aukro.cz{href}"
            title = a.get_text(" ", strip=True)
            if len(title) < 10:
                continue
            if matches_macbook_criteria(title):
                ad_id = hashlib.md5(full_url.split("?")[0].encode()).hexdigest()[:12]
                items.append({
                    "id": f"aukro_{ad_id}",
                    "source": "Aukro.cz",
                    "title": title[:110],
                    "price": 0,
                    "location": "",
                    "url": full_url.split("?")[0],
                })
    except Exception as e:
        print(f"[WARN] Aukro fetch error: {e}")
    return items


def fetch_vinted() -> list[dict]:
    """V6: Používá stabilní katalogový endpoint api.vinted.cz/svc-catalogue/items."""
    items = []
    session = requests.Session()
    session.headers.update(HEADERS)
    try:
        session.get("https://www.vinted.cz/", timeout=12)
        api_url = "https://www.vinted.cz/api/v2/catalog/items"
        fallback_url = "https://api.vinted.cz/svc-catalogue/items"
        params = {
            "search_text": "MacBook",
            "order": "newest_first",
            "per_page": 40,
            "price_from": 12000,
            "price_to": 75000,
        }
        data = None
        for endpoint in (fallback_url, api_url):
            try:
                resp = session.get(endpoint, params=params, timeout=15)
                if resp.status_code == 200:
                    data = resp.json()
                    break
            except Exception:
                continue
        if data and isinstance(data.get("items"), list):
            for it in data["items"]:
                title = it.get("title", "")
                price_info = it.get("price") or {}
                raw_price = price_info.get("amount") if isinstance(price_info, dict) else it.get("price_numeric", 0)
                price = int(float(raw_price)) if raw_price else 0
                item_url = it.get("url") or f"https://www.vinted.cz/items/{it.get('id')}"
                if not item_url.startswith("http"):
                    item_url = f"https://www.vinted.cz{item_url}"
                if matches_macbook_criteria(title, "", price):
                    items.append({
                        "id": f"vinted_{it.get('id')}",
                        "source": "Vinted.cz",
                        "title": title,
                        "price": price,
                        "location": it.get("city", ""),
                        "url": item_url,
                    })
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

    all_items = []
    for fetcher in (fetch_bazos, fetch_sbazar, fetch_aukro, fetch_vinted):
        all_items.extend(fetcher())
        time.sleep(1)

    deduped = {}
    for item in all_items:
        deduped[item["id"]] = item

    new_ads = []
    price_drops = []

    for ad_id, ad in deduped.items():
        price = ad["price"]
        if ad_id not in seen:
            seen[ad_id] = {
                "title": ad["title"],
                "price": price,
                "url": ad["url"],
                "first_seen": datetime.now(timezone.utc).isoformat(),
            }
            new_ads.append(ad)
        else:
            old_price = seen[ad_id].get("price", 0)
            if price > 0 and old_price > 0 and price < old_price:
                ad["old_price"] = old_price
                seen[ad_id]["price"] = price
                price_drops.append(ad)

    for ad in new_ads:
        price_str = f"{ad['price']:,} Kč".replace(",", " ") if ad["price"] else "Neuvedena"
        loc_str = f" | 📍 {ad['location']}" if ad.get("location") else ""
        msg = (
            f"🆕 <b>Nový MacBook ({ad['source']})</b>\n"
            f"💻 {ad['title']}\n"
            f"💰 <b>{price_str}</b>{loc_str}\n"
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

    if EVENT_NAME == "workflow_dispatch":
        send_telegram(
            f"✅ <b>Souhrn ručního běhu (v6)</b>\n"
            f"• Zkontrolováno odpovídajících nabídek: <b>{len(deduped)}</b>\n"
            f"• Nově odesláno: <b>{len(new_ads)}</b> | Slevy: <b>{len(price_drops)}</b>\n"
            f"• Celkem v paměti: <b>{len(seen)}</b>"
        )
    elif now_utc.hour == 7 and state.get("last_heartbeat") != today_str:
        state["last_heartbeat"] = today_str
        send_telegram(
            f"☀️ <b>Denní kontrola stavu – MacBook Hunter v6 běží</b>\n"
            f"• Sledovaných nabídek v paměti: <b>{len(seen)}</b>\n"
            f"• Nových za poslední cyklus: <b>{len(new_ads)}</b>"
        )

    save_state(state)
    print(f"Hotovo (v6). Nalezeno: {len(deduped)}, nových: {len(new_ads)}, slev: {len(price_drops)}.")


if __name__ == "__main__":
    main()
