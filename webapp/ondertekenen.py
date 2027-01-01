"""Elektronisch laten ondertekenen van een gegenereerd huurcontract.

De huurder, de verhuurder(s) van het pand en (indien bekend) de borgsteller
krijgen elk een eigen unieke, niet te raden link om te tekenen (zie
webapp/app.py: /tekenen/<token>). Zodra iedereen getekend heeft, wordt
automatisch de definitieve ondertekende versie gemaakt (zie
contracts.genereer_getekend_contract()) en gemaild aan alle partijen.

Elke ondertekening legt een audit-trail vast: een met de muis/vinger/stylus
getekende handtekening (canvas op de ondertekenpagina), tijdstip, IP-adres,
user-agent en de expliciet getypte naam. Dit is een "gewone" elektronische
handtekening (SES onder de eIDAS-verordening) - voor een tijdelijk
kamerhuurcontract is dat in Nederland rechtsgeldig, mits goed gedocumenteerd
zoals hier.

De stand van zaken per contract (wie heeft al getekend) staat in een JSON-
bestand naast het contract zelf (STATE_DIR/gegenereerde_contracten/<pand>/
<bestandsnaam>.ondertekening.json) - inclusief de getekende handtekening
zelf, als base64-gecodeerde PNG. Een los indexbestand (STATE_DIR/
ondertekentokens.json) koppelt elke token aan het bijbehorende pand/contract,
zodat de publieke /tekenen/<token>-pagina die in één keer kan opzoeken zonder
alle panden te hoeven doorzoeken."""
from __future__ import annotations

import calendar
import html
import json
import secrets
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from kamerverhuur_scanner.models import Pand
from kamerverhuur_scanner.utils import format_bedrag_nl

from . import contracts
from .handtekening import handtekening_base64_uit_data_url  # noqa: F401 (her-export)
from .reminders import AFZENDER_NAAM

_ROLNAMEN_EN = {"huurder": "tenant", "verhuurder": "landlord", "borgsteller": "guarantor"}


def _ronde_pad(pand_slug: str, bestandsnaam: str, state_dir: str) -> Path:
    return contracts.output_dir(pand_slug, state_dir) / f"{Path(bestandsnaam).name}.ondertekening.json"


def _index_pad(state_dir: str) -> Path:
    return Path(state_dir) / "ondertekentokens.json"


def _lees_index(state_dir: str) -> dict:
    pad = _index_pad(state_dir)
    if not pad.is_file():
        return {}
    try:
        return json.loads(pad.read_text())
    except json.JSONDecodeError:
        return {}


def _schrijf_index(state_dir: str, index: dict) -> None:
    pad = _index_pad(state_dir)
    pad.parent.mkdir(parents=True, exist_ok=True)
    pad.write_text(json.dumps(index))


def lees_ondertekenronde(pand_slug: str, bestandsnaam: str, state_dir: str = ".") -> dict | None:
    """De stand van zaken van de ondertekenronde voor dit contract, of None
    als er (nog) geen verzoek tot tekenen is verstuurd."""
    pad = _ronde_pad(pand_slug, bestandsnaam, state_dir)
    if not pad.is_file():
        return None
    return json.loads(pad.read_text())


def _schrijf_ronde(pand_slug: str, bestandsnaam: str, state_dir: str, ronde: dict) -> None:
    pad = _ronde_pad(pand_slug, bestandsnaam, state_dir)
    pad.parent.mkdir(parents=True, exist_ok=True)
    pad.write_text(json.dumps(ronde))


