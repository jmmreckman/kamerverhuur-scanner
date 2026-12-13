"""Het dagelijkse kansen-rapport (mail). Sinds dec 2026 een korte 'topmail' in de
Steenhub-stijl: alleen de NIEUWE kansen van vandaag als kaartjes, elk met een link
naar de woning op kansen.steenhub.nl. Het volledige overzicht (alle openstaande
kansen, filters, kaart) staat op de site zelf - de mail is daar een verlengstuk van.

Waarom kort: het oude rapport zette elke dag alle ~1.700 openstaande woningen met
honderden links in één mail, en Gmail begon die als spam te zien.

Bewust GEEN <style>-blok: veel mailclients (o.a. de Gmail-app) negeren <style>
geheel of deels. Alle opmaak staat inline; de layout is één kolom van max. 600px
(tabellen voor de buitenmaat, zodat ook Outlook het netjes centreert)."""
from __future__ import annotations

import os
from datetime import date
from html import escape
from urllib.parse import quote, quote_plus

from .pipeline import RunResult
from .state import ListingState

# Steenhub-huisstijl (zie webapp/static/style.css in de hoofd-app).
_PRIMARY = "#4f46e5"
_PRIMARY_SOFT = "#eef0ff"
_PAARS = "#8b5cf6"
_BG = "#f2f3f7"
_SURFACE = "#ffffff"
_TEXT = "#14161c"
_MUTED = "#6b7280"
_BORDER = "#e7e8ee"
_OK = "#059669"
_OK_SOFT = "#ecfdf5"
_WARN = "#b45309"
_WARN_SOFT = "#fffbeb"
_BAD = "#dc2626"
_BAD_SOFT = "#fef2f2"
_FONT = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif"

_STANDAARD_SITE = "https://kansen.steenhub.nl"


def site_url() -> str:
    return (os.environ.get("KANSEN_SITE_URL") or _STANDAARD_SITE).rstrip("/")


def woning_url(item: ListingState) -> str:
    """De woning op kansen.steenhub.nl (rekentool-pagina van die woning)."""
    return f"{site_url()}/woning/{quote(item.object_id, safe='')}/berekening"


def _dagen_bekend(item: ListingState, today: date) -> int:
    eerst = date.fromisoformat(item.eerst_gezien)
    return (today - eerst).days


def _euro(bedrag: int | float | None) -> str:
    if bedrag is None:
        return "-"
    teken = "-" if bedrag < 0 else ""
    return f"{teken}€{abs(bedrag):,.0f}".replace(",", ".")


def _advertentie_url(item: ListingState) -> str:
    """Funda-woningen hebben een echte advertentie-URL; NVM/Move-woningen niet
    (url=""), dan een Google-zoeklink op het adres."""
    url = (item.url or "").strip()
    if url.startswith(("http://", "https://")):
        return url
    return f"https://www.google.com/search?q={quote_plus((item.weergavenaam or '') + ' te koop')}"


def _stad(item: ListingState) -> str:
    return "Den Haag" if item.stad == "den_haag" else "Rotterdam"


def _sorteer(items: list[ListingState]) -> list[ListingState]:
    """Laagste eigen inleg p.p. bovenaan (zelfde volgorde als op de site); onbekend achteraan."""
    return sorted(items, key=lambda i: (i.eigen_inleg_pp is None, i.eigen_inleg_pp or 0))


def _nieuwe_kansen(result: RunResult) -> list[ListingState]:
    ids = {i.object_id for i in result.nieuw_actief}
    gezien, lijst = set(), []
    for i in list(result.alle_actief) + list(result.nieuw_actief):
        if i.object_id in ids and i.object_id not in gezien:
            gezien.add(i.object_id)
            lijst.append(i)
    return _sorteer(lijst)


# --- HTML-bouwstenen ---------------------------------------------------------

def _pil(tekst: str, kleur: str, achtergrond: str) -> str:
    return (
        f'<span style="display:inline-block;padding:3px 9px;margin:0 4px 4px 0;border-radius:999px;'
        f'font-size:12px;font-weight:600;color:{kleur};background:{achtergrond}">{escape(tekst)}</span>'
    )


