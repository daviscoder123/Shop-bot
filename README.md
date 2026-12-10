# MacBook 24/7 Hunter (v8)

Automatický hlídač bazarových MacBooků (14", 15", 16" s čipy Apple Silicon M1–M5 a minimálně 16 GB RAM) na portálech **Bazoš.cz**, **Sbazar.cz**, **Aukro.cz** a **Vinted.cz** s okamžitým odesíláním notifikací na Telegram.

## Novinky ve verzi v8
* **Upozornění na velkoprodejce od 3 a více inzerátů (`BULK_SELLER_THRESHOLD = 3`) na Bazoši, Sbazaru, Aukru i Vinted:**
  * **Bazoš.cz:** Načte detail inzerátu, přejde na profil prodejce (`hodnoceni.php` / `uzivatel`) a ověří celkový počet aktivních inzerátů.
  * **Sbazar.cz:** Čte strukturovaná data `__NEXT_DATA__` z vyhledávání i detailu inzerátu a kontroluje profil prodejce (`/uzivatel/<id>`).
  * **Aukro.cz:** Napojeno přímo na veřejné vyhledávací API (`/backend/api/offers/search` a `/backend/api/offers/<id>`) se zálohou přes HTML; u prodejce kontroluje celkový počet aktivních nabídek.
  * **Vinted.cz:** Inicializuje session cookies a CSRF token na `vinted.cz/catalog` před dotazem na katalogové API a kontroluje počet položek na účtu prodejce (`item_count`).
* **Rozpis výsledků po portálech v souhrnu ručního běhu:** Okamžitě vidíš, kolik nabídek přišlo z Bazoše, Sbazaru, Aukra a Vinted.
