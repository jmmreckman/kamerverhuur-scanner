"""Huurders automatisch in Google Contacten (People API) van de beheerder.

Eenmalig koppelen via OAuth (web-client uit de eigen Google Cloud-console:
GOOGLE_CONTACTS_CLIENT_ID / GOOGLE_CONTACTS_CLIENT_SECRET in de env); het token
staat in <state_dir>/google_contacten_token.json, nooit in git. Daarna zet
`zet_contacten()` een huurder als contact neer met een vaste naam
("RDAM MENK Eduardo First floor garden side"). Bestaat het nummer al, dan
wordt alleen de naam bijgewerkt. Alleen urllib, geen extra dependencies.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .utils import whatsapp_nummer

SCOPE = "https://www.googleapis.com/auth/contacts"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://people.googleapis.com/v1"
TOKEN_BESTAND = "google_contacten_token.json"


class ContactenFout(RuntimeError):
    pass


def _client() -> tuple[str, str]:
    return (os.environ.get("GOOGLE_CONTACTS_CLIENT_ID", "").strip(),
            os.environ.get("GOOGLE_CONTACTS_CLIENT_SECRET", "").strip())


def is_ingesteld() -> bool:
    return all(_client())


def _token_pad(state_dir: str) -> Path:
    return Path(state_dir) / TOKEN_BESTAND


def is_gekoppeld(state_dir: str) -> bool:
    return _token_pad(state_dir).is_file()


def ontkoppel(state_dir: str) -> None:
    _token_pad(state_dir).unlink(missing_ok=True)


def autorisatie_url(redirect_uri: str, state: str) -> str:
    return AUTH_URL + "?" + urllib.parse.urlencode({
        "client_id": _client()[0], "redirect_uri": redirect_uri, "response_type": "code",
        "scope": SCOPE, "access_type": "offline", "prompt": "consent", "state": state,
    })


def _post_form(url: str, velden: dict) -> dict:
    data = urllib.parse.urlencode(velden).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=data), timeout=20) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        raise ContactenFout(f"Google weigerde ({exc.code}): {exc.read().decode()[:300]}") from exc


def _bewaar_token(state_dir: str, antwoord: dict, oud: dict | None = None) -> dict:
    token = dict(oud or {})
    token["access_token"] = antwoord["access_token"]
    token["verloopt"] = time.time() + int(antwoord.get("expires_in", 3600)) - 60
    if antwoord.get("refresh_token"):
        token["refresh_token"] = antwoord["refresh_token"]
    pad = _token_pad(state_dir)
    pad.write_text(json.dumps(token))
    pad.chmod(0o600)
    return token


def wissel_code_in(code: str, redirect_uri: str, state_dir: str) -> None:
    cid, geheim = _client()
    antwoord = _post_form(TOKEN_URL, {
        "code": code, "client_id": cid, "client_secret": geheim,
        "redirect_uri": redirect_uri, "grant_type": "authorization_code",
    })
    if not antwoord.get("refresh_token"):
        raise ContactenFout("Google gaf geen refresh-token terug; koppel opnieuw.")
    _bewaar_token(state_dir, antwoord)


def _access_token(state_dir: str) -> str:
    try:
        token = json.loads(_token_pad(state_dir).read_text())
    except (OSError, ValueError) as exc:
        raise ContactenFout("Google Contacten is niet gekoppeld.") from exc
    if token.get("verloopt", 0) > time.time():
        return token["access_token"]
    cid, geheim = _client()
    antwoord = _post_form(TOKEN_URL, {
        "refresh_token": token.get("refresh_token", ""), "client_id": cid,
        "client_secret": geheim, "grant_type": "refresh_token",
    })
    return _bewaar_token(state_dir, antwoord, token)["access_token"]


def _api(methode: str, pad: str, token: str, body: dict | None = None) -> dict:
    req = urllib.request.Request(
        API + pad, method=methode, data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        raise ContactenFout(f"People API {exc.code}: {exc.read().decode()[:300]}") from exc


def contactnaam(pand_afkorting: str, huurder_naam: str, kamer: str) -> str:
    """'RDAM MENK Eduardo First floor garden side' (voornaam = eerste woord)."""
    voornaam = (huurder_naam or "").split()[0] if (huurder_naam or "").split() else ""
    return " ".join(x for x in ("RDAM", (pand_afkorting or "").upper(), voornaam, kamer) if x)


def internationaal(telefoon: str | None) -> str:
    """'06 12345678' -> '+31612345678'; leeg als het geen bruikbaar nummer is."""
    cijfers = whatsapp_nummer(telefoon)
    return f"+{cijfers}" if cijfers else ""


def _alle_contacten(token: str) -> list[dict]:
    personen, pagina = [], ""
    while True:
        pad = "/people/me/connections?personFields=names,phoneNumbers&pageSize=1000"
        if pagina:
            pad += "&pageToken=" + urllib.parse.quote(pagina)
        antwoord = _api("GET", pad, token)
        personen.extend(antwoord.get("connections", []))
        pagina = antwoord.get("nextPageToken", "")
        if not pagina:
            return personen


def zet_contacten(state_dir: str, contacten: list[tuple[str, str, str]]) -> dict:
    """contacten = [(naam, telefoon, email)]. Maakt per nummer een contact aan,
    of hernoemt het bestaande contact met dat nummer. Geeft tellingen terug."""
    telling = {"aangemaakt": 0, "bijgewerkt": 0, "ongewijzigd": 0, "geen_nummer": 0}
    te_doen = [(n, internationaal(t), e) for n, t, e in contacten]
    if not any(t for _n, t, _e in te_doen):
        telling["geen_nummer"] = len(te_doen)
        return telling
    token = _access_token(state_dir)
    per_nummer = {}
    for persoon in _alle_contacten(token):
        for nr in persoon.get("phoneNumbers", []):
            cijfers = whatsapp_nummer(nr.get("value"))
            if cijfers:
                per_nummer.setdefault(cijfers, persoon)
    for naam, nummer, email in te_doen:
        if not nummer:
            telling["geen_nummer"] += 1
            continue
        bestaand = per_nummer.get(nummer[1:])
        if bestaand is None:
            body = {"names": [{"givenName": naam}], "phoneNumbers": [{"value": nummer, "type": "mobile"}]}
            if email:
                body["emailAddresses"] = [{"value": email}]
            per_nummer[nummer[1:]] = _api("POST", "/people:createContact", token, body)
            telling["aangemaakt"] += 1
        elif (bestaand.get("names") or [{}])[0].get("displayName") == naam:
            telling["ongewijzigd"] += 1
        else:
            _api("PATCH", f"/{bestaand['resourceName']}:updateContact?updatePersonFields=names", token,
                 {"etag": bestaand.get("etag", ""), "names": [{"givenName": naam}]})
            telling["bijgewerkt"] += 1
    return telling
