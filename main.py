import os
import json
import html
import logging
from datetime import datetime, timezone, timedelta
from typing import Dict, Any, List
import requests
import yaml

from scrapers import OfferCollector, CouponHunter
from analyzer import OfferAnalyzer

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger(__name__)

STATE_FILE = "state.json"
CONFIG_FILE = "config.yaml"


def load_config() -> Dict[str, Any]:
    with open(CONFIG_FILE, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def load_state() -> Dict[str, Any]:
    if not os.path.exists(STATE_FILE):
        return {
            "seen_offers": {},
            "last_green_alert_iso": None,
            "yellow_queue": [],
        }
    with open(STATE_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def save_state(state: Dict[str, Any], retention_days: int = 45) -> None:
    cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
    cleaned_seen = {}
    for oid, info in state.get("seen_offers", {}).items():
        try:
            seen_dt = datetime.fromisoformat(info["last_seen"])
            if seen_dt >= cutoff:
                cleaned_seen[oid] = info
        except Exception:
            cleaned_seen[oid] = info

    state["seen_offers"] = cleaned_seen
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


def send_telegram_raw(message: str) -> bool:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        logger.warning("Chybí TELEGRAM_BOT_TOKEN nebo TELEGRAM_CHAT_ID.")
        return False

    api_url = f"https://api.telegram.org/bot{token}/sendMessage"
    try:
        resp = requests.post(
            api_url,
            json={
                "chat_id": chat_id,
                "text": message,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
            timeout=15,
        )
        return resp.status_code == 200
    except Exception as e:
        logger.error(f"Chyba odeslání Telegram zprávy: {e}")
        return False


def send_telegram_alert(match: Dict[str, Any], is_price_drop: bool = False, old_price: int = 0) -> bool:
    ext = match["extracted"]
    title_esc = html.escape(match["title"])
    source_esc = html.escape(match["source"])
    loc_esc = html.escape(match.get("location", ""))
    warranty_esc = html.escape(str(ext.get("warranty_info", "Neuvedeno")))
    kb_esc = html.escape(str(ext.get("keyboard_display", ext.get("keyboard_layout", "Neuvedeno"))))

    badges = [f"<b>{match['priority_label']}</b>"]
    if is_price_drop:
        badges.append(f"📉 <b>SLEVA (původně {old_price:,} Kč)</b>".replace(",", " "))
    if match["zone"] == "YELLOW":
        extra = match["extra_over_ideal_czk"]
        badges.append(f"⚠️ <b>TOLERANCE +{extra:,} Kč</b>".replace(",", " "))

    header = " | ".join(badges)

    gross = match["final_gross_czk"]
    net = match["effective_net_czk"]
    if gross == 0:
        price_line = "💰 <b>Cena:</b> Dohodou (ověřit u prodejce)"
    elif match["vat_deductible"]:
        price_line = (
            f"💰 <b>Cena s DPH:</b> {gross:,} Kč "
            f"(<b>čistý náklad bez DPH: {net:,} Kč</b>)"
        ).replace(",", " ")
    else:
        price_line = f"💰 <b>Cena konečná (bez odpočtu DPH):</b> {gross:,} Kč".replace(",", " ")

    coupon_line = ""
    if match.get("coupon_used"):
        c = match["coupon_used"]
        code_esc = html.escape(c["code"])
        desc_esc = html.escape(c["description"])
        coupon_line = f"\n🎟 <b>Slevový kupon:</b> <code>{code_esc}</code> ({desc_esc})"

    bat_val = ext.get("battery_percent")
    bat_str = f"{bat_val} %" if bat_val is not None else "Neuvedeno (ověřit)"

    message = (
        f"{header}\n\n"
        f"💻 <b>{title_esc}</b>\n"
        f"{price_line}{coupon_line}\n"
        f"⚙️ <b>Specifikace:</b> {ext.get('screen_inches')}\" | Apple {ext.get('chip')} | "
        f"{ext.get('ram_gb')} GB RAM | {ext.get('ssd_gb', '?')} GB SSD\n"
        f"🔋 <b>Baterie:</b> {bat_str}\n"
        f"⌨️ <b>Klávesnice:</b> {kb_esc}\n"
        f"🛡 <b>Záruka:</b> {warranty_esc}\n"
        f"📍 <b>Zdroj:</b> {source_esc} ({loc_esc})\n"
        f"🔗 <a href=\"{match['url']}\">Otevřít nabídku</a>"
    )
    return send_telegram_raw(message)


def main():
    config = load_config()
    state = load_state()
    now = datetime.now(timezone.utc)
    now_iso = now.isoformat()
    seen = state.setdefault("seen_offers", {})

    logger.info("1. Stahuji aktivní slevové kupony...")
    coupons = CouponHunter().fetch_active_coupons()
    total_coupons = sum(len(v) for v in coupons.values())
    logger.info(f"Načteno {total_coupons} kuponů pro {len(coupons)} obchodů.")

    logger.info("2. Skenuji e-shopy a bazary přes Playwright...")
    collector = OfferCollector(seen_offers=seen)
    raw_offers = collector.collect_all()
    logger.info(f"Získáno celkem {len(raw_offers)} surových nabídek: {collector.source_stats}")

    analyzer = OfferAnalyzer(config)
    yellow_queue: List[Dict[str, Any]] = state.setdefault("yellow_queue", [])

    alerts_sent_this_run = 0

    for offer in raw_offers:
        oid = offer["id"]
        current_price = offer["price_czk"]

        prev_record = seen.get(oid)
        is_new = prev_record is None
        is_price_drop = (
            prev_record is not None
            and current_price > 0
            and prev_record.get("price_czk", 0) > current_price
        )

        seen[oid] = {
            "price_czk": current_price,
            "last_seen": now_iso,
            "title": offer["title"],
        }

        if not is_new and not is_price_drop:
            continue

        match = analyzer.analyze_offer(offer, coupons)
        if not match:
            continue

        old_price = prev_record.get("price_czk", 0) if prev_record else 0

        if match["zone"] == "GREEN":
            if send_telegram_alert(match, is_price_drop=is_price_drop, old_price=old_price):
                alerts_sent_this_run += 1
                state["last_green_alert_iso"] = now_iso
        elif match["zone"] == "YELLOW":
            if not any(q["id"] == oid for q in yellow_queue):
                match["queued_at_iso"] = now_iso
                match["is_price_drop"] = is_price_drop
                match["old_price"] = old_price
                yellow_queue.append(match)

    delay_hours = config["budget"].get("yellow_zone_delay_hours", 0)
    last_green_iso = state.get("last_green_alert_iso")
    should_flush_yellow = False

    if delay_hours <= 0:
        should_flush_yellow = True
    elif last_green_iso is None:
        if yellow_queue:
            oldest_dt = datetime.fromisoformat(yellow_queue[0]["queued_at_iso"])
            if now - oldest_dt >= timedelta(hours=delay_hours):
                should_flush_yellow = True
    else:
        last_green_dt = datetime.fromisoformat(last_green_iso)
        if now - last_green_dt >= timedelta(hours=delay_hours):
            should_flush_yellow = True

    if should_flush_yellow and yellow_queue:
        logger.info(f"Uvolňuji {len(yellow_queue)} nabídek ze záložního pásma (+2 000 Kč)...")
        yellow_queue.sort(key=lambda x: (x["priority"], x["effective_net_czk"]))
        for item in yellow_queue:
            if send_telegram_alert(
                item,
                is_price_drop=item.get("is_price_drop", False),
                old_price=item.get("old_price", 0),
            ):
                alerts_sent_this_run += 1
        state["yellow_queue"] = []

    save_state(state, retention_days=config["state"]["retention_days"])

    # Při ručním spuštění pošle potvrzovací souhrn, i když zrovna nepadla nová shoda
    event_name = os.getenv("GITHUB_EVENT_NAME", "")
    if event_name == "workflow_dispatch" and alerts_sent_this_run == 0:
        stats_lines = "\n".join(f"• {k}: {v} ks" for k, v in collector.source_stats.items())
        summary_msg = (
            f"✅ <b>Ruční kontrola MacBook Hunter v2 dokončena</b>\n\n"
            f"Zkontrolováno celkem <b>{len(raw_offers)}</b> nabídek a <b>{total_coupons}</b> kuponů:\n"
            f"{stats_lines}\n\n"
            f"V tuto chvíli nebyly nalezeny žádné další nové kusy splňující limit (25 000 Kč + 2 000 Kč tolerance). "
            f"Agent pokračuje v automatickém hlídání každých 15 minut."
        )
        send_telegram_raw(summary_msg)

    logger.info(
        f"Hotovo. Odesláno {alerts_sent_this_run} nabídek, ve frontě tolerance: {len(state['yellow_queue'])}."
    )


if __name__ == "__main__":
    main()
