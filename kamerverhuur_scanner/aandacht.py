"""Todo-lijst (nav "Todo"): taken in vier lijsten, met optioneel een label.

Opslag in `<state_dir>/aandacht.json` (gedeeld door alle beheerders; de
bestandsnaam is historisch):

    {"taken": [{"id": ..., "tekst": ..., "lijst": ..., "pand_slug": ..., "tag": ...,
                "eigenaar": <gebruikersnaam>, "wanneer": ..., "op": ..., "klaar_op": ...}]}

Lijsten (`LIJSTEN`): "vastgoed" (label = pand, `pand_slug`; taken zonder veld
"lijst" horen hier), "verbouwing" (twee losse lijsten Grote taken/Klusjes,
`tag`, zie `VERBOUWING_TAGS`), "prive" (geen labels, alleen prioriteit) en "kopen"
(label = winkel, `tag`, zie `KOPEN_TAGS`).

De lijst is per gebruiker (`eigenaar`); de filtering gebeurt in webapp/app.py.

Een oud veld "verborgen" (weggeklikte meldingen van de vroegere pagina "Wat
vraagt aandacht") wordt genegeerd.
"""
from __future__ import annotations

import json
import os
import threading
import uuid
from pathlib import Path

from .utils import nu_amsterdam

_LOCK = threading.Lock()


def _pad(state_dir: str) -> Path:
    return Path(state_dir) / "aandacht.json"


def laad(state_dir: str) -> dict:
    try:
        data = json.loads(_pad(state_dir).read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    data.setdefault("taken", [])
    return data


def _bewaar(state_dir: str, data: dict) -> None:
    pad = _pad(state_dir)
    pad.parent.mkdir(parents=True, exist_ok=True)
    tmp = pad.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1))
    os.replace(tmp, pad)


def _nu() -> str:
    return nu_amsterdam().isoformat(timespec="minutes")


LIJSTEN = ("vastgoed", "verbouwing", "prive", "kopen")

# De lijst "verbouwing" bestaat uit twee losse lijsten: key -> (naam, kleur).
VERBOUWING_TAGS: dict[str, tuple[str, str]] = {
    "groot": ("Grote taken", "#94a3b8"),
    "klus": ("Klusjes", "#94a3b8"),
}

# Labels (sublijsten) van de lijst "kopen".
KOPEN_TAGS: dict[str, tuple[str, str]] = {
    "ikea": ("IKEA", "#0058a3"),
    "bouwmarkt": ("Bouwmarkt", "#ea580c"),
    "overig": ("Overig", "#94a3b8"),
}

# Lijsten met vaste labels (het label staat in veld `tag`).
TAGS_PER_LIJST: dict[str, dict[str, tuple[str, str]]] = {
    "verbouwing": VERBOUWING_TAGS,
    "kopen": KOPEN_TAGS,
}
# Label van een taak zonder (geldig) label; oude verbouwingstaken vallen onder "groot".
STANDAARD_TAG = {"verbouwing": "groot", "kopen": "overig"}


def lijst_van(taak: dict) -> str:
    lijst = taak.get("lijst")
    return lijst if lijst in LIJSTEN else LIJSTEN[0]


def tag_van(taak: dict) -> str:
    """Het label van een taak binnen zijn lijst: pand-slug (vastgoed, '' =
    algemeen), grote taak/klusje (verbouwing), winkel (kopen) of '' (prive)."""
    lijst = lijst_van(taak)
    if lijst == "vastgoed":
        return taak.get("pand_slug") or ""
    if lijst in TAGS_PER_LIJST:
        tag = taak.get("tag")
        return tag if tag in TAGS_PER_LIJST[lijst] else STANDAARD_TAG[lijst]
    return ""


def _zet_tag(taak: dict, tag: str) -> None:
    lijst = lijst_van(taak)
    if lijst == "vastgoed":
        taak["pand_slug"] = tag or ""
    elif lijst in TAGS_PER_LIJST:
        taak["tag"] = tag if tag in TAGS_PER_LIJST[lijst] else STANDAARD_TAG[lijst]


def voeg_taak_toe(state_dir: str, tekst: str, pand_slug: str = "", wanneer: str = "vandaag",
                  eigenaar: str = "", lijst: str = "vastgoed", tag: str = "") -> str | None:
    tekst = (tekst or "").strip()
    if not tekst:
        return None
    taak_id = uuid.uuid4().hex[:10]
    taak = {"id": taak_id, "tekst": tekst[:500], "lijst": lijst if lijst in LIJSTEN else LIJSTEN[0],
            "pand_slug": "", "wanneer": wanneer if wanneer in WANNEER else WANNEER[0],
            "eigenaar": eigenaar, "op": _nu()}
    _zet_tag(taak, pand_slug if taak["lijst"] == "vastgoed" else tag)
    with _LOCK:
        data = laad(state_dir)
        data["taken"].insert(0, taak)
        _bewaar(state_dir, data)
    return taak_id


