"""Bewaking van de vaste afschrijvingen per pand (hypotheek, energie, internet, ...).

Elke bunq-rekening van een pand heeft vaste lasten die elke maand rond dezelfde
dag worden afgeschreven (zie winst.herken_terugkerende_lasten()). Gaat een
afschrijving per ongeluk van de verkeerde rekening (bv. de hypotheek van pand A
van de rekening van pand B), dan ontbreekt hij bij A. Dat willen we binnen een
paar werkdagen weten, zodat de betaling in bunq naar de juiste rekening verplaatst
kan worden.

Regel per pand en per vaste last (tegenpartij):
- de "normale dag" is de mediaan van de afschrijfdagen in de afgelopen maanden,
  gerekend t.o.v. de maandwissel (zodat 30/31 en 1/2 dicht bij elkaar liggen);
- alleen lasten die de vorige twee maanden allebei rond die dag afgeschreven
  zijn worden bewaakt (een gestopt abonnement geeft dus hooguit één melding);
- is er `MARGE_WERKDAGEN` werkdagen na de normale dag (plus de gebruikelijke
  spreiding van die last) nog niets afgeschreven, dan is het een melding;
- het bedrag maakt niet uit (energie kan wijzigen) - alleen of er iets is
  afgeschreven. Wél gebruiken we het bedrag om te zien of de afschrijving bij
  een ánder pand terechtkwam (Domivest incasseert bv. voor alle panden vanaf
  dezelfde IBAN, dus de tegenpartij alleen zegt niet genoeg).

Elke melding gaat één keer per pand+last+maand per mail naar de beheerder.
"""
from __future__ import annotations

import json
import logging
import os
import statistics
from calendar import monthrange
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from . import winst
from .models import Payment

logger = logging.getLogger(__name__)

MARGE_WERKDAGEN = 2
# Zo ver terug kijken we om het patroon te herkennen (ruim 4 maanden).
TERUGBLIK_DAGEN = 130
# Een afschrijving telt voor een maand als hij binnen dit aantal dagen vóór de
# verwachte datum valt (vroeg afgeschreven) - ruim minder dan een maand, zodat
# de afschrijving van de vorige maand niet meetelt.
_VROEG_DAGEN = 15
# Maximale extra speling bovenop de marge voor lasten die van nature wat
# schuiven (bv. een leverancier die de ene maand de 2e en de andere de 16e int).
_MAX_SPREIDING_DAGEN = 10
# Binnen deze marge (fractie) geldt een bedrag als "hetzelfde soort" afschrijving.
_BEDRAG_MARGE = Decimal("0.10")

MELDINGEN_BESTAND = "afschrijving_meldingen.json"


@dataclass(frozen=True)
class Elders:
    pand_slug: str
    datum: date
    bedrag: Decimal


@dataclass(frozen=True)
class OntbrekendeAfschrijving:
    pand_slug: str
    sleutel: str
    omschrijving: str
    normaal_bedrag: Decimal
    verwacht_op: date
    uiterlijk: date
    # De maand ("jjjj-mm") waarvoor de afschrijving ontbreekt - een hypotheek die
    # eind november wordt geïncasseerd hoort bij december.
    maand: str
    elders: list[Elders] = field(default_factory=list)


# --------------------------------------------------------------------------
# Rekenlaag (puur)
# --------------------------------------------------------------------------

def _offset(d: date) -> int:
    """Afschrijfdag t.o.v. de maandwissel: de 5e -> 4, de 30e (van 31) -> -2.
    Zo liggen 'eind van de maand' en 'begin van de maand' dicht bij elkaar."""
    if d.day <= 15:
        return d.day - 1
    return d.day - monthrange(d.year, d.month)[1] - 1


def _verwacht_in_cyclus(jaar: int, maand: int, offset: int) -> date:
    """De verwachte datum voor 'maand' (offset t.o.v. de 1e van die maand)."""
    return date(jaar, maand, 1) + timedelta(days=offset)


