"""Bewaart het resultaat van de laatste 'check betalingen'-run per pand in een
klein JSON-bestandje, zodat de website dat kan tonen zonder bij elk
paginabezoek opnieuw bunq/Sheets te hoeven bevragen."""
from __future__ import annotations

import json
import os
import re
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from .models import Payment, TenantResult
from .utils import nu_amsterdam


def _schrijf_json(pad: Path, data, ensure_ascii: bool = True) -> None:
    """Schrijft JSON **atomair**: eerst naar een tijdelijk bestand in dezelfde
    map, dan `os.replace()` (een atomaire rename binnen dezelfde filesystem). Zo
    kan een crash midden in het schrijven, of twee gelijktijdige schrijvers (de
    2 app-workers/threads + de achtergrond-scanners), nooit een half-geschreven
    bestand achterlaten dat de pagina bij het volgende inlezen laat crashen. De
    lezer ziet altijd óf de oude, óf de nieuwe, volledige inhoud - nooit iets
    halfs. (De read-modify-write-race op dezelfde sleutel blijft; die lossen we
    pas op als deze state naar de database verhuist.)"""
    pad = Path(pad)
    pad.parent.mkdir(parents=True, exist_ok=True)
    # Pid in de tijdelijke naam: twee processen botsen zo niet op hetzelfde temp-bestand.
    tmp = pad.with_name(f".{pad.name}.tmp-{os.getpid()}")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=ensure_ascii))
    os.replace(tmp, pad)


def _bestandsnaam(pand_slug: str, state_dir: str = ".") -> Path:
    veilige_slug = re.sub(r"[^a-z0-9_-]", "-", pand_slug.lower())
    return Path(state_dir) / f"laatste_resultaat_{veilige_slug}.json"


def save(
    pand_slug: str,
    results: list[TenantResult],
    niet_gekoppelde_betalingen: int,
    state_dir: str = ".",
    unmatched_payments: list[Payment] | None = None,
) -> None:
    """`unmatched_payments` is optioneel (de details van de niet-gekoppelde
    betalingen zelf, i.p.v. alleen het aantal) - zonder dit blijft de
    dashboard-melding werken (die gebruikt alleen het aantal), maar toont de
    betalingenpagina bij het volgende bezoek (buiten een verse "Nu
    controleren"-klik om) geen tabel met wie die betalingen deed. Bewaard als
    kant-en-klare weergavetekst (net als de rest van dit bestand), niet als
    losse datum-/bedragvelden - dit is puur voor tonen, niet voor verder
    rekenen."""
    data = {
        "gecontroleerd_op": nu_amsterdam().strftime("%d-%m-%Y %H:%M"),
        "resultaten": [
            {
                "kamer": r.tenant.kamer,
                "naam": r.tenant.naam,
                "verwacht_bedrag": str(r.tenant.verwacht_bedrag),
                "ontvangen_bedrag": str(r.ontvangen_bedrag),
                "status": r.status.value,
            }
            for r in results
        ],
        "niet_gekoppelde_betalingen": niet_gekoppelde_betalingen,
        "niet_gekoppelde_betalingen_lijst": [
            {
                "datum": p.datum.strftime("%d-%m-%Y"),
                "tegenpartij_naam": p.tegenpartij_naam,
                "bedrag": str(p.bedrag),
                "omschrijving": p.omschrijving,
            }
            for p in (unmatched_payments or [])
        ],
    }
    _schrijf_json(_bestandsnaam(pand_slug, state_dir), data)


def load(pand_slug: str, state_dir: str = ".") -> dict | None:
    p = _bestandsnaam(pand_slug, state_dir)
    if not p.exists():
        return None
    return json.loads(p.read_text())


def status_voor_kamer(cache: dict | None, kamer: str) -> dict | None:
    if not cache:
        return None
    for regel in cache["resultaten"]:
        if regel["kamer"] == kamer:
            return regel
    return None


# --- Handmatige betaal-goedkeuring (override op de automatische controle) ------
# Per pand, per maand (jjjj-mm): {kamer: origineel_status}. Zet een kamer handmatig
# op "Betaald" (groen), los van wat bunq zegt - handig bij huurderwissels of een
# rommelige overboeking. De origineel-status onthouden we zodat "ongedaan maken" de
# echte status weer terug kan zetten. run_check() houdt goedgekeurde kamers groen
# (zie kamerverhuur_scanner/runner.py), zodat een verse controle 'm niet omgooit.
def _handmatig_betaald_bestandsnaam(pand_slug: str, state_dir: str = ".") -> Path:
    veilige_slug = re.sub(r"[^a-z0-9_-]", "-", pand_slug.lower())
    return Path(state_dir) / f"handmatig_betaald_{veilige_slug}.json"