def _knop(href: str, tekst: str, primair: bool = True) -> str:
    stijl = (
        f"background:{_PRIMARY};color:#ffffff;border:1px solid {_PRIMARY};" if primair
        else f"background:{_SURFACE};color:{_PRIMARY};border:1px solid {_BORDER};"
    )
    return (
        f'<a href="{escape(href)}" style="display:inline-block;{stijl}padding:10px 18px;'
        f'border-radius:10px;font-size:14px;font-weight:600;text-decoration:none;margin:0 6px 6px 0">'
        f"{tekst}</a>"
    )


def _cijfer(label: str, waarde: str, kleur: str = _TEXT) -> str:
    return (
        f'<td style="padding:8px 10px 8px 0;vertical-align:top;width:33%">'
        f'<div style="font-size:11px;text-transform:uppercase;letter-spacing:.04em;color:{_MUTED}">{label}</div>'
        f'<div style="font-size:15px;font-weight:700;color:{kleur};margin-top:2px">{waarde}</div></td>'
    )


def _kaart(item: ListingState, today: date) -> str:
    link = woning_url(item)
    m2 = f"{item.primaire_oppervlakte} m²" if item.primaire_oppervlakte else "-"
    kamers_label = "Max bewoners" if item.stad == "den_haag" else "Kamers"
    kamers = str(item.aantal_kamers_mogelijk) if item.aantal_kamers_mogelijk is not None else "-"
    per_m2 = f"{_euro(item.prijs_per_m2)}/m²" if item.prijs_per_m2 else "-"
    winst = f"{_euro(item.winst_pm_pp)}/mnd" if item.winst_pm_pp is not None else "-"
    inleg = _euro(item.eigen_inleg_pp)
    inleg_kleur = _OK if (item.eigen_inleg_pp is not None and item.eigen_inleg_pp <= 0) else _TEXT

    pillen = []
    if item.verkoopstatus in ("onder_bod", "in_optie"):
        pillen.append(_pil("onder bod" if item.verkoopstatus == "onder_bod" else "in optie", _WARN, _WARN_SOFT))
    if item.woz_check_nodig:
        pillen.append(_pil("WOZ nog checken", _WARN, _WARN_SOFT))
    if item.huurprijsopslag_signalen:
        pillen.append(_pil("mogelijke huurprijsopslag", _OK, _OK_SOFT))
    if item.stad == "den_haag" and item.check_signalen:
        pillen.append(_pil(f"{len(item.check_signalen)} aandachtspunten", _WARN, _WARN_SOFT))
    if item.zelfbewoningsplicht:
        pillen.append(_pil("zelfbewoningsplicht in advertentie", _BAD, _BAD_SOFT))
    if item.anti_speculatie:
        pillen.append(_pil("anti-speculatiebeding", _BAD, _BAD_SOFT))
    if item.eigendom_soort == "erfpacht":
        pillen.append(_pil("erfpacht", _MUTED, _BG))
    opmerking = (
        f'<div style="font-size:13px;color:{_MUTED};margin-top:6px">{escape(item.opmerking)}</div>'
        if item.opmerking else ""
    )
    # "wijk " als label: zonder label ziet Gmail "adres + wijknaam" als een adres van
    # twee regels en gaat het zelf (kapotte) Maps-links invoegen.
    wijknaam = (item.wijknaam or "").strip()
    if wijknaam.lower().startswith("wijk "):
        wijknaam = wijknaam[5:].strip()  # Den Haag: "Wijk 04 Benoordenhout" -> geen "wijk Wijk"
    wijk = f"wijk {escape(wijknaam)} &middot; " if wijknaam else ""

    return f"""
<tr><td style="padding:0 0 14px 0">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:{_SURFACE};border:1px solid {_BORDER};border-radius:16px">
    <tr><td style="padding:18px 20px">
      <a href="{escape(link)}" style="font-size:17px;font-weight:700;color:{_TEXT};text-decoration:none">{escape(item.weergavenaam)}</a>
      <div style="font-size:13px;color:{_MUTED};margin-top:3px">{wijk}{_stad(item)}</div>
      <div style="font-size:22px;font-weight:800;color:{_PRIMARY};margin-top:10px">{_euro(item.prijs)}</div>
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin-top:6px">
        <tr>{_cijfer("Oppervlakte", m2)}{_cijfer(kamers_label, kamers)}{_cijfer("Prijs/m²", per_m2)}</tr>
        <tr>{_cijfer("Winst p.p.", winst, _OK if item.winst_pm_pp and item.winst_pm_pp > 0 else _TEXT)}{_cijfer("Eigen inleg p.p.", inleg, inleg_kleur)}<td></td></tr>
      </table>
      {('<div style="margin-top:8px">' + ''.join(pillen) + '</div>') if pillen else ''}
      {opmerking}
      <div style="margin-top:12px">
        {_knop(link, "Bekijk op Steenhub Kansen &rarr;")}{_knop(_advertentie_url(item), "Advertentie", primair=False)}
      </div>
    </td></tr>
  </table>
</td></tr>"""