def bereken_betaalverzoek(huurprijs: Decimal, borg: Decimal, ingangsdatum: date) -> dict:
    """Waarborgsom + de pro-rata huur vanaf de ingangsdatum t/m het einde van
    die kalendermaand (beide dagen meegerekend) - geeft de volledige
    opbouw terug (niet alleen het totaal), zodat het sommetje in de
    betaalverzoek-mail voorgerekend kan worden i.p.v. alleen het eindbedrag
    te tonen."""
    dagen_in_maand = calendar.monthrange(ingangsdatum.year, ingangsdatum.month)[1]
    laatste_dag = date(ingangsdatum.year, ingangsdatum.month, dagen_in_maand)
    dagen_resterend = (laatste_dag - ingangsdatum).days + 1
    pro_rata_huur = (huurprijs * dagen_resterend / dagen_in_maand).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return {
        "borg": borg, "pro_rata_huur": pro_rata_huur, "ingangsdatum": ingangsdatum,
        "laatste_dag_maand": laatste_dag, "dagen_resterend": dagen_resterend,
        "totaal": borg + pro_rata_huur,
    }


def _nieuwe_ondertekenaar(id_: str, rol: str, naam: str, email: str) -> dict:
    return {
        "id": id_, "rol": rol, "naam": naam, "email": email, "token": secrets.token_urlsafe(32),
        "ondertekend_op": None, "ip_adres": None, "user_agent": None, "getekende_naam": None,
        "handtekening_png_base64": None,
    }


def verhuurder_adressen(pand: Pand, verhuurder_emails: list[str]) -> list[tuple[int, tuple[str, str]]]:
    """(volgnummer, (naam, e-mail)) per verhuurder die een mailadres heeft. Een
    eigen adres bij de verhuurder (Panden beheren) gaat voor; anders het adres op
    dezelfde plek in verhuurder_emails (EMAIL_BCC + extra_bcc, oude koppeling)."""
    uit = []
    for i, verhuurder in enumerate(pand.verhuurders, start=1):
        email = (getattr(verhuurder, "email", "") or "").strip()
        if not email and i <= len(verhuurder_emails):
            email = verhuurder_emails[i - 1]
        if email:
            uit.append((i, (verhuurder.naam, email)))
    return uit


def verhuurders_zonder_adres(pand: Pand, verhuurder_emails: list[str]) -> list[str]:
    met = {i for i, _ in verhuurder_adressen(pand, verhuurder_emails)}
    return [v.naam for i, v in enumerate(pand.verhuurders, start=1) if i not in met]


def start_ondertekenronde(
    pand: Pand, pand_slug: str, bestandsnaam: str, metadata: dict,
    verhuurder_emails: list[str], state_dir: str = ".",
) -> dict:
    """Zet een nieuwe ondertekenronde op voor dit contract: de huurder, alle
    verhuurder(s) van het pand (gekoppeld op volgorde aan verhuurder_emails -
    dezelfde adressen als EMAIL_BCC + het pand-specifieke extra_bcc, zie
    webapp/app.py) en - als er een borgsteller met e-mailadres bekend is -
    ook de borgsteller, elk met een eigen unieke ondertekenlink.

    Idempotent: geeft de bestaande ronde terug als er al een loopt, zodat een
    dubbele klik geen nieuwe tokens/mails aanmaakt (wat de al verstuurde
    links zou laten samenvallen met een nieuwe, verwarrende ronde). Deze
    functie verstuurt zelf geen mail (dat gebeurt pas na bevestiging op het
    voorbeeldscherm, zie markeer_verzonden() hieronder) - alleen zo al
    aangemaakt zodat het voorbeeldscherm de echte ondertekenlinks kan tonen."""
    verhuurders = verhuurder_adressen(pand, verhuurder_emails)
    bestaand = lees_ondertekenronde(pand_slug, bestandsnaam, state_dir)
    if bestaand is not None:
        # Nog niet verstuurd en sindsdien een verhuurder(-adres) bijgekomen? Dan
        # die erbij zetten; bestaande tokens (en dus de al getoonde links) blijven.
        if not bestaand.get("verzonden_op"):
            bekend = {o["id"] for o in bestaand["ondertekenaars"]}
            nieuw = [_nieuwe_ondertekenaar(f"verhuurder-{i}", "verhuurder", naam, email)
                     for i, (naam, email) in verhuurders if f"verhuurder-{i}" not in bekend]
            if nieuw:
                bestaand["ondertekenaars"].extend(nieuw)
                _schrijf_ronde(pand_slug, bestandsnaam, state_dir, bestaand)
                _registreer_tokens(state_dir, pand_slug, bestandsnaam, nieuw)
        return bestaand

    ondertekenaars = [
        _nieuwe_ondertekenaar("huurder", "huurder", metadata.get("huurder_naam", ""), metadata.get("email", "")),
    ]
    for i, (naam, email) in verhuurders:
        ondertekenaars.append(_nieuwe_ondertekenaar(f"verhuurder-{i}", "verhuurder", naam, email))
    if metadata.get("borgsteller_naam") and metadata.get("borgsteller_email"):
        ondertekenaars.append(_nieuwe_ondertekenaar(
            "borgsteller", "borgsteller", metadata["borgsteller_naam"], metadata["borgsteller_email"]
        ))

    ronde = {
        "pand_slug": pand_slug, "bestandsnaam": bestandsnaam,
        "aangemaakt_op": datetime.now().isoformat(timespec="seconds"),
        "ondertekenaars": ondertekenaars, "verzonden_op": None,
        "afgerond_op": None, "getekend_bestandsnaam": None,
    }
    _schrijf_ronde(pand_slug, bestandsnaam, state_dir, ronde)

    _registreer_tokens(state_dir, pand_slug, bestandsnaam, ondertekenaars)
    return ronde


