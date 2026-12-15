"""Kamernet-advertenties en -reacties ophalen naar kamernet.db (alleen lezen).

Draait in de `kamernet`-container (Chromium), via cron op de VPS:

    cd /opt/kamerverhuur-scanner/deploy
    docker compose --profile kamernet run --rm kamernet python3 -m scripts.kamernet_sync

Werkwijze:
- Hergebruikt de bewaarde sessie (<state_dir>/kamernet/sessie.json). Is die verlopen,
  dan wordt er precies één keer opnieuw ingelogd. Mislukt dat, dan krijgt de beheerder
  (hoogstens één keer per dag) een mail en stopt de run - niet blijven proberen.
- Leest Kamernet's eigen paginadata (__NEXT_DATA__) van "Mijn advertenties" en per
  advertentie van "Berichten" (?listingID=<id>). Gesprekken worden daarbij niet geopend
  (blijven ongelezen).
- Automatische eerste reactie: staat die voor de gekoppelde Steenhub-kamer AAN (Aanbod
  beheren), dan krijgt elke reactie (ook van vóór het aanzetten) die aan de filters
  voldoet eenmalig dat bericht (gesprek openen, typen, Verstuur, daarna controleren).
- Schrijft naar kamernet.db (zie kamerverhuur_scanner/kamernet_db.py) en verwijdert een
  eventueel "Nu ophalen"-verzoek (<state_dir>/kamernet/ververs).
"""
from __future__ import annotations

import json
import os
import sys
from datetime import date
from pathlib import Path

from kamerverhuur_scanner import kamernet_db
from scripts import kamernet_login_test as login

ADVERTENTIES_URL = "https://kamernet.nl/mijn-advertenties"
BERICHTEN_URL = "https://kamernet.nl/mijn-berichten/default?listingID={id}&pageNo={pagina}"
GESPREK_URL = "https://kamernet.nl/mijn-berichten/default/conversaties/{id}?fromListingID=0"
MAX_PAGINAS = 10
MAX_PER_RUN = 15  # automatische reacties per run (rustig tempo)


def _paginadata(page) -> dict:
    ruw = page.evaluate("() => document.getElementById('__NEXT_DATA__')?.textContent || ''") or "{}"
    data = json.loads(ruw)
    return ((data.get("props") or {}).get("pageProps") or {}).get("targetPageProps") or {}


def _open(page, url: str) -> dict:
    page.goto(url, wait_until="domcontentloaded", timeout=45000)
    page.wait_for_timeout(1500)
    login._pauze(0.5, 1.5)
    return _paginadata(page)


def _inloggen(page, email: str, wachtwoord: str) -> str:
    login._naar_loginpagina(page)
    page.wait_for_selector("input#email", timeout=20000)
    login._pauze()
    page.locator("input#email").click()
    page.locator("input#email").press_sequentially(email, delay=90)
    login._pauze(0.4, 1.0)
    page.locator("input#password").click()
    page.locator("input#password").press_sequentially(wachtwoord, delay=90)
    login._pauze()
    login._klik_inlogknop(page)
    try:
        page.wait_for_load_state("networkidle", timeout=20000)
    except Exception:
        pass
    login._pauze(2, 3)
    return login._beoordeel_na_submit(page)


def _eigen_berichten(page, conn, eigen_ids: set, tekst: str) -> list[str]:
    """Onze berichten in het open gesprek; een aan de tekst herkend afzender-ID wordt
    onthouden (sync_status 'eigen_afzender_id') zodat ook handmatige berichten herkend worden."""
    d = _paginadata(page).get("conversationDetailsResponse") or {}
    berichten, afzender = kamernet_db.eigen_berichten(d, eigen_ids, tekst)
    if afzender is not None and afzender not in eigen_ids:
        eigen_ids.add(afzender)
        kamernet_db.zet_status(conn, "eigen_afzender_id", str(afzender))
    return berichten


