"""Todo-lijst (nav "Todo"): taken met optioneel een pand.

Opslag in `<state_dir>/aandacht.json` (gedeeld door alle beheerders; de
bestandsnaam is historisch):

    {"taken": [{"id": ..., "tekst": ..., "pand_slug": ..., "eigenaar": <gebruikersnaam>,
                "wanneer": ..., "op": ..., "klaar_op": ...}]}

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


def voeg_taak_toe(state_dir: str, tekst: str, pand_slug: str = "", wanneer: str = "vandaag",
                  eigenaar: str = "") -> str | None:
    tekst = (tekst or "").strip()
    if not tekst:
        return None
    taak_id = uuid.uuid4().hex[:10]
    with _LOCK:
        data = laad(state_dir)
        data["taken"].insert(0, {"id": taak_id, "tekst": tekst[:500], "pand_slug": pand_slug or "",
                                 "wanneer": wanneer if wanneer in WANNEER else WANNEER[0],
                                 "eigenaar": eigenaar, "op": _nu()})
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
              pand_slug: str | None = None, wanneer: str | None = None) -> bool:
    """Zet taak `taak_id` direct vóór taak `voor` (of anders direct ná taak `na`;
    zonder beide: achteraan). Met `pand_slug` (ook '' = pandoverstijgend) wisselt
    hij meteen van pand - zo werkt slepen naar een ander pand-blok."""
    with _LOCK:
        data = laad(state_dir)
        taak = _zoek(data["taken"], taak_id)
        if taak is None:
            return False
        lijst = [t for t in data["taken"] if t is not taak]
        if pand_slug is not None:
            taak["pand_slug"] = pand_slug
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


def wijzig_taak(state_dir: str, taak_id: str, tekst: str | None = None, pand_slug: str | None = None) -> bool:
    with _LOCK:
        data = laad(state_dir)
        taak = _zoek(data["taken"], taak_id)
        if taak is None:
            return False
        if tekst is not None and tekst.strip():
            taak["tekst"] = tekst.strip()[:500]
        if pand_slug is not None:
            taak["pand_slug"] = pand_slug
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