def _laad_handmatig_betaald_alles(pand_slug: str, state_dir: str = ".") -> dict:
    p = _handmatig_betaald_bestandsnaam(pand_slug, state_dir)
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text())
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def goedgekeurde_kamers(pand_slug: str, maand: str, state_dir: str = ".") -> set[str]:
    """Kamers die voor `maand` (jjjj-mm) handmatig op 'Betaald' zijn gezet."""
    per_maand = _laad_handmatig_betaald_alles(pand_slug, state_dir).get(maand)
    return set(per_maand) if isinstance(per_maand, dict) else set()


def zet_handmatig_betaald(pand_slug: str, kamer: str, maand: str, origineel_status: str, state_dir: str = ".") -> None:
    data = _laad_handmatig_betaald_alles(pand_slug, state_dir)
    data.setdefault(maand, {})[kamer] = origineel_status
    _schrijf_json(_handmatig_betaald_bestandsnaam(pand_slug, state_dir), data)


def verwijder_handmatig_betaald(pand_slug: str, kamer: str, maand: str, state_dir: str = ".") -> str | None:
    """Haalt de handmatige goedkeuring weg; geeft de onthouden origineel-status terug (of None)."""
    data = _laad_handmatig_betaald_alles(pand_slug, state_dir)
    origineel = data.get(maand, {}).pop(kamer, None)
    if maand in data and not data[maand]:
        del data[maand]
    _schrijf_json(_handmatig_betaald_bestandsnaam(pand_slug, state_dir), data)
    return origineel


def overschrijf_status_in_cache(pand_slug: str, kamer: str, nieuwe_status: str, state_dir: str = ".") -> None:
    """Zet de status van één kamer in de laatst-opgeslagen betaalcache direct om,
    zodat de betaalpagina meteen de nieuwe status toont zonder een nieuwe
    bunq-controle. Doet niets als er nog geen cache is."""
    p = _bestandsnaam(pand_slug, state_dir)
    if not p.exists():
        return
    try:
        data = json.loads(p.read_text())
    except (OSError, json.JSONDecodeError):
        return
    for regel in data.get("resultaten", []):
        if regel.get("kamer") == kamer:
            regel["status"] = nieuwe_status
    _schrijf_json(p, data)


def _verzonden_bestandsnaam(pand_slug: str, state_dir: str = ".") -> Path:
    veilige_slug = re.sub(r"[^a-z0-9_-]", "-", pand_slug.lower())
    return Path(state_dir) / f"verzonden_mails_{veilige_slug}.json"


def markeer_email_verzonden(pand_slug: str, kamer: str, soort: str, maand: str, state_dir: str = ".") -> None:
    """Onthoudt dat een herinnering/ingebrekestelling daadwerkelijk verstuurd
    is voor deze kamer, deze maand - alleen aanroepen ná een geslaagde
    verstuur_email(), niet meteen bij het klikken op de knop. Reset vanzelf
    zodra er een nieuwe maand is (andere `maand`-sleutel)."""
    p = _verzonden_bestandsnaam(pand_slug, state_dir)
    data = json.loads(p.read_text()) if p.exists() else {}
    data[f"{kamer}|{soort}|{maand}"] = nu_amsterdam().strftime("%d-%m-%Y %H:%M")
    _schrijf_json(p, data)


def email_verzonden_op(pand_slug: str, kamer: str, soort: str, maand: str, state_dir: str = ".") -> str | None:
    p = _verzonden_bestandsnaam(pand_slug, state_dir)
    if not p.exists():
        return None
    data = json.loads(p.read_text())
    return data.get(f"{kamer}|{soort}|{maand}")


def _aanzeggingen_bestandsnaam(pand_slug: str, state_dir: str = ".") -> Path:
    veilige_slug = re.sub(r"[^a-z0-9_-]", "-", pand_slug.lower())
    return Path(state_dir) / f"afgehandelde_aanzeggingen_{veilige_slug}.json"


