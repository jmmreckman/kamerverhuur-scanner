"""Eenmalige Kamernet-inlogtest (headless Chromium via Playwright).

Draaien op de VPS (eigen service, zie deploy/docker-compose.yml):
    cd /opt/kamerverhuur-scanner/deploy
    docker compose --profile kamernet build kamernet
    docker compose --profile kamernet run --rm kamernet

Zonder KAMERNET_EMAIL/KAMERNET_PASSWORD in app.env: rooktest. Opent kamernet.nl,
volgt de "Inloggen"-knop naar id.kamernet.nl en controleert of het
inlogformulier er staat. Er wordt niets ingevuld.

Met inloggegevens: hergebruikt eerst een bewaarde sessie (cookies) en logt
alleen in als die niet (meer) geldig is. Rapporteert een van deze uitkomsten:
GELUKT, VERIFICATIE GEVRAAGD (bv. een code per mail), FOUT (onjuiste gegevens)
of ONBEKEND, en bewaart een screenshot + HTML per stap in
<STATE_DIR>/kamernet/ voor nalezen. Wachtwoorden worden nooit gelogd.

Netjes tegen reCAPTCHA en ban-risico: menselijk tempo, één poging per run,
sessie hergebruiken i.p.v. telkens opnieuw inloggen.
"""
from __future__ import annotations

import os
import random
import re
import sys
import time
from pathlib import Path

HOME_URL = "https://kamernet.nl/"
LOGIN_FALLBACK_URL = "https://id.kamernet.nl/nl/login"
LOGIN_HOST = "id.kamernet.nl"


def _pauze(min_s: float = 0.8, max_s: float = 2.0) -> None:
    time.sleep(random.uniform(min_s, max_s))


def _werkmap() -> Path:
    basis = Path(os.environ.get("STATE_DIR", ".").strip() or ".")
    map_ = basis / "kamernet"
    map_.mkdir(parents=True, exist_ok=True)
    return map_


def _vastleggen(page, map_: Path, naam: str) -> None:
    try:
        page.screenshot(path=str(map_ / f"{naam}.png"), full_page=True)
        (map_ / f"{naam}.html").write_text(page.content(), encoding="utf-8")
    except Exception as exc:  # vastleggen mag de test nooit laten mislukken
        print(f"  (kon {naam} niet vastleggen: {exc})")


def _cookiebanner_weg(page) -> None:
    for tekst in ("Alles accepteren", "Accepteren", "Akkoord", "Accept all", "Accept"):
        knop = page.get_by_role("button", name=tekst, exact=False)
        try:
            if knop.count() and knop.first.is_visible():
                knop.first.click(timeout=3000)
                print(f"  cookiebanner weggeklikt ('{tekst}')")
                _pauze()
                return
        except Exception:
            continue


def _naar_loginpagina(page) -> None:
    """Volg de echte 'Inloggen'-knop (zodat id.kamernet.nl een verse authRequestID
    meegeeft; de kale login-URL geeft /bad-request). De knop werkt pas als de
    pagina klaar is met laden, dus eerst daarop wachten en zo nodig nog eens klikken."""
    page.goto(HOME_URL, wait_until="domcontentloaded", timeout=45000)
    try:
        page.wait_for_load_state("load", timeout=20000)
    except Exception:
        pass
    _pauze(1.5, 2.5)
    _cookiebanner_weg(page)
    for poging in range(2):
        for rol in ("button", "link"):
            kandidaat = page.get_by_role(rol, name="Inloggen", exact=False)
            try:
                if kandidaat.count() and kandidaat.first.is_visible():
                    kandidaat.first.click(timeout=5000)
                    page.wait_for_url(lambda url: LOGIN_HOST in url, wait_until="domcontentloaded", timeout=15000)
                    return
            except Exception:
                continue
        _pauze(2, 3)
    print("  'Inloggen'-knop werkte niet, directe login-URL geprobeerd")
    page.goto(LOGIN_FALLBACK_URL, wait_until="domcontentloaded", timeout=45000)


def _heeft_inlogknop(page) -> bool:
    """Op kamernet.nl: staat er nog een zichtbare 'Inloggen'-knop/-link? Zo niet,
    dan is de (bewaarde) sessie geldig."""
    for rol in ("link", "button"):
        kandidaat = page.get_by_role(rol, name="Inloggen", exact=False)
        try:
            if kandidaat.count() and kandidaat.first.is_visible():
                return True
        except Exception:
            continue
    return False


def _ingelogd(page) -> bool:
    """Ingelogd = niet (meer) op de identity-server en geen login-formulier in beeld."""
    if LOGIN_HOST in page.url:
        return False
    return page.locator("input[type=password]").count() == 0