def _registreer_tokens(state_dir: str, pand_slug: str, bestandsnaam: str, ondertekenaars: list[dict]) -> None:
    """Zet de tokens in de index, zodat /tekenen/<token> ze terugvindt."""
    index = _lees_index(state_dir)
    for ondertekenaar in ondertekenaars:
        index[ondertekenaar["token"]] = {"pand_slug": pand_slug, "bestandsnaam": bestandsnaam}
    _schrijf_index(state_dir, index)


def zet_alleen_borg(pand_slug: str, bestandsnaam: str, alleen_borg: bool, state_dir: str = ".") -> dict:
    """Onthoudt of de huurder nu alleen de borg betaalt (de eerste huur pas
    vóór de ingangsdatum), zodat ook de herinnering daarover gaat."""
    ronde = lees_ondertekenronde(pand_slug, bestandsnaam, state_dir)
    ronde["alleen_borg"] = alleen_borg
    _schrijf_ronde(pand_slug, bestandsnaam, state_dir, ronde)
    return ronde


def markeer_verzonden(pand_slug: str, bestandsnaam: str, state_dir: str = ".") -> dict:
    """Markeert dat het ondertekenverzoek daadwerkelijk gemaild is (na
    bevestiging op het voorbeeldscherm) - onderscheidt een 'voorbereide maar
    nog niet verstuurde' ronde (bv. iemand die het voorbeeldscherm opende
    maar niet bevestigde) van een echt verstuurde, zodat de Contracten-
    pagina pas na het echte versturen naar de ondertekenstatus linkt."""
    ronde = lees_ondertekenronde(pand_slug, bestandsnaam, state_dir)
    ronde["verzonden_op"] = datetime.now().isoformat(timespec="seconds")
    _schrijf_ronde(pand_slug, bestandsnaam, state_dir, ronde)
    return ronde


def zoek_via_token(token: str, state_dir: str = ".") -> tuple[str, str, dict] | None:
    """Geeft (pand_slug, bestandsnaam, ondertekenaar) terug voor deze token,
    of None als de token onbekend is."""
    verwijzing = _lees_index(state_dir).get(token)
    if verwijzing is None:
        return None
    ronde = lees_ondertekenronde(verwijzing["pand_slug"], verwijzing["bestandsnaam"], state_dir)
    if ronde is None:
        return None
    for ondertekenaar in ronde["ondertekenaars"]:
        if ondertekenaar["token"] == token:
            return verwijzing["pand_slug"], verwijzing["bestandsnaam"], ondertekenaar
    return None