def _tegel(waarde: int, label: str, kleur: str) -> str:
    return (
        f'<td width="33%" style="padding:0 4px;text-align:center">'
        f'<div style="background:{_SURFACE};border:1px solid {_BORDER};border-radius:14px;padding:12px 6px">'
        f'<div style="font-size:24px;font-weight:800;color:{kleur}">{waarde}</div>'
        f'<div style="font-size:12px;color:{_MUTED};margin-top:2px">{label}</div></div></td>'
    )


def build_html_report(result: RunResult, today: date, scanner_email: str = "", expiry_days: int = 30) -> str:
    """`scanner_email` en `expiry_days` worden niet meer gebruikt (bleven voor de
    bestaande aanroepen); verwijderen gaat nu op de site zelf."""
    nieuw = _nieuwe_kansen(result)
    site = site_url()
    datum = today.strftime("%d-%m-%Y")

    if nieuw:
        intro = (f"Er {'is' if len(nieuw) == 1 else 'zijn'} vandaag <strong>{len(nieuw)} nieuwe "
                 f"{'kans' if len(nieuw) == 1 else 'kansen'}</strong> bijgekomen die door alle checks komen. "
                 "De beste staat bovenaan (laagste eigen inleg per persoon).")
        kaarten = "".join(_kaart(i, today) for i in nieuw)
    else:
        intro = "Vandaag zijn er geen nieuwe kansen bijgekomen. Het volledige overzicht staat op de site."
        kaarten = ""

    fouten = ""
    if result.fouten:
        regels = "".join(f"<li>{escape(f)}</li>" for f in result.fouten)
        fouten = (
            f'<tr><td style="padding:0 0 14px 0"><div style="background:{_WARN_SOFT};border:1px solid #fde68a;'
            f'border-radius:14px;padding:12px 16px;font-size:13px;color:{_WARN}"><strong>Let op: er ging iets mis '
            f'bij het lezen van de bronnen</strong><ul style="margin:6px 0 0 18px;padding:0">{regels}</ul></div></td></tr>'
        )

    onbekend = ""
    if result.nieuw_onbekend_adres:
        regels = "".join(
            f'<li><a href="{escape(_advertentie_url(i))}" style="color:{_PRIMARY}">{escape(i.weergavenaam or i.url)}</a></li>'
            for i in result.nieuw_onbekend_adres
        )
        onbekend = (
            f'<tr><td style="padding:0 0 14px 0"><div style="background:{_SURFACE};border:1px solid {_BORDER};'
            f'border-radius:14px;padding:12px 16px;font-size:13px;color:{_TEXT}"><strong>Zelf even bekijken</strong> '
            f'<span style="color:{_MUTED}">(adres niet automatisch te herleiden)</span>'
            f'<ul style="margin:6px 0 0 18px;padding:0">{regels}</ul></div></td></tr>'
        )

    return f"""<!doctype html>
<html lang="nl">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="format-detection" content="address=no, telephone=no, email=no">
<title>Steenhub Kansen {datum}</title></head>
<body style="margin:0;padding:0;background:{_BG};font-family:{_FONT};color:{_TEXT}">
<div style="display:none;max-height:0;overflow:hidden">{len(nieuw)} nieuwe {'kans' if len(nieuw) == 1 else 'kansen'} vandaag &middot; {len(result.alle_actief)} open</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:{_BG}">
<tr><td align="center" style="padding:24px 12px">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:600px">

  <tr><td style="padding:0 0 18px 0">
    <table role="presentation" cellpadding="0" cellspacing="0"><tr>
      <td style="width:36px;height:36px;border-radius:10px;background:{_PRIMARY};background-image:linear-gradient(135deg,{_PRIMARY},{_PAARS});color:#ffffff;font-weight:800;font-size:16px;text-align:center;vertical-align:middle">S</td>
      <td style="padding-left:10px">
        <a href="{escape(site)}" style="font-size:17px;font-weight:800;color:{_TEXT};text-decoration:none">Steenhub Kansen</a>
        <div style="font-size:12px;color:{_MUTED}">Dagoverzicht {datum}</div>
      </td>
    </tr></table>
  </td></tr>

  <tr><td style="padding:0 0 16px 0">
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr>
      {_tegel(len(nieuw), "nieuw vandaag", _PRIMARY)}{_tegel(len(result.alle_actief), "open in totaal", _TEXT)}{_tegel(len(result.nieuw_afgevallen), "vandaag afgevallen", _MUTED)}
    </tr></table>
  </td></tr>

  <tr><td style="padding:0 0 16px 0;font-size:15px;line-height:1.5">{intro}</td></tr>

  {fouten}
  {kaarten}
  {onbekend}

  <tr><td align="center" style="padding:8px 0 24px 0">
    {_knop(site, "Alle kansen op kansen.steenhub.nl &rarr;")}
  </td></tr>

  <tr><td style="padding:0 4px;font-size:12px;line-height:1.5;color:{_MUTED};text-align:center">
    Winst en eigen inleg komen uit het rekenmodel met de standaard-aannames; reken een woning na in de
    rekentool op de site voordat je een bod doet. Woningen die verkocht zijn of die je niet meer wilt
    zien haal je weg op de site.<br>
    <a href="{escape(site)}/mail-voorkeuren" style="color:{_MUTED}">Mailvoorkeuren aanpassen</a>
  </td></tr>

</table>
</td></tr>
</table>
</body>
</html>
"""


