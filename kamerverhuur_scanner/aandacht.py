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
        data["taken"].append({"id": taak_id, "tekst": tekst[:500], "pand_slug": pand_slug or "", "op": _nu()})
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
