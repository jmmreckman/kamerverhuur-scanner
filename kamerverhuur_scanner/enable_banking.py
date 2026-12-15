"""Rekeningen bij andere banken dan bunq (bv. een Rabobank-privérekening) uitlezen via
Enable Banking (een PSD2-dienstverlener met vergunning; gratis voor het uitlezen van je
eigen rekeningen). Levert betalingen in exact dezelfde vorm als BunqClient, zodat de
betaalcontrole, winstberekening en afschrijvingsbewaking ongewijzigd werken.

Opslag (alles in ``<state_dir>/enablebanking/``, nooit in git):
- ``private.key`` + ``app_id``: de applicatie-sleutel en het Application ID uit het
  Enable Banking Control Panel.
- ``sessies.json``: per gekoppelde IBAN de sessie (account-uid, geldig tot).
- ``cache_<uid>.json``: de opgehaalde transacties. Banken staan zonder dat de
  rekeninghouder erbij is maar 4 opvragingen per dag toe (PSD2), dus we halen hooguit
  eens per ``VERVERS_UUR`` uur nieuwe transacties op en lezen verder uit deze cache.

De toestemming (consent) verloopt na maximaal 180 dagen; daarna opnieuw koppelen via
de Rabo-app (Betalingen-pagina van het pand).
"""
from __future__ import annotations

import base64
import json
import logging
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .models import Pand, Payment

logger = logging.getLogger(__name__)

API = "https://api.enablebanking.com"
VERVERS_UUR = 7  # max ~3 opvragingen per dag, onder de PSD2-grens van 4
TERUGBLIK_DAGEN = 400  # ruim genoeg voor de winstpagina (lastenscan) en geschiedenis
OVERLAP_DAGEN = 14  # bij verversen dit aantal dagen vóór de laatste boeking opnieuw ophalen


class EnableBankingError(RuntimeError):
    pass


# ---------- opslag ----------

def map_(state_dir: str) -> Path:
    return Path(state_dir) / "enablebanking"


def _normaliseer_iban(iban: str | None) -> str:
    return (iban or "").replace(" ", "").upper()


def is_ingesteld(state_dir: str) -> bool:
    m = map_(state_dir)
    return (m / "private.key").is_file() and (m / "app_id").is_file()


def laad_sessies(state_dir: str) -> dict:
    pad = map_(state_dir) / "sessies.json"
    try:
        return json.loads(pad.read_text())
    except (FileNotFoundError, ValueError):
        return {}


def _schrijf_json(pad: Path, data) -> None:
    pad.parent.mkdir(parents=True, exist_ok=True)
    tmp = pad.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False))
    os.replace(tmp, pad)


def sessie_voor(state_dir: str, iban: str | None) -> dict | None:
    """De opgeslagen koppeling voor deze IBAN, of None."""
    return laad_sessies(state_dir).get(_normaliseer_iban(iban))


def geldig_tot(sessie: dict | None) -> date | None:
    if not sessie or not sessie.get("geldig_tot"):
        return None
    try:
        return datetime.fromisoformat(sessie["geldig_tot"].replace("Z", "+00:00")).date()
    except ValueError:
        return None


def is_gekoppeld(state_dir: str, iban: str | None, vandaag: date | None = None) -> bool:
    """True als er voor deze IBAN een nog geldige koppeling is."""
    tot = geldig_tot(sessie_voor(state_dir, iban))
    return tot is not None and tot >= (vandaag or date.today())


# ---------- API ----------

def _b64(data: bytes) -> bytes:
    return base64.urlsafe_b64encode(data).rstrip(b"=")


def _jwt(state_dir: str) -> str:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding

    m = map_(state_dir)
    try:
        app_id = (m / "app_id").read_text().strip()
        sleutel = serialization.load_pem_private_key((m / "private.key").read_bytes(), None)
    except FileNotFoundError as exc:
        raise EnableBankingError("Enable Banking is niet ingesteld (sleutel of app_id ontbreekt).") from exc
    nu = int(time.time())
    kop = _b64(json.dumps({"typ": "JWT", "alg": "RS256", "kid": app_id}).encode())
    body = _b64(json.dumps({"iss": "enablebanking.com", "aud": "api.enablebanking.com",
                            "iat": nu, "exp": nu + 3600}).encode())
    handtekening = _b64(sleutel.sign(kop + b"." + body, padding.PKCS1v15(), hashes.SHA256()))
    return (kop + b"." + body + b"." + handtekening).decode()


