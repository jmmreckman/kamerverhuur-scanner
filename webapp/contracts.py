"""Genereert een concept-huurcontract (HTML, met een echte PDF-export via
xhtml2pdf) op basis van het sjabloon in contract_templates/. Elk pand heeft
zijn eigen submap onder gegenereerde_contracten/, die - net als de aangepaste
sjabloontekst - onder STATE_DIR staat (dus /app/data in productie, gekoppeld
aan een volume in docker-compose.yml) zodat gegenereerde contracten een
herbuild/redeploy overleven in plaats van te verdwijnen zodra de container
opnieuw wordt opgebouwd.

De artikelen (het middenstuk van het contract, tussen de ARTIKELEN:START/
ARTIKELEN:EINDE-markeringen in contract_templates/) zijn via de site zelf aan
te passen ("Contractsjabloon aanpassen", zie lees_artikelen()/
schrijf_artikelen() hieronder) in een simpel tekstverwerker-scherm (geen HTML/
CSS-code te zien) - de aangepaste versie wordt in STATE_DIR opgeslagen
(overleeft dus een herbuild/redeploy) en overschrijft dan de meegeleverde
standaardartikelen. De vaste opmaak eromheen (CSS, kop met partijengegevens,
handtekeningenblok) blijft ongewijzigd en is niet via de site te bewerken -
het handtekeningenblok (tussen HANDTEKENINGEN:START/EINDE) wordt door
webapp/ondertekenen.py automatisch ingevuld zodra een contract elektronisch
volledig ondertekend is (zie genereer_getekend_contract() hieronder).

BELANGRIJK: het meegeleverde sjabloon is gebaseerd op een echt gebruikt
huurcontract, maar is geen juridisch gecontroleerde huurovereenkomst op zich.
Laat de inhoud van contract_templates/huurovereenkomst_voorbeeld.html
controleren (bijv. door een jurist of tegen de Rijksoverheid-
modelhuurovereenkomst) voordat je een gegenereerd contract laat ondertekenen.
"""
from __future__ import annotations

import json
import os
import re
from datetime import date, datetime
from io import BytesIO
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, TemplateSyntaxError, select_autoescape
from werkzeug.datastructures import ImmutableMultiDict
from xhtml2pdf import pisa

from kamerverhuur_scanner.kamer_hernoemen import oude_namen
from kamerverhuur_scanner.models import Pand

from .reminders import AFZENDER_NAAM

TEMPLATE_DIR = Path(__file__).resolve().parent.parent / "contract_templates"
STANDAARD_SJABLOON_NAAM = "huurovereenkomst_voorbeeld.html"

_env = Environment(loader=FileSystemLoader(str(TEMPLATE_DIR)), autoescape=select_autoescape())

# Namen van de variabelen die in het sjabloon gebruikt kunnen worden (zie
# _bouw_context() hieronder) - getoond op het "Contractsjabloon aanpassen"-
# scherm zodat een beheerder weet welke velden beschikbaar zijn.
SJABLOON_VARIABELEN = [
    "pand", "kamer", "kamer_omschrijving", "huurder_naam", "geboortedatum",
    "geboorteplaats", "studentnummer", "studierichting", "borgsteller_naam",
    "borgsteller_relatie", "kale_huurprijs", "servicekosten", "huurprijs",
    "borg", "aantal_bewoners", "ingangsdatum", "einddatum", "bijzonderheden",
    "gegenereerd_op", "pdf_url",
]


_ARTIKELEN_START = "<!-- ARTIKELEN:START -->"
_ARTIKELEN_EINDE = "<!-- ARTIKELEN:EINDE -->"

_HANDTEKENINGEN_START = "<!-- HANDTEKENINGEN:START -->"
_HANDTEKENINGEN_EINDE = "<!-- HANDTEKENINGEN:EINDE -->"

# Achtervoegsel van de bestandsnaam van een volledig ondertekend contract
# (zie genereer_getekend_contract() en webapp/ondertekenen.py) - zo is op de
# Contracten-pagina in één oogopslag te zien of het om het concept of de
# definitieve, ondertekende versie gaat.
GETEKEND_ACHTERVOEGSEL = "-getekend"


class SjabloonFout(RuntimeError):
    """Het opgegeven sjabloon is geen geldige Jinja2-template (bv. een niet-
    gesloten {% if %} of een tikfout in een {{ variabele }})."""


def _sjabloon_override_pad(state_dir: str) -> Path:
    return Path(state_dir) / "contract_sjabloon.html"


def lees_standaard_sjabloon() -> str:
    """De volledige meegeleverde standaardtekst (contract_templates/),
    inclusief de vaste opmaak (CSS, partijentabel, handtekeningenblok) - dit
    is wat er daadwerkelijk gerenderd wordt, niet wat een beheerder op het
    bewerkscherm te zien krijgt (zie lees_standaard_artikelen())."""
    return (TEMPLATE_DIR / STANDAARD_SJABLOON_NAAM).read_text()