def markeer_ondertekend(
    pand_slug: str, bestandsnaam: str, ondertekenaar_id: str, state_dir: str,
    ip_adres: str, user_agent: str, getekende_naam: str, handtekening_png_base64: str | None = None,
) -> dict:
    """Legt de handtekening vast (getekende afbeelding, tijdstip, IP, user-
    agent, getypte naam) en geeft de bijgewerkte ronde terug. Idempotent: is
    deze ondertekenaar al gemarkeerd als getekend, dan blijft de eerste
    registratie staan."""
    ronde = lees_ondertekenronde(pand_slug, bestandsnaam, state_dir)
    if ronde is None:
        raise ValueError(f"Geen ondertekenronde gevonden voor '{bestandsnaam}'.")
    for ondertekenaar in ronde["ondertekenaars"]:
        if ondertekenaar["id"] == ondertekenaar_id and ondertekenaar["ondertekend_op"] is None:
            ondertekenaar["ondertekend_op"] = datetime.now().isoformat(timespec="seconds")
            ondertekenaar["ip_adres"] = ip_adres
            ondertekenaar["user_agent"] = user_agent
            ondertekenaar["getekende_naam"] = getekende_naam
            ondertekenaar["handtekening_png_base64"] = handtekening_png_base64
            break
    _schrijf_ronde(pand_slug, bestandsnaam, state_dir, ronde)
    return ronde


def alles_getekend(ronde: dict) -> bool:
    return all(o["ondertekend_op"] for o in ronde["ondertekenaars"])


def markeer_afgerond(pand_slug: str, bestandsnaam: str, state_dir: str, getekend_bestandsnaam: str) -> dict:
    ronde = lees_ondertekenronde(pand_slug, bestandsnaam, state_dir)
    ronde["afgerond_op"] = datetime.now().isoformat(timespec="seconds")
    ronde["getekend_bestandsnaam"] = getekend_bestandsnaam
    _schrijf_ronde(pand_slug, bestandsnaam, state_dir, ronde)
    return ronde


def bouw_handtekeningen_html(ronde: dict) -> str:
    """Het handtekeningenblok voor het definitieve, ondertekende contract:
    per ondertekenaar de getekende handtekening (afbeelding, indien gezet),
    naam, rol, moment en IP-adres. Alle waarden komen (indirect) van publiek
    toegankelijke formuliervelden, dus expliciet ge-escaped - dit wordt
    rechtstreeks in de contract-HTML geplakt, niet via Jinja2 gerenderd. De
    handtekening zelf staat al gevalideerd als kale base64-payload in de
    ronde (zie handtekening_base64_uit_data_url() hierboven), dus die hoeft
    niet nogmaals ge-escaped te worden."""
    rijen = []
    for o in ronde["ondertekenaars"]:
        rol_tekst = _ROLNAMEN_EN.get(o["rol"], o["rol"])
        naam = html.escape(o["getekende_naam"] or o["naam"])
        try:
            moment = datetime.fromisoformat(o["ondertekend_op"]).strftime("%d-%m-%Y %H:%M")
        except (TypeError, ValueError):
            moment = ""
        ip_adres = html.escape(o["ip_adres"] or "")
        handtekening_html = ""
        if o.get("handtekening_png_base64"):
            handtekening_html = (
                '<img src="data:image/png;base64,' + o["handtekening_png_base64"] + '" alt="signature" '
                'style="max-height:70px; max-width:280px; display:block; margin-bottom:0.3rem;">'
            )
        rijen.append(
            "<tr><td>"
            f"{handtekening_html}"
            f"<strong>{naam}</strong> ({rol_tekst})<br>"
            f"Electronically signed on {moment}, IP address {ip_adres}"
            "</td></tr>"
        )
    return '<table class="handtekeningen">' + "".join(rijen) + "</table>"


def _huur_regel(betaalverzoek: dict) -> str:
    """'Rent' bij een hele maand, anders 'Pro-rated rent'."""
    heel = betaalverzoek["ingangsdatum"].day == 1
    return "Rent" if heel else "Pro-rated rent"


def _afronding(pand: Pand) -> str:
    if pand.heeft_bold_slot:
        return ("we will send you the fully signed agreement, and your digital key (Bold) will be "
                "activated. It becomes valid from the start date of your rental agreement")
    return "we will send you the fully signed agreement"


