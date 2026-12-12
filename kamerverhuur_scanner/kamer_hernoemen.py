"""Een kamer van een pand hernoemen - overal tegelijk.

De kamernaam is in Steenhub geen los label maar een sleutel: hij staat in de
hoofddatabase (huurders, betaalhistorie, aanmeldingen, bezichtigingen,
vertrokken), in de communicatie- en verwarmingsdatabase, in de kleine
JSON-state (handmatig betaald, verzonden herinneringen, afgehandelde
aanzeggingen, betaalcache), in de mapnamen van de lokale media (aanbodfoto's,
inschrijvingsbewijzen), in de documentverzoeken, in de sleutellijst van het
pand en in de bestandsnamen van de WWSO-rapporten in de Drive. Alleen de naam
in de huurders-tabel wijzigen laat dat allemaal "wees" achter.

``hernoem_kamer()`` past al die plekken in één keer aan. Bewust NIET aangeraakt:
bestaande (getekende of concept-)contracten en hun metadata/ondertekenrondes -
een contract is een vastgelegd document. Om die (en oude links, bv. een
gedeelde aanbod-URL) te blijven vinden onthouden we per pand een alias
oud -> nieuw in ``kamer_aliassen.json``; zie ``nieuwe_naam()`` en
``oude_namen()``.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
from pathlib import Path

from .config import Config

logger = logging.getLogger(__name__)

ALIAS_BESTAND = "kamer_aliassen.json"

# Tabellen (met kolommen pand_slug + kamer) per database-bestand in state_dir.
_DB_TABELLEN = {
    "steenhub.db": ["huurders", "historie", "aanmeldingen", "bezichtigingen", "vertrokken"],
    "communicatie.db": ["contacten", "klussen"],
    "verwarming.db": ["zone_config"],
    "kamernet.db": ["advertentie", "auto_reactie"],
}


def _sleutel(naam: str) -> str:
    return " ".join((naam or "").lower().split())


def _veilig(tekst: str) -> str:
    # Moet gelijk blijven aan lokale_media._veilig (mapnaam per kamer).
    return re.sub(r"[^a-z0-9_-]+", "-", tekst.lower()).strip("-") or "onbekend"


def _slug_bestandsnaam(pand_slug: str) -> str:
    return re.sub(r"[^a-z0-9_-]", "-", pand_slug.lower())


# --------------------------------------------------------------------------
# Aliassen (oud -> nieuw)
# --------------------------------------------------------------------------

def _alias_pad(state_dir: str) -> Path:
    return Path(state_dir) / ALIAS_BESTAND


def laad_aliassen(state_dir: str, pand_slug: str) -> dict[str, str]:
    p = _alias_pad(state_dir)
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text())
    except (OSError, json.JSONDecodeError):
        return {}
    per_pand = data.get(pand_slug) if isinstance(data, dict) else None
    return dict(per_pand) if isinstance(per_pand, dict) else {}


def _bewaar_alias(state_dir: str, pand_slug: str, oud: str, nieuw: str) -> None:
    p = _alias_pad(state_dir)
    try:
        data = json.loads(p.read_text()) if p.exists() else {}
    except (OSError, json.JSONDecodeError):
        data = {}
    per_pand = data.setdefault(pand_slug, {})
    # Een eerdere alias die naar de oude naam wees, wijst nu door naar de nieuwe.
    for k, v in list(per_pand.items()):
        if _sleutel(v) == _sleutel(oud):
            per_pand[k] = nieuw
    # Terug-hernoemen naar een vroegere naam: die is dan geen alias meer.
    for k in [k for k in per_pand if _sleutel(k) == _sleutel(nieuw)]:
        del per_pand[k]
    per_pand[oud] = nieuw
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2))


def nieuwe_naam(state_dir: str, pand_slug: str, naam: str) -> str | None:
    """De huidige naam van een (inmiddels hernoemde) kamer, of None als `naam`
    geen bekende oude naam is."""
    gezocht = _sleutel(naam)
    for oud, nieuw in laad_aliassen(state_dir, pand_slug).items():
        if _sleutel(oud) == gezocht:
            return nieuw
    return None


def oude_namen(state_dir: str, pand_slug: str, naam: str) -> list[str]:
    """Alle vroegere namen van de kamer die nu `naam` heet."""
    gezocht = _sleutel(naam)
    return [oud for oud, nieuw in laad_aliassen(state_dir, pand_slug).items() if _sleutel(nieuw) == gezocht]


# --------------------------------------------------------------------------
# Hernoemen
# --------------------------------------------------------------------------

def _hernoem_in_databases(state_dir: str, pand_slug: str, oud: str, nieuw: str, droog: bool) -> list[str]:
    log = []
    for bestand, tabellen in _DB_TABELLEN.items():
        pad = os.path.join(state_dir, bestand)
        if not os.path.exists(pad):
            continue
        conn = sqlite3.connect(pad, timeout=30)
        try:
            for tabel in tabellen:
                try:
                    n = conn.execute(
                        f"SELECT COUNT(*) FROM {tabel} WHERE pand_slug = ? AND kamer = ?", (pand_slug, oud)
                    ).fetchone()[0]
                except sqlite3.OperationalError:
                    continue  # tabel bestaat (nog) niet in deze database
                if n:
                    log.append(f"{bestand}:{tabel}: {n} rij(en)")
                    if not droog:
                        conn.execute(
                            f"UPDATE {tabel} SET kamer = ? WHERE pand_slug = ? AND kamer = ?",
                            (nieuw, pand_slug, oud),
                        )
            if bestand == "steenhub.db":
                log += _hernoem_in_sleutels(conn, pand_slug, oud, nieuw, droog)
            if not droog:
                conn.commit()
        finally:
            conn.close()
    return log


def _vervang_woord(tekst: str, oud: str, nieuw: str) -> str:
    patroon = r"(?<!\w)" + r"\s+".join(re.escape(d) for d in oud.split()) + r"(?!\w)"
    return re.sub(patroon, lambda _m: nieuw, tekst, flags=re.IGNORECASE)


def _hernoem_in_sleutels(conn: sqlite3.Connection, pand_slug: str, oud: str, nieuw: str, droog: bool) -> list[str]:
    """De vrije sleutellijst van het pand (bv. "Lips 961 zolder straatkant")."""
    try:
        rij = conn.execute("SELECT sleutels FROM panden WHERE slug = ?", (pand_slug,)).fetchone()
    except sqlite3.OperationalError:
        return []
    if not rij or not rij[0]:
        return []
    try:
        sleutels = json.loads(rij[0])
    except json.JSONDecodeError:
        return []
    if not isinstance(sleutels, list):
        return []
    nieuwe = [_vervang_woord(str(s), oud, nieuw) for s in sleutels]
    if nieuwe == sleutels:
        return []
    if not droog:
        conn.execute("UPDATE panden SET sleutels = ? WHERE slug = ?", (json.dumps(nieuwe, ensure_ascii=False), pand_slug))
    return [f"panden.sleutels: {sum(a != b for a, b in zip(sleutels, nieuwe))} regel(s)"]


def _lees_json(p: Path):
    try:
        return json.loads(p.read_text())
    except (OSError, json.JSONDecodeError):
        return None


def _schrijf(p: Path, data) -> None:
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2))
    os.replace(tmp, p)


def _hernoem_in_state(state_dir: str, pand_slug: str, oud: str, nieuw: str, droog: bool) -> list[str]:
    log = []
    slug = _slug_bestandsnaam(pand_slug)
    basis = Path(state_dir)

    # Sleutels "<kamer>|..." (verzonden herinneringen, afgehandelde aanzeggingen).
    for naam in (f"verzonden_mails_{slug}.json", f"afgehandelde_aanzeggingen_{slug}.json"):
        p = basis / naam
        data = _lees_json(p) if p.exists() else None
        if not isinstance(data, dict):
            continue
        nieuw_data, n = {}, 0
        for k, v in data.items():
            kamer, sep, rest = k.partition("|")
            if sep and kamer == oud:
                k, n = f"{nieuw}|{rest}", n + 1
            nieuw_data[k] = v
        if n:
            log.append(f"{naam}: {n} sleutel(s)")
            if not droog:
                _schrijf(p, nieuw_data)

    # {maand: {kamer: status}}
    p = basis / f"handmatig_betaald_{slug}.json"
    data = _lees_json(p) if p.exists() else None
    if isinstance(data, dict):
        n = 0
        for maand, per_kamer in data.items():
            if isinstance(per_kamer, dict) and oud in per_kamer:
                per_kamer[nieuw] = per_kamer.pop(oud)
                n += 1
        if n:
            log.append(f"handmatig_betaald_{slug}.json: {n} maand(en)")
            if not droog:
                _schrijf(p, data)

    # Betaalcaches met resultaten[].kamer.
    for naam in (f"laatste_resultaat_{slug}.json", f"komende_maand_{slug}.json"):
        p = basis / naam
        data = _lees_json(p) if p.exists() else None
        if not isinstance(data, dict):
            continue
        n = 0
        for regel in data.get("resultaten") or []:
            if isinstance(regel, dict) and regel.get("kamer") == oud:
                regel["kamer"] = nieuw
                n += 1
        if n:
            log.append(f"{naam}: {n} regel(s)")
            if not droog:
                _schrijf(p, data)

    # Handmatige huuroverzicht-regels (vrije tekst, alleen exacte match).
    p = basis / f"huur_handmatig_{slug}.json"
    data = _lees_json(p) if p.exists() else None
    if isinstance(data, list):
        n = 0
        for regel in data:
            if isinstance(regel, dict) and regel.get("kamer") == oud:
                regel["kamer"] = nieuw
                n += 1
        if n:
            log.append(f"huur_handmatig_{slug}.json: {n} regel(s)")
            if not droog:
                _schrijf(p, data)

    # Documentverzoeken: het veld 'kamer' (de sleutel/bestandsnaam blijft gelijk,
    # want die staat ook in de al verstuurde upload-links).
    map_ = basis / "documentverzoeken" / pand_slug
    if map_.is_dir():
        n = 0
        for f in sorted(map_.glob("*.json")):
            data = _lees_json(f)
            if isinstance(data, dict) and data.get("kamer") == oud:
                data["kamer"] = nieuw
                n += 1
                if not droog:
                    _schrijf(f, data)
        if n:
            log.append(f"documentverzoeken/{pand_slug}: {n} verzoek(en)")
    return log


def _hernoem_media(state_dir: str, pand_slug: str, oud: str, nieuw: str, droog: bool) -> list[str]:
    """media/<pand>/<categorie>/<kamer>/ -> nieuwe mapnaam (aanbod, aanmeldingen)."""
    log = []
    pand_map = Path(state_dir) / "media" / _veilig(pand_slug)
    if not pand_map.is_dir() or _veilig(oud) == _veilig(nieuw):
        return log
    for categorie in sorted(c for c in pand_map.iterdir() if c.is_dir()):
        if categorie.name == "documentverzoeken":
            continue  # per verzoek-sleutel, niet per kamer
        bron, doel = categorie / _veilig(oud), categorie / _veilig(nieuw)
        if not bron.is_dir():
            continue
        log.append(f"media/{pand_map.name}/{categorie.name}/{bron.name} -> {doel.name}")
        if droog:
            continue
        if not doel.exists():
            bron.rename(doel)
        else:
            for f in bron.iterdir():
                if not (doel / f.name).exists():
                    shutil.move(str(f), str(doel / f.name))
            if not any(bron.iterdir()):
                bron.rmdir()
    return log


def _hernoem_wwso_drive(config: Config, pand_naam: str, oud: str, nieuw: str, droog: bool) -> list[str]:
    """wwso/<jaar>/<oud>.pdf -> wwso/<jaar>/<nieuw>.pdf in de Drive-pandmap."""
    if not config.rclone_remote:
        return []
    root = f"{config.rclone_remote.rstrip('/')}/Steenhub {pand_naam}/wwso"
    try:
        uit = subprocess.run(
            ["rclone", "lsf", "-R", "--files-only", root],
            check=True, capture_output=True, text=True, timeout=120,
        ).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        return [f"Drive wwso: niet te lezen ({exc.__class__.__name__}) - handmatig nalopen"]
    log = []
    for rel in uit.splitlines():
        map_, _, bestand = rel.rpartition("/")
        if not bestand.lower().endswith(".pdf") or _sleutel(bestand[:-4]) != _sleutel(oud):
            continue
        doel = f"{map_}/{nieuw}.pdf" if map_ else f"{nieuw}.pdf"
        log.append(f"Drive wwso/{rel} -> wwso/{doel}")
        if droog:
            continue
        try:
            subprocess.run(
                ["rclone", "moveto", f"{root}/{rel}", f"{root}/{doel}"],
                check=True, capture_output=True, timeout=120,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            log[-1] += f"  MISLUKT ({exc.__class__.__name__})"
    return log


def hernoem_kamer(
    config: Config, pand_slug: str, pand_naam: str, oud: str, nieuw: str,
    *, droog: bool = False, drive: bool = True,
) -> list[str]:
    """Hernoemt kamer `oud` -> `nieuw` binnen één pand op alle plekken (zie de
    module-uitleg). Geeft een leesbaar logboek terug van wat er (bij `droog`:
    zou worden) gewijzigd. Idempotent: nog een keer draaien doet niets."""
    oud, nieuw = (oud or "").strip(), (nieuw or "").strip()
    if not oud or not nieuw or oud == nieuw:
        return []
    state_dir = config.state_dir
    log = _hernoem_in_databases(state_dir, pand_slug, oud, nieuw, droog)
    log += _hernoem_in_state(state_dir, pand_slug, oud, nieuw, droog)
    log += _hernoem_media(state_dir, pand_slug, oud, nieuw, droog)
    if drive:
        log += _hernoem_wwso_drive(config, pand_naam, oud, nieuw, droog)
    if not droog:
        _bewaar_alias(state_dir, pand_slug, oud, nieuw)
    logger.info("Kamer hernoemd (%s): %r -> %r%s: %s", pand_slug, oud, nieuw, " [droog]" if droog else "", log)
    return log
