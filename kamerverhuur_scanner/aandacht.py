"""'Wat vraagt aandacht': eigen taken + weggeklikte (verborgen) meldingen.

Opslag in `<state_dir>/aandacht.json` (gedeeld door alle beheerders):

    {"verborgen": {<sleutel>: {"tekst": ..., "op": ...}},
     "taken": [{"id": ..., "tekst": ..., "pand_slug": ..., "op": ...}]}

Een melding heeft een sleutel `<soort>|<pand_slug>|<details>` (bv.
`leeg|baumannlaan|Attic`). Wegklikken bewaart die sleutel. Is de situatie
voorbij (de melding komt niet meer voor), dan ruimt `ruim_verborgen_op` de
sleutel op - zodat dezelfde melding later, bij een nieuwe situatie (de kamer
komt opnieuw leeg), gewoon weer verschijnt.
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
    data.setdefault("verborgen", {})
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


def pand_van_sleutel(sleutel: str) -> str:
    delen = sleutel.split("|")
    return delen[1] if len(delen) > 1 else ""


def verberg(state_dir: str, sleutel: str, tekst: str) -> None:
    with _LOCK:
        data = laad(state_dir)
        data["verborgen"][sleutel] = {"tekst": tekst[:300], "op": _nu()}
        _bewaar(state_dir, data)


def herstel(state_dir: str, sleutel: str) -> None:
    with _LOCK:
        data = laad(state_dir)
        if data["verborgen"].pop(sleutel, None) is not None:
            _bewaar(state_dir, data)


def voeg_taak_toe(state_dir: str, tekst: str, pand_slug: str = "") -> str | None:
    tekst = (tekst or "").strip()
    if not tekst:
        return None
    taak_id = uuid.uuid4().hex[:10]
    with _LOCK:
        data = laad(state_dir)
        data["taken"].insert(0, {"id": taak_id, "tekst": tekst[:500], "pand_slug": pand_slug or "", "op": _nu()})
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


def ruim_verborgen_op(state_dir: str, actieve_sleutels: set[str], bekeken_panden: set[str]) -> None:
    """Verwijdert verborgen sleutels waarvan de melding niet meer voorkomt - alleen
    voor panden waarvan alle meldingen deze keer echt bekeken zijn (`bekeken_panden`,
    '' = pandoverstijgend), zodat een tijdelijke leesfout niets wist."""
    with _LOCK:
        data = laad(state_dir)
        weg = [s for s in data["verborgen"]
               if s not in actieve_sleutels and pand_van_sleutel(s) in bekeken_panden]
        if weg:
            for s in weg:
                del data["verborgen"][s]
            _bewaar(state_dir, data)


# --- Todo-lijst (dezelfde taken, met volgorde + afvinken) ---------------------
# De volgorde van `data["taken"]` is de prioriteit (nieuw = bovenaan). In de
# weergave "per pand" is de volgorde binnen een pand de onderlinge volgorde in
# diezelfde lijst. Afgevinkte taken krijgen `klaar_op` en blijven nog even
# bewaard (terugzetten kan), de oudste vallen er na MAX_AFGEROND af.

MAX_AFGEROND = 50


def is_open(taak: dict) -> bool:
    return not taak.get("klaar_op")


def _zoek(taken: list, taak_id: str | None) -> dict | None:
    return next((t for t in taken if t.get("id") == taak_id), None) if taak_id else None


def haal_taak(state_dir: str, taak_id: str) -> dict | None:
    return _zoek(laad(state_dir)["taken"], taak_id)


def verplaats(state_dir: str, taak_id: str, voor: str | None = None, na: str | None = None,
              pand_slug: str | None = None) -> bool:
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
