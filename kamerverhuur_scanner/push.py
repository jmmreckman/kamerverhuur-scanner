"""Pushmeldingen naar de telefoon (Web Push), voor de Steenhub-app en de site.

Elk toestel waarop iemand "Meldingen aanzetten" kiest, levert een abonnement
(endpoint + sleutels) dat we per gebruiker bewaren in
`<state_dir>/push_abonnementen.json`. `meld()` stuurt een melding naar iedereen
met volledige toegang tot het pand die dat soort melding niet heeft uitgezet.

De VAPID-sleutels (waarmee de pushdienst ziet dat de melding echt van Steenhub
komt) worden bij het eerste gebruik gemaakt en staan in
`<state_dir>/push_vapid.pem` - nooit in git. Alles is best-effort: een mislukte
melding mag nooit de actie zelf (aanmelding, ondertekening, ...) breken."""
from __future__ import annotations

import base64
import json
import logging
import os
import tempfile
import threading
from datetime import datetime
from pathlib import Path

from . import mail_voorkeuren

logger = logging.getLogger(__name__)

# key -> (korte titel, uitleg) - getoond op de pagina Telefoonmeldingen.
PUSH_TYPES: dict[str, tuple[str, str]] = {
    "aanmeldingen": ("Nieuwe aanmelding", "Iemand reageert via de aanbodpagina op een kamer."),
    "bezichtigingen": ("Bezichtigingen", "Een bezichtiger bevestigt of zegt af, of laat weten wel of niet te willen huren."),
    "documenten": ("Documenten aangeleverd", "Een kandidaat heeft zijn documenten geüpload."),
    "contracten": ("Getekend", "Een huurcontract of ander document is door iedereen getekend."),
    "betalingen": ("Alle huur binnen", "De huur van alle kamers van een pand is voor deze maand binnen."),
    "afschrijvingen": ("Vaste afschrijving ontbreekt", "De hypotheek, energie of een andere vaste last is niet afgeschreven."),
    "storingen": ("Storingen", "Iets ging mis wat je zelf moet oplossen, bv. een getekend contract dat niet naar Drive kon."),
}

_lock = threading.Lock()


def _abonnementen_pad(state_dir: str) -> Path:
    return Path(state_dir) / "push_abonnementen.json"


def _vapid_pad(state_dir: str) -> Path:
    return Path(state_dir) / "push_vapid.pem"