def _split_sjabloon(html: str) -> tuple[str, str, str]:
    """Splitst de volledige sjabloontekst in (vaste kop-/partijen-HTML, de
    bewerkbare artikelen, vaste handtekeningen-HTML) aan de hand van de
    ARTIKELEN:START/EINDE-markeringen in het standaardsjabloon."""
    voor, _, rest = html.partition(_ARTIKELEN_START)
    artikelen, _, na = rest.partition(_ARTIKELEN_EINDE)
    return voor, artikelen.strip("\n"), na


def lees_standaard_artikelen() -> str:
    """Alleen de bewerkbare artikelen (Artikel 1 t/m de aanvullende
    afspraken) uit de meegeleverde standaardtekst - dit is wat een beheerder
    ziet en bewerkt op het "Contractsjabloon aanpassen"-scherm."""
    _voor, artikelen, _na = _split_sjabloon(lees_standaard_sjabloon())
    return artikelen


def lees_artikelen(state_dir: str) -> str:
    """De artikelen die daadwerkelijk gebruikt worden om een contract te
    genereren: de aangepaste versie als die bestaat, anders de standaard.
    Een override die (nog) een heel document is - van vóór dit scherm een
    tekstverwerker-editor voor alleen de artikelen werd - wordt genegeerd,
    zodat die niet dubbel in de opmaak terechtkomt."""
    override = _sjabloon_override_pad(state_dir)
    if override.is_file():
        inhoud = override.read_text()
        if "<!doctype" not in inhoud.lower():
            return inhoud
    return lees_standaard_artikelen()


def heeft_aangepast_sjabloon(state_dir: str) -> bool:
    return _sjabloon_override_pad(state_dir).is_file()


# Meegeplakte opmaak die het contractlettertype zou overschrijven: inline
# style=/class= (font-family, font-size, kleur, ...) en <span>/<font>-
# verpakkingen die tekstverwerkers (Word/Google Docs) om geplakte tekst zetten.
# De tag-structuur zelf blijft staan, dus koppen (<h2>/<h3>) blijven groter via
# de vaste contract-opmaak en vet/cursief blijft behouden.
_PLAK_STYLE_ATTR_RE = re.compile(r"""\s+(?:style|class)\s*=\s*("[^"]*"|'[^']*'|[^\s>]+)""", re.IGNORECASE)
_PLAK_SPAN_FONT_RE = re.compile(r"</?(?:span|font)\b[^>]*>", re.IGNORECASE)
# Word/Docs plakken soms een compleet <style>-blok, <meta>-tags of HTML-
# commentaar mee - dat hoort niet in de artikelen thuis.
_PLAK_ROMMEL_RE = re.compile(r"<style\b[^>]*>.*?</style>|<meta\b[^>]*>|<!--.*?-->", re.IGNORECASE | re.DOTALL)
# Alle kop-niveaus (h1 t/m h6) worden één niveau (h2), zodat elke artikeltitel
# even groot is - een meegeplakte <h1> zou anders groter blijven dan de rest.
_PLAK_KOP_OPEN_RE = re.compile(r"<h[1-6]\b[^>]*>", re.IGNORECASE)
_PLAK_KOP_DICHT_RE = re.compile(r"</h[1-6]\s*>", re.IGNORECASE)


def _ontnest_koppen(artikelen_html: str) -> str:
    """Herstelt een kop die een hele alinea (of heel artikel) heeft 'opgeslokt' -
    bv. na plakken vanuit Word/Claude, waar de titel én de body-tekst allemaal
    binnen één <h2>...</h2> terechtkomen (dan rendert álles kopgroot). Als een
    <h2> begint met een <p>, wordt die eerste alinea de titel en komt de rest
    (de body-alinea's) er als gewone alinea's ná - de kop omvat dan weer alleen
    de titelregel."""
    def _fix(match: "re.Match[str]") -> str:
        inner = match.group(1)
        eerste_alinea = re.match(r"\s*<p\b[^>]*>(.*?)</p>(.*)$", inner, re.IGNORECASE | re.DOTALL)
        if not eerste_alinea:
            return match.group(0)  # gewone kop (titel staat niet in een <p>) - ongemoeid laten
        titel = eerste_alinea.group(1).strip()
        rest = eerste_alinea.group(2)
        return f"<h2>{titel}</h2>{rest}"

    return re.sub(r"<h2>(.*?)</h2>", _fix, artikelen_html, flags=re.IGNORECASE | re.DOTALL)


def schoon_artikelen(artikelen_html: str) -> str:
    """Verwijdert meegeplakte opmaak (inline lettertype/-grootte/kleur en
    <span>/<font>-verpakkingen), trekt alle koppen naar één niveau (<h2>), en
    haalt body-tekst die per ongeluk binnen een kop is beland er weer uit (zie
    _ontnest_koppen). Zo rendert alle tekst na opslaan in hetzelfde contract-
    lettertype én is elke artikeltitel even groot (koppen blijven wél groter dan
    de gewone tekst, gestuurd door de vaste contract-opmaak). Jinja-plekhouders
    ({{ ... }} / {% ... %}) blijven ongemoeid: dat is tekst, geen HTML."""
    artikelen_html = _PLAK_ROMMEL_RE.sub("", artikelen_html)
    artikelen_html = _PLAK_SPAN_FONT_RE.sub("", artikelen_html)
    artikelen_html = _PLAK_KOP_OPEN_RE.sub("<h2>", artikelen_html)
    artikelen_html = _PLAK_KOP_DICHT_RE.sub("</h2>", artikelen_html)
    artikelen_html = _PLAK_STYLE_ATTR_RE.sub("", artikelen_html)
    artikelen_html = _ontnest_koppen(artikelen_html)
    return artikelen_html