def _verzoek(state_dir: str, methode: str, pad: str, data: dict | None = None,
             params: dict | None = None) -> dict:
    url = API + pad + (("?" + urllib.parse.urlencode(params)) if params else "")
    headers = {"Authorization": "Bearer " + _jwt(state_dir), "Content-Type": "application/json"}
    body = json.dumps(data).encode() if data is not None else None
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=body, headers=headers, method=methode),
                                    timeout=40) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as exc:
        tekst = exc.read()[:400].decode(errors="replace")
        raise EnableBankingError(f"Enable Banking gaf fout {exc.code}: {tekst}") from exc
    except urllib.error.URLError as exc:
        raise EnableBankingError(f"Enable Banking niet bereikbaar: {exc.reason}") from exc


def start_koppeling(state_dir: str, *, bank: str, land: str, redirect_url: str, state: str) -> str:
    """Start de toestemming bij de bank; geeft de URL waar de gebruiker heen moet
    (daar bevestigt hij in de bank-app)."""
    info = next((a for a in _verzoek(state_dir, "GET", "/aspsps", params={"country": land}).get("aspsps", [])
                 if a.get("name") == bank), None)
    max_sec = (info or {}).get("maximum_consent_validity") or 90 * 86400
    tot = datetime.now(timezone.utc) + timedelta(seconds=max_sec - 3600)
    antwoord = _verzoek(state_dir, "POST", "/auth", {
        "access": {"valid_until": tot.isoformat()},
        "aspsp": {"name": bank, "country": land},
        "state": state,
        "redirect_url": redirect_url,
        "psu_type": "personal",
    })
    return antwoord["url"]


def rond_koppeling_af(state_dir: str, code: str) -> list[str]:
    """Wisselt de code uit de terugkeer-URL in voor een sessie en bewaart per IBAN de
    account-uid. Geeft de gekoppelde IBAN's terug."""
    sessie = _verzoek(state_dir, "POST", "/sessions", {"code": code})
    geldig = (sessie.get("access") or {}).get("valid_until") or ""
    sessies = laad_sessies(state_dir)
    ibans = []
    for acc in sessie.get("accounts", []):
        iban = _normaliseer_iban((acc.get("account_id") or {}).get("iban"))
        if not iban or not acc.get("uid"):
            continue
        sessies[iban] = {"session_id": sessie.get("session_id"), "uid": acc["uid"],
                         "geldig_tot": geldig, "gekoppeld_op": date.today().isoformat()}
        ibans.append(iban)
    _schrijf_json(map_(state_dir) / "sessies.json", sessies)
    return ibans


# ---------- transacties ----------

def _transactie_sleutel(t: dict) -> str:
    return (t.get("entry_reference") or t.get("transaction_id")
            or json.dumps([t.get("booking_date"), (t.get("transaction_amount") or {}).get("amount"),
                           t.get("credit_debit_indicator"), t.get("remittance_information")], sort_keys=True))


def _haal_transacties(state_dir: str, uid: str, vanaf: date) -> list[dict]:
    resultaat, vervolg = [], None
    for _ in range(50):  # vangnet tegen eindeloos bladeren
        params = {"date_from": vanaf.isoformat()}
        if vervolg:
            params["continuation_key"] = vervolg
        antwoord = _verzoek(state_dir, "GET", f"/accounts/{uid}/transactions", params=params)
        resultaat.extend(antwoord.get("transactions") or [])
        vervolg = antwoord.get("continuation_key")
        if not vervolg:
            break
    return resultaat