def _betaalgegevens(pand: Pand) -> str:
    return (f"   To be paid to:\n"
            f"   IBAN: {pand.bunq_rekening_iban}\n"
            f"   Account holder: {pand.rekeninghouder_naam or pand.naam}")


def bouw_betaal_en_tekenmail(
    pand: Pand, metadata: dict, teken_url: str, betaalverzoek: dict, alleen_borg: bool = False,
) -> dict[str, str]:
    """Mail naar de huurder: het betaalverzoek plus de link om het contract
    elektronisch te tekenen. Normaal borg + (pro rata) huur van de eerste maand
    (zie bereken_betaalverzoek()); met `alleen_borg` nu alleen de borg, en de
    eerste huur pas vóór de ingangsdatum."""
    naam = metadata.get("huurder_naam") or "there"
    kamer = metadata.get("kamer", "")
    wie_nog = "the landlord(s)" + (" and guarantor" if metadata.get("borgsteller_naam") else "")
    ingangsdatum = betaalverzoek["ingangsdatum"].strftime("%d-%m-%Y")
    laatste_dag = betaalverzoek["laatste_dag_maand"].strftime("%d-%m-%Y")
    if alleen_borg:
        onderwerp = f"Signature & deposit request: {pand.naam}, {kamer}".strip()
        betaling = (
            f"1) Payment of the security deposit of EUR {format_bedrag_nl(betaalverzoek['borg'])}.\n\n"
            f"{_betaalgegevens(pand)}\n\n"
        )
        huur_later = (
            f"You do not need to pay any rent yet. The first rent of EUR "
            f"{format_bedrag_nl(betaalverzoek['pro_rata_huur'])} ({ingangsdatum} to {laatste_dag}) is due before "
            f"{ingangsdatum}. After that, the rent is paid monthly before the 1st of each month, as set out in "
            f"the rental agreement.\n\n"
        )
        wat_ontvangen = "the deposit has"
    else:
        onderwerp = f"Signature & payment request: {pand.naam}, {kamer}".strip()
        betaling = (
            f"1) Payment of EUR {format_bedrag_nl(betaalverzoek['totaal'])} in total, made up of:\n"
            f"   Security deposit: EUR {format_bedrag_nl(betaalverzoek['borg'])}\n"
            f"   {_huur_regel(betaalverzoek)} from {ingangsdatum} to {laatste_dag} "
            f"({betaalverzoek['dagen_resterend']} days): EUR {format_bedrag_nl(betaalverzoek['pro_rata_huur'])}\n\n"
            f"{_betaalgegevens(pand)}\n\n"
        )
        huur_later = ""
        wat_ontvangen = "the payment has"
    tekst = (
        f"Dear {naam},\n\n"
        f"Thank you for confirming the draft rental agreement for the room at {pand.naam} ({kamer}). "
        f"Two things are needed to finalize it:\n\n"
        f"{betaling}"
        f"2) Signing the rental agreement electronically via this link:\n"
        f"   {teken_url}\n\n"
        f"{huur_later}"
        f"Once {wat_ontvangen} been received and everyone has signed ({wie_nog} still need to sign "
        f"as well), {_afronding(pand)}.\n\n"
        f"Kind regards,\n{AFZENDER_NAAM}"
    )
    return {"onderwerp": onderwerp, "tekst": tekst}


def bouw_tekenmail_overig(rol: str, naam: str, pand: Pand, metadata: dict, teken_url: str) -> dict[str, str]:
    """Mail naar de verhuurder(s) of de borgsteller: verzoek om het contract
    elektronisch te tekenen."""
    kamer = metadata.get("kamer", "")
    huurder_naam = metadata.get("huurder_naam", "")
    onderwerp = f"Signature request: {pand.naam}, {kamer}".strip()
    rol_tekst = _ROLNAMEN_EN.get(rol, rol)
    tekst = (
        f"Dear {naam},\n\n"
        f"Please sign the rental agreement for the room at {pand.naam} ({kamer}, tenant: {huurder_naam}) "
        f"in your role as {rol_tekst}, via this link:\n\n"
        f"{teken_url}\n\n"
        f"Kind regards,\n{AFZENDER_NAAM}"
    )
    return {"onderwerp": onderwerp, "tekst": tekst}