def schrijf_artikelen(state_dir: str, artikelen_html: str) -> None:
    """Slaat aangepaste artikelen op - schoont eerst meegeplakte opmaak op (zie
    schoon_artikelen()) en valideert dan (samen met de vaste opmaak eromheen) of
    het geldige Jinja2-syntax is (ontbrekende {% endif %}'s e.d.), zodat een
    tikfout niet alle toekomstige contractgeneraties kapotmaakt."""
    artikelen_html = schoon_artikelen(artikelen_html)
    voor, _standaard_artikelen, na = _split_sjabloon(lees_standaard_sjabloon())
    try:
        _env.from_string(voor + artikelen_html + na)
    except TemplateSyntaxError as exc:
        raise SjabloonFout(f"Ongeldige sjabloon-syntax: {exc}") from exc
    _sjabloon_override_pad(state_dir).write_text(artikelen_html)


def verwijder_sjabloon_override(state_dir: str) -> None:
    """Zet de artikelen terug naar de meegeleverde standaardtekst."""
    _sjabloon_override_pad(state_dir).unlink(missing_ok=True)


def lees_sjabloon(state_dir: str) -> str:
    """De volledige sjabloontekst (vaste opmaak + de - eventueel aangepaste -
    artikelen) waarmee een contract daadwerkelijk gerenderd wordt."""
    voor, _standaard_artikelen, na = _split_sjabloon(lees_standaard_sjabloon())
    return voor + lees_artikelen(state_dir) + na