def _verstuur_automatische_reacties(page, conn, eigen_id) -> int:
    """Stuurt de ingestelde eerste reactie naar elke reactie die aan de filters
    voldoet (kamernet_db.te_versturen). Per gesprek: eerst kijken of er al een
    bericht van ons staat (dan niets sturen), dan typen + Verstuur, en daarna
    controleren of het bericht er echt staat. Mislukt het, dan wordt dat bewaard
    en na MAX_VERZENDPOGINGEN niet meer geprobeerd."""
    eigen_ids = {eigen_id} if eigen_id is not None else set()
    opgeslagen = kamernet_db.lees_status(conn).get("eigen_afzender_id")
    if opgeslagen and opgeslagen.isdigit():
        eigen_ids.add(int(opgeslagen))
    verstuurd = 0
    for reactie, tekst in kamernet_db.te_versturen(conn)[:MAX_PER_RUN]:
        cid = reactie["conversation_id"]
        try:
            _open(page, GESPREK_URL.format(id=cid))
            if _eigen_berichten(page, conn, eigen_ids, tekst):
                print(f"  gesprek {cid}: er staat al een bericht van ons -> niet opnieuw sturen")
                kamernet_db.markeer_verzonden(conn, cid)
                conn.commit()
                continue
            veld = page.locator("textarea[name=message]")
            veld.wait_for(timeout=15000)
            veld.click()
            veld.fill(tekst)
            login._pauze(0.8, 1.6)
            page.get_by_role("button", name="Verstuur").first.click(timeout=10000)
            page.wait_for_timeout(4000)
            _open(page, GESPREK_URL.format(id=cid))
            if _eigen_berichten(page, conn, eigen_ids, tekst):
                kamernet_db.markeer_verzonden(conn, cid)
                verstuurd += 1
                print(f"  gesprek {cid}: automatische reactie verstuurd")
            else:
                kamernet_db.markeer_fout(conn, cid, "bericht niet teruggevonden na versturen "
                                                   "(geweigerd? bv. een link in de tekst)")
                print(f"  gesprek {cid}: versturen niet gelukt")
        except Exception as exc:  # één gesprek mag de rest niet tegenhouden
            kamernet_db.markeer_fout(conn, cid, f"{exc.__class__.__name__}: {exc}")
            print(f"  gesprek {cid}: fout {exc.__class__.__name__}")
        conn.commit()
        login._pauze(4, 8)
    return verstuurd


def _meld_fout(state_dir: str, melding: str) -> None:
    """Mail de beheerder, hoogstens één keer per dag."""
    vlag = Path(state_dir) / "kamernet" / "fout_gemeld.txt"
    vandaag = date.today().isoformat()
    if vlag.exists() and vlag.read_text().strip() == vandaag:
        return
    try:
        from kamerverhuur_scanner.afschrijvingsbewaking import beheerder_ontvangers
        from kamerverhuur_scanner.config import Config
        from kamerverhuur_scanner.mailer import verstuur_email

        config = Config.load()
        ontvangers = beheerder_ontvangers(config)
        if ontvangers:
            verstuur_email(
                config, ontvangers[0], "Kamernet-koppeling: ophalen mislukt",
                "Steenhub kon de Kamernet-reacties niet ophalen.\n\n"
                f"Melding: {melding}\n\n"
                "Er wordt vandaag niet opnieuw gemaild. Controleer of inloggen op kamernet.nl nog werkt "
                "(en of KAMERNET_EMAIL/KAMERNET_PASSWORD in app.env kloppen).",
                bcc=ontvangers[1:],
            )
        vlag.write_text(vandaag)
    except Exception as exc:  # mailen mag de run niet laten crashen
        print(f"  (foutmail niet verstuurd: {exc})")


