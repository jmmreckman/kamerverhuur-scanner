"""Kleine gedeelde hulpfuncties."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

_AMSTERDAM = ZoneInfo("Europe/Amsterdam")


def is_bunq_iban(iban: str | None) -> bool:
    """True als dit IBAN een bunq-rekening is, en de betalingen er dus automatisch
    uitgelezen kunnen worden. Een Nederlands IBAN heeft op positie 5 t/m 8 de
    bankcode; bij bunq is dat 'BUNQ' (bv. NL12BUNQ2012345678). Rekeningen bij een
    andere bank (bv. 'RABO') kunnen niet via de bunq-API worden gelezen - dan moet de
    app de automatische betaalcontrole netjes overslaan i.p.v. een fout te geven.
    Leeg/onherkenbaar IBAN -> False (voor de zekerheid behandelen als 'niet uitleesbaar')."""
    genormaliseerd = (iban or "").replace(" ", "").upper()
    return len(genormaliseerd) >= 8 and genormaliseerd[4:8] == "BUNQ"


def nu_amsterdam() -> datetime:
    """Huidige tijd in de Nederlandse tijdzone (Europe/Amsterdam, dus mét
    zomer-/wintertijd). De server/container draait op UTC; zonder dit lopen alle
    getoonde tijdstippen 1-2 uur achter. Vereist tzdata (staat in requirements)."""
    return datetime.now(_AMSTERDAM)


def parse_bedrag(raw: str | None) -> Decimal:
    """Parseert een bedrag uit de sheet, van bunq, of rechtstreeks getypt in
    een formulier, naar een Decimal.

    Accepteert "650.00" (bunq), "650,00" of "€ 650,00" (Google Sheets, NL-
    notatie), en de in NL gangbare notatie voor een rond bedrag zonder centen,
    "650,-" (anders crasht het meteen zodra iemand een prijs zonder centen
    intypt in bv. het aanbod-/huurderformulier).
    """
    if raw is None:
        return Decimal("0")
    text = str(raw).strip().replace("€", "").replace(" ", "")
    if not text:
        return Decimal("0")
    if text.endswith(",-"):
        text = text[:-2] + ",00"
    if "," in text and "." in text:
        # NL notatie met duizendtal-punt: "1.234,56"
        text = text.replace(".", "").replace(",", ".")
    elif "," in text:
        text = text.replace(",", ".")
    try:
        return Decimal(text)
    except InvalidOperation as exc:
        raise ValueError(f"Kon bedrag '{raw}' niet interpreteren") from exc


def format_bedrag_nl(bedrag: Decimal) -> str:
    """Het omgekeerde van parse_bedrag(): een Decimal naar NL-notatie
    ("1234.56" -> "1.234,56"), zonder €-teken (roep dat er zelf voor als
    dat nodig is)."""
    return f"{bedrag:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def straatnaam(adres: str | None) -> str:
    """Alleen de straatnaam, zonder huisnummer: 'Burgemeester Baumannlaan 70b' ->
    'Burgemeester Baumannlaan'. Voor de openbare advertenties: het huisnummer krijgt
    een kandidaat pas in de bevestigingsmail van de bezichtiging."""
    woorden = []
    for w in (adres or "").split():
        if any(c.isdigit() for c in w):
            break
        woorden.append(w)
    return " ".join(woorden) or (adres or "")


def volledig_adres(pand) -> str:
    """'Straat 12, 3011 AB Rotterdam' (postcode/plaats alleen als ingevuld)."""
    rest = " ".join(x for x in (getattr(pand, "postcode", ""), getattr(pand, "plaats", "")) if x)
    return f"{pand.naam}, {rest}" if rest else pand.naam


def whatsapp_nummer(telefoon: str | None) -> str:
    """Telefoonnummer als internationaal nummer zonder + voor een wa.me-link
    ('06 12345678' -> '31612345678', '+44 7700 900123' -> '447700900123').
    Bij meerdere nummers telt het eerste; leeg als het geen bruikbaar nummer is."""
    import re

    eerste = re.split(r"[/(,;]| of ", telefoon or "")[0].strip()
    cijfers = re.sub(r"\D", "", eerste)
    if not cijfers:
        return ""
    if not eerste.startswith("+"):
        if cijfers.startswith("00"):
            cijfers = cijfers[2:]
        elif cijfers.startswith("0") and len(cijfers) == 10:
            cijfers = "31" + cijfers[1:]
        elif cijfers.startswith("6") and len(cijfers) == 9:
            cijfers = "31" + cijfers
    return cijfers if 10 <= len(cijfers) <= 15 else ""