def _laad(state_dir: str) -> dict[str, list[dict]]:
    pad = _abonnementen_pad(state_dir)
    if not pad.exists():
        return {}
    try:
        data = json.loads(pad.read_text())
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _bewaar(state_dir: str, data: dict) -> None:
    pad = _abonnementen_pad(state_dir)
    pad.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=pad.parent, prefix=".push-")
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, pad)


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def publieke_sleutel(state_dir: str) -> str:
    """De VAPID-publieke sleutel (base64url, ongecomprimeerd punt) die de
    browser bij het abonneren nodig heeft. Maakt het sleutelpaar bij de
    eerste aanroep."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    pad = _vapid_pad(state_dir)
    with _lock:
        if not pad.exists():
            sleutel = ec.generate_private_key(ec.SECP256R1())
            pad.parent.mkdir(parents=True, exist_ok=True)
            pad.write_bytes(sleutel.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
            ))
            os.chmod(pad, 0o600)
        sleutel = serialization.load_pem_private_key(pad.read_bytes(), password=None)
    return _b64url(sleutel.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint,
    ))


def _geldig_abonnement(abonnement: dict) -> bool:
    keys = abonnement.get("keys") if isinstance(abonnement, dict) else None
    return (
        isinstance(abonnement, dict)
        and str(abonnement.get("endpoint", "")).startswith("https://")
        and isinstance(keys, dict) and bool(keys.get("p256dh")) and bool(keys.get("auth"))
    )


def abonneer(state_dir: str, gebruiker: str, abonnement: dict, toestel: str = "") -> bool:
    """Bewaart (of ververst) het abonnement van dit toestel. Een endpoint hoort
    altijd maar bij één gebruiker: wie op hetzelfde toestel als iemand anders
    inlogt, neemt het over."""
    if not _geldig_abonnement(abonnement):
        return False
    schoon = {"endpoint": abonnement["endpoint"],
              "keys": {"p256dh": abonnement["keys"]["p256dh"], "auth": abonnement["keys"]["auth"]}}
    with _lock:
        data = _laad(state_dir)
        for naam in list(data):
            data[naam] = [a for a in data[naam] if a.get("endpoint") != schoon["endpoint"]]
            if not data[naam]:
                del data[naam]
        data.setdefault(gebruiker, []).append({
            **schoon, "toestel": toestel[:120], "sinds": datetime.now().isoformat(timespec="seconds"),
        })
        _bewaar(state_dir, data)
    return True


def zeg_op(state_dir: str, endpoint: str) -> None:
    with _lock:
        data = _laad(state_dir)
        for naam in list(data):
            data[naam] = [a for a in data[naam] if a.get("endpoint") != endpoint]
            if not data[naam]:
                del data[naam]
        _bewaar(state_dir, data)


def abonnementen_van(state_dir: str, gebruiker: str) -> list[dict]:
    return list(_laad(state_dir).get(gebruiker, []))


def wil_ontvangen(gebruiker: dict, soort: str) -> bool:
    """Standaard aan; per soort uit te zetten op de pagina Telefoonmeldingen."""
    return gebruiker.get("push_voorkeuren", {}).get(soort, True)


def _ontvangers(users: dict, soort: str, pand_slug: str | None, alleen_alle_panden: bool) -> list[str]:
    namen = []
    for naam, g in users.items():
        if g.get("test_account") or g.get("volledige_toegang", True) is False:
            continue  # beperkte accounts zien deze onderwerpen niet in de app
        if alleen_alle_panden and not g.get("alle_panden"):
            continue
        if pand_slug and not mail_voorkeuren.heeft_toegang(g, pand_slug):
            continue
        if wil_ontvangen(g, soort):
            namen.append(naam)
    return namen


def _verstuur(state_dir: str, abonnement: dict, bericht: dict) -> bool | None:
    """True = afgeleverd, False = abonnement bestaat niet meer (weggooien),
    None = tijdelijke fout."""
    from pywebpush import WebPushException, webpush

    try:
        webpush(
            subscription_info={"endpoint": abonnement["endpoint"], "keys": abonnement["keys"]},
            data=json.dumps(bericht),
            vapid_private_key=str(_vapid_pad(state_dir)),
            vapid_claims={"sub": "https://steenhub.nl"},
            ttl=24 * 3600,
            timeout=10,
        )
        return True
    except WebPushException as e:
        status = getattr(e.response, "status_code", None)
        if status in (404, 410):
            return False
        logger.warning("Pushmelding niet afgeleverd (status %s): %s", status, e)
        return None
    except Exception:
        logger.exception("Pushmelding versturen mislukt.")
        return None


def stuur_naar(state_dir: str, gebruikers: list[str], titel: str, tekst: str, url: str = "/",
               tag: str | None = None) -> int:
    """Stuurt de melding naar alle toestellen van deze gebruikers. Geeft het
    aantal afgeleverde meldingen terug; verlopen abonnementen worden opgeruimd."""
    data = _laad(state_dir)
    doelen = [a for g in gebruikers for a in data.get(g, [])]
    if not doelen:
        return 0
    publieke_sleutel(state_dir)  # zorgt dat de sleutel bestaat
    bericht = {"titel": titel, "tekst": tekst, "url": url}
    if tag:
        bericht["tag"] = tag
    afgeleverd, weg = 0, []
    for a in doelen:
        uitkomst = _verstuur(state_dir, a, bericht)
        if uitkomst:
            afgeleverd += 1
        elif uitkomst is False:
            weg.append(a["endpoint"])
    for endpoint in weg:
        zeg_op(state_dir, endpoint)
    return afgeleverd


def meld(config, soort: str, titel: str, tekst: str, url: str = "/", pand_slug: str | None = None,
         alleen_alle_panden: bool = False, tag: str | None = None) -> int:
    """Pushmelding naar iedereen met volledige toegang (tot dit pand) die dit
    soort melding wil. Faalt nooit (logt alleen)."""
    try:
        users = mail_voorkeuren.laad_users(config.users_file)
        gebruikers = _ontvangers(users, soort, pand_slug, alleen_alle_panden)
        return stuur_naar(config.state_dir, gebruikers, titel, tekst, url, tag=tag)
    except Exception:
        logger.exception("Pushmelding (%s) mislukt.", soort)
        return 0


def meld_op_achtergrond(config, *args, **kwargs) -> None:
    """Zelfde als meld(), maar in een eigen thread zodat een webverzoek niet op
    de pushdienst hoeft te wachten."""
    threading.Thread(target=meld, args=(config, *args), kwargs=kwargs, daemon=True).start()
