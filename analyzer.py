import os
import re
import json
import logging
from typing import Dict, Any, List, Optional
import requests

logger = logging.getLogger(__name__)

BLACKLIST_WORDS = [
    "prodáno", "prodano", "rezervace", "rezervováno", "koupím", "koupim",
    "poptávám", "poptavam", "na díly", "na dily", "poškozený", "poskozeny",
    "prasklý", "praskly", "blokovaný", "blokovany", "icloud", "mdm",
    "8gb", "8 gb", "13\"", "13”", "13,3", "13.3", "13,6", "13.6", "13 palců",
    "intel", "core i5", "core i7", "core i9", "lcd displej oem",
]


def safe_int(val: Any, default: int = 0) -> int:
    """Bezpečně převede hodnotu z AI JSON (i None nebo string typu '16 GB') na int."""
    if val is None:
        return default
    if isinstance(val, (int, float)):
        return int(val)
    m = re.search(r"(\d+)", str(val))
    return int(m.group(1)) if m else default


def safe_optional_int(val: Any) -> Optional[int]:
    """Bezpečně převede volitelnou hodnotu (např. baterii) na int nebo None."""
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return int(val)
    m = re.search(r"(\d+)", str(val))
    return int(m.group(1)) if m else None


class OfferAnalyzer:
    def __init__(self, config: Dict[str, Any]):
        self.cfg = config
        self.api_key = os.getenv("GEMINI_API_KEY", "").strip()
        self.vat_rate = config["budget"]["vat_rate"]
        self.ideal_net = config["budget"]["ideal_net_czk"]
        self.max_net = self.ideal_net + config["budget"]["tolerance_extra_czk"]

    def stage_a_prefilter(self, offer: Dict[str, Any]) -> bool:
        """Rychlý deterministický filtr bez nákladů."""
        price = offer.get("price_czk", 0)
        if price > 36500:
            return False

        combined = f"{offer.get('title', '')} {offer.get('description', '')}".lower()

        if any(bad in combined for bad in BLACKLIST_WORDS):
            return False

        # Úhlopříčka 14, 15 nebo 16 palců
        if not re.search(r"\b(14|15|16)(\s*\"|\s*”|\s*″|\s*palc|\s*inch|[,.][23]|\b)", combined):
            return False

        # Apple Silicon čip M1–M5
        if not re.search(r"\bm[1-5](\s*pro|\s*max|\b)", combined):
            return False

        return True

    def apply_best_coupon(
        self, offer: Dict[str, Any], coupons_by_shop: Dict[str, List[Dict[str, Any]]]
    ) -> Dict[str, Any]:
        shop_key = offer.get("shop_key", "")
        price = offer.get("price_czk", 0)
        if price <= 0 or offer.get("source_type") == "classified":
            return {"final_gross_czk": price, "coupon_used": None}

        candidate_coupons = list(coupons_by_shop.get(shop_key, []))
        if shop_key in ("heureka", "zbozi"):
            desc_lower = offer.get("description", "").lower()
            for k, v in coupons_by_shop.items():
                if k in desc_lower:
                    candidate_coupons.extend(v)

        best_discount = 0
        best_coupon = None

        for c in candidate_coupons:
            if price < c.get("min_order_czk", 0):
                continue
            disc = c.get("discount_czk", 0)
            if c.get("discount_pct", 0) > 0:
                disc = max(disc, int(price * (c["discount_pct"] / 100.0)))
            if disc > best_discount:
                best_discount = disc
                best_coupon = c

        return {
            "final_gross_czk": max(0, price - best_discount),
            "coupon_used": best_coupon,
        }

    def analyze_offer(
        self, offer: Dict[str, Any], coupons_by_shop: Dict[str, List[Dict[str, Any]]]
    ) -> Optional[Dict[str, Any]]:
        if not self.stage_a_prefilter(offer):
            return None

        extracted = self._extract_with_gemini(offer) if self.api_key else self._extract_regex_fallback(offer)
        if not isinstance(extracted, dict) or not extracted.get("is_valid_offer"):
            return None

        screen_inches = safe_int(extracted.get("screen_inches"), 0)
        ram_gb = safe_int(extracted.get("ram_gb"), 0)
        ssd_gb = safe_int(extracted.get("ssd_gb"), 0)
        chip = str(extracted.get("chip") or "").upper().strip()

        if screen_inches < self.cfg["hardware"]["min_screen_inches"]:
            return None
        if ram_gb < self.cfg["hardware"]["min_ram_gb"]:
            return None
        if chip not in self.cfg["hardware"]["allowed_chips"]:
            return None

        extracted["screen_inches"] = screen_inches
        extracted["ram_gb"] = ram_gb
        extracted["ssd_gb"] = ssd_gb if ssd_gb > 0 else "?"
        extracted["chip"] = chip

        # Chytrý filtr klávesnice: blokuje cizí (US/UK/DE/SK/INT), neuvedenou pustí s upozorněním
        kb = str(extracted.get("keyboard_layout") or "UNSPECIFIED").upper().strip()
        if kb == "FOREIGN":
            return None
        if self.cfg["hardware"].get("strict_cz_keyboard", False) and kb != "CZ":
            return None

        extracted["keyboard_display"] = (
            "CZ (ověřeno)" if kb == "CZ" else "Neuvedeno (pravděpodobně CZ – ověřit)"
        )

        # Kontrola stavu a baterie (odolná vůči None i řetězcům)
        condition = str(extracted.get("condition") or "used").lower().strip()
        battery_pct = safe_optional_int(extracted.get("battery_percent"))
        extracted["battery_percent"] = battery_pct

        if condition != "new":
            if battery_pct is not None and battery_pct < self.cfg["hardware"]["min_battery_percent"]:
                return None

        # Aplikace kuponu a výpočet čistého nákladu po DPH
        coupon_info = self.apply_best_coupon(offer, coupons_by_shop)
        final_gross = coupon_info["final_gross_czk"]

        if offer["price_czk"] == 0 and offer["source_type"] == "classified":
            zone = "GREEN"
            effective_net = 0
            vat_deductible = False
        else:
            net_hint = offer.get("net_price_hint", 0)
            vat_deductible = offer["source_type"] in ("eshop_new", "eshop_open_box") and bool(
                extracted.get("vat_deductible", True)
            )
            if net_hint > 0 and vat_deductible:
                effective_net = net_hint
            elif vat_deductible:
                effective_net = round(final_gross / (1 + self.vat_rate))
            else:
                effective_net = final_gross

            if effective_net <= self.ideal_net:
                zone = "GREEN"
            elif effective_net <= self.max_net:
                zone = "YELLOW"
            else:
                return None

        if condition == "new":
            priority = 1
            priority_label = "PRIORITA 1 – NOVÝ KUS"
        elif offer["source_type"] in ("eshop_open_box", "eshop_used_no_vat"):
            priority = 2
            priority_label = "PRIORITA 2 – ZÁNOVNÍ / REPAS SE ZÁRUKOU"
        else:
            priority = 3
            priority_label = "PRIORITA 3 – BAZAROVÝ INZERÁT"

        return {
            **offer,
            "extracted": extracted,
            "coupon_used": coupon_info["coupon_used"],
            "final_gross_czk": final_gross,
            "effective_net_czk": effective_net,
            "vat_deductible": vat_deductible,
            "zone": zone,
            "extra_over_ideal_czk": max(0, effective_net - self.ideal_net),
            "priority": priority,
            "priority_label": priority_label,
        }

    def _extract_with_gemini(self, offer: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        prompt = f"""
Analyzuj následující nabídku notebooku Apple MacBook a vrať striktně JSON objekt.
Pravidla pro vyhodnocení:
- is_valid_offer: false, pokud jde o poptávku ("koupím"), prodej příslušenství/dílu, poškozený/blokovaný kus, už prodaný kus, nebo starý model s Intel procesorem.
- screen_inches: číslo (14, 15 nebo 16; u 14.2 vrať 14, u 15.3 vrať 15, u 16.2 vrať 16, pokud není jasné vrať 0).
- chip: základní označení generace čipu ("M1", "M2", "M3", "M4" nebo "M5" – i pro Pro/Max varianty uveď např. "M1").
- ram_gb: velikost operační paměti v GB jako celé číslo (např. 16, 18, 24, 32, pokud není uvedeno vrať 0). Pozor na zápisy jako 16/512 nebo 32GB/1TB.
- ssd_gb: kapacita disku v GB (např. 256, 512, 1024, pokud není uvedeno vrať 0).
- condition: "new" (nový, nerozbalený), "open_box" (rozbaleno, zánovní z obchodu) nebo "used" (použitý / repasovaný).
- vat_deductible: true pokud jde o nový/rozbalený kus z e-shopu nebo inzerát výslovně uvádí "odpočet DPH"; false pokud jde o soukromý bazar nebo použité zboží ve zvláštním režimu DPH.
- battery_percent: kondice baterie v % (celé číslo, u nových kusů 100). Pokud prodejce uvádí jen počet cyklů (např. do 80 cyklů), odhadni konzervativně (např. 95), jinak null.
- keyboard_layout: "CZ" pokud je uvedena česká klávesnice nebo kód končící CZ/A; "FOREIGN" pokud je uvedena US, UK, DE, SK nebo mezinárodní INT klávesnice; "UNSPECIFIED" pokud není v textu vůbec zmíněna.
- warranty_info: stručný popis záruky (max 50 znaků).

Zdroj: {offer.get('source')} ({offer.get('source_type')})
Titulek: {offer.get('title')}
Cena v inzerátu: {offer.get('price_czk')} Kč
Text popisku:
{offer.get('description', '')[:2500]}
"""
        models = [self.cfg["ai"]["primary_model"]] + self.cfg["ai"].get("fallback_models", [])
        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "temperature": 0.1,
            },
        }

        for model in models:
            try:
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={self.api_key}"
                resp = requests.post(url, json=payload, timeout=18)
                if resp.status_code != 200:
                    continue
                data = resp.json()
                raw_text = data["candidates"][0]["content"]["parts"][0]["text"]
                parsed = json.loads(raw_text)
                if isinstance(parsed, list) and parsed:
                    parsed = parsed[0]
                if isinstance(parsed, dict):
                    return parsed
            except Exception as e:
                logger.warning(f"Gemini model {model} selhal: {e}")

        return self._extract_regex_fallback(offer)

    def _extract_regex_fallback(self, offer: Dict[str, Any]) -> Dict[str, Any]:
        text = f"{offer.get('title', '')} {offer.get('description', '')}".lower()

        screen = 15 if re.search(r"\b15([,.]3)?\b", text) else (
            16 if re.search(r"\b16([,.]2)?\b", text) else (
                14 if re.search(r"\b14([,.]2)?\b", text) else 0
            )
        )
        chip_m = re.search(r"\b(m[1-5])(?:\s*pro|\s*max|\b)", text)
        chip = chip_m.group(1).upper() if chip_m else ""

        ram_m = re.search(r"\b(16|18|24|32|36|48|64)(?:\s*gb\b|/(?:256|512|1000|1024|1\s*tb|2\s*tb))", text)
        ram = int(ram_m.group(1)) if ram_m else 0

        ssd_m = re.search(r"\b(256|512|1000|1024)\s*gb\b|/\s*(256|512|1000|1024)\b", text)
        if "1tb" in text or "1 tb" in text:
            ssd = 1024
        elif ssd_m:
            ssd = int(ssd_m.group(1) or ssd_m.group(2))
        else:
            ssd = 0

        bat_m = re.search(r"(?:bateri[eí]|kondice)\s*:?\s*(\d{2,3})\s*%", text)
        if not bat_m:
            bat_m = re.search(r"/\s*(9\d|100)\s*%", text)
        is_new = offer.get("source_type") == "eshop_new"
        battery = 100 if is_new else (int(bat_m.group(1)) if bat_m else None)

        if any(w in text for w in ["us klávesnic", "uk klávesnic", "de klávesnic", "sk klv", "int klv", "anglická klávesnice"]):
            kb = "FOREIGN"
        elif any(w in text for w in ["česká klávesnic", "ceska klavesnic", "cz klávesnic", "cz/a", "cz distribuce"]) or is_new:
            kb = "CZ"
        else:
            kb = "UNSPECIFIED"

        return {
            "is_valid_offer": True,
            "screen_inches": screen,
            "chip": chip,
            "ram_gb": ram,
            "ssd_gb": ssd,
            "condition": "new" if is_new else "used",
            "vat_deductible": offer.get("source_type") in ("eshop_new", "eshop_open_box") or "odpočet dph" in text,
            "battery_percent": battery,
            "keyboard_layout": kb,
            "warranty_info": "12 měs. záruka" if "macbookárna" in text or "záruka" in text else "Dle popisu prodejce",
        }