def main() -> int:
    from playwright.sync_api import sync_playwright

    state_dir = os.environ.get("STATE_DIR", "/app/data").strip() or "/app/data"
    werkmap = Path(state_dir) / "kamernet"
    werkmap.mkdir(parents=True, exist_ok=True)
    sessie = werkmap / "sessie.json"
    email = os.environ.get("KAMERNET_EMAIL", "").strip()
    wachtwoord = os.environ.get("KAMERNET_PASSWORD", "")

    conn = kamernet_db.verbind(state_dir)
    nu = kamernet_db._nu()
    kamernet_db.zet_status(conn, "laatste_poging", nu)
    conn.commit()

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True, args=["--disable-dev-shm-usage", "--disable-blink-features=AutomationControlled"],
        )
        try:
            context = browser.new_context(
                locale="nl-NL", timezone_id="Europe/Amsterdam", viewport={"width": 1280, "height": 900},
                user_agent=login._gewone_user_agent(browser),
                storage_state=str(sessie) if sessie.exists() else None,
            )
            page = context.new_page()

            data = _open(page, ADVERTENTIES_URL)
            if "myListings" not in data:
                # Eerst één keer opnieuw laden: een haperende Kamernet-pagina is
                # geen verlopen sessie (6-12-2026: zo'n hapering leidde tot een
                # onnodige nieuwe login die mislukte).
                page.wait_for_timeout(5000)
                data = _open(page, ADVERTENTIES_URL)
            if "myListings" not in data:
                if not email or not wachtwoord:
                    melding = "niet ingelogd en geen KAMERNET_EMAIL/KAMERNET_PASSWORD ingesteld"
                else:
                    print("Sessie verlopen -> één keer opnieuw inloggen")
                    uitkomst = _inloggen(page, email, wachtwoord)
                    melding = None if uitkomst == "GELUKT" else uitkomst
                    if melding is None:
                        context.storage_state(path=str(sessie))
                        os.chmod(sessie, 0o600)
                        data = _open(page, ADVERTENTIES_URL)
                        if "myListings" not in data:
                            melding = "ingelogd, maar 'Mijn advertenties' gaf geen gegevens"
                if melding:
                    print("MISLUKT:", melding)
                    kamernet_db.zet_status(conn, "laatste_fout", f"{nu}: {melding}")
                    conn.commit()
                    _meld_fout(state_dir, melding)
                    return 1

            advertenties = list(data.get("myListings") or [])
            # Ook de inactieve advertenties (andere tab); onbekende statuswaarden schaden niet.
            for status in (1, 2):
                extra = _open(page, f"{ADVERTENTIES_URL}?listingStatus={status}").get("myListings") or []
                bekend = {a["RoomAdvertID"] for a in advertenties}
                advertenties += [a for a in extra if a["RoomAdvertID"] not in bekend]

            nieuw = 0
            for ad in advertenties:
                kamernet_db.bewaar_advertentie(conn, ad)
                lid = int(ad["RoomAdvertID"])
                for pagina in range(1, MAX_PAGINAS + 1):
                    d = _open(page, BERICHTEN_URL.format(id=lid, pagina=pagina))
                    rp = d.get("routeParams") or {}
                    if rp.get("listingID") != lid or rp.get("pageNo", 1) != pagina:
                        break  # filter/paginering niet (meer) zoals verwacht -> niet gokken
                    gesprekken = d.get("conversations") or []
                    for g in gesprekken:
                        nieuw += kamernet_db.bewaar_reactie(conn, lid, g)
                    if len(gesprekken) < int(rp.get("rowsPerPage") or 20):
                        break
                conn.commit()

            eigen_id = next((a.get("UserID") for a in advertenties if a.get("UserID")), None)
            verstuurd = _verstuur_automatische_reacties(page, conn, eigen_id)

            context.storage_state(path=str(sessie))
            os.chmod(sessie, 0o600)
            kamernet_db.zet_status(conn, "laatste_sync", nu)
            kamernet_db.zet_status(conn, "laatste_fout", "")
            conn.commit()
            (werkmap / "ververs").unlink(missing_ok=True)
            print(f"GELUKT: {len(advertenties)} advertentie(s), {nieuw} nieuwe reactie(s), "
                  f"{verstuurd} automatische reactie(s) verstuurd")
            return 0
        finally:
            browser.close()
            conn.close()


if __name__ == "__main__":
    sys.exit(main())
