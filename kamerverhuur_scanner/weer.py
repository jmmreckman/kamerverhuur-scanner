"""Actueel weer in Rotterdam voor de opmaak "Natuur" van de startpagina.

Bron: Open-Meteo (gratis, geen account of sleutel). Er gaat alleen de vaste
locatie Rotterdam heen. Het antwoord wordt 15 minuten bewaard; bij een fout
blijft het laatste antwoord staan en wordt het pas na 2 minuten opnieuw geprobeerd.
"""
from __future__ import annotations

import json
import threading
import time
import urllib.request

URL = ("https://api.open-meteo.com/v1/forecast?latitude=51.92&longitude=4.48"
       "&current=temperature_2m,weather_code,is_day&timezone=Europe%2FAmsterdam")
GELDIG = 15 * 60
OPNIEUW_NA_FOUT = 2 * 60

_slot = threading.Lock()
_cache: dict = {"weer": None, "tot": 0.0}

# WMO-weercodes -> korte omschrijving (dag, nacht).
_CODES = [
    ((0,), "zonnig", "heldere nacht"),
    ((1,), "overwegend zonnig", "overwegend helder"),
    ((2,), "half bewolkt", "half bewolkt"),
    ((3,), "bewolkt", "bewolkt"),
    ((45, 48), "mist", "mist"),
    ((51, 53, 55, 56, 57), "motregen", "motregen"),
    ((61, 63, 66, 80, 81), "regen", "regen"),
    ((65, 67, 82), "zware regen", "zware regen"),
    ((71, 73, 75, 77, 85, 86), "sneeuw", "sneeuw"),
    ((95, 96, 99), "onweer", "onweer"),
]


def omschrijving(code: int | None, dag: bool) -> str:
    for codes, overdag, snachts in _CODES:
        if code in codes:
            return overdag if dag else snachts
    return ""


def _haal_op() -> dict:
    req = urllib.request.Request(URL, headers={"User-Agent": "steenhub/1.0"})
    with urllib.request.urlopen(req, timeout=4) as resp:
        nu = json.loads(resp.read().decode())["current"]
    dag = bool(nu.get("is_day", 1))
    code = nu.get("weather_code")
    return {"temp": round(float(nu["temperature_2m"])), "dag": dag, "omschrijving": omschrijving(code, dag)}


def uit_cache() -> dict | None:
    """Het laatst bekende weer, zonder netwerk."""
    return _cache["weer"]


def ververs_op_achtergrond() -> None:
    """Haalt het weer op in een losse thread als het bewaarde weer verlopen is,
    zodat een paginaweergave nooit op het netwerk hoeft te wachten."""
    if time.time() >= _cache["tot"] and not _slot.locked():
        threading.Thread(target=huidig, daemon=True).start()


def huidig(nu: float | None = None) -> dict | None:
    """{"temp": 7, "dag": True, "omschrijving": "bewolkt"}, of None als het weer
    (nog) niet op te halen is."""
    nu = time.time() if nu is None else nu
    with _slot:
        if nu < _cache["tot"]:
            return _cache["weer"]
        try:
            _cache["weer"] = _haal_op()
            _cache["tot"] = nu + GELDIG
        except Exception:  # noqa: BLE001 - geen weer is geen ramp
            _cache["tot"] = nu + OPNIEUW_NA_FOUT
        return _cache["weer"]