def build_text_report(result: RunResult, today: date, scanner_email: str = "") -> str:
    nieuw = _nieuwe_kansen(result)
    site = site_url()
    lines = [f"Steenhub Kansen - dagoverzicht {today.strftime('%d-%m-%Y')}", ""]
    lines.append(f"{len(nieuw)} nieuw vandaag, {len(result.alle_actief)} open in totaal, "
                 f"{len(result.nieuw_afgevallen)} vandaag afgevallen.")
    lines.append("")
    if result.fouten:
        lines.append("Let op, er ging iets mis bij het lezen van de bronnen:")
        lines.extend(f"- {f}" for f in result.fouten)
        lines.append("")
    if nieuw:
        lines.append("Nieuwe kansen (laagste eigen inleg p.p. bovenaan):")
        for i in nieuw:
            m2 = f"{i.primaire_oppervlakte} m²" if i.primaire_oppervlakte else "m² onbekend"
            kamers = f", {i.aantal_kamers_mogelijk} kamers" if i.aantal_kamers_mogelijk is not None else ""
            lines.append(f"- {i.weergavenaam} ({i.wijknaam or '-'}, {_stad(i)})")
            lines.append(f"    {_euro(i.prijs)}, {m2}{kamers}")
            if i.winst_pm_pp is not None:
                lines.append(f"    winst p.p. {_euro(i.winst_pm_pp)}/mnd, eigen inleg p.p. {_euro(i.eigen_inleg_pp)}")
            lines.append(f"    {woning_url(i)}")
    else:
        lines.append("Geen nieuwe kansen vandaag.")
    if result.nieuw_onbekend_adres:
        lines.append("")
        lines.append("Zelf even bekijken (adres niet automatisch te herleiden):")
        lines.extend(f"- {_advertentie_url(i)}" for i in result.nieuw_onbekend_adres)
    lines.append("")
    lines.append(f"Alle kansen: {site}")
    return "\n".join(lines)