def bouw_huurder_herinnering(
    pand: Pand, metadata: dict, teken_url: str, betaalverzoek: dict,
    onderteken_herinnering: bool, betaal_herinnering: bool, alleen_borg: bool = False,
) -> dict[str, str]:
    """Mail naar de huurder bij het opnieuw versturen van het ondertekenverzoek
    (zie webapp/app.py: contract_tekenverzoek_opnieuw): per aangevinkte
    checkbox wordt dat onderdeel als herinnering ('nog niet ontvangen')
    geformuleerd, en anders als bevestiging ('al ontvangen'). Met `alleen_borg`
    (zo gekozen bij het tekenverzoek) gaat de betaling alleen over de borg."""
    naam = metadata.get("huurder_naam") or "there"
    kamer = metadata.get("kamer", "")
    if onderteken_herinnering and betaal_herinnering:
        onderwerp = f"Reminder: signature & {'deposit' if alleen_borg else 'payment'}: {pand.naam}, {kamer}".strip()
    elif onderteken_herinnering:
        onderwerp = f"Reminder: signature required: {pand.naam}, {kamer}".strip()
    else:
        onderwerp = f"Reminder: {'deposit' if alleen_borg else 'payment'} required: {pand.naam}, {kamer}".strip()

    ingangsdatum = betaalverzoek["ingangsdatum"].strftime("%d-%m-%Y")
    laatste_dag = betaalverzoek["laatste_dag_maand"].strftime("%d-%m-%Y")
    bedrag = betaalverzoek["borg"] if alleen_borg else betaalverzoek["totaal"]
    if betaal_herinnering and alleen_borg:
        betaal_tekst = (
            f"We have not yet received your security deposit of EUR {format_bedrag_nl(bedrag)}.\n\n"
            f"   Please transfer this to:\n"
            f"   IBAN: {pand.bunq_rekening_iban}\n"
            f"   Account holder: {pand.rekeninghouder_naam or pand.naam}"
        )
    elif betaal_herinnering:
        betaal_tekst = (
            f"We have not yet received your payment of EUR {format_bedrag_nl(bedrag)} in total, "
            f"made up of:\n"
            f"   Security deposit: EUR {format_bedrag_nl(betaalverzoek['borg'])}\n"
            f"   {_huur_regel(betaalverzoek)} from {ingangsdatum} to {laatste_dag} "
            f"({betaalverzoek['dagen_resterend']} days): EUR {format_bedrag_nl(betaalverzoek['pro_rata_huur'])}\n\n"
            f"   Please transfer this to:\n"
            f"   IBAN: {pand.bunq_rekening_iban}\n"
            f"   Account holder: {pand.rekeninghouder_naam or pand.naam}"
        )
    elif alleen_borg:
        betaal_tekst = f"We have received your security deposit of EUR {format_bedrag_nl(bedrag)}, thank you."
    else:
        betaal_tekst = f"We have received your payment of EUR {format_bedrag_nl(bedrag)} in total, thank you."

    if onderteken_herinnering:
        teken_tekst = (
            "We have not yet received your signature on the rental agreement. Please sign it "
            f"electronically via this link:\n   {teken_url}"
        )
    else:
        teken_tekst = "You have already signed the rental agreement, thank you."

    wie_nog = "the landlord(s)" + (" and guarantor" if metadata.get("borgsteller_naam") else "")
    huur_later = (
        f"The first rent of EUR {format_bedrag_nl(betaalverzoek['pro_rata_huur'])} ({ingangsdatum} to "
        f"{laatste_dag}) is due before {ingangsdatum}.\n\n" if alleen_borg else ""
    )
    tekst = (
        f"Dear {naam},\n\n"
        f"This is a follow up regarding the room at {pand.naam} ({kamer}).\n\n"
        f"1) {'Deposit' if alleen_borg else 'Payment'}:\n   {betaal_tekst}\n\n"
        f"2) Signature:\n   {teken_tekst}\n\n"
        f"{huur_later}"
        f"Once the {'deposit' if alleen_borg else 'payment'} has been received and everyone has signed "
        f"({wie_nog} still need to sign as well), {_afronding(pand)}.\n\n"
        f"Kind regards,\n{AFZENDER_NAAM}"
    )
    return {"onderwerp": onderwerp, "tekst": tekst}