def _beoordeel_na_submit(page) -> str:
    tekst = page.inner_text("body").lower()
    if "onjuiste e-mail of wachtwoord" in tekst or (LOGIN_HOST in page.url and "incorrect" in tekst):
        return "FOUT: onjuiste e-mail of wachtwoord"
    if any(w in tekst for w in ("verificatie", "verifieer", "code", "bevestig je")) and LOGIN_HOST in page.url:
        return "VERIFICATIE GEVRAAGD: kijk in de mailbox van het account (zie screenshot)"
    if _ingelogd(page):
        return "GELUKT"
    return "ONBEKEND: zie screenshot/HTML"


def _gewone_user_agent(browser) -> str:
    """De user-agent van deze Chromium, maar zonder 'Headless' erin."""
    versie = browser.version.split(".")[0] if browser.version else "131"
    return (f"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            f"(KHTML, like Gecko) Chrome/{versie}.0.0.0 Safari/537.36")


def _klik_inlogknop(page) -> None:
    knop = page.get_by_role("button", name=re.compile(r"^\s*inloggen\s*$", re.I))
    if knop.count() == 0:
        knop = page.locator("button[type=submit]")
    knop.first.click(timeout=10000)


def main() -> int:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("Playwright ontbreekt: draai dit in de 'kamernet'-service (zie docstring).")
        return 2

    email = os.environ.get("KAMERNET_EMAIL", "").strip()
    wachtwoord = os.environ.get("KAMERNET_PASSWORD", "")
    map_ = _werkmap()
    sessiebestand = map_ / "sessie.json"

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            # zonder dit zet Chromium navigator.webdriver=true -> lage reCAPTCHA-score
            args=["--disable-dev-shm-usage", "--disable-blink-features=AutomationControlled"],
        )
        try:
            context = browser.new_context(
                locale="nl-NL",
                timezone_id="Europe/Amsterdam",
                viewport={"width": 1280, "height": 900},
                user_agent=_gewone_user_agent(browser),
                storage_state=str(sessiebestand) if (email and sessiebestand.exists()) else None,
            )
            page = context.new_page()

            if not email or not wachtwoord:
                print("Geen KAMERNET_EMAIL/KAMERNET_PASSWORD ingesteld -> rooktest (niets invullen)")
                _naar_loginpagina(page)
                _vastleggen(page, map_, "rooktest_login")
                heeft_email = page.locator("input#email").count() > 0
                heeft_ww = page.locator("input#password").count() > 0
                print(f"  URL: {page.url}")
                print(f"  inlogformulier: e-mail={'ja' if heeft_email else 'NEE'}, wachtwoord={'ja' if heeft_ww else 'NEE'}")
                ok = heeft_email and heeft_ww and LOGIN_HOST in page.url
                print("ROOKTEST " + ("GESLAAGD" if ok else "MISLUKT") + f" (screenshot: {map_}/rooktest_login.png)")
                return 0 if ok else 1

            if sessiebestand.exists():
                page.goto(HOME_URL, wait_until="domcontentloaded", timeout=45000)
                _pauze()
                _cookiebanner_weg(page)
                if not _heeft_inlogknop(page):
                    print("Bewaarde sessie is nog geldig (niet opnieuw ingelogd).")
                    _vastleggen(page, map_, "na_login")
                    context.storage_state(path=str(sessiebestand))
                    print(f"GELUKT (sessie hergebruikt). URL: {page.url}")
                    return 0
                print("Bewaarde sessie verlopen -> opnieuw inloggen")
            _naar_loginpagina(page)
            page.wait_for_selector("input#email", timeout=20000)
            _pauze()
            page.locator("input#email").click()
            page.locator("input#email").press_sequentially(email, delay=random.randint(60, 120))
            _pauze(0.4, 1.0)
            page.locator("input#password").click()
            page.locator("input#password").press_sequentially(wachtwoord, delay=random.randint(60, 120))
            _pauze()
            # NIET op Enter drukken: dat verstuurt het kale HTML-formulier (zonder
            # reCAPTCHA-token) naar /api/login -> 404 -> "onjuiste e-mail of wachtwoord".
            _klik_inlogknop(page)
            try:
                page.wait_for_load_state("networkidle", timeout=20000)
            except Exception:
                pass
            _pauze(2, 3)
            _vastleggen(page, map_, "na_login")
            uitkomst = _beoordeel_na_submit(page)
            print(f"  URL na inloggen: {page.url}")
            if uitkomst == "GELUKT":
                context.storage_state(path=str(sessiebestand))
                os.chmod(sessiebestand, 0o600)
                print(f"  sessie bewaard in {sessiebestand}")
            print(uitkomst + f" (screenshot: {map_}/na_login.png)")
            return 0 if uitkomst == "GELUKT" else 1
        finally:
            browser.close()


if __name__ == "__main__":
    sys.exit(main())