def markeer_aanzegging_afgehandeld(pand_slug: str, kamer: str, einddatum: str, state_dir: str = ".") -> None:
    """Onthoudt dat de aanzeg-waarschuwing voor deze kamer/einddatum is
    weggeklikt (de aanzegging is al gedaan). Gesleuteld op (kamer, einddatum)
    zodat een nieuw contract met een andere einddatum vanzelf weer een
    (nieuwe) waarschuwing geeft."""
    p = _aanzeggingen_bestandsnaam(pand_slug, state_dir)
    data = json.loads(p.read_text()) if p.exists() else {}
    data[f"{kamer}|{einddatum}"] = nu_amsterdam().strftime("%d-%m-%Y %H:%M")
    _schrijf_json(p, data)


def aanzegging_is_afgehandeld(pand_slug: str, kamer: str, einddatum: str, state_dir: str = ".") -> bool:
    p = _aanzeggingen_bestandsnaam(pand_slug, state_dir)
    if not p.exists():
        return False
    data = json.loads(p.read_text())
    return f"{kamer}|{einddatum}" in data


def _winst_geschiedenis_bestandsnaam(pand_slug: str, state_dir: str = ".") -> Path:
    veilige_slug = re.sub(r"[^a-z0-9_-]", "-", pand_slug.lower())
    return Path(state_dir) / f"winst_geschiedenis_{veilige_slug}.json"


def voeg_winst_snapshot_toe(pand_slug: str, winst: Decimal, state_dir: str = ".") -> None:
    """Voegt een winst-datapunt toe voor vandaag (overschrijft een eventueel
    al bestaand punt van dezelfde dag, zodat vaker draaien op 1 dag geen
    dubbele punten in de grafiek geeft) - wekelijks aangeroepen door
    scripts/winst_snapshot.py, zodat de grafiek op de winstpagina langzaam
    langer wordt. Bewaart alleen datum + winst (geen inkomsten/lasten-detail
    - dat verandert toch elke keer je 'm bekijkt, de grafiek is puur voor de
    trend over tijd)."""
    p = _winst_geschiedenis_bestandsnaam(pand_slug, state_dir)
    data = json.loads(p.read_text()) if p.exists() else []
    vandaag = nu_amsterdam().strftime("%Y-%m-%d")
    data = [punt for punt in data if punt["datum"] != vandaag]
    data.append({"datum": vandaag, "winst": str(winst)})
    data.sort(key=lambda punt: punt["datum"])
    _schrijf_json(p, data)


def laad_winst_geschiedenis(pand_slug: str, state_dir: str = ".") -> list[dict]:
    p = _winst_geschiedenis_bestandsnaam(pand_slug, state_dir)
    if not p.exists():
        return []
    return json.loads(p.read_text())


def bewaar_winst_geschiedenis(pand_slug: str, punten: list[dict], state_dir: str = ".") -> None:
    """Overschrijft de hele winst-geschiedenis van een pand (handmatig
    gecorrigeerde meetpunten, zie webapp/app.py: winst_meetpunten()). Eén punt
    per datum, oplopend gesorteerd."""
    per_datum = {str(punt["datum"]): str(punt["winst"]) for punt in punten}
    data = [{"datum": d, "winst": w} for d, w in sorted(per_datum.items())]
    _schrijf_json(_winst_geschiedenis_bestandsnaam(pand_slug, state_dir), data)


def _testaccount_logboek_bestandsnaam(state_dir: str = ".") -> Path:
    return Path(state_dir) / "testaccount_logboek.json"


# Hoeveel activiteitsregels we maximaal bewaren (nieuwste onderaan) - genoeg om
# een tijd terug te kijken, maar voorkomt dat het bestand oneindig groeit.
_TESTACCOUNT_LOGBOEK_MAX = 5000


def log_testaccount_activiteit(gebruiker: str, ip: str | None, pad: str, state_dir: str = ".") -> None:
    """Legt elke paginaweergave van een testaccount vast (tijdstip +
    gebruikersnaam + IP-adres + pad), zodat de hoofdgebruiker kan zien hoe vaak,
    hoe lang en waar een tester rondkijkt - niet alleen het ene inlogmoment (zie
    webapp/app.py: _log_testaccount_activiteit() en test_account_logboek())."""
    p = _testaccount_logboek_bestandsnaam(state_dir)
    data = json.loads(p.read_text()) if p.exists() else []
    data.append({
        "tijd": nu_amsterdam().strftime("%d-%m-%Y %H:%M"),
        "gebruiker": gebruiker,
        "ip": ip or "",
        "pad": pad,
    })
    _schrijf_json(p, data[-_TESTACCOUNT_LOGBOEK_MAX:])