def _slugify(tekst: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", tekst.lower()).strip("-") or "onbekend"


def _output_dir(pand_slug: str, state_dir: str) -> Path:
    return Path(state_dir) / "gegenereerde_contracten" / _slugify(pand_slug)


def output_dir(pand_slug: str, state_dir: str) -> Path:
    """Publieke variant van _output_dir() - gebruikt door webapp/ondertekenen.py
    om de ondertekenronde-JSON in dezelfde map als het contract zelf te
    bewaren."""
    return _output_dir(pand_slug, state_dir)


def _datum_lang(iso_datum: str) -> str:
    """Zet een datum in "jjjj-mm-dd"-formaat (HTML date-input) om naar
    "dd-mm-jjjj". Geeft de invoer ongewijzigd terug als het formaat afwijkt
    (bv. al "onbepaalde tijd" of leeg)."""
    try:
        return datetime.strptime(iso_datum, "%Y-%m-%d").strftime("%d-%m-%Y")
    except ValueError:
        return iso_datum


def _metadata_uit_form(form: ImmutableMultiDict, context: dict) -> dict:
    """Bouwt de metadata (naast het contract zelf opgeslagen, zie
    _schrijf_metadata()) die nodig is om het concept later opnieuw te kunnen
    mailen, bewerken (zie bewerk_contract()), of - bij "Verzoek tot tekenen"
    (webapp/ondertekenen.py) - de sheet nog te kunnen bijwerken op basis van
    dít contract, ook al is de generatie zelf allang voorbij. Zelfde velden/
    formaat als het huurcontract-formulier zelf."""
    return {
        "email": form.get("email", "").strip(),
        "huurder_naam": context["huurder_naam"],
        "kamer": context["kamer"],
        "kamer_omschrijving": form.get("kamer_omschrijving", "").strip(),
        "borg": context["borg"],
        "huurprijs": context["huurprijs"],
        "kale_huurprijs": form.get("kale_huurprijs", "").strip(),
        "servicekosten": form.get("servicekosten", "").strip(),
        "aantal_bewoners": form.get("aantal_bewoners", "").strip(),
        "ingangsdatum_iso": form.get("ingangsdatum", "").strip(),
        "einddatum_iso": form.get("einddatum", "").strip(),
        "geboortedatum": form.get("geboortedatum", "").strip(),
        "geboorteplaats": form.get("geboorteplaats", "").strip(),
        "studentnummer": form.get("studentnummer", "").strip(),
        "studierichting": form.get("studierichting", "").strip(),
        "borgsteller_naam": context["borgsteller_naam"],
        "borgsteller_relatie": form.get("borgsteller_relatie", "").strip(),
        "borgsteller_email": form.get("borgsteller_email", "").strip(),
        "bijzonderheden": form.get("bijzonderheden", "").strip(),
    }


def genereer_contract(pand_slug: str, pand: Pand, form: ImmutableMultiDict, state_dir: str = ".") -> str:
    output_dir = _output_dir(pand_slug, state_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    context = _bouw_context(pand, form)

    slug = f"{_slugify(context['kamer'])}-{_slugify(context['huurder_naam'])}"
    bestandsnaam = f"{date.today():%Y-%m-%d}_{slug}.html"
    context["pdf_url"] = f"/pand/{pand_slug}/contracten/{bestandsnaam}/pdf"

    html = _env.from_string(lees_sjabloon(state_dir)).render(**context)
    (output_dir / bestandsnaam).write_text(html)
    _schrijf_metadata(output_dir, bestandsnaam, _metadata_uit_form(form, context))
    return bestandsnaam


def bewerk_contract(pand_slug: str, pand: Pand, bestandsnaam: str, form: ImmutableMultiDict, state_dir: str = ".") -> str:
    """Herschrijft een al bestaand concept-contract met aangepaste gegevens -
    voor als er iets moet worden gecorrigeerd na het genereren (bv. een fout
    uitgelezen naam, een andere kamer of ingangsdatum). Alleen voor nog niet
    ondertekende concepten; is_getekend_contract() moet vooraf gecontroleerd
    zijn door de aanroeper. Wijzigt kamer of naam, dan krijgt het bestand een
    passende nieuwe naam (zelfde datum), tenzij er al een ondertekenronde voor
    loopt. Geeft de (eventueel nieuwe) bestandsnaam terug."""
    output_dir = _output_dir(pand_slug, state_dir)
    context = _bouw_context(pand, form)

    nieuwe_naam = bestandsnaam
    datum = bestandsnaam.split("_", 1)[0]
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", datum):
        kandidaat = f"{datum}_{_slugify(context['kamer'])}-{_slugify(context['huurder_naam'])}.html"
        loopt_ronde = (output_dir / f"{bestandsnaam}.ondertekening.json").exists()
        if kandidaat != bestandsnaam and not loopt_ronde and not (output_dir / kandidaat).exists():
            nieuwe_naam = kandidaat

    context["pdf_url"] = f"/pand/{pand_slug}/contracten/{nieuwe_naam}/pdf"
    html = _env.from_string(lees_sjabloon(state_dir)).render(**context)
    (output_dir / nieuwe_naam).write_text(html)
    _schrijf_metadata(output_dir, nieuwe_naam, _metadata_uit_form(form, context))
    if nieuwe_naam != bestandsnaam:
        (output_dir / bestandsnaam).unlink(missing_ok=True)
        _metadata_pad(output_dir, bestandsnaam).unlink(missing_ok=True)
    return nieuwe_naam


def _metadata_pad(output_dir: Path, bestandsnaam: str) -> Path:
    return output_dir / f"{bestandsnaam}.meta.json"


def _schrijf_metadata(output_dir: Path, bestandsnaam: str, metadata: dict) -> None:
    _metadata_pad(output_dir, bestandsnaam).write_text(json.dumps(metadata))


def lees_metadata(pand_slug: str, bestandsnaam: str, state_dir: str = ".") -> dict:
    """Gegevens die niet in de contracttekst zelf staan maar wel nodig zijn om
    het concept te kunnen mailen (bv. het e-mailadres van de huurder) - lege
    dict als er (nog) geen metadata-bestand is, bv. voor contracten die vóór
    deze functie bestond zijn gegenereerd."""
    veilige_naam = Path(bestandsnaam).name
    pad = _metadata_pad(_output_dir(pand_slug, state_dir), veilige_naam)
    if not pad.is_file():
        return {}
    try:
        return json.loads(pad.read_text())
    except json.JSONDecodeError:
        return {}


def bouw_concept_email(pand: Pand, metadata: dict) -> dict[str, str]:
    """Stelt de (Engelstalige) e-mailtekst op waarmee het concept-huurcontract
    naar de kandidaat-huurder gemaild wordt - net als bouw_herinnering() in
    reminders.py kan de beheerder dit nog aanpassen op het voorbeeldscherm."""
    naam = metadata.get("huurder_naam") or "there"
    kamer = metadata.get("kamer", "")
    onderwerp = f"Draft rental agreement - {pand.naam}, {kamer}".strip()
    if pand.heeft_bold_slot:
        afronding = (
            "your digital key (Bold) will be activated - it becomes valid from the start date of "
            "your rental agreement"
        )
    else:
        afronding = "the rental agreement takes effect from its start date"
    tekst = (
        f"Dear {naam},\n\n"
        f"Please find attached the draft rental agreement for the room at {pand.naam} ({kamer}).\n\n"
        f"Please take your time to review it, and let us know if you have any questions.\n\n"
        f"Once you confirm you are happy with the terms, we will send you a payment request and a "
        f"link to sign the agreement electronically. As soon as the payment and all signatures have "
        f"been received, {afronding}.\n\n"
        f"Kind regards,\n{AFZENDER_NAAM}"
    )
    return {"onderwerp": onderwerp, "tekst": tekst}


def _datum_engels(iso: str) -> str:
    """'2027-02-01' -> '1 February 2027'; '' als het geen geldige datum is."""
    try:
        d = date.fromisoformat((iso or "").strip())
    except ValueError:
        return ""
    return f"{d.day} {d.strftime('%B')} {d.year}"


def sleutelbox_code(pand_slug: str) -> str:
    """Code van de sleutelbox aan de voordeur, uit env SLEUTELBOX_CODES
    ("<pandslug>:<code>,..."): de repository is openbaar, dus nooit in de code."""
    for paar in os.environ.get("SLEUTELBOX_CODES", "").split(","):
        slug, _, code = paar.partition(":")
        if slug.strip() == pand_slug and code.strip():
            return code.strip()
    return ""


def _ondertekening(pand: Pand) -> str:
    """De verhuurders van het pand, de afzender zelf als laatste
    ("Mede Eigenaar & Afzender"); zonder verhuurders de afzendernaam."""
    namen = [v.naam.strip() for v in pand.verhuurders if v.naam.strip()]
    namen.sort(key=lambda n: n == AFZENDER_NAAM)
    return " & ".join(namen) or AFZENDER_NAAM


def bouw_bevestigingsmail(pand: Pand, metadata: dict, bold_link: str = "") -> dict[str, str]:
    """Stelt de (Engelstalige) welkomst-/bevestigingsmail op voor zodra een
    contract volledig ondertekend is ÉN de betaling (incl. borg) binnen is
    (zie webapp/app.py: contract_bevestiging). Bij een Bold digitaal slot:
    eerst de Bold-app installeren, dan de persoonlijke uitnodigingslink openen
    (geldig vanaf de ingangsdatum), sleutels in een keukenla in de kamer. Bij
    een sleutelbox (SLEUTELBOX_CODES) de code; anders alleen de bevestiging."""
    naam = metadata.get("huurder_naam") or "there"
    kamer = metadata.get("kamer", "")
    onderwerp = f"Welcome to {pand.naam} ({kamer})!".strip()
    vanaf = _datum_engels(metadata.get("ingangsdatum_iso", ""))
    code = sleutelbox_code(pand.slug)
    if pand.heeft_bold_slot:
        toegang = (
            "Your digital key works as follows:\n"
            "1. First install the \"Bold\" app from the Google Play Store (Android) or the App Store (iPhone).\n"
            f"2. Then click your personal invitation link on your phone:\n{bold_link}\n\n"
            f"From {vanaf or 'the start date of your rental agreement'} you can open the front door with your "
            "phone: just make sure Bluetooth is switched on and you are within a few metres of the door.\n\n"
            "The keys of your room will be ready for you in your room.\n\n"
        )
    elif code:
        toegang = f"The front door key can be collected from the keybox at the front door - the code is {code}.\n\n"
    else:
        toegang = ""
    tekst = (
        f"Dear {naam},\n\n"
        f"We hereby confirm that we have received your payment and that the rental agreement for the room "
        f"at {pand.naam} ({kamer}) has been signed by all parties. Everything is now settled!\n\n"
        f"{toegang}"
        "Thank you for renting with us, we hope you will feel right at home and wish you a wonderful time at "
        "your new place. If you have any questions, just reply to this e-mail, we are happy to help.\n\n"
        f"Kind regards,\n{_ondertekening(pand)}"
    )
    return {"onderwerp": onderwerp, "tekst": tekst}


def _bouw_context(pand: Pand, form: ImmutableMultiDict) -> dict:
    def bedrag(veld: str) -> str:
        # In het contract staat al "EUR" voor het bedrag: geen dubbele valuta.
        return form.get(veld, "").replace("€", "").strip()

    kale = bedrag("kale_huurprijs")
    service = bedrag("servicekosten")
    try:
        aantal_bewoners = int(form.get("aantal_bewoners", "").strip() or "1")
    except ValueError:
        aantal_bewoners = 1
    return {
        "pand": pand,
        "kamer": form.get("kamer", "").strip(),
        "kamer_omschrijving": form.get("kamer_omschrijving", "").strip(),
        "huurder_naam": form.get("huurder_naam", "").strip(),
        "geboortedatum": _datum_lang(form.get("geboortedatum", "").strip()),
        "geboorteplaats": form.get("geboorteplaats", "").strip(),
        "studentnummer": form.get("studentnummer", "").strip(),
        "studierichting": form.get("studierichting", "").strip(),
        "borgsteller_naam": form.get("borgsteller_naam", "").strip(),
        "borgsteller_relatie": form.get("borgsteller_relatie", "").strip(),
        "kale_huurprijs": kale,
        "servicekosten": service,
        "huurprijs": bedrag("huurprijs"),
        "borg": bedrag("borg"),
        "aantal_bewoners": aantal_bewoners,
        "ingangsdatum": _datum_lang(form.get("ingangsdatum", "").strip()),
        "einddatum": _datum_lang(form.get("einddatum", "").strip()),
        "bijzonderheden": form.get("bijzonderheden", "").strip(),
        "gegenereerd_op": date.today().strftime("%d-%m-%Y"),
    }


def list_contracten(pand_slug: str, state_dir: str = ".") -> list[str]:
    output_dir = _output_dir(pand_slug, state_dir)
    if not output_dir.exists():
        return []
    return sorted((p.name for p in output_dir.glob("*.html")), reverse=True)


def list_contracten_voor_kamer(pand_slug: str, kamer: str, state_dir: str = ".") -> list[str]:
    # Contracten van vóór een kamer-hernoeming dragen nog de oude naam in hun
    # bestandsnaam (bestaande contracten passen we bewust niet aan).
    prefixen = tuple(
        _slugify(n) + "-" for n in [kamer, *oude_namen(state_dir, pand_slug, kamer)]
    )
    resultaat = []
    for naam in list_contracten(pand_slug, state_dir):
        _datum, _, rest = naam.partition("_")
        if rest.startswith(prefixen):
            resultaat.append(naam)
    return resultaat


def verwijder_contract(pand_slug: str, bestandsnaam: str, state_dir: str = ".") -> None:
    """Verwijdert een gegenereerd contract (en de bijbehorende metadata voor
    het mailscherm, als die er is) - bv. een proefcontract of een verkeerd
    ingevuld exemplaar dat niet meer relevant is. Doet niets als het bestand
    niet (meer) bestaat."""
    veilige_naam = Path(bestandsnaam).name  # voorkomt path traversal (../)
    if Path(veilige_naam).suffix != ".html":
        return
    output_dir = _output_dir(pand_slug, state_dir)
    (output_dir / veilige_naam).unlink(missing_ok=True)
    _metadata_pad(output_dir, veilige_naam).unlink(missing_ok=True)


def is_getekend_contract(bestandsnaam: str) -> bool:
    """Herkent aan de bestandsnaam of dit het volledig ondertekende contract
    is (i.p.v. het concept) - zie genereer_getekend_contract()."""
    return Path(bestandsnaam).stem.endswith(GETEKEND_ACHTERVOEGSEL)


def origineel_bestandsnaam(getekend_bestandsnaam: str) -> str:
    """Het bestandsnaam van het concept waaruit deze definitieve, getekende
    versie is gegenereerd (zie genereer_getekend_contract()) - de exacte
    inverse van de "-getekend"-naamgeving. Geeft de invoer ongewijzigd terug
    als dit al geen getekende bestandsnaam is."""
    stem = Path(getekend_bestandsnaam).stem
    if stem.endswith(GETEKEND_ACHTERVOEGSEL):
        stem = stem[: -len(GETEKEND_ACHTERVOEGSEL)]
    return f"{stem}.html"


def kopieer_metadata(pand_slug: str, van_bestandsnaam: str, naar_bestandsnaam: str, state_dir: str = ".") -> None:
    """Kopieert de contractmetadata (huurder_naam, kamer, email, etc.) van het
    concept naar de definitieve ondertekende versie - zodat gegevens die na
    volledige ondertekening nog nodig zijn (bv. voor de bevestigingsmail,
    zie webapp/app.py: contract_bevestiging) beschikbaar blijven, ook als het
    concept daarna wordt verwijderd (zie verwijder_contract()). Doet niets als
    er geen metadata voor het concept is."""
    metadata = lees_metadata(pand_slug, van_bestandsnaam, state_dir)
    if not metadata:
        return
    _schrijf_metadata(_output_dir(pand_slug, state_dir), Path(naar_bestandsnaam).name, metadata)


def genereer_getekend_contract(pand_slug: str, bestandsnaam: str, handtekeningen_html: str, state_dir: str = ".") -> str:
    """Maakt van een (al volledig ondertekend) concept-contract de
    definitieve versie: neemt de eerder gegenereerde contracttekst en
    vervangt het lege handtekeningenblok door de echte ondertekeningen (naam,
    rol, moment, IP-adres - zie webapp/ondertekenen.py). Slaat op onder een
    naam die eindigt op "-getekend", zodat concept en definitief duidelijk te
    onderscheiden zijn op de Contracten-pagina."""
    html = lees_contract(pand_slug, bestandsnaam, state_dir)
    voor, _, rest = html.partition(_HANDTEKENINGEN_START)
    _oorspronkelijke_tabel, _, na = rest.partition(_HANDTEKENINGEN_EINDE)
    nieuwe_html = voor + handtekeningen_html + na

    getekend_bestandsnaam = f"{Path(bestandsnaam).stem}{GETEKEND_ACHTERVOEGSEL}.html"
    output_dir = _output_dir(pand_slug, state_dir)
    (output_dir / getekend_bestandsnaam).write_text(nieuwe_html)
    kopieer_metadata(pand_slug, bestandsnaam, getekend_bestandsnaam, state_dir)
    return getekend_bestandsnaam


def _form_uit_metadata(metadata: dict) -> ImmutableMultiDict:
    """Reconstrueert het contractformulier uit de opgeslagen metadata, zodat een
    contract opnieuw te genereren is met exact dezelfde gegevens. De datumvelden
    staan als ISO in de metadata (ingangsdatum_iso/einddatum_iso); het formulier
    verwacht ze onder ingangsdatum/einddatum in datzelfde ISO-formaat."""
    return ImmutableMultiDict({
        "email": metadata.get("email", ""),
        "huurder_naam": metadata.get("huurder_naam", ""),
        "kamer": metadata.get("kamer", ""),
        "kamer_omschrijving": metadata.get("kamer_omschrijving", ""),
        "borg": metadata.get("borg", ""),
        "huurprijs": metadata.get("huurprijs", ""),
        "kale_huurprijs": metadata.get("kale_huurprijs", ""),
        "servicekosten": metadata.get("servicekosten", ""),
        "aantal_bewoners": metadata.get("aantal_bewoners", ""),
        "ingangsdatum": metadata.get("ingangsdatum_iso", ""),
        "einddatum": metadata.get("einddatum_iso", ""),
        "geboortedatum": metadata.get("geboortedatum", ""),
        "geboorteplaats": metadata.get("geboorteplaats", ""),
        "studentnummer": metadata.get("studentnummer", ""),
        "studierichting": metadata.get("studierichting", ""),
        "borgsteller_naam": metadata.get("borgsteller_naam", ""),
        "borgsteller_relatie": metadata.get("borgsteller_relatie", ""),
        "borgsteller_email": metadata.get("borgsteller_email", ""),
        "bijzonderheden": metadata.get("bijzonderheden", ""),
    })


def _unieke_concept_naam(output_dir: Path, basis_stem: str) -> str:
    """'<vandaag>_<basis_stem>.html', met een -2/-3-achtervoegsel als er die dag
    voor dezelfde kamer/huurder al één bestaat (zodat opnieuw tekenen op dezelfde
    dag een bestaand concept niet overschrijft)."""
    naam = f"{date.today():%Y-%m-%d}_{basis_stem}.html"
    n = 2
    while (output_dir / naam).exists():
        naam = f"{date.today():%Y-%m-%d}_{basis_stem}-{n}.html"
        n += 1
    return naam


def werk_metadata_bij(pand_slug: str, bestandsnaam: str, updates: dict, state_dir: str = ".") -> None:
    """Vult de metadata van een contract aan/overschrijft velden (maakt het
    bestand aan als het nog niet bestond). Alleen niet-lege waarden worden
    weggeschreven, zodat bestaande gegevens niet per ongeluk gewist worden -
    gebruikt bij "opnieuw tekenen" om een vers concept te verrijken met gegevens
    die uit de sheet/ondertekenronde zijn teruggevonden (bv. het e-mailadres)."""
    metadata = lees_metadata(pand_slug, bestandsnaam, state_dir)
    metadata.update({k: v for k, v in updates.items() if v})
    _schrijf_metadata(_output_dir(pand_slug, state_dir), Path(bestandsnaam).name, metadata)


def _reset_handtekeningenblok_in_getekend(getekend_html: str, pand: Pand, metadata: dict, state_dir: str) -> tuple[str, bool]:
    """Zet in een al-getekende contract-HTML het handtekeningenblok terug naar
    een LEEG blok mét markeringen, zodat het als vers concept opnieuw ondertekend
    kan worden. De rest van het document (alle afspraken) blijft exact gelijk.
    In de getekende versie zijn de HANDTEKENINGEN-markeringen weg (zie
    genereer_getekend_contract()) en staat er een gevulde `<table
    class="handtekeningen">`; die ene tabel vervangen we door het lege blok uit
    het sjabloon. Geeft (nieuwe_html, gevonden) terug."""
    sjabloon = lees_sjabloon(state_dir)
    _voor, _, s_rest = sjabloon.partition(_HANDTEKENINGEN_START)
    blok_sjabloon, _, _ = s_rest.partition(_HANDTEKENINGEN_EINDE)
    leeg_blok = _env.from_string(blok_sjabloon).render(
        pand=pand, huurder_naam=metadata.get("huurder_naam", ""),
        borgsteller_naam=metadata.get("borgsteller_naam", ""),
    )
    vervanging = _HANDTEKENINGEN_START + leeg_blok + _HANDTEKENINGEN_EINDE
    nieuw, n = re.subn(r'<table class="handtekeningen">.*?</table>',
                       lambda _m: vervanging, getekend_html, count=1, flags=re.DOTALL)
    return nieuw, bool(n)


def hergebruik_als_nieuw_concept(pand_slug: str, pand: Pand, bron_bestandsnaam: str,
                                 state_dir: str = ".", extra_metadata: dict | None = None) -> str:
    """Maakt van een bestaand contract (een concept of een al getekende versie)
    een VERS concept met exact dezelfde inhoud maar een nieuwe bestandsnaam
    (datum van vandaag) en een leeg handtekeningenblok - klaar voor een nieuwe
    ondertekenronde. De afspraken (ingangsdatum, huurprijs, artikelen) blijven
    gelijk; alleen de ondertekening wordt straks opnieuw met verse data gezet.
    Handig als een gemeente bijvoorbeeld een handtekening van < 3 maanden oud
    eist voor de inschrijving.

    Bronvolgorde (van meest naar minst getrouw):
      1. het oorspronkelijke concept (markeringen + leeg blok nog intact);
      2. anders de getekende HTML met het handtekeningenblok teruggezet naar leeg
         (behoudt de exacte afsprakentekst);
      3. als laatste redmiddel opnieuw genereren uit de metadata.
    `extra_metadata` (bv. e-mail/naam uit de sheet/ondertekenronde teruggevonden)
    wordt zowel voor de opbouw gebruikt als op het verse concept weggeschreven.
    Geeft de nieuwe bestandsnaam terug. FileNotFoundError als er niets bruikbaars
    is."""
    output = _output_dir(pand_slug, state_dir)
    output.mkdir(parents=True, exist_ok=True)
    metadata = {**lees_metadata(pand_slug, bron_bestandsnaam, state_dir), **(extra_metadata or {})}
    concept_naam = (origineel_bestandsnaam(bron_bestandsnaam)
                    if is_getekend_contract(bron_bestandsnaam) else bron_bestandsnaam)
    _datum, _, rest = concept_naam.partition("_")
    basis_stem = Path(rest).stem or "contract"
    nieuwe_naam = _unieke_concept_naam(output, basis_stem)

    bron_concept = output / Path(concept_naam).name
    if bron_concept.is_file():
        # 1. Getrouw: de exacte concept-HTML (markeringen + leeg blok intact).
        html = bron_concept.read_text()
    elif is_getekend_contract(bron_bestandsnaam):
        # 2. Concept weg: handtekeningenblok in de getekende HTML terug naar leeg.
        getekend_html = lees_contract(pand_slug, bron_bestandsnaam, state_dir)
        html, gevonden = _reset_handtekeningenblok_in_getekend(getekend_html, pand, metadata, state_dir)
        if not gevonden:
            # 3. Laatste redmiddel: opnieuw genereren uit de metadata.
            if not metadata:
                raise FileNotFoundError(bron_bestandsnaam)
            context = _bouw_context(pand, _form_uit_metadata(metadata))
            context["pdf_url"] = f"/pand/{pand_slug}/contracten/{nieuwe_naam}/pdf"
            html = _env.from_string(lees_sjabloon(state_dir)).render(**context)
    else:
        raise FileNotFoundError(bron_bestandsnaam)

    # In-document PDF-link naar het nieuwe bestand laten wijzen.
    html = re.sub(rf"/pand/{re.escape(pand_slug)}/contracten/[^/]+/pdf",
                  f"/pand/{pand_slug}/contracten/{nieuwe_naam}/pdf", html)
    (output / nieuwe_naam).write_text(html)
    # Metadata: de bron-metadata kopiëren, daarna de verrijking eroverheen.
    kopieer_metadata(pand_slug, bron_bestandsnaam, nieuwe_naam, state_dir)
    if extra_metadata:
        werk_metadata_bij(pand_slug, nieuwe_naam, extra_metadata, state_dir)
    return nieuwe_naam


def lees_contract(pand_slug: str, bestandsnaam: str, state_dir: str = ".") -> str:
    veilige_naam = Path(bestandsnaam).name  # voorkomt path traversal (../)
    pad = _output_dir(pand_slug, state_dir) / veilige_naam
    if pad.suffix != ".html" or not pad.is_file():
        raise FileNotFoundError(bestandsnaam)
    return pad.read_text()


_FONT_MAPPEN = ("/usr/share/fonts/truetype/dejavu", "/usr/share/fonts/dejavu")


def _unicode_lettertype_css() -> str:
    """CSS die een TrueType-lettertype met brede tekenset (DejaVu Sans) inlaadt.
    xhtml2pdf's standaard-Helvetica kent alleen West-Europese tekens, waardoor
    bv. Poolse namen (ł, ń) als zwarte blokjes in de PDF kwamen. Geen lettertype
    gevonden -> lege string (oude gedrag)."""
    map_ = _font_map()
    if map_ is None:
        return ""
    vet = map_ / "DejaVuSans-Bold.ttf"
    css = f'@font-face {{ font-family: "SteenhubSans"; src: url("{map_ / "DejaVuSans.ttf"}"); }}\n'
    if vet.is_file():
        css += f'@font-face {{ font-family: "SteenhubSans"; src: url("{vet}"); font-weight: bold; }}\n'
    return css + ('body, p, li, td, th, h1, h2, h3, h4, div, span, strong, b, em '
                  '{ font-family: "SteenhubSans"; }\n')


def _font_map() -> Path | None:
    for map_ in _FONT_MAPPEN:
        if (Path(map_) / "DejaVuSans.ttf").is_file():
            return Path(map_)
    return None


def _pdf_opties() -> dict:
    """xhtml2pdf (>=0.2.2x) leest lokale bestanden alleen binnen de werkmap; de
    lettertype-map moet daarom expliciet worden toegestaan."""
    map_ = _font_map()
    if map_ is None:
        return {}
    try:
        from xhtml2pdf.config.resources import ResourceAccessPolicy
    except ImportError:  # oudere xhtml2pdf zonder resource-beleid
        return {}
    return {"resource_policy": ResourceAccessPolicy(extra_roots=(map_,))}


def _met_unicode_lettertype(html: str) -> str:
    css = _unicode_lettertype_css()
    if not css:
        return html
    blok = f"<style>\n{css}</style>"
    if re.search(r"</head>", html, re.IGNORECASE):
        return re.sub(r"</head>", lambda _m: blok + "</head>", html, count=1, flags=re.IGNORECASE)
    return blok + html


def genereer_pdf(pand_slug: str, bestandsnaam: str, state_dir: str = ".") -> bytes:
    """Zet een eerder gegenereerd contract om naar PDF - handig om direct te
    kunnen uploaden naar DocHub voor de handtekeningaanvraag."""
    html = _met_unicode_lettertype(lees_contract(pand_slug, bestandsnaam, state_dir))
    buffer = BytesIO()
    resultaat = pisa.CreatePDF(html, dest=buffer, **_pdf_opties())
    if resultaat.err:
        raise PdfGenerationError(f"PDF-generatie mislukt voor '{bestandsnaam}' ({resultaat.err} fout(en)).")
    return buffer.getvalue()


class PdfGenerationError(RuntimeError):
    pass
