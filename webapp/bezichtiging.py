"""Bezichtigingen inplannen voor geselecteerde aanmelders (reacties op de
aanbodpagina): tijdsloten berekenen, en de bevestigingsmail (aanmelder, Engels)
en overzichtsmail (beheerders, Nederlands) opstellen. Bevestigde bezichtigingen
worden door SheetClient.add_bezichtiging() in het "Bezichtigingen"-tabblad
gelogd - hierdoor kan een latere ronde ("Bezichtigers toevoegen aan bestaande
lijst") een eerder geplande dag terugvinden en er verder op aansluiten
(zie groepeer_per_datum())."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta

from kamerverhuur_scanner.models import Pand
from kamerverhuur_scanner.utils import volledig_adres

_AANMELDER_VELDEN = ("kamer", "naam", "email", "telefoon", "bezichtiging", "videobel_nummer")
_AFSPRAAK_VELDEN = _AANMELDER_VELDEN + ("tijd_start", "tijd_eind")

# Mogelijke reacties van een aanmelder op de bevestigingsmail (groene/rode knop).
# Leeg = nog geen reactie (uitgenodigd). Afgezegde bezichtigingen blijven in de
# lijst staan, maar vallen uit het "actieve" overzicht (zie app.py:
# bezichtigingen_overzicht() en templates/bezichtigingen_overzicht.html).
REACTIE_BEVESTIGD = "bevestigd"
REACTIE_AFGEZEGD = "afgezegd"


class BezichtigingFout(ValueError):
    pass


def serialiseer_aanmelder(kamer: str, naam: str, email: str, telefoon: str, bezichtiging: str, videobel_nummer: str) -> str:
    """Codeert één aanmelder als waarde van een checkbox op de aanmeldingen-
    pagina - zo hoeft de rest van de flow niet terug de sheet in om deze
    gegevens opnieuw op te zoeken (dezelfde stijl als de bestaande "Contract
    maken"-link, die ook rauwe rijgegevens als URL-parameters meegeeft)."""
    return "|".join([kamer, naam, email, telefoon, bezichtiging, videobel_nummer])


def parse_aanmelder(ruw: str) -> dict:
    delen = ruw.split("|")
    if len(delen) != len(_AANMELDER_VELDEN):
        raise BezichtigingFout("Ongeldige aanmelder-gegevens - probeer opnieuw vanaf de aanmeldingenlijst.")
    return dict(zip(_AANMELDER_VELDEN, delen))


def serialiseer_afspraak(afspraak: dict) -> str:
    return "|".join(str(afspraak[veld]) for veld in _AFSPRAAK_VELDEN)


def parse_afspraak(ruw: str) -> dict:
    delen = ruw.split("|")
    if len(delen) != len(_AFSPRAAK_VELDEN):
        raise BezichtigingFout("Ongeldige afspraakgegevens - probeer opnieuw vanaf de aanmeldingenlijst.")
    return dict(zip(_AFSPRAAK_VELDEN, delen))


def bel_nummer(aanmelder: dict) -> str:
    """Het nummer dat gebeld moet worden: bij een video call het opgegeven
    video-bel-nummer (als dat is ingevuld), anders altijd het algemene
    telefoonnummer van de aanmelder."""
    if aanmelder["bezichtiging"] == "Video call" and aanmelder["videobel_nummer"]:
        return aanmelder["videobel_nummer"]
    return aanmelder["telefoon"]


def bereken_planning(aanmelders: list[dict], tijd_vanaf: time, duur_minuten: int) -> list[dict]:
    """Plant de aanmelders achter elkaar in, in de volgorde waarin ze zijn
    aangevinkt, elk `duur_minuten` lang vanaf tijd_vanaf. tijd_start/tijd_eind
    worden als "UU:MM"-string opgeslagen (i.p.v. een time-object), zodat ze
    zonder omwegen als hidden-veld door de rest van de flow heen kunnen."""
    basis = datetime.combine(date.today(), tijd_vanaf)
    afspraken = []
    for i, aanmelder in enumerate(aanmelders):
        start = basis + timedelta(minutes=i * duur_minuten)
        eind = start + timedelta(minutes=duur_minuten)
        afspraken.append({
            **aanmelder,
            "tijd_start": start.strftime("%H:%M"),
            "tijd_eind": eind.strftime("%H:%M"),
        })
    return afspraken


def vind_dubbele_emails(afspraken: list[dict], bestaande_emails: set[str]) -> set[str]:
    """Geeft de (genormaliseerde, lowercase) e-mailadressen terug waarvoor de
    beheerder gewaarschuwd moet worden vóór het versturen: adressen die
    vaker dan 1x voorkomen onder de aangevinkte aanmelders in dit voorstel,
    of die al eerder zijn uitgenodigd (staan in bestaande_emails, ongeacht
    op welke datum) - bv. iemand die het aanmeldformulier per ongeluk twee
    keer heeft ingevuld en zo ongemerkt twee keer wordt uitgenodigd."""
    tellingen: dict[str, int] = {}
    for afspraak in afspraken:
        email = (afspraak.get("email") or "").strip().lower()
        if email:
            tellingen[email] = tellingen.get(email, 0) + 1
    bestaand_genormaliseerd = {e.strip().lower() for e in bestaande_emails if e.strip()}
    return {email for email, aantal in tellingen.items() if aantal > 1 or email in bestaand_genormaliseerd}


def bouw_bevestigingsmail(
    pand: Pand, afspraak: dict, datum: date,
    bevestig_url: str | None = None, afzeg_url: str | None = None,
) -> dict[str, str | None]:
    """De (Engelstalige) bevestigingsmail naar de aanmelder zelf, met locatie,
    datum, tijdstip en manier van bezichtigen.

    Zijn `bevestig_url`/`afzeg_url` meegegeven, dan bevat de mail een duidelijke
    groene knop ("Yes, I'll be there") en rode knop ("No longer interested") -
    de HTML-variant onder "html", met in de platte tekst dezelfde twee links als
    terugval. Zo krijgt de verhuurder een betrouwbaar beeld van wie er echt komt:
    wie op de rode knop drukt, valt uit het actieve bezichtigingenoverzicht
    (zie app.py)."""
    adres = volledig_adres(pand)
    manier = (
        f"a video call - we will call you at {bel_nummer(afspraak)}"
        if afspraak["bezichtiging"] == "Video call"
        else f"an in-person viewing at {adres}"
    )
    onderwerp = f"Your viewing for {pand.naam}, {afspraak['kamer']}"
    tekst = (
        f"Dear {afspraak['naam']},\n\n"
        f"Your viewing for the room at {pand.naam} ({afspraak['kamer']}) has been scheduled:\n\n"
        f"Date: {datum.strftime('%d-%m-%Y')}\n"
        f"Time: {afspraak['tijd_start']} - {afspraak['tijd_eind']}\n"
        f"How: {manier}\n\n"
    )
    html = None
    if bevestig_url and afzeg_url:
        tekst += (
            "Please let us know whether you'll be there:\n\n"
            f"  YES, I confirm and will attend: {bevestig_url}\n"
            f"  NO, I'm no longer interested: {afzeg_url}\n\n"
            "(You can change your answer later by clicking the other link.)\n\n"
            "Kind regards,\nSteenhub"
        )
        html = _bevestigingsmail_html(pand, afspraak, datum, manier, bevestig_url, afzeg_url)
    else:
        tekst += (
            "If anything changes on your end, just let us know by replying to this email.\n\n"
            "Kind regards,\nSteenhub"
        )
    return {"onderwerp": onderwerp, "tekst": tekst, "html": html}


def _bevestigingsmail_html(
    pand: Pand, afspraak: dict, datum: date, manier: str, bevestig_url: str, afzeg_url: str,
) -> str:
    """HTML-variant van de bevestigingsmail met een groene bevestig- en een rode
    afzeg-knop. Bewust simpele, inline-gestylede opmaak (geen externe CSS/
    afbeeldingen) zodat het in zoveel mogelijk mailprogramma's goed oogt."""
    from markupsafe import escape

    naam = escape(afspraak["naam"])
    kamer = escape(afspraak["kamer"])
    pandnaam = escape(pand.naam)
    tijd = f"{escape(afspraak['tijd_start'])} - {escape(afspraak['tijd_eind'])}"
    datum_str = datum.strftime("%d-%m-%Y")
    manier_html = escape(manier)
    knop = (
        "display:inline-block;padding:14px 26px;margin:6px 0;border-radius:8px;"
        "font-weight:700;font-size:16px;text-decoration:none;color:#ffffff;"
    )
    return (
        '<div style="font-family:Arial,Helvetica,sans-serif;font-size:15px;color:#1a1a1a;'
        'max-width:520px;margin:0 auto;line-height:1.5">'
        f"<p>Dear {naam},</p>"
        f"<p>Your viewing for the room at <strong>{pandnaam}</strong> (<strong>{kamer}</strong>) "
        "has been scheduled:</p>"
        '<table style="border-collapse:collapse;margin:0 0 20px">'
        f'<tr><td style="padding:2px 10px 2px 0;color:#666">Date</td><td><strong>{datum_str}</strong></td></tr>'
        f'<tr><td style="padding:2px 10px 2px 0;color:#666">Time</td><td><strong>{tijd}</strong></td></tr>'
        f'<tr><td style="padding:2px 10px 2px 0;color:#666">How</td><td>{manier_html}</td></tr>'
        "</table>"
        '<p style="margin:0 0 10px;font-weight:700">Please let us know whether you\'ll be there:</p>'
        f'<p style="margin:0 0 6px"><a href="{bevestig_url}" '
        f'style="{knop}background:#1a9850">&#10003;&nbsp; Yes, I confirm and will attend</a></p>'
        f'<p style="margin:0 0 18px"><a href="{afzeg_url}" '
        f'style="{knop}background:#d73027">&#10007;&nbsp; No, I\'m no longer interested</a></p>'
        '<p style="color:#666;font-size:13px">You can change your answer later by clicking the '
        "other button. If anything else changes, just reply to this email.</p>"
        "<p>Kind regards,<br>Steenhub</p>"
        "</div>"
    )


def bouw_herinneringsmail(
    pand: Pand, afspraak: dict, datum: date, afzeg_url: str | None = None,
) -> dict[str, str | None]:
    """Korte, vriendelijke HERINNERING vlak vóór de bezichtiging naar de
    aanmelder. Dit is bewust GEEN nieuwe bevestigingsvraag (die is bij het
    inplannen al gesteld), maar een reminder met tijd/plaats en - als er een
    afzeg-token is - één duidelijke, laagdrempelige rode knop om alsnog af te
    zeggen als het toch niet lukt. Zo hoeft de verhuurder niet dubbel om
    bevestiging te vragen, terwijl afzeggen heel makkelijk blijft (minder
    no-shows, tijdslot komt vrij). Hergebruikt dezelfde afzeg-link/-token als de
    bevestigingsmail; wie afzegt zakt uit het actieve overzicht (zie app.py).

    Verwacht een "rijke" afspraak-dict (SheetClient.get_bezichtigingen_rijk):
    sleutels `naam`, `kamer`, `manier`, `bel_nummer`, `tijd_start`, `tijd_eind`."""
    adres = volledig_adres(pand)
    manier = (
        f"a video call - we'll call you at {afspraak['bel_nummer']}"
        if afspraak.get("manier") == "Video call"
        else f"an in-person viewing at {adres}"
    )
    wanneer = "today" if datum == date.today() else f"on {datum.strftime('%d-%m-%Y')}"
    onderwerp = f"Reminder: your viewing {wanneer} for {pand.naam}, {afspraak['kamer']}"
    tekst = (
        f"Dear {afspraak['naam']},\n\n"
        f"Just a quick reminder of your viewing {wanneer}:\n\n"
        f"Date: {datum.strftime('%d-%m-%Y')}\n"
        f"Time: {afspraak['tijd_start']} - {afspraak['tijd_eind']}\n"
        f"How: {manier}\n\n"
        "We're looking forward to seeing you!\n\n"
    )
    html = None
    if afzeg_url:
        tekst += (
            "Can't make it after all? No problem - please let us know so we can give "
            "the slot to someone else:\n\n"
            f"  CANCEL my viewing: {afzeg_url}\n\n"
            "(Still coming? Then you don't need to do anything.)\n\n"
            "Kind regards,\nSteenhub"
        )
        html = _herinneringsmail_html(pand, afspraak, datum, manier, wanneer, afzeg_url)
    else:
        tekst += (
            "Can't make it after all? Just reply to this email and we'll free up the slot.\n\n"
            "Kind regards,\nSteenhub"
        )
    return {"onderwerp": onderwerp, "tekst": tekst, "html": html}


def _herinneringsmail_html(
    pand: Pand, afspraak: dict, datum: date, manier: str, wanneer: str, afzeg_url: str,
) -> str:
    """HTML-variant van de herinneringsmail: tijd/plaats + één prominente rode
    "afzeggen"-knop (geen groene bevestigknop - we vragen bewust niet opnieuw om
    bevestiging). Simpele inline-opmaak, net als de bevestigingsmail."""
    from markupsafe import escape

    naam = escape(afspraak["naam"])
    kamer = escape(afspraak["kamer"])
    pandnaam = escape(pand.naam)
    tijd = f"{escape(afspraak['tijd_start'])} - {escape(afspraak['tijd_eind'])}"
    datum_str = datum.strftime("%d-%m-%Y")
    manier_html = escape(manier)
    wanneer_html = escape(wanneer)
    knop = (
        "display:inline-block;padding:14px 26px;margin:6px 0;border-radius:8px;"
        "font-weight:700;font-size:16px;text-decoration:none;color:#ffffff;"
    )
    return (
        '<div style="font-family:Arial,Helvetica,sans-serif;font-size:15px;color:#1a1a1a;'
        'max-width:520px;margin:0 auto;line-height:1.5">'
        f"<p>Dear {naam},</p>"
        f"<p>Just a quick reminder of your viewing <strong>{wanneer_html}</strong> for "
        f"the room at <strong>{pandnaam}</strong> (<strong>{kamer}</strong>):</p>"
        '<table style="border-collapse:collapse;margin:0 0 20px">'
        f'<tr><td style="padding:2px 10px 2px 0;color:#666">Date</td><td><strong>{datum_str}</strong></td></tr>'
        f'<tr><td style="padding:2px 10px 2px 0;color:#666">Time</td><td><strong>{tijd}</strong></td></tr>'
        f'<tr><td style="padding:2px 10px 2px 0;color:#666">How</td><td>{manier_html}</td></tr>'
        "</table>"
        "<p>We're looking forward to seeing you!</p>"
        '<p style="margin:18px 0 8px;color:#666">Can\'t make it after all? No problem - '
        "just let us know so we can give the slot to someone else:</p>"
        f'<p style="margin:0 0 18px"><a href="{afzeg_url}" '
        f'style="{knop}background:#d73027">&#10007;&nbsp; I can\'t make it - cancel my viewing</a></p>'
        '<p style="color:#666;font-size:13px">Still coming? Great - you don\'t need to do '
        "anything, just show up at the time above.</p>"
        "<p>Kind regards,<br>Steenhub</p>"
        "</div>"
    )


def _manier_rijk(pand: Pand, afspraak: dict) -> str:
    if afspraak.get("manier") == "Video call":
        return f"a video call - we'll call you at {afspraak.get('bel_nummer', '')}"
    return f"an in-person viewing at {volledig_adres(pand)}"


def bouw_bevestig_reminder(
    pand: Pand, afspraak: dict, datum: date, bevestig_url: str, afzeg_url: str,
) -> dict[str, str]:
    """Reminder voor wie nog niet op de bevestigingsmail reageerde: opnieuw de
    groene en rode knop (zelfde token), met de vraag even te laten weten of het
    lukt. Verwacht een rijke afspraak-dict (get_bezichtigingen_rijk)."""
    from markupsafe import escape

    manier = _manier_rijk(pand, afspraak)
    datum_str = datum.strftime("%d-%m-%Y")
    tijd = f"{afspraak['tijd_start']} - {afspraak['tijd_eind']}"
    onderwerp = f"Please confirm: your viewing on {datum_str} for {pand.naam}, {afspraak['kamer']}"
    tekst = (
        f"Dear {afspraak['naam']},\n\n"
        f"We haven't heard from you yet about your viewing for the room at {pand.naam} "
        f"({afspraak['kamer']}):\n\n"
        f"Date: {datum_str}\nTime: {tijd}\nHow: {manier}\n\n"
        "Could you please let us know whether you can make it? If we don't hear from you, "
        "we may give your slot to someone else.\n\n"
        f"  YES, I confirm and will attend: {bevestig_url}\n"
        f"  NO, I'm no longer interested: {afzeg_url}\n\n"
        "Kind regards,\nSteenhub"
    )
    knop = (
        "display:inline-block;padding:14px 26px;margin:6px 0;border-radius:8px;"
        "font-weight:700;font-size:16px;text-decoration:none;color:#ffffff;"
    )
    html = (
        '<div style="font-family:Arial,Helvetica,sans-serif;font-size:15px;color:#1a1a1a;'
        'max-width:520px;margin:0 auto;line-height:1.5">'
        f"<p>Dear {escape(afspraak['naam'])},</p>"
        "<p>We haven't heard from you yet about your viewing for the room at "
        f"<strong>{escape(pand.naam)}</strong> (<strong>{escape(afspraak['kamer'])}</strong>):</p>"
        '<table style="border-collapse:collapse;margin:0 0 20px">'
        f'<tr><td style="padding:2px 10px 2px 0;color:#666">Date</td><td><strong>{datum_str}</strong></td></tr>'
        f'<tr><td style="padding:2px 10px 2px 0;color:#666">Time</td><td><strong>{escape(tijd)}</strong></td></tr>'
        f'<tr><td style="padding:2px 10px 2px 0;color:#666">How</td><td>{escape(manier)}</td></tr>'
        "</table>"
        '<p style="margin:0 0 10px;font-weight:700">Can you make it? Please let us know with one click:</p>'
        f'<p style="margin:0 0 6px"><a href="{bevestig_url}" '
        f'style="{knop}background:#1a9850">&#10003;&nbsp; Yes, I confirm and will attend</a></p>'
        f'<p style="margin:0 0 18px"><a href="{afzeg_url}" '
        f'style="{knop}background:#d73027">&#10007;&nbsp; No, I\'m no longer interested</a></p>'
        '<p style="color:#666;font-size:13px">If we don\'t hear from you, we may give your slot '
        "to someone else.</p>"
        "<p>Kind regards,<br>Steenhub</p>"
        "</div>"
    )
    return {"onderwerp": onderwerp, "tekst": tekst, "html": html}


def bouw_afwijsmail(pand: Pand, afspraak: dict, datum: date) -> dict[str, str]:
    """Na geen reactie op de reminder: het tijdslot is vrijgegeven."""
    datum_str = datum.strftime("%d-%m-%Y")
    onderwerp = f"Your viewing on {datum_str} for {pand.naam} has been cancelled"
    tekst = (
        f"Dear {afspraak['naam']},\n\n"
        f"Since we didn't receive a confirmation from you, we have cancelled your viewing for "
        f"the room at {pand.naam} ({afspraak['kamer']}) on {datum_str} at "
        f"{afspraak['tijd_start']}, and given the slot to someone else.\n\n"
        "Thank you for your interest, and good luck with your search.\n\n"
        "Kind regards,\nSteenhub"
    )
    return {"onderwerp": onderwerp, "tekst": tekst}


def bouw_huurders_inlichten_mail(datum: date, tijd_vanaf: str, tijd_tot: str) -> dict[str, str]:
    """De (Engelstalige) mail naar de huidige huurders om ze op de hoogte te
    stellen van een ingeplande bezichtiging - ze hoeven zelf niets te doen,
    maar krijgen wel te horen dat er in de gemeenschappelijke ruimtes iemand
    rond kan lopen. Bedoeld als voorgevulde tekst voor "Mail het hele
    huishouden" (zie webapp/app.py: licht_huurders_in())."""
    onderwerp = f"Heads-up: room viewing on {datum.strftime('%d-%m-%Y')}"
    tekst = (
        "Hi all,\n\n"
        f"Just a heads-up: we have a room viewing scheduled on {datum.strftime('%d-%m-%Y')} "
        f"between {tijd_vanaf} and {tijd_tot}.\n\n"
        "You don't need to do anything for this - we won't come into your room, but please be "
        "aware that we (and the visitor(s)) may walk around in the shared/common areas "
        "(kitchen, hallway, etc.) during this time.\n\n"
        "Thanks,\nSteenhub"
    )
    return {"onderwerp": onderwerp, "tekst": tekst}


def _engels_opsomming(items: list[str]) -> str:
    """["A"] -> "A"; ["A","B"] -> "A and B"; ["A","B","C"] -> "A, B and C"."""
    items = [i for i in items if i]
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    return ", ".join(items[:-1]) + " and " + items[-1]


def bouw_bewoners_inlichten_mail(
    datum: date, tijd_vanaf: str, tijd_tot: str, aantal: int, vertrekkers: list[dict],
) -> dict[str, str]:
    """De (Engelstalige) mail naar de HUIDIGE bewoners van het huis: er zijn
    bezichtigingen voor de kamer(s) van de vertrekkende huurder(s). Noemt bewust
    de NAAM van de vertrekker(s) (+ vertrekdatum indien bekend) - niet het
    kamernummer - plus het tijdvak en het aantal bezichtigingen. Bedoeld als
    voorgevulde tekst voor "Mail het hele huishouden" (bewerkbaar vóór verzenden).

    `vertrekkers` is een lijst van {"naam": str, "vertrekdatum": str|None}, één
    per vertrekkende kamer, in volgorde. "today" alleen als `datum` echt vandaag
    is; anders de datum. Lukt het niet een naam te vinden (kamer staat leeg),
    dan valt de tekst terug op een neutrale formulering zonder naam."""
    vandaag = datum == date.today()
    wanneer = "today" if vandaag else f"on {datum.strftime('%d-%m-%Y')}"
    viewing_woord = "viewing" if aantal == 1 else "viewings"

    geldig = [v for v in vertrekkers if (v.get("naam") or "").strip()]

    def _schone_datum(v: dict) -> str | None:
        vd = (v.get("vertrekdatum") or "").strip()
        if vd and vd.lower() not in ("onbepaalde tijd", "onbepaald", "n.v.t.", "nvt"):
            return vd
        return None

    if geldig:
        namen_bezit = _engels_opsomming([f"{v['naam'].strip()}'s" for v in geldig])
        if len(geldig) == 1:
            naam = geldig[0]["naam"].strip()
            vd = _schone_datum(geldig[0])
            # Enkelvoud: datum netjes ná "will be moving out".
            intro = f"{naam} will be moving out (as of {vd})" if vd else f"{naam} will be moving out"
            hun_kamer = "their room"
            kamer_bezit = f"{namen_bezit} room"
        else:
            # Meervoud: datum (indien bekend) inline achter elke naam.
            delen = []
            for v in geldig:
                naam = v["naam"].strip()
                vd = _schone_datum(v)
                delen.append(f"{naam} (as of {vd})" if vd else naam)
            intro = f"{_engels_opsomming(delen)} will be moving out"
            hun_kamer = "their rooms"
            kamer_bezit = f"{namen_bezit} rooms"
        zin1 = (
            f"Just a quick heads-up: {intro}, so {wanneer} we have {aantal} {viewing_woord} "
            f"for {hun_kamer}, between {tijd_vanaf} and {tijd_tot}."
        )
    else:
        kamer_bezit = "the room in question"
        zin1 = (
            f"Just a quick heads-up: {wanneer} we have {aantal} {viewing_woord} for one of "
            f"the rooms, between {tijd_vanaf} and {tijd_tot}."
        )

    onderwerp = (
        "Heads-up: viewings in the house today" if vandaag
        else f"Heads-up: viewings in the house on {datum.strftime('%d-%m-%Y')}"
    )
    tekst = (
        "Hi all,\n\n"
        f"{zin1}\n\n"
        "There's nothing you need to do, and we won't come into your rooms. You're welcome "
        "to say hello if you're home, but no need to. We just wanted to let you know that "
        f"I'll be around between {tijd_vanaf} and {tijd_tot}, and that we and the visitor(s) "
        f"will be in the shared/common areas and {kamer_bezit} during that time.\n\n"
        "Thanks for your understanding!\nSteenhub"
    )
    return {"onderwerp": onderwerp, "tekst": tekst}


def groepeer_per_datum(rijen: list[list[str]]) -> dict[str, list[dict]]:
    """Groepeert de rauwe rijen uit SheetClient.get_bezichtigingen() per datum
    (ISO-notatie, "jjjj-mm-dd"), oplopend gesorteerd - zowel de datums
    onderling als de afspraken binnen elke datum (op tijd_start). Gebruikt om
    te bepalen welke bestaande lijsten er al zijn voor "Bezichtigers
    toevoegen aan bestaande lijst"."""
    per_datum: dict[str, list[dict]] = {}
    for row in rijen:
        datum, tijd_start, tijd_eind, kamer, naam, email, telefoon, manier, bel_nr, _bevestigd_op = row
        per_datum.setdefault(datum, []).append({
            "tijd_start": tijd_start, "tijd_eind": tijd_eind, "kamer": kamer, "naam": naam,
            "email": email, "telefoon": telefoon, "bezichtiging": manier, "bel_nummer": bel_nr,
        })
    for afspraken in per_datum.values():
        afspraken.sort(key=lambda a: a["tijd_start"])
    return dict(sorted(per_datum.items()))


def groepeer_actief_per_datum(rijke_rijen: list[dict]) -> dict[str, list[dict]]:
    """Als groepeer_per_datum(), maar op basis van de RIJKE rijen
    (SheetClient.get_bezichtigingen_rijk()) en ZONDER afgezegde bezichtigingen.
    Dit is de "actieve" lijst: wie zelf afzegde (rode knop) telt niet meer mee
    als iemand die komt kijken en z'n tijdslot is weer vrij. Gebruikt voor de
    beheerders-overzichtsmail, het inlichten van huurders én het aansluiten op
    een bestaande lijst. Output identiek aan groepeer_per_datum (zelfde sleutels,
    gesorteerd op datum en op tijd_start)."""
    per_datum: dict[str, list[dict]] = {}
    for b in rijke_rijen:
        if b.get("reactie") == REACTIE_AFGEZEGD:
            continue
        per_datum.setdefault(b["datum"], []).append({
            "tijd_start": b["tijd_start"], "tijd_eind": b["tijd_eind"], "kamer": b["kamer"],
            "naam": b["naam"], "email": b["email"], "telefoon": b["telefoon"],
            "bezichtiging": b["manier"], "bel_nummer": b["bel_nummer"],
        })
    for afspraken in per_datum.values():
        afspraken.sort(key=lambda a: a["tijd_start"])
    return dict(sorted(per_datum.items()))


def duur_minuten_van(afspraak: dict) -> int:
    start = datetime.strptime(afspraak["tijd_start"], "%H:%M")
    eind = datetime.strptime(afspraak["tijd_eind"], "%H:%M")
    return int((eind - start).total_seconds() // 60)


def bouw_overzichtsmail_beheerders(pand: Pand, afspraken: list[dict], datum: date) -> dict[str, str]:
    """Interne overzichtsmail naar alle beheerders met de volledige,
    actuele lijst ingeplande bezichtigingen voor deze datum (dus inclusief
    eerder al bevestigde bezichtigingen als dit een aanvulling is via
    "Bezichtigers toevoegen aan bestaande lijst") - Nederlands, puur intern.
    Verwacht dat `afspraak["bel_nummer"]` al gezet is (zowel verse afspraken
    als de rijen uit groepeer_per_datum() hebben dit al)."""
    onderwerp = f"Bezichtigingen ingepland - {pand.naam}, {datum.strftime('%d-%m-%Y')}"
    regels = []
    for a in afspraken:
        manier = "videobellen" if a["bezichtiging"] == "Video call" else "in persoon"
        regels.append(
            f"- {a['tijd_start']}-{a['tijd_eind']}: {a['naam']} (kamer {a['kamer']}), {manier}, "
            f"te bellen op {a['bel_nummer']}, {a['email']}"
        )
    tekst = (
        f"Er zijn bezichtigingen ingepland voor {pand.naam} op {datum.strftime('%d-%m-%Y')}:\n\n"
        + "\n".join(regels)
        + "\n\n- Steenhub (automatisch bericht)"
    )
    return {"onderwerp": onderwerp, "tekst": tekst}


# --- Na de bezichtiging: "wil je de kamer huren?" (groene/rode knop) ---

INTERESSE_JA = "ja"
INTERESSE_NEE = "nee"


def bouw_interessemail_concept(pand: Pand, datum: date) -> dict[str, str]:
    """Bewerkbaar concept (Engels) van de mail aan de bezichtigers van `datum`.
    {naam} en {kamer} worden per ontvanger ingevuld; de groene en rode knop komen
    er bij het versturen automatisch onder (zie interessemail_per_ontvanger)."""
    onderwerp = f"Would you like to rent the room at {pand.naam}?"
    tekst = (
        "Dear {naam},\n\n"
        f"Thank you for coming to the viewing of the room at {pand.naam} ({{kamer}}) "
        f"on {datum.strftime('%d-%m-%Y')}.\n\n"
        "Are you interested in renting this room? Please let us know with one of the buttons below. "
        "If you are, you can add any remarks, such as your preferred start date or a preference for a "
        "particular room. You will then directly receive an email to upload your documents, so we can "
        "prepare the draft rental agreement.\n\n"
        "Kind regards,\nSteenhub"
    )
    return {"onderwerp": onderwerp, "tekst": tekst}


def _vul_in(tekst: str, bez: dict) -> str:
    return tekst.replace("{naam}", bez.get("naam") or "there").replace("{kamer}", bez.get("kamer") or "")


def interessemail_per_ontvanger(onderwerp: str, tekst: str, bez: dict, ja_url: str, nee_url: str) -> dict[str, str]:
    """Maakt van het (bewerkte) concept de mail voor één bezichtiger: platte
    tekst met beide links als terugval, plus een HTML-variant met knoppen."""
    from markupsafe import escape

    ingevuld = _vul_in(tekst, bez)
    plat = (
        f"{ingevuld}\n\n"
        f"  YES, I would like to rent the room: {ja_url}\n"
        f"  NO, I'm no longer interested: {nee_url}\n"
    )
    alineas = "".join(
        f"<p>{str(escape(a)).replace(chr(10), '<br>')}</p>" for a in ingevuld.split("\n\n") if a.strip()
    )
    knop = (
        "display:inline-block;padding:14px 26px;margin:6px 0;border-radius:8px;"
        "font-weight:700;font-size:16px;text-decoration:none;color:#ffffff;"
    )
    html = (
        '<div style="font-family:Arial,Helvetica,sans-serif;font-size:15px;color:#1a1a1a;'
        'max-width:520px;margin:0 auto;line-height:1.5">'
        f"{alineas}"
        f'<p style="margin:14px 0 6px"><a href="{ja_url}" '
        f'style="{knop}background:#1a9850">&#10003;&nbsp; Yes, I would like to rent the room</a></p>'
        f'<p style="margin:0 0 18px"><a href="{nee_url}" '
        f'style="{knop}background:#d73027">&#10007;&nbsp; No, I\'m no longer interested</a></p>'
        "</div>"
    )
    return {"onderwerp": _vul_in(onderwerp, bez), "tekst": plat, "html": html}


def bouw_interesse_melding(pand: Pand, bez: dict) -> dict[str, str]:
    """Korte (NL) melding aan de beheerder: iemand wil huren, met de opmerking."""
    opm = bez.get("interesse_opmerking") or "(geen opmerking)"
    return {
        "onderwerp": f"{bez['naam']} wil huren - {pand.naam}, {bez['kamer']}",
        "tekst": (
            f"{bez['naam']} ({bez['email']}) heeft na de bezichtiging van {bez['datum']} doorgegeven de kamer "
            f"{bez['kamer']} in {pand.naam} te willen huren.\n\nOpmerking:\n{opm}\n\n"
            "Het documentverzoek is automatisch verstuurd. Zodra de documenten binnen zijn, "
            "staat het concept-huurcontract klaar om na te kijken en zelf te versturen."
        ),
    }