def laad_testaccount_logboek(state_dir: str = ".") -> list[dict]:
    """Alle activiteitsregels van testaccounts (oudste eerst, zoals opgeslagen)."""
    p = _testaccount_logboek_bestandsnaam(state_dir)
    if not p.exists():
        return []
    return json.loads(p.read_text())


def _eigen_ips_bestandsnaam(state_dir: str = ".") -> Path:
    return Path(state_dir) / "eigen_ips.json"


def laad_eigen_ips(state_dir: str = ".") -> dict[str, str]:
    """IP-adressen waarvandaan de hoofdgebruiker de site gebruikte (ip -> laatst
    gezien, jjjj-mm-dd). Bezoeken van andere accounts vanaf zo'n IP zijn de
    hoofdgebruiker zelf (testen) en tellen niet mee in het logboek."""
    p = _eigen_ips_bestandsnaam(state_dir)
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text())
    except json.JSONDecodeError:
        return {}


def onthoud_eigen_ip(ip: str | None, state_dir: str = ".") -> None:
    """Schrijft alleen bij een nieuw IP of een nieuwe dag (niet bij elke pagina)."""
    if not ip:
        return
    vandaag = nu_amsterdam().strftime("%Y-%m-%d")
    data = laad_eigen_ips(state_dir)
    if data.get(ip) != vandaag:
        data[ip] = vandaag
        _schrijf_json(_eigen_ips_bestandsnaam(state_dir), data)


def _huur_handmatig_bestandsnaam(pand_slug: str, state_dir: str = ".") -> Path:
    veilige_slug = re.sub(r"[^a-z0-9_-]", "-", pand_slug.lower())
    return Path(state_dir) / f"huur_handmatig_{veilige_slug}.json"


def laad_huur_handmatig(pand_slug: str, state_dir: str = ".") -> list[dict]:
    """Handmatig ingevoerde huurregels voor het Huuroverzicht (bv. oude huurders of
    kamers die nog niet in de Google Sheet staan). Elke regel: {id, kamer, naam,
    kale, servicekosten} (bedragen als string). Leeg/onleesbaar -> lege lijst."""
    p = _huur_handmatig_bestandsnaam(pand_slug, state_dir)
    if not p.exists():
        return []
    try:
        data = json.loads(p.read_text())
    except (OSError, json.JSONDecodeError):
        return []
    return data if isinstance(data, list) else []


def voeg_huur_handmatig_toe(
    pand_slug: str, kamer: str, naam: str, kale: str, servicekosten: str, state_dir: str = "."
) -> None:
    rijen = laad_huur_handmatig(pand_slug, state_dir)
    nieuw_id = max((int(r.get("id", 0)) for r in rijen), default=0) + 1
    rijen.append({
        "id": nieuw_id, "kamer": kamer, "naam": naam,
        "kale": kale, "servicekosten": servicekosten,
    })
    _schrijf_json(_huur_handmatig_bestandsnaam(pand_slug, state_dir), rijen)


def verwijder_huur_handmatig(pand_slug: str, regel_id: int, state_dir: str = ".") -> None:
    rijen = [r for r in laad_huur_handmatig(pand_slug, state_dir) if int(r.get("id", 0)) != regel_id]
    _schrijf_json(_huur_handmatig_bestandsnaam(pand_slug, state_dir), rijen)


def _persoonlijke_leningen_bestandsnaam(username: str, state_dir: str = ".") -> Path:
    veilige = re.sub(r"[^a-z0-9_-]", "-", username.lower())
    return Path(state_dir) / f"persoonlijke_leningen_{veilige}.json"


def laad_persoonlijke_leningen(username: str, state_dir: str = ".") -> list[dict]:
    """Persoonlijke leningen (bv. familielening) per gebruiker, voor de totale-
    rentedekking op het Huuroverzicht. Elke regel: {id, omschrijving, bedrag,
    jaarrente} (bedrag/jaarrente als string). Per gebruiker, want het is iemands
    eigen financiering - niet gedeeld met mede-gebruikers."""
    p = _persoonlijke_leningen_bestandsnaam(username, state_dir)
    if not p.exists():
        return []
    try:
        data = json.loads(p.read_text())
    except (OSError, json.JSONDecodeError):
        return []
    return data if isinstance(data, list) else []