def verwijder_taak(state_dir: str, taak_id: str) -> bool:
    with _LOCK:
        data = laad(state_dir)
        over = [t for t in data["taken"] if t.get("id") != taak_id]
        if len(over) == len(data["taken"]):
            return False
        data["taken"] = over
        _bewaar(state_dir, data)
    return True


# De volgorde van `data["taken"]` is de prioriteit (nieuw = bovenaan). In de
# weergave "per pand" is de volgorde binnen een pand de onderlinge volgorde in
# diezelfde lijst. Afgevinkte taken krijgen `klaar_op` en blijven nog even
# bewaard (terugzetten kan); de oudste vallen er na MAX_AFGEROND af.
MAX_AFGEROND = 50

# Blokken in de weergave "prioriteit". Een taak zonder veld valt onder "vandaag".
WANNEER = ("vandaag", "binnenkort", "ooit")


def wanneer_van(taak: dict) -> str:
    w = taak.get("wanneer")
    return w if w in WANNEER else WANNEER[0]


def is_open(taak: dict) -> bool:
    return not taak.get("klaar_op")


def _zoek(taken: list, taak_id: str | None) -> dict | None:
    return next((t for t in taken if t.get("id") == taak_id), None) if taak_id else None


def haal_taak(state_dir: str, taak_id: str) -> dict | None:
    return _zoek(laad(state_dir)["taken"], taak_id)


def verplaats(state_dir: str, taak_id: str, voor: str | None = None, na: str | None = None,
              pand_slug: str | None = None, wanneer: str | None = None, tag: str | None = None) -> bool:
    """Zet taak `taak_id` direct vóór taak `voor` (of anders direct ná taak `na`;
    zonder beide: achteraan). Met `pand_slug` (ook '' = pandoverstijgend) wisselt
    hij meteen van pand - zo werkt slepen naar een ander pand-blok; `tag` doet
    hetzelfde voor het label van een verbouwingstaak."""
    with _LOCK:
        data = laad(state_dir)
        taak = _zoek(data["taken"], taak_id)
        if taak is None:
            return False
        lijst = [t for t in data["taken"] if t is not taak]
        if pand_slug is not None:
            taak["pand_slug"] = pand_slug
        if tag is not None:
            _zet_tag(taak, tag)
        if wanneer in WANNEER:
            taak["wanneer"] = wanneer
        doel = _zoek(lijst, voor)
        if doel is not None:
            lijst.insert(lijst.index(doel), taak)
        elif (doel := _zoek(lijst, na)) is not None:
            lijst.insert(lijst.index(doel) + 1, taak)
        else:
            lijst.append(taak)
        data["taken"] = lijst
        _bewaar(state_dir, data)
    return True


def zet_klaar(state_dir: str, taak_id: str, klaar: bool = True) -> bool:
    with _LOCK:
        data = laad(state_dir)
        taak = _zoek(data["taken"], taak_id)
        if taak is None:
            return False
        if klaar:
            taak["klaar_op"] = _nu()
            afgerond = sorted((t for t in data["taken"] if not is_open(t)),
                              key=lambda t: t["klaar_op"], reverse=True)
            te_oud = {t["id"] for t in afgerond[MAX_AFGEROND:]}
            data["taken"] = [t for t in data["taken"] if t.get("id") not in te_oud]
        else:
            taak.pop("klaar_op", None)
        _bewaar(state_dir, data)
    return True


def wijzig_taak(state_dir: str, taak_id: str, tekst: str | None = None, pand_slug: str | None = None,
                tag: str | None = None) -> bool:
    with _LOCK:
        data = laad(state_dir)
        taak = _zoek(data["taken"], taak_id)
        if taak is None:
            return False
        if tekst is not None and tekst.strip():
            taak["tekst"] = tekst.strip()[:500]
        if pand_slug is not None:
            taak["pand_slug"] = pand_slug
        if tag is not None:
            _zet_tag(taak, tag)
        _bewaar(state_dir, data)
    return True


def wis_afgerond(state_dir: str, taak_ids: set[str]) -> int:
    """Verwijdert de afgevinkte taken met deze id's definitief (open taken blijven)."""
    with _LOCK:
        data = laad(state_dir)
        over = [t for t in data["taken"] if is_open(t) or t.get("id") not in taak_ids]
        weg = len(data["taken"]) - len(over)
        if weg:
            data["taken"] = over
            _bewaar(state_dir, data)
    return weg
