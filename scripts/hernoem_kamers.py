"""Kamers hernoemen - overal tegelijk (database, state, media, WWSO in de Drive).

Gebruik op de VPS:

    docker compose exec app python3 -m scripts.hernoem_kamers /app/data/kamer_hernoeming.json --droog
    docker compose exec app python3 -m scripts.hernoem_kamers /app/data/kamer_hernoeming.json

Het JSON-bestand: ``{"<pand_slug>": {"<oude naam>": "<nieuwe naam>", ...}, ...}``.
Zie kamerverhuur_scanner/kamer_hernoemen.py voor wat er precies meegaat (en
wat bewust niet: bestaande contracten).
"""
from __future__ import annotations

import argparse
import json
import sys

from kamerverhuur_scanner.config import Config
from kamerverhuur_scanner.db import laad_panden
from kamerverhuur_scanner.kamer_hernoemen import hernoem_kamer


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("mapping", help="JSON-bestand {pand_slug: {oud: nieuw}}")
    parser.add_argument("--droog", action="store_true", help="alleen tonen, niets wijzigen")
    parser.add_argument("--zonder-drive", action="store_true", help="WWSO-bestanden in de Drive niet hernoemen")
    args = parser.parse_args(argv)

    with open(args.mapping, encoding="utf-8") as f:
        mapping = json.load(f)
    config = Config.load()
    panden = {p.slug: p for p in laad_panden(config)}
    fout = False
    for slug, paren in mapping.items():
        pand = panden.get(slug)
        if pand is None:
            print(f"!! onbekend pand: {slug}")
            fout = True
            continue
        for oud, nieuw in paren.items():
            print(f"== {slug}: {oud!r} -> {nieuw!r}{' [droog]' if args.droog else ''}")
            for regel in hernoem_kamer(
                config, slug, pand.naam, oud, nieuw, droog=args.droog, drive=not args.zonder_drive,
            ):
                print(f"   {regel}")
    return 1 if fout else 0


if __name__ == "__main__":
    sys.exit(main())