def voeg_persoonlijke_lening_toe(
    username: str, omschrijving: str, bedrag: str, jaarrente: str, state_dir: str = "."
) -> None:
    rijen = laad_persoonlijke_leningen(username, state_dir)
    nieuw_id = max((int(r.get("id", 0)) for r in rijen), default=0) + 1
    rijen.append({"id": nieuw_id, "omschrijving": omschrijving, "bedrag": bedrag, "jaarrente": jaarrente})
    _schrijf_json(_persoonlijke_leningen_bestandsnaam(username, state_dir), rijen)


def verwijder_persoonlijke_lening(username: str, lening_id: int, state_dir: str = ".") -> None:
    rijen = [r for r in laad_persoonlijke_leningen(username, state_dir) if int(r.get("id", 0)) != lening_id]
    _schrijf_json(_persoonlijke_leningen_bestandsnaam(username, state_dir), rijen)


def _komende_maand_bestandsnaam(pand_slug: str, state_dir: str = ".") -> Path:
    veilige_slug = re.sub(r"[^a-z0-9_-]", "-", pand_slug.lower())
    return Path(state_dir) / f"komende_maand_{veilige_slug}.json"


def bewaar_komende_maand(pand_slug: str, maand: str, resultaten: list[dict], state_dir: str = ".") -> None:
    """Bewaart de (langzame, live opgehaalde) vooruitbetaal-controle voor de
    komende maand per pand, zodat de "Totaal overzicht"-pagina die meteen uit
    cache kan tonen i.p.v. bij elk bezoek opnieuw bunq/Sheets te bevragen.
    `maand` is de doelmaand als "YYYY-MM", zodat een cache van vorige maand
    vanzelf verouderd (en dus genegeerd) raakt. `resultaten` is een lijst dicts
    met verwacht_bedrag/ontvangen_bedrag/status (kant-en-klaar om op te tellen)."""
    data = {
        "berekend_op": nu_amsterdam().strftime("%d-%m-%Y %H:%M"),
        "maand": maand,
        "resultaten": resultaten,
    }
    _schrijf_json(_komende_maand_bestandsnaam(pand_slug, state_dir), data)


def laad_komende_maand(pand_slug: str, state_dir: str = ".") -> dict | None:
    p = _komende_maand_bestandsnaam(pand_slug, state_dir)
    if not p.exists():
        return None
    return json.loads(p.read_text())


def _genegeerde_lasten_bestandsnaam(pand_slug: str, state_dir: str = ".") -> Path:
    veilige_slug = re.sub(r"[^a-z0-9_-]", "-", pand_slug.lower())
    return Path(state_dir) / f"genegeerde_lasten_{veilige_slug}.json"


def negeer_last(pand_slug: str, sleutel: str, omschrijving: str, state_dir: str = ".") -> None:
    """Zet een tegenpartij (zie kamerverhuur_scanner.winst._tegenpartij_sleutel)
    definitief op de negeerlijst van dit pand - komt daarna nooit meer voor
    als "vaste last" op de winstpagina, ongeacht hoe vaak/regelmatig 'ie
    terugkomt (zie webapp/app.py: winst_last_negeren())."""
    p = _genegeerde_lasten_bestandsnaam(pand_slug, state_dir)
    data = json.loads(p.read_text()) if p.exists() else {}
    data[sleutel] = omschrijving
    _schrijf_json(p, data)


def verwijder_genegeerde_last(pand_slug: str, sleutel: str, state_dir: str = ".") -> None:
    """Haalt een tegenpartij weer van de negeerlijst af (zie webapp/app.py:
    winst_negeerlijst_herstellen()) - komt daarna weer gewoon in aanmerking
    als vaste last zodra 'ie weer aan de herkenningsregels voldoet."""
    p = _genegeerde_lasten_bestandsnaam(pand_slug, state_dir)
    if not p.exists():
        return
    data = json.loads(p.read_text())
    data.pop(sleutel, None)
    _schrijf_json(p, data)