def transacties(state_dir: str, uid: str, forceer: bool = False, nu: datetime | None = None) -> list[dict]:
    """Alle bekende transacties van deze rekening, uit de cache; ververst die als hij
    ouder is dan VERVERS_UUR. Lukt verversen niet, dan valt hij terug op de cache."""
    nu = nu or datetime.now(timezone.utc)
    pad = map_(state_dir) / f"cache_{uid}.json"
    try:
        cache = json.loads(pad.read_text())
    except (FileNotFoundError, ValueError):
        cache = {}
    oud = cache.get("transacties") or []
    opgehaald = cache.get("opgehaald")
    vers = False
    if opgehaald and not forceer:
        try:
            vers = nu - datetime.fromisoformat(opgehaald) < timedelta(hours=VERVERS_UUR)
        except ValueError:
            vers = False
    if vers:
        return oud
    if oud:
        laatste = max((t.get("booking_date") or t.get("value_date") or "") for t in oud)
        vanaf = (date.fromisoformat(laatste) if laatste else nu.date()) - timedelta(days=OVERLAP_DAGEN)
    else:
        vanaf = nu.date() - timedelta(days=TERUGBLIK_DAGEN)
    try:
        nieuw = _haal_transacties(state_dir, uid, vanaf)
    except EnableBankingError:
        if oud:
            logger.exception("Enable Banking: verversen mislukt, de cache wordt gebruikt.")
            return oud
        raise
    samen = {_transactie_sleutel(t): t for t in oud}
    for t in nieuw:
        samen[_transactie_sleutel(t)] = t
    lijst = list(samen.values())
    _schrijf_json(pad, {"opgehaald": nu.isoformat(), "transacties": lijst})
    return lijst


def naar_payment(t: dict) -> tuple[bool, Payment] | None:
    """Zet een Enable Banking-transactie om naar (inkomend?, Payment). Alleen geboekte
    transacties; None voor onbruikbare regels."""
    if (t.get("status") or "BOOK") != "BOOK":
        return None
    bedrag_info = t.get("transaction_amount") or {}
    try:
        bedrag = abs(Decimal(str(bedrag_info.get("amount"))))
    except (InvalidOperation, TypeError):
        return None
    inkomend = t.get("credit_debit_indicator") == "CRDT"
    partij = (t.get("debtor") if inkomend else t.get("creditor")) or {}
    rekening = (t.get("debtor_account") if inkomend else t.get("creditor_account")) or {}
    datum_tekst = t.get("booking_date") or t.get("value_date") or t.get("transaction_date")
    if not datum_tekst:
        return None
    omschrijving = t.get("remittance_information") or []
    if isinstance(omschrijving, str):
        omschrijving = [omschrijving]
    return inkomend, Payment(
        bedrag=bedrag,
        valuta=bedrag_info.get("currency") or "EUR",
        tegenpartij_naam=partij.get("name") or "",
        tegenpartij_iban=_normaliseer_iban(rekening.get("iban")) or None,
        omschrijving=" ".join(str(r) for r in omschrijving).strip(),
        datum=date.fromisoformat(datum_tekst[:10]),
    )


class EnableBankingClient:
    """Zelfde interface als BunqClient (get_incoming_payments/get_outgoing_payments)."""

    def __init__(self, state_dir: str):
        self._state_dir = state_dir

    def _payments(self, pand: Pand, since: date, inkomend: bool) -> list[Payment]:
        sessie = sessie_voor(self._state_dir, pand.bunq_rekening_iban)
        if not sessie:
            raise EnableBankingError(
                f"De rekening van '{pand.naam}' is niet gekoppeld via Enable Banking. "
                "Koppel hem op de Betalingen-pagina van het pand.")
        if not is_gekoppeld(self._state_dir, pand.bunq_rekening_iban):
            raise EnableBankingError(
                f"De bankkoppeling van '{pand.naam}' is verlopen. Koppel opnieuw op de Betalingen-pagina.")
        uit = []
        for t in transacties(self._state_dir, sessie["uid"]):
            omgezet = naar_payment(t)
            if omgezet and omgezet[0] == inkomend and omgezet[1].datum >= since:
                uit.append(omgezet[1])
        uit.sort(key=lambda p: p.datum, reverse=True)
        return uit

    def get_incoming_payments(self, pand: Pand, since: date) -> list[Payment]:
        return self._payments(pand, since, inkomend=True)

    def get_outgoing_payments(self, pand: Pand, since: date) -> list[Payment]:
        return self._payments(pand, since, inkomend=False)
