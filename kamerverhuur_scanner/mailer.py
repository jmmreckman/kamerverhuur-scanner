"""Verstuurt e-mails (betaalherinnering / ingebrekestelling) via SMTP.

Vereist SMTP_HOST/SMTP_PORT/SMTP_USERNAME/SMTP_PASSWORD/SMTP_FROM_EMAIL in
.env (zie README) - zonder die instellingen geeft verstuur_email() een
duidelijke MailError in plaats van de app te laten crashen.
"""
from __future__ import annotations

import html as html_lib
import re
import smtplib
from email.message import EmailMessage

from .config import Config


class MailError(RuntimeError):
    """SMTP niet (volledig) geconfigureerd, of versturen is mislukt."""


def tekst_naar_html(tekst: str) -> str:
    """Platte tekst als eenvoudige HTML: links klikbaar, regels behouden. Eén
    regel zonder regeleinden, zodat geen enkele regel met "From " begint (dat
    zetten mailservers in platte tekst om naar ">From")."""
    delen = []
    for stuk in re.split(r"(https?://[^\s<>]+)", tekst):
        if stuk.startswith(("http://", "https://")):
            kaal = stuk.rstrip(".,;:!?)")  # leesteken achter de link hoort er niet bij
            url = html_lib.escape(kaal, quote=True)
            delen.append(f'<a href="{url}">{url}</a>' + html_lib.escape(stuk[len(kaal):]))
        else:
            delen.append(html_lib.escape(stuk).replace("\n", "<br>"))
    return '<div style="font-family:Arial,sans-serif;font-size:14px;line-height:1.5">' + "".join(delen) + "</div>"


def verstuur_email(
    config: Config,
    aan: str,
    onderwerp: str,
    tekst: str,
    bcc: list[str] | None = None,
    cc: list[str] | None = None,
    bijlagen: list[tuple[str, str, bytes]] | None = None,
    html: str | None = None,
    extra_headers: dict[str, str] | None = None,
) -> None:
    """Verstuurt de mail. `bcc` overschrijft (indien gegeven) config.email_bcc -
    zo kan de aanroeper per pand extra BCC-adressen toevoegen (bv. een
    mede-eigenaar van alleen dat pand) zonder dat die voor alle panden gelden.
    `cc` is (in tegenstelling tot bcc) zichtbaar voor de ontvanger - gebruikt
    bv. bij het mailen van een concept-huurcontract, waar de beheerders bewust
    zichtbaar meegenomen worden. `bijlagen` is een lijst van
    (bestandsnaam, mimetype, inhoud)-tuples. `html` (optioneel) voegt een
    HTML-variant toe náást de platte tekst (multipart/alternative) - bv. voor
    de bevestig/afzeg-knoppen in de bezichtigingsmail; mailprogramma's die geen
    HTML tonen vallen terug op `tekst`, dus de platte tekst moet zelfstandig
    leesbaar blijven."""
    if not (config.smtp_host and config.smtp_username and config.smtp_password and config.smtp_from_email):
        raise MailError(
            "E-mail versturen is nog niet ingesteld - vul SMTP_HOST, SMTP_PORT, "
            "SMTP_USERNAME, SMTP_PASSWORD en SMTP_FROM_EMAIL in .env in (zie README)."
        )

    msg = EmailMessage()
    msg["Subject"] = onderwerp
    afzender = f"{config.smtp_from_naam} <{config.smtp_from_email}>" if config.smtp_from_naam else config.smtp_from_email
    msg["From"] = afzender
    msg["To"] = aan
    # Threading-headers (In-Reply-To/References) bij een antwoord op een
    # bestaande mail, zodat het bij de ontvanger netjes onder de thread hangt.
    for sleutel, waarde in (extra_headers or {}).items():
        if waarde:
            msg[sleutel] = waarde
    if cc:
        msg["Cc"] = ", ".join(cc)
    bcc_adressen = bcc if bcc is not None else config.email_bcc
    if bcc_adressen:
        msg["Bcc"] = ", ".join(bcc_adressen)
        # Reageert de huurder op deze mail, dan moet dat rechtstreeks bij de
        # beheerder(s) terechtkomen (dezelfde adressen als de BCC) - niet
        # alleen in de info@-mailbox belanden, die niemand dagelijks leest.
        msg["Reply-To"] = ", ".join(bcc_adressen)
    msg.set_content(tekst)
    msg.add_alternative(html or tekst_naar_html(tekst), subtype="html")
    for naam, mimetype, inhoud in bijlagen or []:
        hoofdtype, _, subtype = mimetype.partition("/")
        msg.add_attachment(inhoud, maintype=hoofdtype or "application", subtype=subtype or "octet-stream", filename=naam)

    try:
        if config.smtp_port == 465:
            with smtplib.SMTP_SSL(config.smtp_host, config.smtp_port, timeout=20) as smtp:
                smtp.login(config.smtp_username, config.smtp_password)
                smtp.send_message(msg)
        else:
            with smtplib.SMTP(config.smtp_host, config.smtp_port, timeout=20) as smtp:
                smtp.starttls()
                smtp.login(config.smtp_username, config.smtp_password)
                smtp.send_message(msg)
    except (smtplib.SMTPException, OSError) as exc:
        raise MailError(f"Versturen via SMTP is mislukt: {exc}") from exc