def laad_genegeerde_lasten(pand_slug: str, state_dir: str = ".") -> dict[str, str]:
    """Geeft {sleutel: omschrijving} van alle genegeerde tegenpartijen van
    dit pand."""
    p = _genegeerde_lasten_bestandsnaam(pand_slug, state_dir)
    if not p.exists():
        return {}
    return json.loads(p.read_text())


def _pand_volgorde_bestandsnaam(state_dir: str = ".") -> Path:
    # Eén bestand voor alle gebruikers: {username: [slug, slug, ...]}. De
    # pandkiezer toont de panden van een gebruiker in deze zelfgekozen volgorde
    # (zie webapp/app.py: start() en pand_volgorde_opslaan()).
    return Path(state_dir) / "pand_volgorde.json"


def _laad_pand_volgorde_alles(state_dir: str = ".") -> dict:
    p = _pand_volgorde_bestandsnaam(state_dir)
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text())
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def laad_pand_volgorde(username: str, state_dir: str = ".") -> list[str]:
    """De zelfgekozen volgorde van pand-slugs voor deze gebruiker, of [] als er
    nog niets bewaard is."""
    volgorde = _laad_pand_volgorde_alles(state_dir).get(username, [])
    return [str(s) for s in volgorde] if isinstance(volgorde, list) else []


def bewaar_pand_volgorde(username: str, slugs: list[str], state_dir: str = ".") -> None:
    """Slaat de volgorde van pand-slugs op voor deze gebruiker."""
    p = _pand_volgorde_bestandsnaam(state_dir)
    data = _laad_pand_volgorde_alles(state_dir)
    data[username] = [str(s) for s in slugs]
    p.parent.mkdir(parents=True, exist_ok=True)
    _schrijf_json(p, data, ensure_ascii=False)


def laad_tegel_volgorde(username: str, state_dir: str = ".") -> list[str]:
    """Zelfgekozen volgorde van de grote tegels op het pand-dashboard (voor alle panden gelijk)."""
    p = Path(state_dir) / "tegel_volgorde.json"
    try:
        volgorde = json.loads(p.read_text()).get(username, []) if p.exists() else []
    except (json.JSONDecodeError, AttributeError):
        return []
    return [str(s) for s in volgorde] if isinstance(volgorde, list) else []


OPMAKEN = ("basis", "natuur")


def laad_opmaak(username: str, state_dir: str = ".") -> str:
    """Gekozen opmaak van de startpagina voor deze gebruiker ("basis" als er niets gekozen is)."""
    p = Path(state_dir) / "opmaak.json"
    try:
        keuze = json.loads(p.read_text()).get(username) if p.exists() else None
    except (json.JSONDecodeError, AttributeError):
        keuze = None
    return keuze if keuze in OPMAKEN else "basis"


def bewaar_opmaak(username: str, opmaak: str, state_dir: str = ".") -> None:
    if opmaak not in OPMAKEN:
        raise ValueError(f"Onbekende opmaak: {opmaak}")
    p = Path(state_dir) / "opmaak.json"
    try:
        data = json.loads(p.read_text()) if p.exists() else {}
    except json.JSONDecodeError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    data[username] = opmaak
    p.parent.mkdir(parents=True, exist_ok=True)
    _schrijf_json(p, data, ensure_ascii=False)


def bewaar_tegel_volgorde(username: str, sleutels: list[str], state_dir: str = ".") -> None:
    p = Path(state_dir) / "tegel_volgorde.json"
    try:
        data = json.loads(p.read_text()) if p.exists() else {}
    except json.JSONDecodeError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    data[username] = [str(s) for s in sleutels]
    p.parent.mkdir(parents=True, exist_ok=True)
    _schrijf_json(p, data, ensure_ascii=False)


def sorteer_op_volgorde(panden: list, volgorde: list[str], sleutel=lambda p: p.slug) -> list:
    """Sorteert `panden` volgens de opgeslagen `volgorde` van slugs. Panden die
    (nog) niet in de volgorde staan - bv. een net toegevoegd pand - komen achteraan,
    in hun oorspronkelijke onderlinge volgorde. Zo blijft de lijst stabiel, ook als er
    later een pand bij komt of af gaat."""
    rang = {slug: i for i, slug in enumerate(volgorde)}
    # Stabiele sort: onbekende slugs krijgen een index voorbij het einde, en
    # behouden onderling hun huidige volgorde (sorted is stabiel in Python).
    return sorted(panden, key=lambda p: rang.get(sleutel(p), len(rang) + 1))