def _plus_werkdagen(d: date, n: int) -> date:
    while n > 0:
        d += timedelta(days=1)
        if d.weekday() < 5:
            n -= 1
    return d


def _vorige_maand(jaar: int, maand: int) -> tuple[int, int]:
    return (jaar - 1, 12) if maand == 1 else (jaar, maand - 1)


def _in_venster(reeks: list[Payment], verwacht: date, tot: date) -> list[Payment]:
    van = verwacht - timedelta(days=_VROEG_DAGEN)
    return [b for b in reeks if van <= b.datum <= tot]


def _lijkt_op(bedrag: Decimal, normaal: Decimal) -> bool:
    if normaal == 0:
        return bedrag == 0
    return abs(bedrag - normaal) <= abs(normaal) * _BEDRAG_MARGE


def _profielen(uitgaven: list[Payment], genegeerd: set[str]) -> dict[str, dict]:
    """Per terugkerende last: reeks betalingen, mediaan-offset, spreiding, normaal bedrag."""
    lasten = winst.herken_terugkerende_lasten(uitgaven, genegeerd)
    profielen = {}
    for last in lasten:
        reeks = sorted((b for b in uitgaven if winst._tegenpartij_sleutel(b) == last.sleutel), key=lambda b: b.datum)
        offsets = [_offset(b.datum) for b in reeks]
        mediaan = int(statistics.median(offsets))
        spreiding = min(max(abs(o - mediaan) for o in offsets), _MAX_SPREIDING_DAGEN)
        profielen[last.sleutel] = {
            "reeks": reeks, "offset": mediaan, "spreiding": spreiding, "omschrijving": last.omschrijving,
            "normaal": Decimal(str(statistics.median([b.bedrag for b in reeks]))).quantize(Decimal("0.01")),
        }
    return profielen


def zoek_ontbrekende_afschrijvingen(
    uitgaven_per_pand: dict[str, list[Payment]],
    vandaag: date,
    genegeerd_per_pand: dict[str, set[str]] | None = None,
) -> list[OntbrekendeAfschrijving]:
    genegeerd_per_pand = genegeerd_per_pand or {}
    profielen = {
        slug: _profielen(uitgaven, genegeerd_per_pand.get(slug, set()))
        for slug, uitgaven in uitgaven_per_pand.items()
    }
    resultaat = []
    for slug, per_last in profielen.items():
        for sleutel, prof in per_last.items():
            marge = MARGE_WERKDAGEN

            def _deadline(verwacht: date) -> date:
                return _plus_werkdagen(verwacht + timedelta(days=prof["spreiding"]), marge)

            # De meest recente cyclus waarvan de deadline al verstreken is.
            jaar, maand = vandaag.year, vandaag.month
            if vandaag.day > 15:  # eind-van-de-maand-offsets horen bij de volgende maand
                jaar, maand = (jaar + 1, 1) if maand == 12 else (jaar, maand + 1)
            for _ in range(3):
                verwacht = _verwacht_in_cyclus(jaar, maand, prof["offset"])
                if _deadline(verwacht) <= vandaag:
                    break
                jaar, maand = _vorige_maand(jaar, maand)
            else:
                continue

            # Alleen bewaken als de twee cycli daarvóór er allebei één hadden.
            vj, vm = _vorige_maand(jaar, maand)
            vvj, vvm = _vorige_maand(vj, vm)
            stabiel = all(
                _in_venster(prof["reeks"], v, _deadline(v))
                for v in (_verwacht_in_cyclus(vj, vm, prof["offset"]), _verwacht_in_cyclus(vvj, vvm, prof["offset"]))
            )
            if not stabiel:
                continue
            if _in_venster(prof["reeks"], verwacht, vandaag):
                continue  # gewoon afgeschreven

            elders = []
            for ander, ander_lasten in profielen.items():
                if ander == slug:
                    continue
                ander_uit = [b for b in uitgaven_per_pand[ander] if winst._tegenpartij_sleutel(b) == sleutel]
                eigen = ander_lasten.get(sleutel)
                for b in _in_venster(ander_uit, verwacht, vandaag):
                    if not _lijkt_op(b.bedrag, prof["normaal"]):
                        continue
                    # Bij de ander alleen verdacht als het niet gewoon diens eigen
                    # afschrijving is (ander bedrag, of meer dan één deze cyclus).
                    if eigen is None or not _lijkt_op(b.bedrag, eigen["normaal"]) or len(
                        _in_venster(ander_uit, verwacht, vandaag)) > 1:
                        elders.append(Elders(ander, b.datum, b.bedrag))
            resultaat.append(OntbrekendeAfschrijving(
                pand_slug=slug, sleutel=sleutel, omschrijving=prof["omschrijving"],
                normaal_bedrag=prof["normaal"], verwacht_op=verwacht, uiterlijk=_deadline(verwacht),
                maand=f"{jaar:04d}-{maand:02d}", elders=elders,
            ))
    return resultaat