def bouw_tekenmail_overig_herinnering(rol: str, naam: str, pand: Pand, metadata: dict, teken_url: str) -> dict[str, str]:
    """Herinneringsmail naar de verhuurder(s) of borgsteller bij het opnieuw
    versturen: alleen het tekenverzoek is voor hen relevant (zij betalen
    niets), dus geen bevestiging/herinnering-onderscheid zoals bij de
    huurder - altijd een herinnering om te tekenen."""
    kamer = metadata.get("kamer", "")
    huurder_naam = metadata.get("huurder_naam", "")
    onderwerp = f"Reminder: signature request: {pand.naam}, {kamer}".strip()
    rol_tekst = _ROLNAMEN_EN.get(rol, rol)
    tekst = (
        f"Dear {naam},\n\n"
        f"This is a reminder that we have not yet received your signature on the rental agreement for "
        f"the room at {pand.naam} ({kamer}, tenant: {huurder_naam}), in your role as {rol_tekst}. Please sign "
        f"it via this link:\n\n"
        f"{teken_url}\n\n"
        f"Kind regards,\n{AFZENDER_NAAM}"
    )
    return {"onderwerp": onderwerp, "tekst": tekst}


def bouw_getekend_contract_mail(
    pand: Pand, metadata: dict, rol: str, naam: str, documenten_url: str | None = None,
) -> dict[str, str]:
    """Mail met het volledig ondertekende contract als bijlage, verstuurd
    naar elke partij zodra iedereen getekend heeft - met een eigen aanhef en
    passende inhoud per rol (huurder/borgsteller/verhuurder), i.p.v. dezelfde
    mail met de naam van de huurder als aanhef naar iedereen."""
    kamer = metadata.get("kamer", "")
    huurder_naam = metadata.get("huurder_naam") or ""

    if rol == "verhuurder":
        onderwerp = f"Getekend huurcontract: {pand.naam}, {kamer}".strip()
        drive_regel = (
            f"\n\nJe kunt het ook terugvinden onder Documenten op de website:\n{documenten_url}"
            if documenten_url else ""
        )
        tekst = (
            f"Beste {naam},\n\n"
            f"Bijgevoegd het volledig ondertekende huurcontract voor {pand.naam} ({kamer}) "
            f"(huurder: {huurder_naam}). Alle partijen hebben nu getekend."
            f"{drive_regel}\n\n"
            f"Met vriendelijke groet,\n{AFZENDER_NAAM}"
        )
        return {"onderwerp": onderwerp, "tekst": tekst}

    onderwerp = f"Signed rental agreement: {pand.naam}, {kamer}".strip()
    if rol == "borgsteller":
        tekst = (
            f"Dear {naam or 'there'},\n\n"
            f"Please find attached the fully signed rental agreement for the room at {pand.naam} ({kamer}) "
            f"(tenant: {huurder_naam}). All parties have now signed. This is for your own records as "
            f"guarantor.\n\n"
            f"Kind regards,\n{AFZENDER_NAAM}"
        )
        return {"onderwerp": onderwerp, "tekst": tekst}

    tekst = (
        f"Dear {naam or 'there'},\n\n"
        f"Please find attached the fully signed rental agreement for the room at {pand.naam} ({kamer}). "
        f"All parties have now signed.\n\n"
        f"You will need this document to register (inschrijven) at this address with the municipality "
        f"(gemeente).\n\n"
        f"Kind regards,\n{AFZENDER_NAAM}"
    )
    return {"onderwerp": onderwerp, "tekst": tekst}
