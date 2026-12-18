"""Configuratie voor de kamerverhuur-scanner, geladen uit omgevingsvariabelen (.env).

Instellingen die voor alle panden gelden (dit bestand). Instellingen die per
pand verschillen (welke sheet, welke bunq-rekening, welke Drive-map) staan
in properties.json - zie kamerverhuur_scanner/properties.py.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from decimal import Decimal


class ConfigError(RuntimeError):
    """Ontbrekende of ongeldige configuratie in .env."""


def _require(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise ConfigError(
            f"Omgevingsvariabele '{name}' ontbreekt of is leeg. "
            f"Controleer je .env bestand (zie .env.example)."
        )
    return value


@dataclass(frozen=True)
class Config:
    google_service_account_file: str
    properties_file: str

    bunq_conf_file: str
    bunq_environment: str
    bunq_api_key: str | None

    users_file: str
    flask_secret_key: str

    bedrag_tolerantie: Decimal
    # Niet meer gebruikt door de matchlogica zelf (die hanteert nu een vaste
    # regel: 1e t/m 17e van de maand telt voor die maand, 18e t/m einde van de
    # maand voor de maand erna - zie runner.py:_effectieve_maand). Blijft hier
    # staan zodat een bestaande .env met VOORUITBETALING_DAGEN niet stukloopt.
    vooruitbetaling_dagen: int

    # Map waar de "laatste controle"-cache (laatste_resultaat_<pand>.json) in
    # wordt opgeslagen. Moet op een blijvend gekoppeld volume staan (zie
    # deploy/app.env: STATE_DIR=/app/data) - anders is de Betalingen-pagina na
    # elke herbuild/deploy weer leeg, ook al is er niets echt kwijt.
    state_dir: str = "."

    # E-mail (betaalherinnering/ingebrekestelling) - optioneel, alleen nodig
    # als je die knoppen op de Betalingen-pagina gebruikt.
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_username: str | None = None
    smtp_password: str | None = None
    smtp_from_email: str | None = None
    smtp_from_naam: str = "Steenhub"
    email_bcc: list[str] = field(default_factory=list)
    # Aparte, smallere BCC-lijst voor de "opnieuw mailen"-herinneringen bij
    # het ondertekenen (zie webapp/ondertekenen.py) - die gaan bewust niet
    # naar alle mede-eigenaren in EMAIL_BCC, alleen naar de beheerder. Valt
    # terug op email_bcc als deze niet gezet is.
    email_bcc_beheerder: list[str] = field(default_factory=list)

    # Voor het optionele AI-uitlezen van geuploade documenten (zie
    # kamerverhuur_scanner/document_ai.py) - alleen nodig als je die functie gebruikt.
    anthropic_api_key: str | None = None
    anthropic_model: str = "claude-sonnet-5"

    # rclone-remote (bv. "gdrive:vastgoed") voor het automatisch wegschrijven
    # van getekende contracten naar Drive - zie kamerverhuur_scanner/drive_sync.py.
    # Optioneel: zonder deze instelling doet die module gewoon niets.
    rclone_remote: str | None = None

    # IMAP-host van het info@-postvak (webapp/postvak.py; zelfde creds als SMTP).
    steenhub_imap_host: str = "imap.strato.com"

    # Verwarmingsmodule (Tado): pad naar het refresh-token-bestand (device-flow,
    # zie scripts/verwarming_login.py). Leeg = <state_dir>/tado_token.json. Het
    # token zelf staat op de VPS (data-volume), nooit in git.
    tado_token_file: str | None = None

    # Verwarmingsmodule (evohome/Honeywell): gewone Total Connect Comfort-inlog.
    # Leeg = evohome uit. evohome_skip_locaties = komma-gescheiden locatie-namen
    # of -id's die we negeren (bv. een verkocht pand).
    evohome_username: str | None = None
    evohome_password: str | None = None
    evohome_token_file: str | None = None
    evohome_skip_locaties: str = ""

    @staticmethod
    def load() -> "Config":
        return Config(
            google_service_account_file=_require("GOOGLE_SERVICE_ACCOUNT_FILE"),
            properties_file=os.environ.get("PROPERTIES_FILE", "properties.json").strip(),
            bunq_conf_file=_require("BUNQ_CONF_FILE"),
            bunq_environment=os.environ.get("BUNQ_ENVIRONMENT", "PRODUCTION").strip().upper(),
            bunq_api_key=os.environ.get("BUNQ_API_KEY", "").strip() or None,
            users_file=os.environ.get("USERS_FILE", "users.json").strip(),
            flask_secret_key=_require("FLASK_SECRET_KEY"),
            bedrag_tolerantie=Decimal(os.environ.get("BEDRAG_TOLERANTIE_CENT", "1")) / Decimal(100),
            vooruitbetaling_dagen=int(os.environ.get("VOORUITBETALING_DAGEN", "14")),
            state_dir=os.environ.get("STATE_DIR", ".").strip() or ".",
            smtp_host=os.environ.get("SMTP_HOST", "").strip() or None,
            smtp_port=int(os.environ.get("SMTP_PORT", "587").strip() or "587"),
            smtp_username=os.environ.get("SMTP_USERNAME", "").strip() or None,
            smtp_password=os.environ.get("SMTP_PASSWORD", "").strip() or None,
            smtp_from_email=os.environ.get("SMTP_FROM_EMAIL", "").strip() or None,
            smtp_from_naam=os.environ.get("SMTP_FROM_NAAM", "Steenhub").strip(),
            email_bcc=[e.strip() for e in os.environ.get("EMAIL_BCC", "").split(",") if e.strip()],
            email_bcc_beheerder=[
                e.strip() for e in os.environ.get("EMAIL_BCC_BEHEERDER", "").split(",") if e.strip()
            ],
            anthropic_api_key=os.environ.get("ANTHROPIC_API_KEY", "").strip() or None,
            anthropic_model=os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5").strip() or "claude-sonnet-5",
            rclone_remote=os.environ.get("RCLONE_REMOTE", "").strip() or None,
            steenhub_imap_host=os.environ.get("STEENHUB_IMAP_HOST", "imap.strato.com").strip() or "imap.strato.com",
            tado_token_file=os.environ.get("TADO_TOKEN_FILE", "").strip() or None,
            evohome_username=os.environ.get("EVOHOME_USERNAME", "").strip() or None,
            evohome_password=os.environ.get("EVOHOME_PASSWORD", "").strip() or None,
            evohome_token_file=os.environ.get("EVOHOME_TOKEN_FILE", "").strip() or None,
            evohome_skip_locaties=os.environ.get("EVOHOME_SKIP_LOCATIES", "").strip(),
        )

    def tado_token_pad(self) -> str:
        """Pad naar het Tado-refresh-token - expliciet ingesteld of standaard in state_dir."""
        return self.tado_token_file or os.path.join(self.state_dir, "tado_token.json")

    def evohome_token_pad(self) -> str:
        """Pad naar het evohome-token - expliciet ingesteld of standaard in state_dir."""
        return self.evohome_token_file or os.path.join(self.state_dir, "evohome_token.json")