# --------------------------------------------------------------------------
# Mail + dubbel-melding-administratie
# --------------------------------------------------------------------------

def _meldingen_pad(state_dir: str) -> Path:
    return Path(state_dir) / MELDINGEN_BESTAND


def _laad_meldingen(state_dir: str) -> dict:
    p = _meldingen_pad(state_dir)
    try:
        return json.loads(p.read_text()) if p.exists() else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _melding_sleutel(o: OntbrekendeAfschrijving) -> str:
    return f"{o.pand_slug}|{o.sleutel}|{o.maand}"


def _markeer_gemeld(state_dir: str, items: list[OntbrekendeAfschrijving]) -> None:
    data = _laad_meldingen(state_dir)
    nu = datetime.now().strftime("%d-%m-%Y %H:%M")
    for o in items:
        data[_melding_sleutel(o)] = nu
    p = _meldingen_pad(state_dir)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2))
    os.replace(tmp, p)


def _eur(bedrag: Decimal) -> str:
    return "€" + f"{bedrag:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def bouw_mail(pand, items: list[OntbrekendeAfschrijving], panden_op_slug: dict) -> tuple[str, str]:
    namen = ", ".join(o.omschrijving for o in items)
    onderwerp = f"Let op: afschrijving ontbreekt - {pand.naam} ({namen})"
    regels = [
        "Hoi,",
        "",
        f"Op de rekening van {pand.naam} ({pand.bunq_rekening_iban}) is deze maand een vaste "
        "afschrijving nog niet afgeschreven, terwijl die normaal rond deze tijd wel komt:",
        "",
    ]
    for o in items:
        regels.append(
            f"- {o.omschrijving}: normaal {_eur(o.normaal_bedrag)} rond {o.verwacht_op:%d-%m-%Y} - "
            "inmiddels nog steeds niets afgeschreven."
        )
        for e in o.elders:
            ander = panden_op_slug.get(e.pand_slug)
            regels.append(
                f"  Waarschijnlijk van de verkeerde rekening: op {e.datum:%d-%m-%Y} is {_eur(e.bedrag)} "
                f"naar dezelfde partij afgeschreven van de rekening van {ander.naam if ander else e.pand_slug}."
            )
    regels += [
        "",
        "Controleer in bunq of de automatische betaling/incasso op de juiste rekening staat, en "
        "verplaats hem zo nodig naar de rekening van dit pand.",
        "",
        "Is deze last definitief gestopt (bv. een opgezegd abonnement)? Dan kun je hem op de "
        "winstberekening-pagina van het pand negeren, dan komt deze melding niet meer.",
        "",
        "Groet,",
        "Steenhub",
    ]
    return onderwerp, "\n".join(regels)


