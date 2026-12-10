# MacBook 24/7 Hunter (v6)

Automatický hlídač bazarových MacBooků (14", 15", 16" s čipy Apple Silicon M1–M5 a minimálně 16 GB RAM) na portálech **Bazoš.cz**, **Sbazar.cz**, **Aukro.cz** a **Vinted.cz** s okamžitým odesíláním notifikací na Telegram.

## Co je nového ve verzi v6
* **Opravené napojení na Vinted.cz:** Přechod na katalogový endpoint `api.vinted.cz/svc-catalogue/items` se záložní cestou a správou session cookies.
* **Posunutý cron plánovač (`7,22,37,52 * * * *`):** Spouštění mimo plné čtvrthodiny výrazně snižuje zpoždění ve frontě GitHub Actions.
* **Denní kontrolní hlášení (heartbeat):** Každé ráno kolem 8:00–9:00 SEČ pošle krátké potvrzení, že bot běží i ve dnech, kdy nepřibude žádný nový inzerát.

## Nasazení na GitHub
1. Nahraj všechny soubory z tohoto balíčku do svého repozitáře na GitHubu (včetně skryté složky `.github/workflows/monitor.yml`).
2. V repozitáři otevři **Settings -> Secrets and variables -> Actions** a zkontroluj, že máš uložené:
   * `TELEGRAM_BOT_TOKEN`
   * `TELEGRAM_CHAT_ID`
3. V záložce **Settings -> Actions -> General** v sekci *Workflow permissions* vyber **Read and write permissions**, aby mohl skript ukládat `state.json`.
4. V záložce **Actions** spusť workflow poprvé ručně přes **Run workflow**.