def beheerder_ontvangers(config) -> list[str]:
    """Alleen de beheerder: EMAIL_BCC_BEHEERDER (valt terug op EMAIL_BCC), met de
    mailvoorkeuren toegepast (type 'afschrijvingen') en aangevuld met accounts
    met toegang tot álle panden - bewust níet de mede-eigenaren per pand."""
    from . import mail_voorkeuren

    basis = list(config.email_bcc_beheerder or config.email_bcc)
    users = mail_voorkeuren.laad_users(config.users_file)
    afgemeld = {
        g["email"].strip().lower() for g in users.values()
        if isinstance(g, dict) and g.get("email") and not mail_voorkeuren.wil_ontvangen(g, "afschrijvingen")
    }
    extra = [
        g["email"].strip() for g in users.values()
        if isinstance(g, dict) and g.get("email") and g.get("alle_panden") and not g.get("testaccount")
        and mail_voorkeuren.wil_ontvangen(g, "afschrijvingen")
    ]
    gezien, uit = set(), []
    for adres in basis + extra:
        k = adres.strip().lower()
        if k not in afgemeld and k not in gezien:
            gezien.add(k)
            uit.append(adres)
    return uit


def controleer_en_meld(config, panden, vandaag: date | None = None, verstuur: bool = True) -> list[OntbrekendeAfschrijving]:
    """Haalt de uitgaande betalingen van alle bunq-panden op, zoekt ontbrekende
    vaste afschrijvingen en mailt per pand één keer per maand. Geeft de nieuwe
    (nog niet eerder gemelde) bevindingen terug."""
    from . import state
    from . import bankkoppeling
    from .mailer import MailError, verstuur_email

    vandaag = vandaag or date.today()
    bunq_panden = [p for p in panden if bankkoppeling.leesbaar(config, p)]
    if len(bunq_panden) == 0:
        return []
    sinds = vandaag - timedelta(days=TERUGBLIK_DAGEN)
    uitgaven, genegeerd = {}, {}
    for p in bunq_panden:
        try:
            bunq = bankkoppeling.client(config, p)
            uitgaven[p.slug] = winst.corrigeer_verplaatste_betalingen(
                bunq.get_outgoing_payments(p, since=sinds), bunq.get_incoming_payments(p, since=sinds),
            )
        except Exception:  # noqa: BLE001 - één rekening die faalt stopt de rest niet
            logger.exception("[%s] Afschrijvingsbewaking: uitgaven ophalen mislukt.", p.slug)
            continue
        genegeerd[p.slug] = set(state.laad_genegeerde_lasten(p.slug, config.state_dir))

    gevonden = zoek_ontbrekende_afschrijvingen(uitgaven, vandaag, genegeerd)
    al_gemeld = _laad_meldingen(config.state_dir)
    nieuw = [o for o in gevonden if _melding_sleutel(o) not in al_gemeld]
    if not nieuw or not verstuur:
        return nieuw

    ontvangers = beheerder_ontvangers(config)
    if not ontvangers:
        logger.warning("Afschrijvingsbewaking: geen beheerder-adres (EMAIL_BCC_BEHEERDER/EMAIL_BCC) - niet gemaild.")
        return nieuw
    op_slug = {p.slug: p for p in panden}
    for slug in dict.fromkeys(o.pand_slug for o in nieuw):
        items = [o for o in nieuw if o.pand_slug == slug]
        onderwerp, tekst = bouw_mail(op_slug[slug], items, op_slug)
        try:
            verstuur_email(config, ontvangers[0], onderwerp, tekst, bcc=ontvangers[1:])
        except MailError:
            logger.exception("[%s] Afschrijvingsbewaking: mail versturen mislukt.", slug)
            continue
        _markeer_gemeld(config.state_dir, items)
        from . import push
        push.meld(config, "afschrijvingen", f"Afschrijving ontbreekt · {op_slug[slug].naam}",
                  ", ".join(o.omschrijving for o in items), f"/pand/{slug}/winst", pand_slug=slug,
                  alleen_alle_panden=True)
        logger.info("[%s] Afschrijvingsbewaking: melding gemaild (%s).", slug, ", ".join(o.omschrijving for o in items))
    return nieuw
