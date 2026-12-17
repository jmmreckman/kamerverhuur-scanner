"""Flask-website voor meerdere panden: dashboard, kamers, betalingen-check,
contracten en documenten, per pand. Login is beperkt tot de gebruikers in
users.json, elk met eigen pand-toegang (zie webapp/auth.py).

Starten (development): python -m webapp.app
Starten (productie): zie README (gunicorn + webapp.app:create_app()).
"""
from __future__ import annotations

import dataclasses
import json
import logging
import mimetypes
import re
import secrets
import threading
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from functools import wraps
from pathlib import Path

from dotenv import load_dotenv
from flask import Flask, Response, abort, flash, g, jsonify, redirect, render_template, request, session, url_for
from flask_login import LoginManager, current_user, login_required, login_user, logout_user
from werkzeug.datastructures import ImmutableMultiDict
from werkzeug.middleware.proxy_fix import ProxyFix

from kamerverhuur_scanner import (
    aanwezigheid, document_ai, drive_browse, drive_sync, huuroverzicht, mail_voorkeuren,
    state, verwarming_db, verwarming_regels, winst,
)
from kamerverhuur_scanner import aandacht, bankkoppeling, db, enable_banking, kamer_hernoemen, kamernet_db
from kamerverhuur_scanner.config import Config, ConfigError
from kamerverhuur_scanner.lokale_media import LokaleMediaClient
from kamerverhuur_scanner.mailer import MailError, verstuur_email
from kamerverhuur_scanner.matcher import betaling_matcht_naam
from kamerverhuur_scanner.models import Status, Tenant
from kamerverhuur_scanner.properties import find_pand, splits_verhuurder_regel
from kamerverhuur_scanner.runner import (
    backfill_geschiedenis,
    bereken_winstoverzicht,
    run_check,
    verwachte_huurinkomsten_specificatie,
)
# De gegevens staan sinds nov 2026 in de eigen SQLite-hoofddatabase (zie
# kamerverhuur_scanner/db.py), niet meer in Google Sheets. DbClient is een
# drop-in vervanger van de oude SheetClient (zelfde methodes/retourtypes), dus
# we importeren 'm onder die naam en laten alle `SheetClient(config, pand)`-
# aanroepen hieronder ongemoeid. sheet_id_uit_invoer blijft uit sheet_client
# komen (puur, pelt een geplakte Google-Sheet-link terug tot het ID - alleen
# nog relevant voor het legacy-veld in het pand-formulier/de back-up).
from kamerverhuur_scanner.db_client import DbClient as SheetClient
from kamerverhuur_scanner.sheet_client import sheet_id_uit_invoer
from kamerverhuur_scanner.utils import format_bedrag_nl, parse_bedrag, straatnaam

from . import (
    ads, afwijzing, bezichtiging, communicatie_ai, communicatie_db, contracts,
    documentverzoek, ondertekenen, tekenportaal, whatsapp_import, wwso,
)
from .aanmeldingen import (
    AanmeldingFout,
    bouw_aanmelding_bevestigingsmail,
    bouw_nieuwe_aanmelding_mail,
    valideer_en_bouw,
)
from .aanzegging import bereken_aanzeg_status
from .auth import User, load_users, save_users, user_uit_gegevens, verify_login, zet_gebruiker, zet_mail_voorkeuren
from .reliability import bereken_betrouwbaarheid, voeg_actuele_maand_toe
from .reminders import bouw_herinnering, bouw_ingebrekestelling
from .throttle import LoginThrottle

load_dotenv()

# De "hoofdgebruiker": alleen dit account ziet de knop + pagina met het
# login-logboek van testaccounts (zie test_account_logboek()).
HOOFDGEBRUIKER = "jmmreckman"

# Inlog-throttling (brute-force-rem): de pure teller-logica staat los-testbaar
# in webapp/throttle.py. Hier één gedeelde instantie voor de login-route.
_login_throttle = LoginThrottle()


def _client_ip() -> str:
    """Het echte bezoekers-IP. ProxyFix (x_for=1) heeft request.remote_addr al
    op de eerste X-Forwarded-For-waarde gezet; dit is dus het IP van de bezoeker
    en niet dat van Caddy."""
    return request.remote_addr or "onbekend"

# Zonder dit staat het root-logniveau standaard op WARNING, waardoor alle
# logger.info()-regels in kamerverhuur_scanner (bv. run_check() tijdens "Nu
# controleren") nooit in de gunicorn/docker-logs verschijnen - main.py en de
# scripts/-CLI's zetten dit zelf al bij het opstarten, maar de webapp draait
# via gunicorn "webapp.app:create_app()" en komt hier nooit langs.
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")


def create_app(config: Config | None = None) -> Flask:
    app = Flask(__name__)
    # Achter Caddy (reverse proxy) staat request.remote_addr anders op het
    # interne Docker-IP van Caddy i.p.v. het echte bezoekers-IP - cruciaal
    # voor de audit-trail bij het elektronisch ondertekenen van contracten
    # (zie webapp/ondertekenen.py). x_for=1 vertrouwt precies één hop.
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    if config is None:
        try:
            config = Config.load()
        except ConfigError as exc:
            raise SystemExit(f"Configuratiefout: {exc}") from exc

    db.verbind(config).close()  # initialiseert de hoofddatabase (schema) bij het starten

    def _properties() -> list:
        # Steeds opnieuw uit de hoofddatabase lezen (net als users.json) zodat
        # wijzigingen via "Panden beheren" meteen gelden, zonder de app te
        # herstarten. Een lege database (nog geen panden) is geldig.
        return db.laad_panden(config)

    def _comm_db():
        """Verbinding met de communicatie-/onderhoudsdatabase (SQLite in state_dir),
        lui geopend per request en aan het eind van de request automatisch gesloten.
        Alleen de communicatie-/onderhoudsroutes raken dit aan - andere pagina's
        openen dus niets."""
        db = getattr(g, "_comm_db_conn", None)
        if db is None:
            db = communicatie_db.verbind(communicatie_db.pad(config.state_dir))
            g._comm_db_conn = db
        return db

    @app.teardown_appcontext
    def _sluit_comm_db(_exc):
        db = getattr(g, "_comm_db_conn", None)
        if db is not None:
            db.close()

    def _verwarming_db():
        """Verbinding met de verwarmingsdatabase (SQLite in state_dir), lui
        geopend per request en aan het eind automatisch gesloten. Alleen de
        verwarmingsroutes raken dit aan."""
        db = getattr(g, "_verw_db_conn", None)
        if db is None:
            db = verwarming_db.verbind(verwarming_db.pad(config.state_dir))
            g._verw_db_conn = db
        return db

    @app.teardown_appcontext
    def _sluit_verwarming_db(_exc):
        db = getattr(g, "_verw_db_conn", None)
        if db is not None:
            db.close()

    app.secret_key = config.flask_secret_key

    # Veilige sessiecookie-instellingen. HTTPONLY houdt de cookie buiten bereik
    # van JavaScript; SAMESITE=Lax beschermt tegen de meeste CSRF (een POST vanaf
    # een andere site stuurt de sessiecookie niet mee) zonder dat gewone
    # navigatie/links breken.
    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
    )

    @app.before_request
    def _cookie_secure_bij_https():
        # SECURE (cookie alleen over https) zetten we per request op basis van of
        # de verbinding echt https is. In productie staat de site achter Caddy met
        # gedwongen https (ProxyFix leidt dit af uit X-Forwarded-Proto), dus dan
        # krijgt de sessiecookie de Secure-vlag. Onder tests/lokaal (http) blijft
        # 'ie uit, zodat de werkzeug-testclient de cookie niet wegfiltert.
        app.config["SESSION_COOKIE_SECURE"] = request.is_secure

    @app.after_request
    def _beveiligingsheaders(response: Response) -> Response:
        """Een paar standaard beveiligingsheaders die de browser aanzetten.
        Onzichtbaar voor de gebruiker; breekt niets aan de werking."""
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        if request.is_secure:
            response.headers.setdefault(
                "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
            )
        return response

    @app.template_filter("eur")
    def eur(value) -> str:
        return f"€{format_bedrag_nl(Decimal(str(value)))}"

    @app.template_filter("status_klasse")
    def status_klasse(status_tekst: str) -> str:
        return "status-" + status_tekst.lower().replace(" ", "-")

    @app.template_filter("hexkleur")
    def hexkleur(waarde) -> str:
        """Geeft de waarde alleen terug als het een geldige 6-cijferige hexkleur is,
        anders een lege string - zodat een pandkleur veilig in inline CSS gebruikt
        kan worden (base.html/pand_kiezer.html)."""
        if isinstance(waarde, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", waarde.strip()):
            return waarde.strip()
        return ""

    @app.template_filter("korte_pandnaam")
    def korte_pandnaam(naam: str) -> str:
        """De straatnaam als korte pandaanduiding: 'Burgemeester Baumannlaan 70b'
        -> 'Baumannlaan', 'Mahoniestraat 15' -> 'Mahoniestraat'."""
        woorden = [w for w in (naam or "").split() if not any(c.isdigit() for c in w)]
        return woorden[-1] if woorden else (naam or "")

    app.add_template_filter(straatnaam, "straatnaam")

    @app.template_filter("pand_afkorting")
    def pand_afkorting(pand) -> str:
        """De ingestelde afkorting (bv. 'BAU'), anders de eerste 3 letters van de
        korte pandnaam in hoofdletters."""
        return (getattr(pand, "afkorting", "") or korte_pandnaam(pand.naam)[:3]).upper()

    _MAAND_NAMEN = [
        "januari", "februari", "maart", "april", "mei", "juni",
        "juli", "augustus", "september", "oktober", "november", "december",
    ]

    @app.template_filter("maandnaam")
    def maandnaam(waarde: str) -> str:
        try:
            jaar, maand = waarde.split("-")
            return f"{_MAAND_NAMEN[int(maand) - 1]} {jaar}"
        except (ValueError, IndexError):
            return waarde

    login_manager = LoginManager()
    login_manager.login_view = "login"
    login_manager.init_app(app)

    @login_manager.user_loader
    def load_user(username: str) -> User | None:
        users = load_users(config.users_file)
        gebruiker = users.get(username)
        return user_uit_gegevens(username, gebruiker) if gebruiker else None

    @app.before_request
    def _laad_pand_en_check_toegang():
        if not request.view_args or "pand_slug" not in request.view_args:
            return None
        pand_slug = request.view_args["pand_slug"]
        pand = find_pand(_properties(), pand_slug)
        if pand is None:
            abort(404, f"Pand '{pand_slug}' bestaat niet.")
        g.pand = pand
        if not current_user.is_authenticated:
            return None  # login_required op de route zorgt voor de redirect naar /login
        if not current_user.heeft_toegang(pand_slug):
            return render_template("geen_toegang.html", pand=pand), 403
        return None

    # Endpoints die een testaccount wél zelf mag uitvoeren (alles wat geen echte,
    # onomkeerbare of naar-buiten-tredende actie is): uitloggen en de eigen
    # mailvoorkeuren instellen (zodat een testaccount met een e-mailadres gewoon
    # meldingen kan aanzetten). Al het overige POST'en wordt geblokkeerd.
    _TESTACCOUNT_TOEGESTANE_ACTIES = {"logout", "mail_voorkeuren_overzicht"}

    @app.before_request
    def _blokkeer_echte_acties_voor_testaccount():
        """Een testaccount mag alles zien en elke pagina/flow doorlopen, maar op
        het moment dat een stap 'echt' wordt (mail versturen, iets opslaan/
        wijzigen/verwijderen, een gebruiker/pand beheren) grijpen we in met een
        waarschuwing i.p.v. de actie uit te voeren. Bewust default-deny op alle
        schrijf-methodes met een kleine witte lijst, zodat een nieuwe 'echte'
        knop nooit per ongeluk tóch voor een testaccount werkt."""
        if request.method not in ("POST", "PUT", "PATCH", "DELETE"):
            return None
        if not current_user.is_authenticated or not current_user.is_test_account():
            return None
        if request.endpoint in _TESTACCOUNT_TOEGESTANE_ACTIES:
            return None
        boodschap = (
            "Dit is een testaccount - deze stap wordt niet echt uitgevoerd. "
            "Je kunt alles bekijken en doorlopen, maar mails, wijzigingen en "
            "verwijderingen worden bewust geblokkeerd."
        )
        if request.accept_mimetypes.accept_json and not request.accept_mimetypes.accept_html:
            return jsonify({"fout": boodschap, "testaccount": True}), 403
        flash(boodschap)
        return redirect(request.referrer or url_for("start"))

    @app.before_request
    def _log_testaccount_activiteit():
        """Legt elke paginaweergave van een ingelogd testaccount vast, zodat de
        hoofdgebruiker (zie test_account_logboek()) niet alleen het ene
        inlogmoment ziet maar echt hoe vaak/lang/waar een tester rondkijkt.
        Alleen GET-pagina's (geen static, geen schrijf-acties) en alleen
        testaccounts - voor gewone gebruikers gebeurt hier niets."""
        if request.method != "GET" or request.endpoint in (None, "static"):
            return None
        if not current_user.is_authenticated or not current_user.is_test_account():
            return None
        state.log_testaccount_activiteit(current_user.id, request.remote_addr, request.path, config.state_dir)
        return None

    # Endpoints met alléén pand_slug als dynamisch urldeel worden 1-op-1
    # hergebruikt bij het wisselen van pand (zie _pand_wissel_url()). Voor
    # detailpagina's (kamer/contract/document/etc., die een extra urldeel
    # hebben dat niet vanzelfsprekend ook bestaat bij het andere pand) valt
    # dit terug op de overzichtspagina van diezelfde sectie, aan de hand van
    # het eerste urldeel na "/pand/<pand_slug>/".
    _PAND_SECTIE_OVERZICHT = {
        "": "dashboard", "dashboard": "dashboard", "huuropzegging": "huuropzegging",
        "kamers": "kamers_overzicht", "huurders": "huurders", "betalingen": "betalingen",
        "contracten": "contracten_overzicht", "documenten": "documenten",
        "aanmeldingen": "aanmeldingen_overzicht",
    }

    def _pand_sectie_overzicht_endpoint() -> str:
        pand = getattr(g, "pand", None)
        if pand is None:
            return "dashboard"
        prefix = f"/pand/{pand.slug}/"
        if not request.path.startswith(prefix):
            return "dashboard"
        sectie = request.path[len(prefix):].split("/", 1)[0]
        return _PAND_SECTIE_OVERZICHT.get(sectie, "dashboard")

    def _pand_wissel_url(doelpand_slug: str) -> str:
        """URL voor het wisselen van pand via de dropdown in de navigatie -
        blijft zoveel mogelijk op dezelfde (soort) pagina staan i.p.v. altijd
        terug te vallen op het dashboard van het andere pand."""
        if request.endpoint == "pand_bewerken":
            return url_for("pand_bewerken", slug=doelpand_slug)
        if request.endpoint and request.view_args and set(request.view_args) == {"pand_slug"}:
            return url_for(request.endpoint, pand_slug=doelpand_slug)
        return url_for(_pand_sectie_overzicht_endpoint(), pand_slug=doelpand_slug)

    @app.context_processor
    def _template_context():
        eigen_panden = []
        alle_panden = []
        if current_user.is_authenticated:
            alle_panden = _properties()
            eigen_panden = [p for p in alle_panden if current_user.heeft_toegang(p.slug)]
        return {
            "eigen_panden": eigen_panden, "alle_panden": alle_panden, "huidig_pand": getattr(g, "pand", None),
            "pand_wissel_url": _pand_wissel_url,
            "huidig_jaar": date.today().year,
            "kamernet_beschikbaar": _volledige_toegang(),
        }

    def _kamer_of_404(sheet: SheetClient, kamer_naam: str) -> Tenant:
        for kamer in sheet.get_kamers():
            if kamer.kamer == kamer_naam:
                return kamer
        # Hernoemde kamer (zie kamerverhuur_scanner/kamer_hernoemen.py): een oude
        # link - bv. een gedeelde aanbod-URL of een bladwijzer - stuurt door naar
        # dezelfde pagina onder de nieuwe naam.
        nieuw = kamer_hernoemen.nieuwe_naam(config.state_dir, g.pand.slug, kamer_naam)
        if nieuw and request.endpoint and "kamer_naam" in (request.view_args or {}):
            doel = url_for(request.endpoint, **{**request.view_args, "kamer_naam": nieuw}, **request.args)
            abort(redirect(doel, code=301 if request.method == "GET" else 307))
        abort(404, f"Kamer '{kamer_naam}' niet gevonden.")

    def _aanbod_media(pand=None) -> LokaleMediaClient:
        return LokaleMediaClient(config, pand or g.pand, "aanbod")

    # Breedtes voor de ?size=-varianten: thumb voor de kaartjes/grids, web voor de
    # detail-/lightbox-weergave. Zonder ?size= wordt het origineel geserveerd.
    _MEDIA_BREEDTES = {"thumb": 500, "web": 1600}

    def _serveer_media(media_client: LokaleMediaClient, kamer_naam: str, file_id: str) -> Response:
        """Serveert een aanbod-foto/video, desgevraagd als verkleinde WebP-variant
        (?size=thumb|web). Lang + immutable cachen: id+size is uniek per upload, dus de
        browser hoeft 'm nooit opnieuw op te halen."""
        size = request.args.get("size")
        breedte = _MEDIA_BREEDTES.get(size)
        if breedte:
            gevonden = media_client.lees_variant(kamer_naam, file_id, breedte)
            if not gevonden:
                abort(404)
            mimetype, inhoud = gevonden
        else:
            rauw = media_client.lees_bestand(kamer_naam, file_id)
            if not rauw:
                abort(404)
            _naam, mimetype, inhoud = rauw
        return Response(inhoud, mimetype=mimetype, headers={"Cache-Control": "public, max-age=31536000, immutable"})

    def _aanmeldingen_media(pand=None) -> LokaleMediaClient:
        return LokaleMediaClient(config, pand or g.pand, "aanmeldingen")

    def _lees_aanbod_media_veilig(kamer_naam: str) -> list:
        """Haalt de geüploade foto's/video's op voor "Aanbod beheren" - vangt
        een fout af (bv. een beschadigd .meta-bestand, of een schijf-/
        bestandssysteemhapering) zodat één probleembestand niet de hele
        "Aanbod beheren"-pagina laat crashen (kale 500-fout), alleen een
        lege/onvolledige lijst laat zien met een duidelijke melding."""
        try:
            return _aanbod_media().list_bestanden(kamer_naam)
        except Exception:
            app.logger.exception("Ophalen van aanbod-media voor kamer %s is mislukt.", kamer_naam)
            flash("De lijst met foto's/video's kon niet volledig geladen worden - de rest van de pagina werkt gewoon.")
            return []

    def admin_required(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not current_user.mag_gebruikers_beheren():
                flash("Je hebt geen toegang tot gebruikersbeheer.")
                return redirect(url_for("start"))
            return view(*args, **kwargs)
        return wrapped

    # --- Login/logout ---

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            ip = _client_ip()
            if _login_throttle.geblokkeerd(ip):
                flash("Te veel mislukte inlogpogingen. Wacht een paar minuten en probeer het opnieuw.")
                return render_template("login.html"), 429
            username = request.form.get("username", "").strip()
            password = request.form.get("password", "")
            users = load_users(config.users_file)
            if verify_login(users, username, password):
                _login_throttle.wis(ip)
                login_user(user_uit_gegevens(username, users[username]))
                return redirect(url_for("start"))
            _login_throttle.registreer_mislukt(ip)
            flash("Onjuiste gebruikersnaam of wachtwoord.")
        return render_template("login.html")

    @app.route("/logout")
    @login_required
    def logout():
        logout_user()
        return redirect(url_for("login"))

    # --- Mailvoorkeuren (zelfbediening: welke soorten BCC/meldingen wil ik) ---

    @app.route("/account/mail-voorkeuren", methods=["GET", "POST"])
    @login_required
    def mail_voorkeuren_overzicht():
        users = load_users(config.users_file)
        gebruiker = users.get(current_user.id, {})
        if request.method == "POST":
            email = request.form.get("email", "").strip()
            if email and "@" not in email:
                flash("Vul een geldig e-mailadres in (of laat het leeg).")
            else:
                voorkeuren = {
                    type_key: request.form.get(f"voorkeur_{type_key}") == "on"
                    for type_key in mail_voorkeuren.NOTIFICATIE_TYPES
                }
                zet_mail_voorkeuren(users, current_user.id, email, voorkeuren)
                save_users(config.users_file, users)
                flash("Mailvoorkeuren opgeslagen.")
                return redirect(url_for("mail_voorkeuren_overzicht"))
        return render_template(
            "mail_voorkeuren.html", types=mail_voorkeuren.NOTIFICATIE_TYPES, email=gebruiker.get("email") or "",
            voorkeuren={k: mail_voorkeuren.wil_ontvangen(gebruiker, k) for k in mail_voorkeuren.NOTIFICATIE_TYPES},
        )

    def _ontvangers(pand_slug: str, type_key: str, basis: list[str]) -> list[str]:
        """Past de mailvoorkeuren van gebruikers met een account toe op
        `basis` (de bestaande EMAIL_BCC/EMAIL_BCC_BEHEERDER/extra_bcc-lijst)
        - zie kamerverhuur_scanner/mail_voorkeuren.py. `pand_slug` bewust
        expliciet (i.p.v. impliciet g.pand) - deze functie wordt ook gebruikt
        vanuit /tekenen/<token>, een publieke route zonder pand_slug in de
        URL, waar g.pand niet gezet wordt (zie _laad_pand_en_check_toegang())."""
        return mail_voorkeuren.ontvangers(load_users(config.users_file), pand_slug, type_key, basis)

    # --- Pandkiezer (landingspagina na het inloggen) ---

    @app.route("/")
    @login_required
    def start():
        eigen_panden = [p for p in _properties() if current_user.heeft_toegang(p.slug)]
        if len(eigen_panden) == 1:
            return redirect(url_for("dashboard", pand_slug=eigen_panden[0].slug))
        volgorde = state.laad_pand_volgorde(current_user.id, config.state_dir)
        eigen_panden = state.sorteer_op_volgorde(eigen_panden, volgorde)
        zichtbaar, taken, _verborgen = _aandacht_overzicht(eigen_panden)
        return render_template("pand_kiezer.html", panden=eigen_panden, aandacht=zichtbaar, taken=taken)

    # --- Wat vraagt aandacht ---
    # Elke melding is een dict {sleutel, pand_slug, soort, tekst, url}. Weggeklikte
    # meldingen en eigen taken staan in kamerverhuur_scanner/aandacht.py.

    def _aandacht_meldingen(panden: list) -> tuple[list[dict], set[str]]:
        """Alle meldingen voor deze panden + de set panden ('' = pandoverstijgend)
        waarvan alles goed gelezen is (voor het opruimen van verborgen sleutels)."""
        sig = _aandacht_goedkope_signalen(panden)
        meldingen: list[dict] = []
        bekeken = {""} | {p.slug for p in panden}

        def m(soort, slug, details, tekst, url):
            meldingen.append({"sleutel": f"{soort}|{slug}|{details}", "pand_slug": slug,
                              "soort": soort, "tekst": tekst, "url": url})

        if sig["concepten"]:
            m("Communicatie", "", sig["concepten"], f"{sig['concepten']} concept(en) te keuren", url_for("acties_overzicht"))
        for o in sig["onderhoud_open"]:
            m("Onderhoud", o["pand_slug"], o["aantal"], f"{o['aantal']} openstaande klus(sen)",
              url_for("onderhoud_overzicht", pand=o["pand_slug"]) if o["pand_slug"] else url_for("onderhoud_overzicht"))
        maand = date.today().strftime("%Y-%m")
        for b in sig["betaal_achter"]:
            m("Betaling", b["pand_slug"], f"{maand}|{','.join(sorted(b['kamers']))}",
              "achterstand: " + ", ".join(b["kamers"]), url_for("betalingen", pand_slug=b["pand_slug"]))
        for w in sig["verwarming_warm"]:
            m("Verwarming", w["pand_slug"], f"{w['provider']}-{w['home_id']}-{w['zone_id']}",
              f"{w['kamer']} stookt al dagen hoog (gem. {w['gem']}°) - overweeg een terugschakel-regel",
              url_for("verwarming_zone", pand_slug=w["pand_slug"], provider=w["provider"], home_id=w["home_id"], zone_id=w["zone_id"]))
        for v in sig["verwarming_vocht"]:
            m("Vocht", v["pand_slug"], f"{v['provider']}-{v['home_id']}-{v['zone_id']}",
              f"{v['kamer']} is al dagen vochtig (gem. {v['gem']}%, piek {v['piek']}%) - schimmelrisico, check de ventilatie",
              url_for("verwarming_zone", pand_slug=v["pand_slug"], provider=v["provider"], home_id=v["home_id"], zone_id=v["zone_id"]))
        for p in panden:
            sessie = enable_banking.sessie_voor(config.state_dir, p.bunq_rekening_iban) if not p.heeft_bunq_rekening else None
            tot = enable_banking.geldig_tot(sessie)
            if tot and (tot - date.today()).days <= 14:
                dagen = (tot - date.today()).days
                m("Bankkoppeling", p.slug, tot.isoformat(),
                  "bankkoppeling verlopen - opnieuw koppelen" if dagen < 0 else f"bankkoppeling verloopt over {dagen} dagen - opnieuw koppelen",
                  url_for("betalingen", pand_slug=p.slug))
        for p in panden:
            try:
                kamers = SheetClient(config, p).get_kamers()
            except Exception:
                app.logger.exception("Aandacht-signalen ophalen voor pand %s mislukt.", p.slug)
                bekeken.discard(p.slug)
                continue
            for k in kamers:
                url = url_for("kamer_detail", pand_slug=p.slug, kamer_naam=k.kamer)
                if not k.naam:
                    m("Lege kamer", p.slug, k.kamer, k.kamer, url)
                    continue
                st = bereken_aanzeg_status(k.contract_einddatum)
                if st and 0 <= st.dagen_tot_einddatum <= _AANZEG_TEGEL_DAGEN:
                    m("Contract loopt af", p.slug, f"{k.kamer}|{k.contract_einddatum}",
                      f"{k.kamer} ({st.dagen_tot_einddatum} dagen)", url)
        return meldingen, bekeken

    def _aandacht_overzicht(panden: list) -> tuple[list[dict], list[dict], list[dict]]:
        """(zichtbare meldingen, eigen taken, verborgen meldingen) voor de huidige
        gebruiker. Verborgen sleutels van voorbije situaties worden opgeruimd."""
        meldingen, bekeken = _aandacht_meldingen(panden)
        aandacht.ruim_verborgen_op(config.state_dir, {x["sleutel"] for x in meldingen}, bekeken)
        data = aandacht.laad(config.state_dir)
        verborgen = data["verborgen"]
        zichtbaar = [x for x in meldingen if x["sleutel"] not in verborgen]
        weg = [dict(x, verborgen_op=verborgen[x["sleutel"]]["op"]) for x in meldingen if x["sleutel"] in verborgen]
        slugs = {p.slug for p in panden}
        taken = [t for t in data["taken"]
                 if (t.get("pand_slug") in slugs) or (not t.get("pand_slug") and _volledige_toegang())]
        return zichtbaar, taken, weg

    @app.route("/aandacht")
    @login_required
    def aandacht_pagina():
        panden = _toegankelijke_panden()
        zichtbaar, taken, verborgen = _aandacht_overzicht(panden)
        return render_template("aandacht.html", panden=panden, aandacht=zichtbaar, taken=taken, verborgen=verborgen)

    @app.route("/aandacht/verbergen", methods=["POST"])
    @login_required
    def aandacht_verbergen():
        sleutel = request.form.get("sleutel", "")
        slug = aandacht.pand_van_sleutel(sleutel)
        if sleutel and (current_user.heeft_toegang(slug) if slug else _volledige_toegang()):
            aandacht.verberg(config.state_dir, sleutel, request.form.get("tekst", ""))
        return redirect(url_for("aandacht_pagina"))

    @app.route("/aandacht/terugzetten", methods=["POST"])
    @login_required
    def aandacht_terugzetten():
        sleutel = request.form.get("sleutel", "")
        slug = aandacht.pand_van_sleutel(sleutel)
        if sleutel and (current_user.heeft_toegang(slug) if slug else _volledige_toegang()):
            aandacht.herstel(config.state_dir, sleutel)
        return redirect(url_for("aandacht_pagina") + "#verborgen")

    @app.route("/aandacht/taak", methods=["POST"])
    @login_required
    def aandacht_taak_toevoegen():
        slug = request.form.get("pand_slug", "")
        if slug and not current_user.heeft_toegang(slug):
            abort(403)
        if not slug and not _volledige_toegang():
            abort(403)
        if not aandacht.voeg_taak_toe(config.state_dir, request.form.get("tekst", ""), slug):
            flash("Vul een omschrijving van de taak in.")
        return redirect(url_for("aandacht_pagina"))

    @app.route("/aandacht/taak/<taak_id>/klaar", methods=["POST"])
    @login_required
    def aandacht_taak_klaar(taak_id: str):
        taak = next((t for t in aandacht.laad(config.state_dir)["taken"] if t.get("id") == taak_id), None)
        if taak is None:
            abort(404)
        slug = taak.get("pand_slug") or ""
        if not (current_user.heeft_toegang(slug) if slug else _volledige_toegang()):
            abort(403)
        aandacht.verwijder_taak(config.state_dir, taak_id)
        return redirect(url_for("aandacht_pagina"))

    def _aandacht_goedkope_signalen(panden: list) -> dict:
        """De ruwe signalen uit de lokale databases/state: concepten in de wachtrij,
        open onderhoudsklussen, betaalachterstanden (opgeslagen betaalcontrole) en
        verwarming/vocht. Lege kamers/aflopende contracten: _aandacht_meldingen."""
        slugs = [p.slug for p in panden]
        db = _comm_db()
        # Per pand (zodat elk signaal met het pand-merkje getoond kan worden).
        betaal_achter = []
        for p in panden:
            cache = state.load(p.slug, config.state_dir)
            if cache:
                kamers = [
                    r.get("kamer") or "?" for r in cache.get("resultaten", [])
                    if r.get("status") in ("Nog niet ontvangen", "Te weinig ontvangen")
                ]
                if kamers:
                    betaal_achter.append({"pand_slug": p.slug, "kamers": kamers})
        onderhoud_per_pand: dict[str, int] = {}
        for klus in communicatie_db.lijst_klussen(db, pand_slugs=slugs, alleen_open=True):
            slug = klus["pand_slug"] or ""
            onderhoud_per_pand[slug] = onderhoud_per_pand.get(slug, 0) + 1
        return {
            "concepten": communicatie_db.tel_open_acties(db, pand_slugs=slugs),
            "onderhoud_open": [
                {"pand_slug": slug, "aantal": n} for slug, n in onderhoud_per_pand.items()
            ],
            "betaal_achter": betaal_achter,
            "verwarming_warm": _verwarming_aandacht(panden),
            "verwarming_drempel": 22,
            "verwarming_vocht": _verwarming_vocht_aandacht(panden),
            "vocht_drempel": 70,
        }

    def _verwarming_aandacht(panden: list, drempel: float = 22.0, dagen: float = 2) -> list:
        """Kamers die al `dagen` lang gemiddeld >= `drempel` gemeten zijn én nog geen
        terugschakel-regel hebben - een hint om er misschien een in te stellen."""
        db = _verwarming_db()
        nu = datetime.now(timezone.utc)
        sinds = (nu - timedelta(days=dagen)).isoformat(timespec="seconds")
        span = (nu - timedelta(days=dagen * 0.75)).isoformat(timespec="seconds")
        min_n = max(3, int(dagen * 24 * 0.5))   # genoeg metingen over het venster
        items = []
        for p in panden:
            try:
                for r in verwarming_db.lang_warme_zones(db, p.slug, sinds, span, drempel, min_n):
                    items.append({
                        "pand_slug": p.slug, "pand_naam": p.naam, "provider": r["p"],
                        "home_id": r["h"], "zone_id": r["z"],
                        "kamer": r["kamer"] or r["zn"] or ("zone %s" % r["z"]),
                        "gem": round(r["gem"], 1),
                    })
            except Exception:
                app.logger.exception("Verwarming-aandachtsignaal mislukt voor %s.", p.slug)
        return items

    def _verwarming_vocht_aandacht(panden: list, drempel: float = 70.0, dagen: float = 3) -> list:
        """Kamers die al `dagen` lang gemiddeld >= `drempel`% luchtvochtigheid gemeten zijn:
        aanhoudend vochtig -> schimmelrisico. Korte douche-/kookpieken middelen weg; het gaat
        om het aanhoudende beeld. Alleen Tado-knoppen meten vocht."""
        db = _verwarming_db()
        nu = datetime.now(timezone.utc)
        sinds = (nu - timedelta(days=dagen)).isoformat(timespec="seconds")
        span = (nu - timedelta(days=dagen * 0.75)).isoformat(timespec="seconds")
        min_n = max(3, int(dagen * 24 * 0.5))   # genoeg metingen over het venster
        items = []
        for p in panden:
            try:
                for r in verwarming_db.vochtige_zones(db, p.slug, sinds, span, drempel, min_n):
                    items.append({
                        "pand_slug": p.slug, "pand_naam": p.naam, "provider": r["p"],
                        "home_id": r["h"], "zone_id": r["z"],
                        "kamer": r["kamer"] or r["zn"] or ("zone %s" % r["z"]),
                        "gem": round(r["gem"]), "piek": round(r["piek"]),
                    })
            except Exception:
                app.logger.exception("Vocht-aandachtsignaal mislukt voor %s.", p.slug)
        return items

    # --- Kamernet-reacties (alleen volledige-toegang beheerders; het is één Kamernet-account) ---
    # De gegevens komen uit kamernet.db, gevuld door scripts/kamernet_sync.py in de
    # kamernet-container (cron). De webapp zelf praat nooit met Kamernet.

    def _kamernet_verzoekbestand() -> Path:
        return Path(config.state_dir) / "kamernet" / "ververs"

    @app.route("/kamernet")
    @login_required
    def kamernet_overzicht():
        if not _volledige_toegang():
            abort(403)
        a = request.args

        def _int(naam):
            try:
                return int(a.get(naam)) if a.get(naam) else None
            except ValueError:
                return None

        filt = kamernet_db.Filter(
            listing_id=_int("advertentie"),
            keuze=a.get("keuze") if a.get("keuze") in kamernet_db.KEUZES else None,
            min_leeftijd=_int("min_leeftijd"), max_leeftijd=_int("max_leeftijd"),
            alleen_studenten=a.get("studenten") == "1",
            verhuis_vanaf=a.get("verhuis_vanaf") or None, verhuis_tot=a.get("verhuis_tot") or None,
            min_maanden=_int("min_maanden"), zoek=(a.get("zoek") or "").strip() or None,
        )
        conn = kamernet_db.verbind(config.state_dir)
        try:
            advertenties = kamernet_db.lijst_advertenties(conn)
            reacties = kamernet_db.lijst_reacties(conn, filt)
            status = kamernet_db.lees_status(conn)
        finally:
            conn.close()
        panden = _properties()
        kamers_per_pand = []
        for p in panden:
            try:
                kamers_per_pand.append((p, [k.kamer for k in SheetClient(config, p).get_kamers()]))
            except Exception:
                app.logger.exception("Kamers ophalen voor %s mislukt (Kamernet-koppeling).", p.slug)
        return render_template(
            "kamernet.html", advertenties=advertenties, reacties=reacties, status=status, filt=filt,
            kamers_per_pand=kamers_per_pand, verzoek_loopt=_kamernet_verzoekbestand().exists(),
            panden_op_slug={p.slug: p for p in panden},
        )

    @app.route("/kamernet/ververs", methods=["POST"])
    @login_required
    def kamernet_ververs():
        if not _volledige_toegang():
            abort(403)
        pad = _kamernet_verzoekbestand()
        pad.parent.mkdir(parents=True, exist_ok=True)
        pad.write_text(date.today().isoformat())
        flash("Ophalen aangevraagd - binnen een paar minuten staan de nieuwe reacties hier.")
        return redirect(url_for("kamernet_overzicht"))

    @app.route("/kamernet/koppel/<int:listing_id>", methods=["POST"])
    @login_required
    def kamernet_koppel(listing_id: int):
        if not _volledige_toegang():
            abort(403)
        pand_slug, _, kamer = (request.form.get("koppeling") or "").partition("|")
        conn = kamernet_db.verbind(config.state_dir)
        try:
            kamernet_db.koppel(conn, listing_id, pand_slug or None, kamer or None)
            conn.commit()
        finally:
            conn.close()
        flash("Koppeling opgeslagen." if pand_slug else "Koppeling verwijderd.")
        return redirect(url_for("kamernet_overzicht"))

    @app.route("/kamernet/keuze", methods=["POST"])
    @login_required
    def kamernet_keuze():
        if not _volledige_toegang():
            abort(403)
        keuze = request.form.get("keuze")
        if keuze not in kamernet_db.KEUZES:
            abort(400)
        ids = [int(i) for i in request.form.getlist("reactie") if i.isdigit()]
        if not ids:
            flash("Vink eerst een of meer reacties aan.")
        else:
            conn = kamernet_db.verbind(config.state_dir)
            try:
                n = kamernet_db.zet_keuze(conn, ids, keuze)
                conn.commit()
            finally:
                conn.close()
            flash(f"{n} reactie(s) op '{keuze}' gezet.")
        terug = request.form.get("terug") or ""
        return redirect(terug if terug.startswith("/kamernet") else url_for("kamernet_overzicht"))

    # --- Volledige toegang (beheerder, geen testaccount) ---
    # Het info@-postvak in de app (nav "Mail") is in dec 2026 weggehaald: de Gmail-
    # app is handiger. De IMAP-basislaag webapp/postvak.py (lijst/lezen/markeren/
    # bijlagen/verwijderen/antwoord-velden, los getest) blijft bewaard voor latere
    # automatische taken die inkomende mail moeten uitlezen.

    def _volledige_toegang() -> bool:
        return current_user.is_authenticated and current_user.mag_gebruikers_beheren() and not current_user.is_test_account()

    @app.route("/pand-volgorde", methods=["POST"])
    @login_required
    def pand_volgorde_opslaan():
        """Bewaart de door de gebruiker versleepte volgorde van de pandtegels
        (zie pand_kiezer.html). Alleen slugs waartoe de gebruiker toegang heeft
        worden bewaard; onbekende slugs worden genegeerd."""
        gevraagd = (request.get_json(silent=True) or {}).get("volgorde", [])
        toegestaan = [p.slug for p in _properties() if current_user.heeft_toegang(p.slug)]
        schoon = [s for s in gevraagd if s in toegestaan]
        state.bewaar_pand_volgorde(current_user.id, schoon, config.state_dir)
        return {"ok": True}

    # --- Gebruikersbeheer (alleen voor beheerders met toegang tot alle panden) ---

    def _panden_uit_form(form) -> tuple[bool, list[str]]:
        alle_panden = form.get("alle_panden") == "on"
        panden = form.getlist("panden") if not alle_panden else []
        return alle_panden, panden

    @app.route("/beheer/gebruikers")
    @login_required
    @admin_required
    def gebruikers_overzicht():
        users = load_users(config.users_file)
        return render_template("gebruikers.html", users=users)

    @app.route("/beheer/gebruikers/nieuw", methods=["GET", "POST"])
    @login_required
    @admin_required
    def gebruiker_nieuw():
        if request.method == "POST":
            username = request.form.get("username", "").strip()
            wachtwoord = request.form.get("wachtwoord", "")
            users = load_users(config.users_file)
            if not username:
                flash("Gebruikersnaam is verplicht.")
            elif username in users:
                flash(f"Gebruiker '{username}' bestaat al.")
            elif len(wachtwoord) < 8:
                flash("Gebruik een wachtwoord van minimaal 8 tekens.")
            else:
                alle_panden, panden = _panden_uit_form(request.form)
                test_account = request.form.get("test_account") == "on"
                kleurenherkenning = request.form.get("kleurenherkenning") == "on"
                zet_gebruiker(users, username, wachtwoord, alle_panden, panden, test_account, kleurenherkenning)
                save_users(config.users_file, users)
                flash(f"Gebruiker '{username}' aangemaakt.")
                return redirect(url_for("gebruikers_overzicht"))
        return render_template("gebruiker_form.html", gebruiker=None, username=None, panden=_properties())

    @app.route("/beheer/gebruikers/<username>/bewerken", methods=["GET", "POST"])
    @login_required
    @admin_required
    def gebruiker_bewerken(username: str):
        users = load_users(config.users_file)
        gebruiker = users.get(username)
        if gebruiker is None:
            abort(404, f"Gebruiker '{username}' bestaat niet.")
        if request.method == "POST":
            wachtwoord = request.form.get("wachtwoord", "")
            alle_panden, panden = _panden_uit_form(request.form)
            test_account = request.form.get("test_account") == "on"
            kleurenherkenning = request.form.get("kleurenherkenning") == "on"
            if wachtwoord and len(wachtwoord) < 8:
                flash("Gebruik een wachtwoord van minimaal 8 tekens.")
            elif username == current_user.id and not alle_panden:
                flash("Je kunt jezelf niet de toegang tot alle panden ontnemen.")
            else:
                zet_gebruiker(users, username, wachtwoord or None, alle_panden, panden, test_account, kleurenherkenning)
                save_users(config.users_file, users)
                flash(f"Gebruiker '{username}' bijgewerkt.")
                return redirect(url_for("gebruikers_overzicht"))
        return render_template("gebruiker_form.html", gebruiker=gebruiker, username=username, panden=_properties())

    @app.route("/beheer/gebruikers/<username>/verwijderen", methods=["POST"])
    @login_required
    @admin_required
    def gebruiker_verwijderen(username: str):
        if username == current_user.id:
            flash("Je kunt jezelf niet verwijderen.")
            return redirect(url_for("gebruikers_overzicht"))
        users = load_users(config.users_file)
        if users.pop(username, None) is not None:
            save_users(config.users_file, users)
            flash(f"Gebruiker '{username}' verwijderd.")
        return redirect(url_for("gebruikers_overzicht"))

    # --- Panden beheren (alleen voor beheerders met toegang tot alle panden) ---

    def _pand_gegevens_uit_form(form) -> dict:
        verhuurders = []
        for regel in form.get("verhuurders", "").splitlines():
            regel = regel.strip()
            if not regel:
                continue
            # "Naam | Adres | e-mail" of "Naam, Adres" (adres en e-mail optioneel)
            v = splits_verhuurder_regel(regel)
            if not v["email"]:
                del v["email"]  # zonder adres: opslag ongewijzigd t.o.v. vroeger
            verhuurders.append(v)
        return {
            "naam": form.get("naam", "").strip(),
            "google_sheet_id": sheet_id_uit_invoer(form.get("google_sheet_id", "")),
            "google_sheet_worksheet": form.get("google_sheet_worksheet", "").strip() or "Huurders",
            "history_worksheet": form.get("history_worksheet", "").strip() or "Historie",
            "aanmeldingen_worksheet": form.get("aanmeldingen_worksheet", "").strip() or "Aanmeldingen",
            "vertrokken_worksheet": form.get("vertrokken_worksheet", "").strip() or "Vertrokken",
            "bunq_rekening_iban": form.get("bunq_rekening_iban", "").strip().replace(" ", "").upper(),
            "extra_bcc": [e.strip() for e in form.get("extra_bcc", "").split(",") if e.strip()],
            "postcode": form.get("postcode", "").strip(),
            "plaats": form.get("plaats", "").strip(),
            "verhuurders": verhuurders,
            "rekeninghouder_naam": form.get("rekeninghouder_naam", "").strip(),
            "gedeelde_ruimtes": form.get("gedeelde_ruimtes", "").strip(),
            "bijzondere_bepalingen": form.get("bijzondere_bepalingen", "").strip(),
            "gemeente_meldpunt": form.get("gemeente_meldpunt", "").strip(),
            "heeft_bold_slot": form.get("heeft_bold_slot") == "on",
            "onderhoud_reserve_per_maand": form.get("onderhoud_reserve_per_maand", "").strip() or None,
            "energiekosten_per_maand": form.get("energiekosten_per_maand", "").strip() or None,
            "belasting_per_maand": form.get("belasting_per_maand", "").strip() or None,
            "hypotheek_rente_per_maand": form.get("hypotheek_rente_per_maand", "").strip() or None,
            "hypotheek_schuld": form.get("hypotheek_schuld", "").strip() or None,
            "aantal_eigenaren": form.get("aantal_eigenaren", "").strip() or None,
            "sleutels": [r.strip() for r in form.get("sleutels", "").splitlines() if r.strip()],
            # Alleen een kleur opslaan als het vinkje "eigen kleur" aanstaat; een
            # <input type=color> levert altijd een geldige hex, maar we filteren
            # 'm alsnog (defensief) via het hexkleur-filter bij weergave.
            "kleur": form.get("kleur", "").strip() if form.get("kleur_aan") == "on" else "",
            "afkorting": form.get("afkorting", "").strip(),
        }

    @app.route("/beheer/panden")
    @login_required
    @admin_required
    def panden_overzicht():
        return render_template("panden.html", panden=_properties())

    @app.route("/beheer/panden/nieuw", methods=["GET", "POST"])
    @login_required
    @admin_required
    def pand_nieuw():
        if request.method == "POST":
            slug = request.form.get("slug", "").strip().lower()
            gegevens = _pand_gegevens_uit_form(request.form)
            bestaande_slugs = {p.slug for p in _properties()}
            if not re.fullmatch(r"[a-z0-9-]+", slug or ""):
                flash("Slug mag alleen kleine letters, cijfers en streepjes bevatten.")
            elif slug in bestaande_slugs:
                flash(f"Pand met slug '{slug}' bestaat al.")
            elif not gegevens["naam"] or not gegevens["bunq_rekening_iban"]:
                flash("Naam en bunq-IBAN zijn verplicht.")
            else:
                db.zet_pand(config, slug, gegevens)
                flash(f"Pand '{gegevens['naam']}' aangemaakt. Voeg nu de kamers toe via 'Huurders bewerken'.")
                return redirect(url_for("panden_overzicht"))
        return render_template("pand_form.html", pand=None, slug=None)

    @app.route("/beheer/panden/<slug>/bewerken", methods=["GET", "POST"])
    @login_required
    @admin_required
    def pand_bewerken(slug: str):
        pand = find_pand(_properties(), slug)
        if pand is None:
            abort(404, f"Pand '{slug}' bestaat niet.")
        if request.method == "POST":
            gegevens = _pand_gegevens_uit_form(request.form)
            if not gegevens["naam"] or not gegevens["bunq_rekening_iban"]:
                flash("Naam en bunq-IBAN zijn verplicht.")
            else:
                oude_naam = pand.naam
                db.zet_pand(config, slug, gegevens)
                # De Drive-map hangt aan de pandnaam (Steenhub <naam>), niet aan de
                # vaste slug. Wijzigt de naam, dan de bestaande map meehernoemen,
                # anders raakt alles (WWSO-rapporten, huurdersmappen) "verweesd"
                # onder de oude naam. Best-effort, net als de rest van drive_sync.
                if gegevens["naam"] != oude_naam:
                    drive_sync.hernoem_pand_map(config, oude_naam, gegevens["naam"])
                flash(f"Pand '{gegevens['naam']}' bijgewerkt.")
                return redirect(url_for("panden_overzicht"))
        return render_template("pand_form.html", pand=pand, slug=slug)

    @app.route("/beheer/panden/<slug>/verwijderen", methods=["POST"])
    @login_required
    @admin_required
    def pand_verwijderen(slug: str):
        if len(_properties()) <= 1:
            flash("Je kunt het laatste overgebleven pand niet verwijderen (de site heeft minstens één pand nodig om te starten).")
            return redirect(url_for("panden_overzicht"))
        db.verwijder_pand(config, slug)
        flash(f"Pand '{slug}' verwijderd (gebruikerstoegang tot dit pand blijft ongebruikt in users.json staan, maar heeft geen effect meer).")
        return redirect(url_for("panden_overzicht"))

    # --- Contractsjabloon (basistekst/artikelen, geldt voor alle panden) ---

    @app.route("/beheer/contractsjabloon", methods=["GET", "POST"])
    @login_required
    @admin_required
    def contractsjabloon_bewerken():
        if request.method == "POST":
            inhoud = request.form.get("sjabloon", "")
            try:
                contracts.schrijf_artikelen(config.state_dir, inhoud)
            except contracts.SjabloonFout as exc:
                flash(str(exc))
                return render_template(
                    "contractsjabloon.html", sjabloon=inhoud,
                    variabelen=contracts.SJABLOON_VARIABELEN,
                    aangepast=contracts.heeft_aangepast_sjabloon(config.state_dir),
                )
            flash("Contractsjabloon opgeslagen - geldt voor alle nieuw te genereren contracten.")
            return redirect(url_for("contractsjabloon_bewerken"))
        return render_template(
            "contractsjabloon.html", sjabloon=contracts.lees_artikelen(config.state_dir),
            variabelen=contracts.SJABLOON_VARIABELEN,
            aangepast=contracts.heeft_aangepast_sjabloon(config.state_dir),
        )

    @app.route("/beheer/contractsjabloon/terugzetten", methods=["POST"])
    @login_required
    @admin_required
    def contractsjabloon_terugzetten():
        contracts.verwijder_sjabloon_override(config.state_dir)
        flash("Contractsjabloon teruggezet naar de standaardtekst.")
        return redirect(url_for("contractsjabloon_bewerken"))

    # --- Dashboard ---

    _AANZEG_TEGEL_DAGEN = 60  # ~2 maanden, voor de "loopt binnenkort af"-tegel

    def _laatste_winst(pand_slug: str) -> Decimal | None:
        """Winst van het laatst opgeslagen datapunt (zie state.laad_winst_geschiedenis())
        - GEEN live bunq-aanroep, dat zou elk dashboardbezoek trager maken.
        Wordt bijgewerkt zodra iemand de winstberekeningspagina van dat pand
        bezoekt (en sowieso wekelijks via scripts/winst_snapshot.py)."""
        geschiedenis = state.laad_winst_geschiedenis(pand_slug, config.state_dir)
        return Decimal(geschiedenis[-1]["winst"]) if geschiedenis else None

    def _aantal_beheerders(pand_slug: str) -> int:
        # Testaccounts tellen bewust niet mee: die zijn er om mee rond te kijken,
        # niet om de winst over te verdelen (anders zou de winst per beheerder
        # dalen zodra je een testaccount toegang tot een pand geeft).
        users = load_users(config.users_file)
        aantal = sum(
            1 for gebruiker in users.values()
            if mail_voorkeuren.heeft_toegang(gebruiker, pand_slug) and not gebruiker.get("test_account")
        )
        return aantal or 1

    def _winst_specificatie_alle_panden(panden: list) -> list[dict]:
        """Per pand: laatst bekende winst, aantal beheerders, en het eigen deel
        daarvan (zie winst.verdeelde_winst()) - laat precies zien hoe de
        "totale winst alle panden"-tegel tot stand komt. `laatste`/`verdeeld`
        zijn None voor een pand zonder enig winst-datapunt (nog nooit de
        winstpagina bezocht, en de wekelijkse snapshot nog niet geweest) -
        telt dan niet mee in het totaal, maar staat wel in het rijtje."""
        specificatie = []
        for pand in panden:
            laatste = _laatste_winst(pand.slug)
            aantal_beheerders = _aantal_beheerders(pand.slug)
            verdeeld = winst.verdeelde_winst(laatste, aantal_beheerders) if laatste is not None else None
            specificatie.append({
                "pand": pand, "laatste": laatste, "aantal_beheerders": aantal_beheerders, "verdeeld": verdeeld,
            })
        return specificatie

    def _totale_winst(specificatie: list[dict]) -> Decimal:
        return sum((regel["verdeeld"] for regel in specificatie if regel["verdeeld"] is not None), Decimal("0"))

    _BETAALD_STATUSSEN = {Status.BETAALD.value, Status.TE_VEEL.value}

    def _aggregeer_betalingen(resultaten: list[dict]) -> dict:
        """Telt betaal-resultaten (dicts met verwacht_bedrag/ontvangen_bedrag/status,
        zowel uit de state-cache als uit een live run_check) op tot totalen over alle
        panden: hoeveel kamers al betaald zijn (status Betaald of Te veel ontvangen),
        het totaal aantal kamers, en het totaal ontvangen/verwacht bedrag."""
        return {
            "betaald": sum(1 for r in resultaten if r["status"] in _BETAALD_STATUSSEN),
            "totaal": len(resultaten),
            "ontvangen": sum((Decimal(r["ontvangen_bedrag"]) for r in resultaten), Decimal("0")),
            "verwacht": sum((Decimal(r["verwacht_bedrag"]) for r in resultaten), Decimal("0")),
        }

    def _betalingen_huidige_maand(panden: list) -> dict:
        """Betalingen deze maand over alle opgegeven panden, uit de state-cache (de
        laatste 'Nu controleren'/dagelijkse controle) - dus snel, geen live
        bunq-/sheet-aanroepen. Panden zonder cache tellen simpelweg niet mee."""
        resultaten: list[dict] = []
        for pand in panden:
            cache = state.load(pand.slug, config.state_dir)
            if cache:
                resultaten.extend(cache["resultaten"])
        return _aggregeer_betalingen(resultaten)

    def _eerste_van_volgende_maand(vandaag: date) -> date:
        return date(vandaag.year + 1, 1, 1) if vandaag.month == 12 else date(vandaag.year, vandaag.month + 1, 1)

    def _specificeer_komende_maand(panden: list, per_pand_resultaten: dict) -> tuple[dict, list[dict]]:
        """Bouwt uit reeds opgehaalde vooruitbetaal-resultaten per pand (dict
        pand.slug -> lijst resultaat-dicts) de totalen én de uitsplitsing per
        pand (welk pand hoeveel vooruitbetalingen bijdraagt), gesorteerd op
        meeste vooruitbetalingen eerst. Panden die niets bijdragen komen niet
        in de uitsplitsing."""
        resultaten: list[dict] = []
        per_pand: list[dict] = []
        for pand in panden:
            pand_resultaten = per_pand_resultaten.get(pand.slug)
            if pand_resultaten is None:
                continue
            resultaten.extend(pand_resultaten)
            pand_totalen = _aggregeer_betalingen(pand_resultaten)
            if pand_totalen["betaald"]:
                per_pand.append({"naam": pand.naam, **pand_totalen})
        per_pand.sort(key=lambda p: p["betaald"], reverse=True)
        return _aggregeer_betalingen(resultaten), per_pand

    def _komende_maand_uit_cache(panden: list, volgende: date) -> tuple[dict, list[dict], str | None]:
        """Leest de vooruitbetaal-controle voor de komende maand uit de cache
        (snel, geen bunq/sheet-aanroepen). Panden zonder cache - of met een
        cache van een oudere doelmaand - tellen niet mee. Geeft de totalen, de
        uitsplitsing per pand, en het moment van de laatste verversing terug
        (None als er nog niets in cache staat)."""
        maand_sleutel = volgende.strftime("%Y-%m")
        per_pand_resultaten: dict = {}
        laatst: str | None = None
        for pand in panden:
            cache = state.laad_komende_maand(pand.slug, config.state_dir)
            if not cache or cache.get("maand") != maand_sleutel:
                continue
            per_pand_resultaten[pand.slug] = cache["resultaten"]
            laatst = cache.get("berekend_op") or laatst
        totalen, per_pand = _specificeer_komende_maand(panden, per_pand_resultaten)
        return totalen, per_pand, laatst

    def _ververs_komende_maand(panden: list, volgende: date) -> list[str]:
        """Haalt per pand live (dry-run) op wie er al voor de komende maand
        vooruitbetaald heeft en schrijft dat naar de cache. Dit is de langzame
        stap (bunq/Sheets per pand), bewust losgetrokken van het gewone
        paginabezoek. Een pand dat faalt mag de rest niet breken; die komt in de
        teruggegeven foutenlijst."""
        maand_sleutel = volgende.strftime("%Y-%m")
        fouten: list[str] = []
        for pand in panden:
            if not bankkoppeling.leesbaar(config, pand):
                continue  # niet automatisch uit te lezen, stil overslaan
            try:
                _tenants, results, _unmatched = run_check(config, pand, dry_run=True, vandaag=volgende)
            except Exception as exc:  # noqa: BLE001 - één pand mag de rest niet breken
                fouten.append(f"{pand.naam}: kon komende maand niet ophalen ({exc})")
                continue
            resultaten = [
                {
                    "verwacht_bedrag": str(r.tenant.verwacht_bedrag),
                    "ontvangen_bedrag": str(r.ontvangen_bedrag),
                    "status": r.status.value,
                }
                for r in results
            ]
            state.bewaar_komende_maand(pand.slug, maand_sleutel, resultaten, config.state_dir)
        return fouten

    @app.route("/pand/<pand_slug>/")
    @login_required
    def dashboard(pand_slug: str):
        cache = state.load(pand_slug, config.state_dir)
        sheet = SheetClient(config, g.pand)
        kamers = sheet.get_kamers()
        kamer_statussen = [
            (kamer, bereken_aanzeg_status(kamer.contract_einddatum))
            for kamer in kamers
            if kamer.naam
        ]
        kamer_statussen = [(kamer, status) for kamer, status in kamer_statussen if status]

        # De tegel "kamer komt leeg" is puur informatief (er loopt een contract
        # af, ongeacht of de wettelijke aanzegging al gedaan is) en blijft dus
        # staan totdat de kamer daadwerkelijk weer een (nieuw) contract heeft -
        # wegklikken van de aanzeg-waarschuwing hieronder mag deze niet
        # verbergen, want aangezegd hebben betekent niet dat er al een nieuwe
        # huurder gevonden is.
        aflopende_contracten = sorted(
            (
                (kamer, status)
                for kamer, status in kamer_statussen
                if 0 <= status.dagen_tot_einddatum <= _AANZEG_TEGEL_DAGEN
            ),
            key=lambda ks: ks[1].dagen_tot_einddatum,
        )

        niet_afgehandeld = [
            (kamer, status)
            for kamer, status in kamer_statussen
            if not state.aanzegging_is_afgehandeld(pand_slug, kamer.kamer, status.einddatum.isoformat(), config.state_dir)
        ]
        aanzeg_waarschuwingen = [
            (kamer, status) for kamer, status in niet_afgehandeld if status.moet_nu_aanzeggen or status.venster_verstreken
        ]
        return render_template(
            "dashboard.html", cache=cache,
            aanzeg_waarschuwingen=aanzeg_waarschuwingen, aflopende_contracten=aflopende_contracten,
            samenvatting=_dashboard_samenvatting(pand_slug),
        )

    def _dashboard_samenvatting(pand_slug: str) -> dict:
        """Status voor de Contracten-tegel op het pand-dashboard: hoeveel contracten
        nog op een handtekening wachten (alleen lokale bestanden, geen Drive)."""
        s = {"contracten": "", "contracten_wachtend": 0}
        try:
            bestanden = contracts.list_contracten(pand_slug, config.state_dir)
            getekend = {contracts.origineel_bestandsnaam(b) for b in bestanden if contracts.is_getekend_contract(b)}
            wachtend = 0
            for b in bestanden:
                if contracts.is_getekend_contract(b) or b in getekend:
                    continue
                ronde = ondertekenen.lees_ondertekenronde(pand_slug, b, config.state_dir)
                if ronde and ronde.get("verzonden_op") and not ondertekenen.alles_getekend(ronde):
                    wachtend += 1
            s["contracten_wachtend"] = wachtend
            s["contracten"] = f"{wachtend} wacht{'' if wachtend == 1 else 'en'} op handtekening"
        except Exception:  # noqa: BLE001 - één tegel mag het dashboard niet breken
            app.logger.exception("Dashboard: contractstatus mislukt (%s)", pand_slug)
        return s

    @app.route("/pand/<pand_slug>/sleutels")
    @login_required
    def sleuteloverzicht(pand_slug: str):
        return render_template("sleuteloverzicht.html", sleutels=g.pand.sleutels)

    @app.route("/pand/<pand_slug>/winst")
    @login_required
    def winstberekening(pand_slug: str):
        sheet = SheetClient(config, g.pand)
        specificatie = verwachte_huurinkomsten_specificatie(sheet.get_kamers())
        overzicht = bereken_winstoverzicht(config, g.pand, specificatie)
        state.voeg_winst_snapshot_toe(pand_slug, overzicht.winst, config.state_dir)
        return render_template(
            "winst.html", overzicht=overzicht,
            geschiedenis=state.laad_winst_geschiedenis(pand_slug, config.state_dir),
        )

    @app.route("/pand/<pand_slug>/winst/meetpunten", methods=["GET", "POST"])
    @login_required
    def winst_meetpunten(pand_slug: str):
        """De punten van de winstgrafiek als bewerkbare tabel: een foute meting
        (bv. een uitschieter door een verkeerd afgeschreven last) aanpassen of
        verwijderen."""
        if request.method == "POST":
            punten, verwijderd, fouten = [], 0, []
            try:
                aantal = int(request.form.get("aantal", "0"))
            except ValueError:
                aantal = 0
            for i in range(aantal):
                datum_ruw = request.form.get(f"datum_{i}", "").strip()
                try:
                    date.fromisoformat(datum_ruw)
                except ValueError:
                    continue
                if request.form.get(f"verwijder_{i}") == "on":
                    verwijderd += 1
                    continue
                ruw = request.form.get(f"winst_{i}", "").strip()
                try:
                    if not ruw:
                        raise ValueError("leeg")
                    bedrag = parse_bedrag(ruw)
                except (ValueError, ArithmeticError):
                    fouten.append(datum_ruw)
                    continue
                punten.append({"datum": datum_ruw, "winst": str(bedrag.quantize(Decimal("0.01")))})
            if fouten:
                flash("Niet opgeslagen - ongeldig bedrag bij: " + ", ".join(fouten) + ".")
                return redirect(url_for("winst_meetpunten", pand_slug=pand_slug))
            state.bewaar_winst_geschiedenis(pand_slug, punten, config.state_dir)
            flash(f"Meetpunten opgeslagen ({verwijderd} verwijderd).")
            return redirect(url_for("winst_meetpunten", pand_slug=pand_slug))

        geschiedenis = state.laad_winst_geschiedenis(pand_slug, config.state_dir)
        waarden = [Decimal(p["winst"]) for p in geschiedenis]
        punten = []
        for i, punt in enumerate(geschiedenis):
            # Vergelijk met de mediaan van de buren (3 aan elke kant) - een
            # uitschieter springt eruit zonder zijn buren mee te trekken.
            buren = sorted(waarden[max(0, i - 3):i] + waarden[i + 1:i + 4])
            if buren:
                midden = len(buren) // 2
                mediaan = buren[midden] if len(buren) % 2 else (buren[midden - 1] + buren[midden]) / 2
            else:
                mediaan = None
            afwijkend = bool(mediaan) and abs(waarden[i] - mediaan) > abs(mediaan) * Decimal("0.25")
            punten.append({
                "datum": punt["datum"],
                "datum_nl": date.fromisoformat(punt["datum"]).strftime("%d-%m-%Y"),
                "winst_nl": format_bedrag_nl(waarden[i]),
                "afwijkend": afwijkend,
            })
        punten.reverse()  # nieuwste bovenaan
        return render_template("winst_meetpunten.html", punten=punten)

    @app.route("/pand/<pand_slug>/winst/negeer", methods=["POST"])
    @login_required
    def winst_last_negeren(pand_slug: str):
        sleutel = request.form.get("sleutel", "").strip()
        omschrijving = request.form.get("omschrijving", "").strip() or sleutel
        if sleutel:
            state.negeer_last(pand_slug, sleutel, omschrijving, config.state_dir)
            flash(f"'{omschrijving}' telt niet meer mee als vaste last.")
        return redirect(url_for("winstberekening", pand_slug=pand_slug))

    @app.route("/pand/<pand_slug>/winst/negeerlijst")
    @login_required
    def winst_negeerlijst(pand_slug: str):
        genegeerd = state.laad_genegeerde_lasten(pand_slug, config.state_dir)
        return render_template("winst_negeerlijst.html", genegeerd=genegeerd)

    @app.route("/pand/<pand_slug>/winst/negeerlijst/herstel", methods=["POST"])
    @login_required
    def winst_negeerlijst_herstellen(pand_slug: str):
        sleutel = request.form.get("sleutel", "").strip()
        if sleutel:
            state.verwijder_genegeerde_last(pand_slug, sleutel, config.state_dir)
            flash("Weer teruggezet - telt weer mee als die aan de herkenningsregels voldoet.")
        return redirect(url_for("winst_negeerlijst", pand_slug=pand_slug))

    @app.route("/winst-overzicht")
    @login_required
    def winst_overzicht():
        eigen_panden = [p for p in _properties() if current_user.heeft_toegang(p.slug)]
        reeksen = {p.slug: state.laad_winst_geschiedenis(p.slug, config.state_dir) for p in eigen_panden}
        aantal_beheerders = {p.slug: _aantal_beheerders(p.slug) for p in eigen_panden}
        geschiedenis = winst.gecombineerde_winst_over_tijd(reeksen, aantal_beheerders)
        specificatie = _winst_specificatie_alle_panden(eigen_panden)
        totaal = _totale_winst(specificatie)

        vandaag = date.today()
        betalingen_nu = _betalingen_huidige_maand(eigen_panden)
        volgende = _eerste_van_volgende_maand(vandaag)
        betalingen_komend, komend_per_pand, komend_berekend_op = _komende_maand_uit_cache(eigen_panden, volgende)
        return render_template(
            "winst_overzicht.html", geschiedenis=geschiedenis, panden=eigen_panden,
            specificatie=specificatie, totaal=totaal,
            huidige_maandnaam=f"{_MAAND_NAMEN[vandaag.month - 1]} {vandaag.year}",
            komende_maandnaam=f"{_MAAND_NAMEN[volgende.month - 1]} {volgende.year}",
            betalingen_nu=betalingen_nu, betalingen_komend=betalingen_komend,
            komend_per_pand=komend_per_pand, komend_berekend_op=komend_berekend_op,
            toon_test_logboek=current_user.id == HOOFDGEBRUIKER,
        )

    # Twee paginaweergaven van hetzelfde testaccount die verder dan dit uit elkaar
    # liggen tellen als aparte "sessies" (aparte kijkbeurten).
    _TESTACCOUNT_SESSIE_GAT = timedelta(minutes=30)

    def _testaccount_samenvatting(regels: list[dict]) -> list[dict]:
        """Vat de losse activiteitsregels per testaccount samen: hoe vaak (aantal
        paginaweergaven + aparte sessies), hoe lang (geschatte actieve tijd, som
        van de sessieduren) en waar (meest bekeken pagina's)."""
        per_gebruiker: dict[str, list[dict]] = {}
        for regel in regels:
            per_gebruiker.setdefault(regel["gebruiker"], []).append(regel)

        samenvatting = []
        for gebruiker, eigen in per_gebruiker.items():
            tijden = sorted(datetime.strptime(r["tijd"], "%d-%m-%Y %H:%M") for r in eigen)
            sessies = [[tijden[0], tijden[0]]]
            for t in tijden[1:]:
                if t - sessies[-1][1] > _TESTACCOUNT_SESSIE_GAT:
                    sessies.append([t, t])
                else:
                    sessies[-1][1] = t
            actieve_minuten = sum(int((einde - start).total_seconds() // 60) for start, einde in sessies)

            paden: dict[str, int] = {}
            for r in eigen:
                paden[r.get("pad", "")] = paden.get(r.get("pad", ""), 0) + 1
            top_paden = sorted(paden.items(), key=lambda kv: kv[1], reverse=True)[:12]

            samenvatting.append({
                "gebruiker": gebruiker,
                "weergaven": len(eigen),
                "sessies": len(sessies),
                "eerste": tijden[0].strftime("%d-%m-%Y %H:%M"),
                "laatste": tijden[-1].strftime("%d-%m-%Y %H:%M"),
                "actieve_minuten": actieve_minuten,
                "top_paden": top_paden,
            })
        samenvatting.sort(key=lambda s: s["laatste"], reverse=True)
        return samenvatting

    @app.route("/winst-overzicht/test-logboek")
    @login_required
    def test_account_logboek():
        # Alleen de hoofdgebruiker mag zien hoe vaak/lang/waar testaccounts kijken.
        if current_user.id != HOOFDGEBRUIKER:
            abort(403)
        alle = state.laad_testaccount_logboek(config.state_dir)
        return render_template(
            "test_account_logboek.html",
            samenvatting=_testaccount_samenvatting(alle),
            recent=list(reversed(alle))[:200],
        )

    @app.route("/winst-overzicht/winst-bijwerken", methods=["POST"])
    @login_required
    def winst_overzicht_bijwerken():
        """Rekent de winst van alle (eigen) panden nu opnieuw uit met de actuele
        bunq-gegevens en legt het meetpunt van vandaag vast - bv. nadat een
        afschrijving in bunq naar de juiste rekening is verplaatst. Zonder deze
        knop gebeurt dat pas bij het openen van de winstpagina van elk pand of
        bij de wekelijkse snapshot."""
        eigen_panden = [p for p in _properties() if current_user.heeft_toegang(p.slug)]
        bijgewerkt, fouten = 0, []
        for pand in eigen_panden:
            try:
                specificatie = verwachte_huurinkomsten_specificatie(SheetClient(config, pand).get_kamers())
                overzicht = bereken_winstoverzicht(config, pand, specificatie)
            except Exception as exc:  # noqa: BLE001 - één pand mag de rest niet tegenhouden
                app.logger.exception("[%s] Winst bijwerken mislukt", pand.slug)
                fouten.append(f"{pand.naam}: bijwerken mislukt ({exc.__class__.__name__}).")
                continue
            state.voeg_winst_snapshot_toe(pand.slug, overzicht.winst, config.state_dir)
            bijgewerkt += 1
        for f in fouten:
            flash(f)
        flash(f"Winst opnieuw berekend voor {bijgewerkt} pand(en).")
        return redirect(url_for("winst_overzicht"))

    @app.route("/winst-overzicht/ververs-komende-maand", methods=["POST"])
    @login_required
    def winst_overzicht_ververs_komende():
        eigen_panden = [p for p in _properties() if current_user.heeft_toegang(p.slug)]
        volgende = _eerste_van_volgende_maand(date.today())
        fouten = _ververs_komende_maand(eigen_panden, volgende)
        if fouten:
            for f in fouten:
                flash(f)
        else:
            flash("Komende maand bijgewerkt.")
        return redirect(url_for("winst_overzicht"))

    # --- Huuroverzicht ("bankview": kale huur / servicekosten / totale huur per
    # huurder, + hypotheeklasten, netto (kale - rente), jouw aandeel en ICR). ---
    def _huur_aandeel(pand) -> int:
        """Aantal eigenaren waarover de netto van dit pand verdeeld wordt: de
        handmatige override (pand.aantal_eigenaren) als die is ingevuld, anders het
        aantal accounts met toegang tot het pand (_aantal_beheerders())."""
        return pand.aantal_eigenaren or _aantal_beheerders(pand.slug)

    def _bedrag_of_nul(waarde) -> Decimal:
        if waarde in (None, ""):
            return Decimal("0")
        try:
            return parse_bedrag(str(waarde))
        except Exception:  # noqa: BLE001 - een rommelig handmatig bedrag mag de pagina niet breken
            return Decimal("0")

    def _percentage_of_nul(waarde) -> Decimal:
        """Parse een rentepercentage ('6', '6,0', '6%') naar een Decimal. Rommel -> 0."""
        if waarde in (None, ""):
            return Decimal("0")
        tekst = str(waarde).replace("%", "").replace(",", ".").strip()
        try:
            return Decimal(tekst)
        except Exception:  # noqa: BLE001
            return Decimal("0")

    def _persoonlijke_leningen() -> list:
        return [
            huuroverzicht.PersoonlijkeLening(
                omschrijving=r.get("omschrijving", ""), bedrag=_bedrag_of_nul(r.get("bedrag")),
                jaarrente=_percentage_of_nul(r.get("jaarrente")), lening_id=int(r.get("id", 0)),
            )
            for r in state.laad_persoonlijke_leningen(current_user.id, config.state_dir)
        ]

    def _bouw_huuroverzicht(pand) -> huuroverzicht.PandHuur:
        """Bouwt het huuroverzicht van één pand: live kale/servicekosten per
        bewoonde kamer uit de Huurders-sheet, plus de handmatig ingevoerde regels
        (oude huurders / nog niet in de sheet), plus de hypotheekbedragen van het
        pand. Een onleesbare sheet breekt de pagina niet (fout-veld + handmatige
        regels blijven)."""
        regels: list[huuroverzicht.HuurRegel] = []
        fout = None
        try:
            for t in SheetClient(config, pand).get_kamers():
                kale = t.kale_huurprijs or Decimal("0")
                service = t.servicekosten or Decimal("0")
                # Een kamer meenemen zodra er een huurder OF een (verwachte) huur is
                # ingevuld. Zo tellen ook nog-lege kamers met een ingevulde huur mee in
                # de totalen - handig voor een portefeuilleoverzicht (Domivest rekent de
                # verwachte huur mee). Alleen een volledig lege kamer (geen naam én geen
                # bedrag) slaan we over.
                if not t.naam and kale == 0 and service == 0:
                    continue
                regels.append(huuroverzicht.HuurRegel(
                    kamer=t.kamer, naam=t.naam, kale=kale, servicekosten=service,
                ))
        except Exception:  # noqa: BLE001 - externe Google-fouten zijn divers
            logging.exception("Huurders-sheet lezen mislukt voor huuroverzicht pand %s", pand.slug)
            fout = "De Huurders-sheet kon niet gelezen worden; alleen eventuele handmatige regels staan hieronder."
        for r in state.laad_huur_handmatig(pand.slug, config.state_dir):
            regels.append(huuroverzicht.HuurRegel(
                kamer=r.get("kamer", ""), naam=r.get("naam", ""),
                kale=_bedrag_of_nul(r.get("kale")), servicekosten=_bedrag_of_nul(r.get("servicekosten")),
                handmatig=True, regel_id=int(r.get("id", 0)),
            ))
        return huuroverzicht.PandHuur(
            slug=pand.slug, naam=pand.naam, regels=regels,
            rente=pand.hypotheek_rente_per_maand,
            schuld=pand.hypotheek_schuld,
            aantal_eigenaren=_huur_aandeel(pand), fout=fout,
        )

    @app.route("/huur-overzicht")
    @login_required
    def huur_overzicht():
        eigen_panden = [p for p in _properties() if current_user.heeft_toegang(p.slug)]
        overzichten = [_bouw_huuroverzicht(p) for p in eigen_panden]
        totalen = huuroverzicht.totaliseer(overzichten)
        leningen = _persoonlijke_leningen()
        lening_rente = huuroverzicht.som_maandrente(leningen)
        lening_bedrag = huuroverzicht.som_leningbedrag(leningen)
        # Totale schuld = alle hypotheekschulden + de openstaande persoonlijke
        # lening(en), zodat je in één oogopslag je totale schuldpositie ziet.
        schuld_incl = totalen.schuld + lening_bedrag
        # Totale rentedekking = alle kale huur t.o.v. alle rentelasten (JOUW
        # huishoud-check, los van Domivest's per-pand-ICR): zonder en met de
        # persoonlijke lening(en), zodat de impact meteen zichtbaar is.
        dekking_hyp = huuroverzicht.rentedekking(totalen.kale, totalen.rente)
        dekking_incl = huuroverzicht.rentedekking(totalen.kale, totalen.rente + lening_rente)
        return render_template(
            "huur_overzicht.html", overzichten=overzichten, totalen=totalen,
            leningen=leningen, lening_rente=lening_rente, lening_bedrag=lening_bedrag,
            schuld_incl=schuld_incl,
            dekking_hyp=dekking_hyp, dekking_incl=dekking_incl,
        )

    @app.route("/huur-overzicht/lening", methods=["POST"])
    @login_required
    def huur_overzicht_lening_toevoegen():
        omschrijving = request.form.get("omschrijving", "").strip() or "Persoonlijke lening"
        bedrag = request.form.get("bedrag", "").strip()
        jaarrente = request.form.get("jaarrente", "").strip()
        if not bedrag or not jaarrente:
            flash("Vul zowel een leenbedrag als een rentepercentage in.")
        else:
            state.voeg_persoonlijke_lening_toe(current_user.id, omschrijving, bedrag, jaarrente, config.state_dir)
            flash("Persoonlijke lening toegevoegd.")
        return redirect(url_for("huur_overzicht"))

    @app.route("/huur-overzicht/lening/<int:lening_id>/verwijderen", methods=["POST"])
    @login_required
    def huur_overzicht_lening_verwijderen(lening_id: int):
        state.verwijder_persoonlijke_lening(current_user.id, lening_id, config.state_dir)
        flash("Persoonlijke lening verwijderd.")
        return redirect(url_for("huur_overzicht"))

    @app.route("/huur-overzicht/<pand_slug>/regel", methods=["POST"])
    @login_required
    def huur_overzicht_regel_toevoegen(pand_slug: str):
        pand = find_pand(_properties(), pand_slug)
        if pand is None or not current_user.heeft_toegang(pand_slug):
            abort(404)
        kamer = request.form.get("kamer", "").strip()
        naam = request.form.get("naam", "").strip()
        kale = request.form.get("kale", "").strip()
        servicekosten = request.form.get("servicekosten", "").strip()
        if not (kamer or naam) or not kale:
            flash("Vul minstens een kamer of naam én een kale huur in.")
        else:
            state.voeg_huur_handmatig_toe(pand_slug, kamer, naam, kale, servicekosten, config.state_dir)
            flash("Handmatige huurregel toegevoegd.")
        return redirect(url_for("huur_overzicht"))

    @app.route("/huur-overzicht/<pand_slug>/regel/<int:regel_id>/verwijderen", methods=["POST"])
    @login_required
    def huur_overzicht_regel_verwijderen(pand_slug: str, regel_id: int):
        pand = find_pand(_properties(), pand_slug)
        if pand is None or not current_user.heeft_toegang(pand_slug):
            abort(404)
        state.verwijder_huur_handmatig(pand_slug, regel_id, config.state_dir)
        flash("Handmatige huurregel verwijderd.")
        return redirect(url_for("huur_overzicht"))

    @app.route("/pand/<pand_slug>/dashboard/aanzegging-afhandelen", methods=["POST"])
    @login_required
    def aanzegging_afhandelen(pand_slug: str):
        kamer = request.form.get("kamer", "").strip()
        einddatum = request.form.get("einddatum", "").strip()
        if kamer and einddatum:
            state.markeer_aanzegging_afgehandeld(pand_slug, kamer, einddatum, config.state_dir)
            flash(f"Aanzegging voor kamer {kamer} gemarkeerd als afgehandeld.")
        return redirect(url_for("dashboard", pand_slug=pand_slug))

    def _kamer_snapshot_velden(kamer: Tenant) -> dict:
        """Alle bewerkbare velden van een kamer als kwargs voor
        sheet.update_kamer(), zodat een gerichte wijziging (bv. alleen de
        einddatum) niet per ongeluk de rest van de rij leegmaakt."""
        return {
            "naam": kamer.naam, "kamer": kamer.kamer, "verwacht_bedrag": kamer.verwacht_bedrag,
            "iban": kamer.iban, "zoekwoord": kamer.zoekwoord, "kale_huurprijs": kamer.kale_huurprijs,
            "servicekosten": kamer.servicekosten, "contract_einddatum": kamer.contract_einddatum,
            "opmerking": kamer.opmerking, "email": kamer.email, "telefoonnummer": kamer.telefoonnummer,
            "geboortedatum": kamer.geboortedatum, "geboorteplaats": kamer.geboorteplaats,
            "studentnummer": kamer.studentnummer, "studierichting": kamer.studierichting,
            "borgsteller_naam": kamer.borgsteller_naam, "borgsteller_relatie": kamer.borgsteller_relatie,
            "contract_startdatum": kamer.contract_startdatum, "borg_bedrag": kamer.borg_bedrag,
        }

    @app.route("/pand/<pand_slug>/huuropzegging", methods=["GET", "POST"])
    @login_required
    def huuropzegging_doorgeven(pand_slug: str):
        sheet = SheetClient(config, g.pand)
        tenants = sheet.get_tenants()
        if request.method == "POST":
            kamer_naam = request.form.get("kamer", "").strip()
            einddatum = request.form.get("einddatum", "").strip()
            kamer = next((k for k in tenants if k.kamer == kamer_naam), None)
            if not kamer or not einddatum:
                flash("Kies een huurder en een einddatum.")
            else:
                einddatum_nl = contracts._datum_lang(einddatum)
                velden = _kamer_snapshot_velden(kamer)
                velden["contract_einddatum"] = einddatum_nl
                sheet.update_kamer(row_index=kamer.row_index, **velden)
                flash(f"Huuropzegging verwerkt: kamer {kamer.kamer} ({kamer.naam}) loopt af op {einddatum_nl}.")
                return redirect(url_for("dashboard", pand_slug=pand_slug))
        return render_template("huuropzegging.html", tenants=tenants)

    # --- Huurders ---

    @app.route("/pand/<pand_slug>/huurders")
    @login_required
    def huurders(pand_slug: str):
        sheet = SheetClient(config, g.pand)
        kamers = sheet.get_kamers()
        return render_template(
            "huurders.html", kamers=kamers,
            vertrokken_huurders=sheet.get_recent_vertrokken_huurders(),
        )

    def _grid_bedrag(waarde: str):
        waarde = (waarde or "").strip()
        return parse_bedrag(waarde) if waarde else None

    @app.route("/pand/<pand_slug>/huurders/grid", methods=["GET", "POST"])
    @login_required
    def huurders_grid(pand_slug: str):
        """Spreadsheet-achtig bewerkbaar overzicht van alle kamers van dit pand -
        vervangt het met de hand bewerken van de (nu verdwenen) Google Sheet.
        Inline bewerken + in één keer opslaan, plus rijen toevoegen/verwijderen.

        Bewust voor snelle correcties: een huurderwissel (met archivering van de
        vertrekkende huurder en de Drive-mappen) doe je via 'Huurders → bewerken'
        of een nieuw huurcontract - niet hier. De diepe contractvelden
        (geboortedatum, studentnummer, borgsteller, ...) blijven bij een
        gridwijziging ongemoeid; die bewerk je op de huurder-detailpagina."""
        sheet = SheetClient(config, g.pand)
        if request.method == "POST":
            huidig = {k.row_index: k for k in sheet.get_kamers()}
            indices = [i for i in request.form.get("rij_indices", "").split(",") if i]
            toegevoegd = verwijderd = bijgewerkt = 0
            hernoemd: list[str] = []
            for idx in indices:
                rid = request.form.get(f"r_{idx}_id", "").strip()
                verwijder = request.form.get(f"r_{idx}_verwijder") == "on"
                kamer = request.form.get(f"r_{idx}_kamer", "").strip()
                grid = {
                    "naam": request.form.get(f"r_{idx}_naam", "").strip(),
                    "kamer": kamer,
                    "verwacht_bedrag": parse_bedrag(request.form.get(f"r_{idx}_verwacht_bedrag", "0") or "0"),
                    "iban": request.form.get(f"r_{idx}_iban", "").strip().replace(" ", "").upper() or None,
                    "zoekwoord": request.form.get(f"r_{idx}_zoekwoord", "").strip() or None,
                    "kale_huurprijs": _grid_bedrag(request.form.get(f"r_{idx}_kale_huurprijs")),
                    "servicekosten": _grid_bedrag(request.form.get(f"r_{idx}_servicekosten")),
                    "contract_startdatum": request.form.get(f"r_{idx}_contract_startdatum", "").strip() or None,
                    "contract_einddatum": request.form.get(f"r_{idx}_contract_einddatum", "").strip() or None,
                    "email": request.form.get(f"r_{idx}_email", "").strip() or None,
                    "telefoonnummer": request.form.get(f"r_{idx}_telefoonnummer", "").strip() or None,
                    "borg_bedrag": _grid_bedrag(request.form.get(f"r_{idx}_borg_bedrag")),
                    "opmerking": request.form.get(f"r_{idx}_opmerking", "").strip() or None,
                }
                if rid:
                    bestaande = huidig.get(int(rid))
                    if bestaande is None:
                        continue
                    if verwijder:
                        sheet.verwijder_kamer(bestaande.row_index)
                        verwijderd += 1
                        continue
                    # Begin bij alle huidige velden (zodat de diepe contractvelden
                    # behouden blijven) en leg de grid-kolommen eroverheen.
                    velden = _kamer_snapshot_velden(bestaande)
                    velden.update(grid)
                    # Kamernaam gewijzigd: overal meehernoemen (historie,
                    # aanmeldingen, media, WWSO in de Drive, ...), niet alleen
                    # in deze rij - tenzij een andere rij de oude naam nog draagt.
                    if kamer and kamer != bestaande.kamer and not any(
                        k.kamer == bestaande.kamer for rid2, k in huidig.items() if rid2 != bestaande.row_index
                    ):
                        kamer_hernoemen.hernoem_kamer(
                            config, g.pand.slug, g.pand.naam, bestaande.kamer, kamer,
                        )
                        hernoemd.append(f"{bestaande.kamer} → {kamer}")
                    sheet.update_kamer(row_index=bestaande.row_index, **velden)
                    bijgewerkt += 1
                elif not verwijder and kamer:
                    nieuw_id = sheet.voeg_kamer_toe(kamer)
                    sheet.update_kamer(row_index=nieuw_id, **grid)
                    toegevoegd += 1
            flash(f"Huurders-grid opgeslagen: {bijgewerkt} bijgewerkt, {toegevoegd} toegevoegd, {verwijderd} verwijderd.")
            if hernoemd:
                flash("Kamer hernoemd (ook in historie, aanmeldingen, foto's en WWSO-rapporten): " + ", ".join(hernoemd))
            return redirect(url_for("huurders_grid", pand_slug=pand_slug))
        return render_template("huurders_grid.html", kamers=sheet.get_kamers())

    @app.route("/pand/<pand_slug>/huurders/oud")
    @login_required
    def oude_huurders(pand_slug: str):
        sheet = SheetClient(config, g.pand)
        return render_template("oude_huurders.html", oude_huurders=sheet.get_alle_vertrokken_huurders())

    @app.route("/pand/<pand_slug>/huurders/oud/<int:row_index>")
    @login_required
    def oude_huurder_detail(pand_slug: str, row_index: int):
        sheet = SheetClient(config, g.pand)
        oud = sheet.get_vertrokken_huurder(row_index)
        if oud is None:
            abort(404)
        # Historie-regels blijven permanent per kamer staan (ook nadat een
        # andere huurder is ingevoerd) en de huurdernaam van een bestaande
        # regel wordt nooit meer overschreven (zie SheetClient.upsert_history)
        # - dus filteren op naam geeft precies de maanden terug die déze
        # (voormalige) huurder zelf betaalde.
        geschiedenis = [r for r in sheet.get_geschiedenis(oud.kamer) if r.huurder == oud.naam]
        return render_template(
            "oude_huurder_detail.html", oud=oud, geschiedenis=list(reversed(geschiedenis)),
        )

    # --- Huurderscommunicatie (Fase 1: tijdlijn + handmatig loggen + AI) ---

    def _contact_voor_kamer(kamer: Tenant):
        """Zorgt dat er een contact bestaat voor de huurder op deze kamer (geseed
        uit de sheet) en geeft (db, contact_id) terug."""
        db = _comm_db()
        contact_id = communicatie_db.seed_contact(
            db, naam=kamer.naam, pand_slug=g.pand.slug, kamer=kamer.kamer,
            email=kamer.email, telefoon=kamer.telefoonnummer,
        )
        return db, contact_id

    @app.route("/pand/<pand_slug>/huurders/<kamer_naam>/communicatie")
    @login_required
    def huurder_communicatie(pand_slug: str, kamer_naam: str):
        sheet = SheetClient(config, g.pand)
        kamer = _kamer_of_404(sheet, kamer_naam)
        if not kamer.naam:
            flash("Deze kamer heeft nog geen huurder, dus er is geen communicatie om te tonen.")
            return redirect(url_for("huurders", pand_slug=pand_slug))
        db, contact_id = _contact_voor_kamer(kamer)
        return render_template(
            "huurder_communicatie.html", kamer=kamer,
            contact=communicatie_db.get_contact(db, contact_id),
            berichten=communicatie_db.berichten_van_contact(db, contact_id),
            concept=None, stopwoorden=[],
        )

    @app.route("/pand/<pand_slug>/huurders/<kamer_naam>/communicatie/bericht", methods=["POST"])
    @login_required
    def huurder_communicatie_bericht(pand_slug: str, kamer_naam: str):
        sheet = SheetClient(config, g.pand)
        kamer = _kamer_of_404(sheet, kamer_naam)
        if not kamer.naam:
            abort(404)
        db, contact_id = _contact_voor_kamer(kamer)
        body = request.form.get("body", "").strip()
        if not body:
            flash("Het bericht was leeg, er is niets gelogd.")
            return redirect(url_for("huurder_communicatie", pand_slug=pand_slug, kamer_naam=kamer_naam))
        datum = request.form.get("datum", "").strip()
        datum_iso = f"{datum}T12:00:00+00:00" if re.fullmatch(r"\d{4}-\d{2}-\d{2}", datum) else None
        kanaal = request.form.get("kanaal", "communicatie").strip()
        if kanaal not in {"communicatie", "whatsapp", "telefoon", "info"}:
            kanaal = "communicatie"
        communicatie_db.voeg_bericht_toe(
            db, contact_id=contact_id, pand_slug=pand_slug, kanaal=kanaal,
            richting="in" if request.form.get("richting") == "in" else "uit",
            onderwerp=request.form.get("onderwerp", "").strip() or None,
            body=body, datum=datum_iso, bron="handmatig",
        )
        flash("Bericht gelogd.")
        return redirect(url_for("huurder_communicatie", pand_slug=pand_slug, kamer_naam=kamer_naam))

    @app.route("/pand/<pand_slug>/huurders/<kamer_naam>/communicatie/whatsapp", methods=["POST"])
    @login_required
    def huurder_communicatie_whatsapp(pand_slug: str, kamer_naam: str):
        """Importeert een geexporteerde WhatsApp-chat (.txt, geupload of geplakt)
        in de tijdlijn van een huurder. Opnieuw importeren voegt niet dubbel toe
        (gesynthetiseerd message_id)."""
        sheet = SheetClient(config, g.pand)
        kamer = _kamer_of_404(sheet, kamer_naam)
        if not kamer.naam:
            abort(404)
        db, contact_id = _contact_voor_kamer(kamer)

        bestand = request.files.get("bestand")
        if bestand and bestand.filename:
            tekst = bestand.read().decode("utf-8", errors="replace")
        else:
            tekst = request.form.get("tekst", "")
        if not tekst.strip():
            flash("Geen WhatsApp-tekst ontvangen. Upload het geexporteerde .txt-bestand of plak de chat.")
            return redirect(url_for("huurder_communicatie", pand_slug=pand_slug, kamer_naam=kamer_naam))

        eigen_namen = [n.strip() for n in request.form.get("eigen_naam", "").split(",") if n.strip()]
        berichten = whatsapp_import.parse_whatsapp_export(tekst, eigen_namen=eigen_namen)
        if not berichten:
            flash("Geen berichten herkend in de export. Klopt het dat dit een WhatsApp-chat-export is?")
            return redirect(url_for("huurder_communicatie", pand_slug=pand_slug, kamer_naam=kamer_naam))

        toegevoegd = 0
        for b in berichten:
            mid = whatsapp_import.synthetiseer_message_id(contact_id, b["datum"], b["afzender"], b["body"])
            resultaat = communicatie_db.voeg_bericht_toe(
                db, contact_id=contact_id, pand_slug=pand_slug, kanaal="whatsapp",
                richting=b["richting"], van=b["afzender"], body=b["body"],
                datum=b["datum"], bron="whatsapp-export", message_id=mid,
            )
            if resultaat is not None:
                toegevoegd += 1
        overgeslagen = len(berichten) - toegevoegd
        flash(f"WhatsApp geimporteerd: {toegevoegd} bericht(en) toegevoegd"
              + (f", {overgeslagen} al aanwezig (overgeslagen)." if overgeslagen else ".")
              + " Werk eventueel de samenvatting bij zodat deze de WhatsApp meeneemt.")
        return redirect(url_for("huurder_communicatie", pand_slug=pand_slug, kamer_naam=kamer_naam))

    @app.route("/pand/<pand_slug>/huurders/<kamer_naam>/communicatie/concept", methods=["POST"])
    @login_required
    def huurder_communicatie_concept(pand_slug: str, kamer_naam: str):
        sheet = SheetClient(config, g.pand)
        kamer = _kamer_of_404(sheet, kamer_naam)
        if not kamer.naam:
            abort(404)
        db, contact_id = _contact_voor_kamer(kamer)
        berichten = communicatie_db.berichten_van_contact(db, contact_id)
        contact = communicatie_db.get_contact(db, contact_id)
        instructie = request.form.get("instructie", "").strip() or None
        # Gericht relevante oudere berichten terughalen op het onderwerp van dit
        # gesprek (jouw aanwijzing + het laatste inkomende bericht), zodat een
        # onderwerp van langer geleden niet gemist wordt zonder alles mee te sturen.
        laatste_in = next((b for b in reversed(berichten) if b["richting"] == "in"), None)
        querytekst = " ".join(
            t for t in [instructie, laatste_in["body"] if laatste_in else None] if t
        )
        recent_ids = {b["id"] for b in berichten[-communicatie_ai._RECENT_VOOR_ANTWOORD:]}
        relevante = communicatie_db.zoek_berichten(
            db, contact_id, communicatie_ai.zoektermen(querytekst), limiet=15, uitsluiten_ids=recent_ids,
        )
        concept, stopwoorden = None, []
        try:
            concept = communicatie_ai.genereer_antwoord(
                config, pand_naam=g.pand.naam, huurder_naam=kamer.naam, berichten=berichten,
                extra_instructie=instructie, samenvatting=contact["samenvatting"] if contact else None,
                relevante_berichten=relevante,
            )
            stopwoorden = communicatie_ai.vind_ai_stopwoorden(concept)
        except communicatie_ai.CommunicatieAIError as exc:
            flash(str(exc))
        return render_template(
            "huurder_communicatie.html", kamer=kamer, contact=contact,
            berichten=berichten, concept=concept, stopwoorden=stopwoorden,
        )

    @app.route("/pand/<pand_slug>/huurders/<kamer_naam>/communicatie/vraag", methods=["POST"])
    @login_required
    def huurder_communicatie_vraag(pand_slug: str, kamer_naam: str):
        """Interne vraag over het dossier van een huurder - geeft een AI-antwoord
        op basis van samenvatting + berichten, zonder een conceptmail te maken."""
        sheet = SheetClient(config, g.pand)
        kamer = _kamer_of_404(sheet, kamer_naam)
        if not kamer.naam:
            abort(404)
        db, contact_id = _contact_voor_kamer(kamer)
        berichten = communicatie_db.berichten_van_contact(db, contact_id)
        contact = communicatie_db.get_contact(db, contact_id)
        vraag = request.form.get("instructie", "").strip()
        if not vraag:
            flash("Typ eerst een vraag in het veld voordat je 'Vraag beantwoorden' klikt.")
            return render_template(
                "huurder_communicatie.html", kamer=kamer, contact=contact,
                berichten=berichten, concept=None, stopwoorden=[],
            )
        # Zelfde gerichte retrieval als bij een concept, maar op de vraag.
        recent_ids = {b["id"] for b in berichten[-communicatie_ai._RECENT_VOOR_ANTWOORD:]}
        relevante = communicatie_db.zoek_berichten(
            db, contact_id, communicatie_ai.zoektermen(vraag), limiet=15, uitsluiten_ids=recent_ids,
        )
        antwoord = None
        try:
            antwoord = communicatie_ai.beantwoord_vraag(
                config, pand_naam=g.pand.naam, huurder_naam=kamer.naam, berichten=berichten,
                vraag=vraag, samenvatting=contact["samenvatting"] if contact else None,
                relevante_berichten=relevante,
            )
        except communicatie_ai.CommunicatieAIError as exc:
            flash(str(exc))
        return render_template(
            "huurder_communicatie.html", kamer=kamer, contact=contact,
            berichten=berichten, concept=None, stopwoorden=[], antwoord=antwoord, vraag=vraag,
        )

    @app.route("/pand/<pand_slug>/huurders/<kamer_naam>/communicatie/samenvatting", methods=["POST"])
    @login_required
    def huurder_communicatie_samenvatting(pand_slug: str, kamer_naam: str):
        sheet = SheetClient(config, g.pand)
        kamer = _kamer_of_404(sheet, kamer_naam)
        if not kamer.naam:
            abort(404)
        db, contact_id = _contact_voor_kamer(kamer)
        if not communicatie_db.berichten_van_contact(db, contact_id):
            flash("Er zijn nog geen berichten om samen te vatten.")
            return redirect(url_for("huurder_communicatie", pand_slug=pand_slug, kamer_naam=kamer_naam))
        naam = kamer.naam

        # Watermerk NU vastleggen (voor het samenvatten): berichten die tijdens het
        # samenvatten binnenkomen vallen dan de volgende keer niet buiten de boot.
        watermerk = communicatie_db.nu()
        volledig_opnieuw = request.form.get("volledig") == "1"
        contact = communicatie_db.get_contact(db, contact_id)
        heeft_samenvatting = bool(contact and contact["samenvatting"]
                                  and contact["samenvatting_bijgewerkt"])
        incrementeel = heeft_samenvatting and not volledig_opnieuw
        if incrementeel:
            nieuwe = communicatie_db.berichten_sinds(db, contact_id, contact["samenvatting_bijgewerkt"])
            if not nieuwe:
                flash("De samenvatting is al bij: er zijn geen nieuwe berichten sinds de vorige keer.")
                return redirect(url_for("huurder_communicatie", pand_slug=pand_slug, kamer_naam=kamer_naam))

        def _samenvatten_op_achtergrond():
            # Eigen db-verbinding: de request-verbinding is bij terugkeer al gesloten.
            eigen_db = communicatie_db.verbind(communicatie_db.pad(config.state_dir))
            try:
                if incrementeel:
                    nieuwe_b = communicatie_db.berichten_sinds(
                        eigen_db, contact_id, contact["samenvatting_bijgewerkt"]
                    )
                    nieuw_tekst = communicatie_ai.formatteer_geschiedenis(nieuwe_b)
                    # Veel nieuwe berichten (bv. lang niet bijgewerkt)? Dan toch een
                    # volledige herberekening, anders incrementeel invouwen (1 call).
                    if nieuwe_b and len(nieuw_tekst) <= communicatie_ai._MAX_CHARS_SAMENVATTING:
                        samenvatting = communicatie_ai.werk_samenvatting_bij(
                            config, huurder_naam=naam,
                            bestaande_samenvatting=contact["samenvatting"],
                            nieuwe_berichten=nieuwe_b,
                        )
                    else:
                        berichten = communicatie_db.berichten_van_contact(eigen_db, contact_id)
                        samenvatting = communicatie_ai.genereer_samenvatting(
                            config, huurder_naam=naam, berichten=berichten
                        )
                else:
                    berichten = communicatie_db.berichten_van_contact(eigen_db, contact_id)
                    samenvatting = communicatie_ai.genereer_samenvatting(
                        config, huurder_naam=naam, berichten=berichten
                    )
                communicatie_db.zet_samenvatting(eigen_db, contact_id, samenvatting, bijgewerkt=watermerk)
            except Exception:
                app.logger.exception("Samenvatting op de achtergrond is mislukt (contact %s).", contact_id)
            finally:
                eigen_db.close()

        # Op de achtergrond draaien: bij een lange historie duurt het samenvatten
        # (map-reduce, meerdere AI-aanroepen) te lang voor één request - dat zou de
        # verbinding laten aflopen. Daarom teruggeven en het werk apart doen.
        if app.testing:
            _samenvatten_op_achtergrond()
            flash("Samenvatting bijgewerkt.")
        elif incrementeel:
            threading.Thread(target=_samenvatten_op_achtergrond, daemon=True).start()
            flash(f"De samenvatting wordt op de achtergrond bijgewerkt met {len(nieuwe)} nieuw(e) "
                  "bericht(en). Ververs over een halve minuut.")
        else:
            threading.Thread(target=_samenvatten_op_achtergrond, daemon=True).start()
            flash("De samenvatting wordt volledig opnieuw opgesteld op de achtergrond. Ververs over "
                  "een halve minuut (bij een heel lange historie kan het een paar minuten duren).")
        return redirect(url_for("huurder_communicatie", pand_slug=pand_slug, kamer_naam=kamer_naam))

    @app.route("/pand/<pand_slug>/huurders/<kamer_naam>/onderhoud-nieuw", methods=["POST"])
    @login_required
    def huurder_onderhoud_nieuw(pand_slug: str, kamer_naam: str):
        """Maakt een onderhoudsticket aan vanaf de communicatiepagina van een
        huurder - meteen gekoppeld aan die huurder/kamer."""
        sheet = SheetClient(config, g.pand)
        kamer = _kamer_of_404(sheet, kamer_naam)
        if not kamer.naam:
            abort(404)
        db, contact_id = _contact_voor_kamer(kamer)
        titel = request.form.get("titel", "").strip() or f"Onderhoud kamer {kamer.kamer}"
        omschrijving = request.form.get("omschrijving", "").strip() or None
        klus_id = communicatie_db.maak_klus(
            db, titel=titel, pand_slug=pand_slug, contact_id=contact_id, kamer=kamer.kamer,
            omschrijving=omschrijving,
        )
        if omschrijving:
            communicatie_db.voeg_bericht_toe(
                db, contact_id=contact_id, pand_slug=pand_slug, kanaal="onderhoud",
                richting="in", body=omschrijving, bron="handmatig", klus_id=klus_id,
            )
        return redirect(url_for("onderhoud_detail", klus_id=klus_id))

    @app.route("/pand/<pand_slug>/huurders/<kamer_naam>/communicatie/wachtrij", methods=["POST"])
    @login_required
    def huurder_communicatie_wachtrij(pand_slug: str, kamer_naam: str):
        sheet = SheetClient(config, g.pand)
        kamer = _kamer_of_404(sheet, kamer_naam)
        if not kamer.naam:
            abort(404)
        body = request.form.get("body", "").strip()
        if not body:
            flash("Leeg concept, er is niets in de wachtrij gezet.")
            return redirect(url_for("huurder_communicatie", pand_slug=pand_slug, kamer_naam=kamer_naam))
        db, contact_id = _contact_voor_kamer(kamer)
        actie_id = communicatie_db.maak_actie(
            db, type="concept-huurder", concept_body=body,
            concept_onderwerp=request.form.get("onderwerp", "").strip() or None,
            contact_id=contact_id, pand_slug=pand_slug, ontvanger=kamer.email or None,
        )
        flash("Concept in de wachtrij gezet." if kamer.email else
              "Concept in de wachtrij gezet. Let op: deze huurder heeft geen e-mailadres, "
              "dus versturen kan pas als je dat invult.")
        return redirect(url_for("actie_detail", actie_id=actie_id))

    # --- Onderhoud: centrale tickets over alle (toegankelijke) panden ---

    def _toegankelijke_panden() -> list:
        return [p for p in _properties() if current_user.heeft_toegang(p.slug)]

    def _klus_of_404(db, klus_id: int):
        klus = communicatie_db.get_klus(db, klus_id)
        if klus is None or not current_user.heeft_toegang(klus["pand_slug"]):
            abort(404)
        return klus

    @app.route("/onderhoud")
    @login_required
    def onderhoud_overzicht():
        panden = _toegankelijke_panden()
        slugs = [p.slug for p in panden]
        pand_namen = {p.slug: p.naam for p in panden}
        db = _comm_db()
        pand_filter = request.args.get("pand") or None
        if pand_filter not in slugs:
            pand_filter = None
        status_filter = request.args.get("status") or None
        if status_filter not in communicatie_db.ALLE_STATUSSEN:
            status_filter = None
        toon_afgerond = request.args.get("afgerond") == "1"
        klussen = communicatie_db.lijst_klussen(
            db, pand_slugs=[pand_filter] if pand_filter else slugs,
            status=status_filter,
            alleen_open=not toon_afgerond and status_filter is None,
        )
        rijen = []
        for k in klussen:
            contact = communicatie_db.get_contact(db, k["contact_id"]) if k["contact_id"] else None
            rijen.append({
                "klus": k, "pand_naam": pand_namen.get(k["pand_slug"], k["pand_slug"]),
                "contact_naam": contact["naam"] if contact else None,
            })
        return render_template(
            "onderhoud_overzicht.html", rijen=rijen, panden=panden,
            pand_filter=pand_filter, status_filter=status_filter, toon_afgerond=toon_afgerond,
            statussen=communicatie_db.ALLE_STATUSSEN, status_labels=communicatie_db.STATUS_LABELS,
        )

    @app.route("/onderhoud/kamers")
    @login_required
    def onderhoud_kamers():
        """JSON-lijstje huurders (kamer + naam) voor een pand - voor de
        huurder-keuze in het 'nieuw ticket'-formulier (vult zich pas als je een
        pand kiest, zodat de sheet alleen gelezen wordt wanneer nodig)."""
        pand_slug = request.args.get("pand", "")
        if not current_user.heeft_toegang(pand_slug):
            return jsonify([])
        pand = find_pand(_properties(), pand_slug)
        if pand is None:
            return jsonify([])
        try:
            kamers = SheetClient(config, pand).get_kamers()
        except Exception:
            app.logger.exception("Huurders ophalen voor onderhoud-ticket (pand %s) mislukt.", pand_slug)
            return jsonify([])
        return jsonify([{"kamer": k.kamer, "naam": k.naam} for k in kamers if k.naam])

    @app.route("/onderhoud/nieuw", methods=["POST"])
    @login_required
    def onderhoud_nieuw():
        titel = request.form.get("titel", "").strip()
        pand_slug = request.form.get("pand", "").strip()
        if not titel or not current_user.heeft_toegang(pand_slug):
            flash("Kies een pand en geef een korte titel op.")
            return redirect(url_for("onderhoud_overzicht"))
        db = _comm_db()
        # Optioneel meteen aan een huurder koppelen (kamer uit het formulier).
        contact_id, kamer_label = None, None
        kamer_naam = request.form.get("kamer", "").strip()
        if kamer_naam:
            pand = find_pand(_properties(), pand_slug)
            try:
                for k in SheetClient(config, pand).get_kamers():
                    if k.kamer == kamer_naam and k.naam:
                        contact_id = communicatie_db.seed_contact(
                            db, naam=k.naam, pand_slug=pand_slug, kamer=k.kamer,
                            email=k.email, telefoon=k.telefoonnummer,
                        )
                        kamer_label = k.kamer
                        break
            except Exception:
                app.logger.exception("Huurder koppelen aan nieuw ticket (pand %s) mislukt.", pand_slug)
        omschrijving = request.form.get("omschrijving", "").strip() or None
        klus_id = communicatie_db.maak_klus(
            db, titel=titel, pand_slug=pand_slug, contact_id=contact_id, kamer=kamer_label,
            omschrijving=omschrijving,
        )
        if omschrijving:
            communicatie_db.voeg_bericht_toe(
                db, contact_id=contact_id, pand_slug=pand_slug, kanaal="onderhoud",
                richting="in", body=omschrijving, bron="handmatig", klus_id=klus_id,
            )
        return redirect(url_for("onderhoud_detail", klus_id=klus_id))

    def _render_onderhoud_detail(db, klus, concept=None, stopwoorden=None):
        return render_template(
            "onderhoud_detail.html", klus=klus,
            berichten=communicatie_db.berichten_van_klus(db, klus["id"]),
            contact=communicatie_db.get_contact(db, klus["contact_id"]) if klus["contact_id"] else None,
            pand=find_pand(_properties(), klus["pand_slug"]),
            concept=concept, stopwoorden=stopwoorden or [],
            statussen=communicatie_db.ALLE_STATUSSEN, status_labels=communicatie_db.STATUS_LABELS,
            vakmannen=communicatie_db.lijst_vakmannen(db),
            vakman=communicatie_db.get_vakman(db, klus["vakman_id"]) if klus["vakman_id"] else None,
        )

    @app.route("/onderhoud/<int:klus_id>")
    @login_required
    def onderhoud_detail(klus_id: int):
        db = _comm_db()
        return _render_onderhoud_detail(db, _klus_of_404(db, klus_id))

    @app.route("/onderhoud/<int:klus_id>/bericht", methods=["POST"])
    @login_required
    def onderhoud_bericht(klus_id: int):
        db = _comm_db()
        klus = _klus_of_404(db, klus_id)
        body = request.form.get("body", "").strip()
        if body:
            datum = request.form.get("datum", "").strip()
            datum_iso = f"{datum}T12:00:00+00:00" if re.fullmatch(r"\d{4}-\d{2}-\d{2}", datum) else None
            communicatie_db.voeg_bericht_toe(
                db, contact_id=klus["contact_id"], pand_slug=klus["pand_slug"], kanaal="onderhoud",
                richting="in" if request.form.get("richting") == "in" else "uit",
                onderwerp=request.form.get("onderwerp", "").strip() or None,
                body=body, datum=datum_iso, bron="handmatig", klus_id=klus_id,
            )
            communicatie_db.raak_klus_aan(db, klus_id)
            flash("Bericht toegevoegd.")
        return redirect(url_for("onderhoud_detail", klus_id=klus_id))

    @app.route("/onderhoud/<int:klus_id>/concept", methods=["POST"])
    @login_required
    def onderhoud_concept(klus_id: int):
        db = _comm_db()
        klus = _klus_of_404(db, klus_id)
        berichten = communicatie_db.berichten_van_klus(db, klus_id)
        contact = communicatie_db.get_contact(db, klus["contact_id"]) if klus["contact_id"] else None
        pand = find_pand(_properties(), klus["pand_slug"])
        concept, stopwoorden = None, []
        try:
            concept = communicatie_ai.genereer_antwoord(
                config, pand_naam=pand.naam if pand else klus["pand_slug"],
                huurder_naam=contact["naam"] if contact else "de huurder",
                berichten=berichten, extra_instructie=request.form.get("instructie", "").strip() or None,
            )
            stopwoorden = communicatie_ai.vind_ai_stopwoorden(concept)
        except communicatie_ai.CommunicatieAIError as exc:
            flash(str(exc))
        return _render_onderhoud_detail(db, klus, concept=concept, stopwoorden=stopwoorden)

    @app.route("/onderhoud/<int:klus_id>/status", methods=["POST"])
    @login_required
    def onderhoud_status(klus_id: int):
        db = _comm_db()
        klus = _klus_of_404(db, klus_id)
        nieuwe = request.form.get("status", "")
        if nieuwe in communicatie_db.ALLE_STATUSSEN:
            communicatie_db.zet_klus_status(db, klus_id, nieuwe)
            flash("Status bijgewerkt.")
        return redirect(url_for("onderhoud_detail", klus_id=klus_id))

    @app.route("/onderhoud/<int:klus_id>/wachtrij", methods=["POST"])
    @login_required
    def onderhoud_wachtrij(klus_id: int):
        db = _comm_db()
        klus = _klus_of_404(db, klus_id)
        body = request.form.get("body", "").strip()
        if not body:
            flash("Leeg concept, er is niets in de wachtrij gezet.")
            return redirect(url_for("onderhoud_detail", klus_id=klus_id))
        emails = communicatie_db.emails_van_contact(db, klus["contact_id"]) if klus["contact_id"] else []
        actie_id = communicatie_db.maak_actie(
            db, type="concept-huurder", concept_body=body,
            concept_onderwerp=request.form.get("onderwerp", "").strip() or None,
            contact_id=klus["contact_id"], pand_slug=klus["pand_slug"], klus_id=klus_id,
            ontvanger=emails[0] if emails else None,
        )
        flash("Concept in de wachtrij gezet." if emails else
              "Concept in de wachtrij gezet. Let op: geen e-mailadres bekend voor deze huurder, "
              "dus versturen kan pas als dat ingevuld is.")
        return redirect(url_for("actie_detail", actie_id=actie_id))

    # --- Klusjesmannen-beheer + vakman inschakelen (dubbele mail) ---

    @app.route("/onderhoud/vakmannen", methods=["GET", "POST"])
    @login_required
    def vakmannen_beheer():
        db = _comm_db()
        if request.method == "POST":
            naam = request.form.get("naam", "").strip()
            if naam:
                communicatie_db.voeg_vakman_toe(
                    db, naam=naam, vak=request.form.get("vak", "").strip() or None,
                    email=request.form.get("email", "").strip() or None,
                    telefoon=request.form.get("telefoon", "").strip() or None,
                )
                flash("Klusjesman toegevoegd.")
            else:
                flash("Geef in elk geval een naam op.")
            return redirect(url_for("vakmannen_beheer"))
        return render_template(
            "vakmannen.html", vakmannen=communicatie_db.lijst_vakmannen(db, alleen_actief=False)
        )

    @app.route("/onderhoud/vakmannen/<int:vakman_id>/actief", methods=["POST"])
    @login_required
    def vakman_actief(vakman_id: int):
        db = _comm_db()
        communicatie_db.zet_vakman_actief(db, vakman_id, request.form.get("actief") == "1")
        return redirect(url_for("vakmannen_beheer"))

    @app.route("/onderhoud/<int:klus_id>/vakman-inschakelen", methods=["POST"])
    @login_required
    def onderhoud_vakman_inschakelen(klus_id: int):
        db = _comm_db()
        klus = _klus_of_404(db, klus_id)
        vakman = communicatie_db.get_vakman(db, request.form.get("vakman_id", type=int) or 0)
        if vakman is None:
            flash("Kies een klusjesman.")
            return redirect(url_for("onderhoud_detail", klus_id=klus_id))
        pand = find_pand(_properties(), klus["pand_slug"])
        contact = communicatie_db.get_contact(db, klus["contact_id"]) if klus["contact_id"] else None
        huurder_naam = contact["naam"] if contact else "de huurder"
        adres = (pand.naam if pand else klus["pand_slug"]) + (f" (kamer {klus['kamer']})" if klus["kamer"] else "")
        reden = klus["titel"] + (f": {klus['omschrijving']}" if klus["omschrijving"] else "")
        emails = communicatie_db.emails_van_contact(db, klus["contact_id"]) if klus["contact_id"] else []

        # 1. Concept naar de huurder (met de vakman-info erin verwerkt).
        vakman_contact = ", ".join(x for x in [vakman["telefoon"], vakman["email"]] if x)
        extra = (
            f"Laat de huurder weten dat {vakman['naam']}"
            + (f" ({vakman['vak']})" if vakman["vak"] else "")
            + " is ingeschakeld voor deze klus"
            + (f" en rechtstreeks bereikbaar is op {vakman_contact}" if vakman_contact else "")
            + ". De huurder mag zelf een afspraak maken."
        )
        try:
            huurder_concept = communicatie_ai.genereer_antwoord(
                config, pand_naam=pand.naam if pand else klus["pand_slug"],
                huurder_naam=huurder_naam, berichten=communicatie_db.berichten_van_klus(db, klus_id),
                extra_instructie=extra,
            )
            communicatie_db.maak_actie(
                db, type="concept-huurder", concept_body=huurder_concept,
                concept_onderwerp=f"Re: {klus['titel']}", contact_id=klus["contact_id"],
                pand_slug=klus["pand_slug"], klus_id=klus_id, ontvanger=emails[0] if emails else None,
            )
        except communicatie_ai.CommunicatieAIError as exc:
            flash(f"Het AI-concept voor de huurder is niet gelukt ({exc}); de mail aan de klusjesman staat wel klaar.")

        # 2. Mail aan de klusjesman (vaste sjabloontekst met de vaste instructies).
        vak_onderwerp, vak_body = communicatie_ai.bouw_vakman_mail(
            vakman_naam=vakman["naam"], vak=vakman["vak"], huurder_naam=huurder_naam,
            adres=adres, reden=reden, beheerder_telefoon=config.beheerder_telefoon,
        )
        communicatie_db.maak_actie(
            db, type="concept-vakman", concept_body=vak_body, concept_onderwerp=vak_onderwerp,
            contact_id=klus["contact_id"], pand_slug=klus["pand_slug"], klus_id=klus_id,
            ontvanger=vakman["email"],
        )
        communicatie_db.koppel_vakman(db, klus_id, vakman["id"])
        communicatie_db.zet_klus_status(db, klus_id, communicatie_db.KLUS_VAKMAN)
        flash("Klusjesman ingeschakeld. Twee concepten staan klaar in Openstaande acties (huurder + klusjesman).")
        return redirect(url_for("acties_overzicht"))

    # --- Goedkeuringswachtrij (openstaande acties: concepten die op jouw akkoord wachten) ---

    def _actie_of_404(db, actie_id: int):
        actie = communicatie_db.get_actie(db, actie_id)
        if actie is None or not current_user.heeft_toegang(actie["pand_slug"]):
            abort(404)
        return actie

    @app.route("/acties")
    @login_required
    def acties_overzicht():
        panden = _toegankelijke_panden()
        pand_namen = {p.slug: p.naam for p in panden}
        db = _comm_db()
        acties = communicatie_db.lijst_acties(
            db, pand_slugs=[p.slug for p in panden],
            inclusief_ongekoppeld=current_user.alle_panden,
        )
        rijen = []
        for a in acties:
            contact = communicatie_db.get_contact(db, a["contact_id"]) if a["contact_id"] else None
            rijen.append({
                "actie": a,
                "pand_naam": pand_namen.get(a["pand_slug"], a["pand_slug"] or "Nog koppelen"),
                "contact_naam": contact["naam"] if contact else None,
            })
        return render_template("acties_overzicht.html", rijen=rijen)

    @app.route("/acties/<int:actie_id>")
    @login_required
    def actie_detail(actie_id: int):
        db = _comm_db()
        actie = _actie_of_404(db, actie_id)
        contact = communicatie_db.get_contact(db, actie["contact_id"]) if actie["contact_id"] else None
        return render_template(
            "actie_detail.html", actie=actie, contact=contact,
            pand=find_pand(_properties(), actie["pand_slug"]),
            stopwoorden=communicatie_ai.vind_ai_stopwoorden(actie["concept_body"] or ""),
        )

    @app.route("/acties/<int:actie_id>/opslaan", methods=["POST"])
    @login_required
    def actie_opslaan(actie_id: int):
        db = _comm_db()
        _actie_of_404(db, actie_id)
        communicatie_db.werk_actie_concept_bij(
            db, actie_id, request.form.get("onderwerp", "").strip() or None,
            request.form.get("body", "").strip(),
        )
        flash("Concept opgeslagen.")
        return redirect(url_for("actie_detail", actie_id=actie_id))

    @app.route("/acties/<int:actie_id>/versturen", methods=["POST"])
    @login_required
    def actie_versturen(actie_id: int):
        db = _comm_db()
        actie = _actie_of_404(db, actie_id)
        onderwerp = request.form.get("onderwerp", "").strip()
        body = request.form.get("body", "").strip()
        ontvanger = (actie["ontvanger"] or "").strip()
        if not ontvanger:
            flash("Geen e-mailadres bekend, dus versturen kan niet. Vul het e-mailadres bij de "
                  "huurder in (Huurders -> Bewerken) en zet daarna een nieuw concept in de wachtrij.")
            return redirect(url_for("actie_detail", actie_id=actie_id))
        if not body:
            flash("Lege tekst, er is niets verstuurd.")
            return redirect(url_for("actie_detail", actie_id=actie_id))
        # De (eventueel aangepaste) tekst eerst vastleggen, dan pas versturen.
        communicatie_db.werk_actie_concept_bij(db, actie_id, onderwerp or None, body)
        try:
            verstuur_email(config, ontvanger, onderwerp or "(geen onderwerp)", body, bcc=[])
        except MailError as exc:
            flash(f"Versturen is mislukt: {exc}")
            return redirect(url_for("actie_detail", actie_id=actie_id))
        kanaal = "onderhoud" if actie["klus_id"] else "communicatie"
        communicatie_db.voeg_bericht_toe(
            db, contact_id=actie["contact_id"], pand_slug=actie["pand_slug"], kanaal=kanaal,
            richting="uit", naar=ontvanger, onderwerp=onderwerp or None, body=body,
            bron="verzonden", klus_id=actie["klus_id"],
        )
        if actie["klus_id"]:
            communicatie_db.raak_klus_aan(db, actie["klus_id"])
        communicatie_db.zet_actie_status(db, actie_id, communicatie_db.ACTIE_VERZONDEN)
        flash(f"Verstuurd naar {ontvanger}.")
        return redirect(url_for("acties_overzicht"))

    @app.route("/acties/<int:actie_id>/verwerpen", methods=["POST"])
    @login_required
    def actie_verwerpen(actie_id: int):
        db = _comm_db()
        _actie_of_404(db, actie_id)
        communicatie_db.zet_actie_status(db, actie_id, communicatie_db.ACTIE_VERWORPEN)
        flash("Concept verworpen.")
        return redirect(url_for("acties_overzicht"))

    def _kamer_form_naar_velden(form) -> dict:
        kale_huurprijs = form.get("kale_huurprijs", "").strip()
        servicekosten = form.get("servicekosten", "").strip()
        borg_bedrag = form.get("borg_bedrag", "").strip()
        return {
            "naam": form.get("naam", "").strip(),
            "kamer": form.get("kamer", "").strip(),
            "verwacht_bedrag": parse_bedrag(form.get("verwacht_bedrag", "0")),
            "iban": form.get("iban", "").strip().replace(" ", "").upper() or None,
            "zoekwoord": form.get("zoekwoord", "").strip() or None,
            "kale_huurprijs": parse_bedrag(kale_huurprijs) if kale_huurprijs else None,
            "servicekosten": parse_bedrag(servicekosten) if servicekosten else None,
            "contract_einddatum": form.get("contract_einddatum", "").strip() or None,
            "opmerking": form.get("opmerking", "").strip() or None,
            "email": form.get("email", "").strip() or None,
            "telefoonnummer": form.get("telefoonnummer", "").strip() or None,
            "geboortedatum": form.get("geboortedatum", "").strip() or None,
            "geboorteplaats": form.get("geboorteplaats", "").strip() or None,
            "studentnummer": form.get("studentnummer", "").strip() or None,
            "studierichting": form.get("studierichting", "").strip() or None,
            "borgsteller_naam": form.get("borgsteller_naam", "").strip() or None,
            "borgsteller_relatie": form.get("borgsteller_relatie", "").strip() or None,
            "contract_startdatum": form.get("contract_startdatum", "").strip() or None,
            "borg_bedrag": parse_bedrag(borg_bedrag) if borg_bedrag else None,
        }

    @app.route("/pand/<pand_slug>/huurders/<kamer_naam>/bewerken", methods=["GET", "POST"])
    @login_required
    def huurder_bewerken(pand_slug: str, kamer_naam: str):
        sheet = SheetClient(config, g.pand)
        kamer = _kamer_of_404(sheet, kamer_naam)
        if request.method == "POST":
            velden = _kamer_form_naar_velden(request.form)
            if kamer.naam and kamer.naam != velden["naam"]:
                # een andere (of geen) huurder komt voor deze kamer in de plaats -
                # bewaar de vertrekkende huurder nog even (zie Huurders-pagina).
                sheet.archiveer_vertrokken_huurder(kamer)
                drive_sync.verhuis_naar_oude_huurders(config, g.pand, kamer.naam)
            if velden["naam"] and velden["naam"] != kamer.naam:
                drive_sync.maak_huurder_map(config, g.pand, velden["naam"])
            if velden["kamer"] and velden["kamer"] != kamer.kamer and not any(
                k.kamer == kamer.kamer for k in sheet.get_kamers() if k.row_index != kamer.row_index
            ):
                # Kamernaam gewijzigd: overal meehernoemen (zie kamer_hernoemen).
                kamer_hernoemen.hernoem_kamer(config, g.pand.slug, g.pand.naam, kamer.kamer, velden["kamer"])
            sheet.update_kamer(row_index=kamer.row_index, **velden)
            flash(f"Kamer {velden['kamer'] or kamer_naam} bijgewerkt.")
            return redirect(url_for("huurders", pand_slug=pand_slug))
        return render_template("huurder_bewerken.html", kamer=kamer)

    @app.route("/pand/<pand_slug>/huurders/mailen", methods=["GET", "POST"])
    @login_required
    def huishouden_mailen(pand_slug: str):
        sheet = SheetClient(config, g.pand)
        tenants = sheet.get_tenants()
        tenants_met_mail = [t for t in tenants if t.email]
        tenants_zonder_mail = [t for t in tenants if not t.email]
        # Ruimere termijn dan het grijze "recent vertrokken"-blokje op de
        # Huurders-pagina (dat gaat om zichtbaarheid, dit om nog daadwerkelijk
        # kunnen mailen) - soms staat een nieuwe huurder al in de sheet
        # terwijl de vorige huurder de laatste weken van hun opzegtermijn nog
        # gewoon in de kamer woont, en moet je dus de vertrokken huurder
        # kunnen bereiken i.p.v. de nieuwe.
        oude_huurders = sheet.get_recent_vertrokken_huurders(dagen=61)
        oude_huurders_met_mail = [h for h in oude_huurders if h.email]
        oude_huurders_zonder_mail = [h for h in oude_huurders if not h.email]

        if request.method == "POST":
            onderwerp = request.form.get("onderwerp", "").strip()
            tekst = request.form.get("tekst", "").strip()
            geselecteerde_kamers = request.form.getlist("kamers")
            try:
                geselecteerde_oude_huurders = [int(r) for r in request.form.getlist("oude_huurders")]
            except ValueError:
                geselecteerde_oude_huurders = []
            ontvangers = [t for t in tenants_met_mail if t.kamer in geselecteerde_kamers]
            ontvangers += [h for h in oude_huurders_met_mail if h.row_index in geselecteerde_oude_huurders]
            if not onderwerp or not tekst or not ontvangers:
                if not onderwerp or not tekst:
                    flash("Onderwerp en tekst zijn verplicht.")
                else:
                    flash("Selecteer minstens 1 huurder om naar te mailen.")
                return render_template(
                    "huishouden_mailen.html", tenants_met_mail=tenants_met_mail,
                    tenants_zonder_mail=tenants_zonder_mail, oude_huurders_met_mail=oude_huurders_met_mail,
                    oude_huurders_zonder_mail=oude_huurders_zonder_mail, onderwerp=onderwerp, tekst=tekst,
                    geselecteerde_kamers=geselecteerde_kamers,
                    geselecteerde_oude_huurders=geselecteerde_oude_huurders,
                )
            bcc = _ontvangers(g.pand.slug, "huishouden", list(dict.fromkeys(config.email_bcc + g.pand.extra_bcc)))
            aan = ", ".join(t.email for t in ontvangers)
            try:
                verstuur_email(config, aan, onderwerp, tekst, bcc=bcc)
                flash(
                    f"Mail verstuurd naar het hele huishouden ({len(ontvangers)} huurder(s), "
                    "als groep in één mail)."
                )
            except MailError:
                flash("Versturen van de mail is mislukt.")
            zonder_mail = tenants_zonder_mail + oude_huurders_zonder_mail
            if zonder_mail:
                flash(
                    "Geen e-mailadres bekend voor: "
                    f"{', '.join(t.naam for t in zonder_mail)} - deze hebben niets ontvangen."
                )
            return redirect(url_for("huurders", pand_slug=pand_slug))

        return render_template(
            "huishouden_mailen.html", tenants_met_mail=tenants_met_mail,
            tenants_zonder_mail=tenants_zonder_mail, oude_huurders_met_mail=oude_huurders_met_mail,
            oude_huurders_zonder_mail=oude_huurders_zonder_mail,
            onderwerp=request.args.get("onderwerp", ""), tekst=request.args.get("tekst", ""),
            geselecteerde_kamers=[t.kamer for t in tenants_met_mail], geselecteerde_oude_huurders=[],
        )

    # --- Betalingen ---

    @app.route("/pand/<pand_slug>/betalingen", methods=["GET", "POST"])
    @login_required
    def betalingen(pand_slug: str):
        net_gecontroleerd = None
        if request.method == "POST":
            if not bankkoppeling.leesbaar(config, g.pand):
                flash(
                    "Dit pand heeft geen bunq-rekening gekoppeld (het IBAN is geen bunq-rekening), "
                    "dus de betalingen kunnen niet automatisch worden uitgelezen. Je kunt de "
                    "huurdersgegevens wel gewoon beheren."
                )
                return redirect(url_for("betalingen", pand_slug=pand_slug))
            _tenants, results, unmatched = run_check(config, g.pand, dry_run=False)
            net_gecontroleerd = {"results": results, "unmatched": unmatched}
        sheet = SheetClient(config, g.pand)
        tenants_by_kamer = {k.kamer: k for k in sheet.get_kamers()}
        huidige_maand = date.today().strftime("%Y-%m")
        verzonden = {
            (kamer, soort): state.email_verzonden_op(pand_slug, kamer, soort, huidige_maand, config.state_dir)
            for kamer in tenants_by_kamer
            for soort in _EMAIL_SOORTEN
        }
        cache = state.load(pand_slug, config.state_dir)

        # Oud-huurder-signaal: een niet-gekoppelde betaling die op de naam van een
        # vertrokken huurder lijkt, is vaak een vergeten automatische overschrijving
        # van iemand die net is uitgetrokken. Die wil je niet missen - vandaar een
        # aparte, prominente waarschuwing bovenaan (naast het gewone rijtje). Puur een
        # verrijking: mag de betaalpagina nooit breken, ook niet als de "Vertrokken"-
        # sheet ontbreekt of de opvraging hapert.
        try:
            vertrokken = sheet.get_alle_vertrokken_huurders()
        except Exception:  # noqa: BLE001 - niet-kritisch: val terug op geen signaal
            vertrokken = []

        def _oud_huurder(tegenpartij_naam, omschrijving):
            for oud in vertrokken:
                if betaling_matcht_naam(tegenpartij_naam or "", omschrijving or "", oud.naam):
                    return oud
            return None

        if net_gecontroleerd:
            ongekoppeld = [
                (p.tegenpartij_naam, p.omschrijving, p.bedrag, p.datum.strftime("%d-%m-%Y"))
                for p in net_gecontroleerd["unmatched"]
            ]
        else:
            ongekoppeld = [
                (p.get("tegenpartij_naam", ""), p.get("omschrijving", ""), p.get("bedrag"), p.get("datum"))
                for p in (cache or {}).get("niet_gekoppelde_betalingen_lijst", [])
            ]
        oud_huurder_signalen = []
        for tegenpartij_naam, omschrijving, bedrag, datum in ongekoppeld:
            oud = _oud_huurder(tegenpartij_naam, omschrijving)
            if oud is not None:
                oud_huurder_signalen.append({
                    "oud_naam": oud.naam, "kamer": oud.kamer, "row_index": oud.row_index,
                    "tegenpartij_naam": tegenpartij_naam, "bedrag": bedrag, "datum": datum,
                })

        return render_template(
            "betalingen.html",
            net_gecontroleerd=net_gecontroleerd,
            cache=cache,
            tenants_by_kamer=tenants_by_kamer,
            verzonden=verzonden,
            herken_oud_huurder=_oud_huurder,
            oud_huurder_signalen=oud_huurder_signalen,
            heeft_bunq_rekening=bankkoppeling.leesbaar(config, g.pand),
            bank_sessie=(enable_banking.sessie_voor(config.state_dir, g.pand.bunq_rekening_iban)
                         if not g.pand.heeft_bunq_rekening else None),
            bank_geldig_tot=enable_banking.geldig_tot(
                enable_banking.sessie_voor(config.state_dir, g.pand.bunq_rekening_iban)
                if not g.pand.heeft_bunq_rekening else None),
            bank_verlopen=bool(g.pand.bunq_rekening_iban) and not g.pand.heeft_bunq_rekening and not enable_banking.is_gekoppeld(
                config.state_dir, g.pand.bunq_rekening_iban),
            bank_koppelbaar=(not g.pand.heeft_bunq_rekening and _volledige_toegang()
                             and enable_banking.is_ingesteld(config.state_dir)),
            handmatig_goedgekeurd=state.goedgekeurde_kamers(pand_slug, huidige_maand, config.state_dir),
        )

    @app.route("/pand/<pand_slug>/betalingen/<kamer_naam>/goedkeuren", methods=["POST"])
    @login_required
    def betaling_goedkeuren(pand_slug: str, kamer_naam: str):
        # Zet een kamer handmatig op "Betaald" (groen) - handig bij huurderwissels /
        # rommelige overboekingen. De automatische controle houdt 'm daarna groen
        # (run_check overlay) tot je het ongedaan maakt. De origineel-status onthouden
        # we voor "ongedaan maken".
        maand = date.today().strftime("%Y-%m")
        regel = state.status_voor_kamer(state.load(pand_slug, config.state_dir), kamer_naam)
        origineel = (regel or {}).get("status") or Status.NIET_ONTVANGEN.value
        state.zet_handmatig_betaald(pand_slug, kamer_naam, maand, origineel, config.state_dir)
        state.overschrijf_status_in_cache(pand_slug, kamer_naam, Status.BETAALD.value, config.state_dir)
        flash(f"Kamer '{kamer_naam}' handmatig op Betaald gezet. De automatische controle laat 'm nu groen "
              "staan (geen herinneringen) tot je het ongedaan maakt.")
        return redirect(url_for("betalingen", pand_slug=pand_slug))

    @app.route("/pand/<pand_slug>/betalingen/<kamer_naam>/goedkeuren-ongedaan", methods=["POST"])
    @login_required
    def betaling_goedkeuren_ongedaan(pand_slug: str, kamer_naam: str):
        maand = date.today().strftime("%Y-%m")
        origineel = state.verwijder_handmatig_betaald(pand_slug, kamer_naam, maand, config.state_dir)
        state.overschrijf_status_in_cache(pand_slug, kamer_naam, origineel or Status.NIET_ONTVANGEN.value, config.state_dir)
        flash(f"Handmatige goedkeuring voor '{kamer_naam}' ongedaan gemaakt. Klik 'Nu controleren' voor de "
              "actuele status uit bunq.")
        return redirect(url_for("betalingen", pand_slug=pand_slug))

    @app.route("/pand/<pand_slug>/bank/koppelen", methods=["POST"])
    @login_required
    def bank_koppelen(pand_slug: str):
        """Start de koppeling van een niet-bunq rekening (Rabobank) via Enable Banking:
        stuurt door naar de bank, waar je in de bank-app bevestigt."""
        if not _volledige_toegang() or g.pand.heeft_bunq_rekening:
            abort(403)
        kenmerk = secrets.token_urlsafe(24)
        session["bank_koppeling"] = {"state": kenmerk, "pand_slug": pand_slug}
        try:
            url = enable_banking.start_koppeling(
                config.state_dir, bank="Rabobank", land="NL",
                redirect_url=url_for("bank_callback", _external=True), state=kenmerk,
            )
        except enable_banking.EnableBankingError as exc:
            flash(f"Koppelen starten mislukt: {exc}")
            return redirect(url_for("betalingen", pand_slug=pand_slug))
        return redirect(url)

    @app.route("/bank/callback")
    @login_required
    def bank_callback():
        """Terugkeer van de bank na het bevestigen: sessie aanmaken en bewaren."""
        if not _volledige_toegang():
            abort(403)
        verwacht = session.pop("bank_koppeling", None) or {}
        pand_slug = verwacht.get("pand_slug")
        terug = url_for("betalingen", pand_slug=pand_slug) if pand_slug else url_for("start")
        if request.args.get("error"):
            flash(f"Koppelen afgebroken: {request.args.get('error_description') or request.args.get('error')}")
            return redirect(terug)
        if not verwacht or request.args.get("state") != verwacht.get("state") or not request.args.get("code"):
            flash("Koppelen mislukt: onbekende of verlopen aanvraag. Probeer het opnieuw.")
            return redirect(terug)
        try:
            ibans = enable_banking.rond_koppeling_af(config.state_dir, request.args["code"])
        except enable_banking.EnableBankingError as exc:
            flash(f"Koppelen mislukt: {exc}")
            return redirect(terug)
        if not ibans:
            flash("De bank gaf geen rekening terug. Probeer het opnieuw en kies de rekening van het pand.")
        else:
            flash(f"Bankrekening gekoppeld ({len(ibans)} rekening(en)). Klik 'Nu controleren' om de betalingen op te halen.")
        return redirect(terug)

    @app.route("/pand/<pand_slug>/betalingen/geschiedenis-aanvullen", methods=["POST"])
    @login_required
    def geschiedenis_aanvullen(pand_slug: str):
        if not bankkoppeling.leesbaar(config, g.pand):
            flash("Dit pand heeft geen bunq-rekening; de betaalgeschiedenis kan niet automatisch worden aangevuld.")
            return redirect(url_for("betalingen", pand_slug=pand_slug))
        aantal = backfill_geschiedenis(config, g.pand)
        flash(
            f"Betaalgeschiedenis aangevuld voor in totaal {aantal} maand(en) - per kamer vanaf de "
            "bekende contract-startdatum (kolom 'Contract startdatum'), of anders de standaard "
            "12 maanden terug."
        )
        return redirect(url_for("betalingen", pand_slug=pand_slug))

    _EMAIL_SOORTEN = {
        "herinnering": (bouw_herinnering, "Betaalherinnering"),
        "ingebrekestelling": (bouw_ingebrekestelling, "Ingebrekestelling"),
    }

    @app.route("/pand/<pand_slug>/kamers/<kamer_naam>/email/<soort>", methods=["GET", "POST"])
    @login_required
    def kamer_email(pand_slug: str, kamer_naam: str, soort: str):
        if soort not in _EMAIL_SOORTEN:
            abort(404)
        bouwer, titel = _EMAIL_SOORTEN[soort]
        sheet = SheetClient(config, g.pand)
        kamer = _kamer_of_404(sheet, kamer_naam)
        if not kamer.email:
            flash(f"Kamer {kamer_naam} heeft geen e-mailadres - vul dit eerst in bij Huurders.")
            return redirect(url_for("betalingen", pand_slug=pand_slug))

        status = state.status_voor_kamer(state.load(pand_slug, config.state_dir), kamer_naam)
        ontvangen_bedrag = parse_bedrag(status["ontvangen_bedrag"]) if status else Decimal("0")

        if request.method == "POST":
            onderwerp = request.form.get("onderwerp", "").strip()
            tekst = request.form.get("tekst", "").strip()
            bcc = _ontvangers(g.pand.slug, "herinneringen", list(dict.fromkeys(config.email_bcc + g.pand.extra_bcc)))
            try:
                verstuur_email(config, kamer.email, onderwerp, tekst, bcc=bcc)
            except MailError as exc:
                flash(str(exc))
                return render_template(
                    "kamer_email.html", kamer=kamer, soort=soort, titel=titel,
                    onderwerp=onderwerp, tekst=tekst,
                )
            huidige_maand = date.today().strftime("%Y-%m")
            state.markeer_email_verzonden(pand_slug, kamer_naam, soort, huidige_maand, config.state_dir)
            flash(f"{titel} verstuurd naar {kamer.naam} ({kamer.email}).")
            return redirect(url_for("betalingen", pand_slug=pand_slug))

        opgesteld = bouwer(g.pand, kamer, ontvangen_bedrag)
        return render_template(
            "kamer_email.html", kamer=kamer, soort=soort, titel=titel,
            onderwerp=opgesteld["onderwerp"], tekst=opgesteld["tekst"],
        )

    # --- Kamers ---

    @app.route("/pand/<pand_slug>/kamers")
    @login_required
    def kamers_overzicht(pand_slug: str):
        sheet = SheetClient(config, g.pand)
        return render_template("kamers.html", kamers=sheet.get_kamers(), cache=state.load(pand_slug, config.state_dir))

    @app.route("/pand/<pand_slug>/kamers/<kamer_naam>")
    @login_required
    def kamer_detail(pand_slug: str, kamer_naam: str):
        sheet = SheetClient(config, g.pand)
        kamer = _kamer_of_404(sheet, kamer_naam)
        cache_status = state.status_voor_kamer(state.load(pand_slug, config.state_dir), kamer_naam)
        geschiedenis = sheet.get_geschiedenis(kamer_naam)
        if kamer.naam:
            geschiedenis = voeg_actuele_maand_toe(geschiedenis, cache_status, kamer_naam, kamer.naam)
        return render_template(
            "kamer_detail.html",
            kamer=kamer,
            geschiedenis=list(reversed(geschiedenis)),
            betrouwbaarheid=bereken_betrouwbaarheid(geschiedenis),
            cache_status=cache_status,
            contracten=contracts.list_contracten_voor_kamer(pand_slug, kamer_naam, config.state_dir),
            aanzeg_status=bereken_aanzeg_status(kamer.contract_einddatum),
        )

    # --- Aanbod beheren (foto's/video's + beschikbaarheid voor de publieke aanbodpagina) ---

    @app.route("/pand/<pand_slug>/kamers/<kamer_naam>/aanbod", methods=["GET", "POST"])
    @login_required
    def kamer_aanbod(pand_slug: str, kamer_naam: str):
        sheet = SheetClient(config, g.pand)
        kamer = _kamer_of_404(sheet, kamer_naam)
        if request.method == "POST":
            # Eén statuskeuze: verborgen / beschikbaar (groen) / in optie (oranje) /
            # verhuurd (rood). Zonder "aanbod_status" (oud formulier/tests): de losse vinkjes.
            aanbod_status = request.form.get("aanbod_status")
            if aanbod_status in ("verborgen", "beschikbaar", "optie", "verhuurd"):
                beschikbaar = aanbod_status in ("beschikbaar", "optie")
                aanbod_optie = aanbod_status == "optie"
                aanbod_verhuurd = aanbod_status == "verhuurd"
            else:
                beschikbaar = request.form.get("beschikbaar") == "on"
                aanbod_verhuurd = request.form.get("aanbod_verhuurd") == "on"
                aanbod_optie = False
            studenten_verplicht = request.form.get("studenten_verplicht") == "on"
            omschrijving = request.form.get("omschrijving", "").strip() or None
            prijs = request.form.get("advertentie_prijs", "").strip()
            oppervlakte = request.form.get("advertentie_oppervlakte", "").strip() or None
            beschikbaar_per = request.form.get("advertentie_beschikbaar_per", "").strip() or None
            beschikbaar_tot = request.form.get("advertentie_beschikbaar_tot", "").strip() or None
            borg = request.form.get("advertentie_borg", "").strip()
            try:
                prijs_bedrag = parse_bedrag(prijs) if prijs else None
                borg_bedrag = parse_bedrag(borg) if borg else None
            except ValueError:
                flash("Kon de prijs of waarborgsom niet lezen - vul een bedrag in zoals 725,00 of 725.")
                media = _lees_aanbod_media_veilig(kamer_naam)
                standaard_omschrijving = kamer.advertentie_omschrijving or ads.genereer_advertentie(g.pand, kamer)["beschrijving"]
                return render_template(
                    "kamer_aanbod.html", kamer=kamer, media=media, standaard_omschrijving=standaard_omschrijving,
                )
            try:
                sheet.update_aanbod(
                    kamer.row_index, beschikbaar, omschrijving, kamer.advertentie_map_id,
                    prijs=prijs_bedrag, oppervlakte=oppervlakte,
                    beschikbaar_per=beschikbaar_per, beschikbaar_tot=beschikbaar_tot,
                    borg=borg_bedrag, aanbod_verhuurd=aanbod_verhuurd,
                    studenten_verplicht=studenten_verplicht, aanbod_optie=aanbod_optie,
                )
            except Exception:
                app.logger.exception(
                    "Bijwerken van aanbod voor kamer %s (pand %s) is mislukt.", kamer_naam, pand_slug
                )
                flash(
                    "Opslaan is helaas mislukt door een fout bij het schrijven naar de sheet - "
                    "probeer het nog eens, en laat het weten als dit blijft gebeuren."
                )
                media = _lees_aanbod_media_veilig(kamer_naam)
                standaard_omschrijving = kamer.advertentie_omschrijving or ads.genereer_advertentie(g.pand, kamer)["beschrijving"]
                return render_template(
                    "kamer_aanbod.html", kamer=kamer, media=media, standaard_omschrijving=standaard_omschrijving,
                )
            flash("Aanbod bijgewerkt.")
            return redirect(url_for("kamer_aanbod", pand_slug=pand_slug, kamer_naam=kamer_naam))
        media = _lees_aanbod_media_veilig(kamer_naam)
        standaard_omschrijving = kamer.advertentie_omschrijving or ads.genereer_advertentie(g.pand, kamer)["beschrijving"]
        kamernet = None
        if _volledige_toegang():
            conn = kamernet_db.verbind(config.state_dir)
            try:
                kamernet = {
                    "cfg": kamernet_db.laad_auto_reactie(conn, g.pand.slug, kamer.kamer) or {},
                    "advertenties": [a for a in kamernet_db.lijst_advertenties(conn)
                                     if a["pand_slug"] == g.pand.slug and a["kamer"] == kamer.kamer],
                }
            finally:
                conn.close()
        return render_template(
            "kamer_aanbod.html", kamer=kamer, media=media, standaard_omschrijving=standaard_omschrijving,
            kamernet=kamernet,
        )

    @app.route("/pand/<pand_slug>/kamers/<kamer_naam>/kamernet-reactie", methods=["POST"])
    @login_required
    def kamer_kamernet_reactie(pand_slug: str, kamer_naam: str):
        """Automatische eerste reactie op Kamernet voor deze kamer: tekst + filters
        opslaan, en aan/uit zetten (aan = geldt voor reacties vanaf nu)."""
        if not _volledige_toegang():
            abort(403)
        kamer = _kamer_of_404(SheetClient(config, g.pand), kamer_naam)
        f = request.form
        actie = f.get("actie")
        tekst = (f.get("tekst") or "").strip()
        try:
            max_leeftijd = int(f["max_leeftijd"]) if (f.get("max_leeftijd") or "").strip() else None
        except ValueError:
            flash("Maximale leeftijd moet een getal zijn.")
            return redirect(url_for("kamer_aanbod", pand_slug=pand_slug, kamer_naam=kamer_naam) + "#kamernet")
        if actie == "aan" and not tekst:
            flash("Plak eerst de tekst van de reactie - zonder tekst kan de automatische reactie niet aan.")
            return redirect(url_for("kamer_aanbod", pand_slug=pand_slug, kamer_naam=kamer_naam) + "#kamernet")
        conn = kamernet_db.verbind(config.state_dir)
        try:
            kamernet_db.bewaar_auto_reactie(
                conn, g.pand.slug, kamer.kamer, tekst=tekst, geslacht=f.get("geslacht", ""),
                max_leeftijd=max_leeftijd, student=f.get("student", ""),
                uiterlijke_ingang=(f.get("uiterlijke_ingang") or "").strip() or None,
            )
            gekoppeld = any(a["pand_slug"] == g.pand.slug and a["kamer"] == kamer.kamer
                            for a in kamernet_db.lijst_advertenties(conn))
            if actie in ("aan", "uit"):
                kamernet_db.zet_auto_actief(conn, g.pand.slug, kamer.kamer, actie == "aan")
            conn.commit()
        finally:
            conn.close()
        if actie == "aan":
            flash("Automatische reactie staat AAN: alle Kamernet-reacties (ook de bestaande) die aan de filters voldoen krijgen dit bericht bij de volgende ophaalronde."
                  + ("" if gekoppeld else " Let op: er is nog geen Kamernet-advertentie aan deze kamer gekoppeld (zie Kamernet)."))
        elif actie == "uit":
            flash("Automatische reactie staat UIT.")
        else:
            flash("Tekst en filters opgeslagen.")
        return redirect(url_for("kamer_aanbod", pand_slug=pand_slug, kamer_naam=kamer_naam) + "#kamernet")

    @app.route("/pand/<pand_slug>/kamers/<kamer_naam>/aanbod/upload", methods=["POST"])
    @login_required
    def kamer_aanbod_upload(pand_slug: str, kamer_naam: str):
        _kamer_of_404(SheetClient(config, g.pand), kamer_naam)
        media_client = _aanbod_media()
        try:
            aantal, overgeslagen = 0, []
            for bestand in request.files.getlist("bestand"):
                if bestand and bestand.filename:
                    soort = bestand.mimetype or ""
                    if not soort.startswith(("image/", "video/")):
                        soort = mimetypes.guess_type(bestand.filename)[0] or ""  # bv. .heic als octet-stream
                    if not soort.startswith(("image/", "video/")):
                        overgeslagen.append(bestand.filename)
                        continue
                    media_client.upload_bestand(kamer_naam, bestand.filename, soort, bestand.read())
                    aantal += 1
            if overgeslagen:
                flash("Overgeslagen (geen foto of video): " + ", ".join(overgeslagen))
            if aantal or not overgeslagen:
                flash(f"{aantal} bestand(en) geupload." if aantal else "Geen bestand geselecteerd.")
        except Exception:
            app.logger.exception("Uploaden van aanbod-foto/video voor kamer %s is mislukt.", kamer_naam)
            flash("Uploaden is helaas mislukt (probeer het opnieuw).")
        return redirect(url_for("kamer_aanbod", pand_slug=pand_slug, kamer_naam=kamer_naam))

    @app.route("/pand/<pand_slug>/kamers/<kamer_naam>/aanbod/<file_id>/verwijderen", methods=["POST"])
    @login_required
    def kamer_aanbod_media_verwijderen(pand_slug: str, kamer_naam: str, file_id: str):
        _kamer_of_404(SheetClient(config, g.pand), kamer_naam)
        _aanbod_media().verwijder_bestand(kamer_naam, file_id)
        flash("Bestand verwijderd.")
        return redirect(url_for("kamer_aanbod", pand_slug=pand_slug, kamer_naam=kamer_naam))

    @app.route("/pand/<pand_slug>/kamers/<kamer_naam>/aanbod/<file_id>/weergeven")
    @login_required
    def kamer_aanbod_media(pand_slug: str, kamer_naam: str, file_id: str):
        """Toont een aanbod-foto/video inline (geen Content-Disposition: attachment,
        anders tonen <img>/<video>-tags op de 'Aanbod beheren'-pagina niets)."""
        _kamer_of_404(SheetClient(config, g.pand), kamer_naam)
        return _serveer_media(_aanbod_media(), kamer_naam, file_id)

    # --- Aanmeldingen (reacties op de publieke aanbodpagina) ---

    @app.route("/pand/<pand_slug>/aanmeldingen")
    @login_required
    def aanmeldingen_overzicht(pand_slug: str):
        sheet = SheetClient(config, g.pand)
        # (kamer, naam, email) van elke al ingeplande bezichtiging - zodat de
        # pagina kan tonen wie al is uitgenodigd, handig bij het kiezen van
        # een vervanger voor een afgezegd tijdslot.
        ingepland = {(b[3], b[4], b[5]) for b in sheet.get_bezichtigingen()}
        return render_template("aanmeldingen.html", rijen=sheet.get_aanmeldingen(), ingepland=ingepland)

    @app.route("/pand/<pand_slug>/aanmeldingen/wissen", methods=["POST"])
    @login_required
    def aanmeldingen_wissen(pand_slug: str):
        sheet = SheetClient(config, g.pand)
        sheet.wis_aanmeldingen()
        flash("Lijst met aanmeldingen gewist.")
        return redirect(url_for("aanmeldingen_overzicht", pand_slug=pand_slug))

    @app.route("/pand/<pand_slug>/aanmeldingen/bezichtigingen")
    @login_required
    def bezichtigingen_overzicht(pand_slug: str):
        sheet = SheetClient(config, g.pand)
        alle = sheet.get_bezichtigingen_rijk()
        alle.sort(key=lambda b: (b["datum"], b["tijd_start"]))
        # Wie "geen interesse meer" aanklikte (rode knop) valt uit het actieve
        # overzicht, maar blijft - apart getoond - wél in de lijst staan.
        actief = [b for b in alle if b["reactie"] != bezichtiging.REACTIE_AFGEZEGD]
        afgezegd = [b for b in alle if b["reactie"] == bezichtiging.REACTIE_AFGEZEGD]
        # Per (actieve) datum één "herinnering sturen"-knop: aantal ingeplande
        # bezichtigers die dag, nette NL-datum voor de knoptekst.
        actieve_datums = []
        for d in sorted({b["datum"] for b in actief}):
            try:
                d_nl = date.fromisoformat(d).strftime("%d-%m-%Y")
            except ValueError:
                d_nl = d
            actieve_datums.append(
                {"iso": d, "nl": d_nl, "aantal": sum(1 for b in actief if b["datum"] == d)}
            )
        return render_template(
            "bezichtigingen_overzicht.html", actief=actief, afgezegd=afgezegd,
            actieve_datums=actieve_datums,
            REACTIE_BEVESTIGD=bezichtiging.REACTIE_BEVESTIGD,
        )

    @app.route("/pand/<pand_slug>/bezichtiging/<token>/<actie>")
    def bezichtiging_reactie(pand_slug: str, token: str, actie: str):
        """Publieke (geen login) landingspagina van de groene/rode knop uit de
        bevestigingsmail: de aanmelder bevestigt zijn komst of geeft aan geen
        interesse meer te hebben. Idempotent, laatste klik wint - de pagina toont
        ook de tegenovergestelde knop zodat een per ongeluk (of door een mail-
        scanner) ingedrukte knop te corrigeren is. `g.pand` is al gezet door
        _laad_pand_en_check_toegang (404 bij een onbekend pand)."""
        if actie not in ("bevestigen", "afzeggen"):
            abort(404)
        reactie = bezichtiging.REACTIE_BEVESTIGD if actie == "bevestigen" else bezichtiging.REACTIE_AFGEZEGD
        sheet = SheetClient(config, g.pand)
        try:
            bez = sheet.zet_reactie_via_token(token, reactie)
        except Exception:
            app.logger.exception("Reactie op bezichtiging verwerken mislukt (pand %s).", pand_slug)
            bez = None
        if bez is None:
            return render_template("bezichtiging_reactie.html", pand=g.pand, onbekend=True), 404
        if bez.get("afgewezen_op"):
            return render_template("bezichtiging_reactie.html", pand=g.pand, bez=bez, vrijgegeven=True)
        return render_template(
            "bezichtiging_reactie.html", pand=g.pand, bez=bez, token=token,
            bevestigd=(reactie == bezichtiging.REACTIE_BEVESTIGD),
        )

    @app.route("/pand/<pand_slug>/aanmeldingen/bezichtigingen/verwijderen", methods=["POST"])
    @login_required
    def bezichtigingen_verwijderen(pand_slug: str):
        sheet = SheetClient(config, g.pand)
        try:
            rijnummers = [int(r) for r in request.form.getlist("rijnummers")]
        except ValueError:
            flash("Ongeldige aanvraag - probeer opnieuw.")
            return redirect(url_for("bezichtigingen_overzicht", pand_slug=pand_slug))
        if not rijnummers:
            flash("Selecteer minstens 1 bezichtiging om te verwijderen.")
            return redirect(url_for("bezichtigingen_overzicht", pand_slug=pand_slug))
        # van hoog naar laag rijnummer verwijderen - anders schuiven latere
        # rijnummers op en verwijder je per ongeluk de verkeerde regel
        for rijnummer in sorted(rijnummers, reverse=True):
            try:
                sheet.verwijder_bezichtiging(rijnummer)
            except Exception:
                app.logger.exception("Verwijderen van bezichtiging (rij %s) mislukt.", rijnummer)
                flash("Verwijderen van één of meer bezichtigingen is mislukt - probeer het nog eens.")
                return redirect(url_for("bezichtigingen_overzicht", pand_slug=pand_slug))
        flash(f"{len(rijnummers)} bezichtiging(en) verwijderd - dat tijdslot is nu weer vrij.")
        return redirect(url_for("bezichtigingen_overzicht", pand_slug=pand_slug))

    @app.route("/pand/<pand_slug>/aanmeldingen/bezichtigingen/herinnering", methods=["POST"])
    @login_required
    def bezichtiging_herinnering(pand_slug: str):
        """Stuurt vlak vóór de bezichtiging een korte herinnering naar iedereen
        die op de gekozen datum nog actief ingepland staat (afgezegden niet).
        Geen nieuwe bevestigingsvraag - alleen een reminder met één duidelijke
        rode afzeg-knop (zelfde token/link als de bevestigingsmail), zodat wie
        toch niet kan dat laagdrempelig doorgeeft en z'n tijdslot vrijkomt."""
        sheet = SheetClient(config, g.pand)
        datum_iso = request.form.get("datum", "").strip()
        try:
            datum = date.fromisoformat(datum_iso)
        except ValueError:
            flash("Ongeldige datum voor de herinnering.")
            return redirect(url_for("bezichtigingen_overzicht", pand_slug=pand_slug))
        actief = [
            b for b in sheet.get_bezichtigingen_rijk()
            if b["datum"] == datum_iso and b["reactie"] != bezichtiging.REACTIE_AFGEZEGD
        ]
        if not actief:
            flash("Geen actieve bezichtigingen op die datum - geen herinnering verstuurd.")
            return redirect(url_for("bezichtigingen_overzicht", pand_slug=pand_slug))
        # BCC naar de beheerder(s), zodat je zelf een kopie krijgt van elke
        # verstuurde herinnering - net als bij de bevestigingsmail.
        beheerder_bcc = _ontvangers(g.pand.slug, "bezichtigingen", config.email_bcc_beheerder or config.email_bcc)
        verstuurd = 0
        mislukt = []
        for b in actief:
            afzeg_url = None
            if b.get("token"):
                afzeg_url = url_for(
                    "bezichtiging_reactie", pand_slug=pand_slug, token=b["token"],
                    actie="afzeggen", _external=True,
                )
            mail = bezichtiging.bouw_herinneringsmail(g.pand, b, datum, afzeg_url)
            try:
                verstuur_email(config, b["email"], mail["onderwerp"], mail["tekst"], bcc=beheerder_bcc, html=mail.get("html"))
                verstuurd += 1
            except MailError:
                app.logger.exception("Herinneringsmail bezichtiging mislukt voor %s.", b["email"])
                mislukt.append(b["naam"])
        if verstuurd:
            flash(
                f"Herinnering met afzegknop verstuurd naar {verstuurd} ingeplande "
                f"bezichtiger(s) voor {datum.strftime('%d-%m-%Y')}."
            )
        if mislukt:
            flash("Mislukt voor: " + ", ".join(mislukt) + " - controleer het e-mailadres.")
        return redirect(url_for("bezichtigingen_overzicht", pand_slug=pand_slug))

    def _bezichtiging_uit_form(sheet):
        try:
            bez = sheet.get_bezichtiging(int(request.form.get("bezichtiging_id", "")))
        except ValueError:
            bez = None
        if bez is None:
            flash("Bezichtiging niet gevonden - ververs de pagina en probeer opnieuw.")
        return bez

    @app.route("/pand/<pand_slug>/aanmeldingen/bezichtigingen/bevestig-reminder", methods=["POST"])
    @login_required
    def bezichtiging_bevestig_reminder(pand_slug: str):
        """Eén aanmelder die nog niet reageerde opnieuw vragen of hij komt
        (groene/rode knop, zelfde token). Het tijdstip wordt onthouden en op het
        overzicht getoond; daarna verschijnt daar de knop Afwijzen."""
        sheet = SheetClient(config, g.pand)
        terug = redirect(url_for("bezichtigingen_overzicht", pand_slug=pand_slug))
        bez = _bezichtiging_uit_form(sheet)
        if bez is None:
            return terug
        if bez["reactie"] or not bez["token"]:
            flash(f"{bez['naam']} heeft al gereageerd of heeft geen knoppen-link - geen reminder verstuurd.")
            return terug
        try:
            datum = date.fromisoformat(bez["datum"])
        except ValueError:
            flash("Ongeldige datum bij deze bezichtiging.")
            return terug

        def link(actie):
            return url_for("bezichtiging_reactie", pand_slug=pand_slug, token=bez["token"],
                           actie=actie, _external=True)

        mail = bezichtiging.bouw_bevestig_reminder(g.pand, bez, datum, link("bevestigen"), link("afzeggen"))
        kopie = _ontvangers(g.pand.slug, "bezichtigingen", config.email_bcc_beheerder or config.email_bcc)
        try:
            verstuur_email(config, bez["email"], mail["onderwerp"], mail["tekst"], bcc=kopie, html=mail["html"])
        except MailError:
            app.logger.exception("Bevestig-reminder bezichtiging mislukt (id %s).", bez["id"])
            flash(f"Reminder naar {bez['naam']} mislukt - controleer het e-mailadres.")
            return terug
        sheet.zet_reminder_verstuurd(bez["id"])
        flash(f"Reminder met bevestigknoppen verstuurd naar {bez['naam']}.")
        return terug

    @app.route("/pand/<pand_slug>/aanmeldingen/bezichtigingen/afwijzen", methods=["POST"])
    @login_required
    def bezichtiging_afwijzen(pand_slug: str):
        """Geen reactie op de reminder: tijdslot vrijgeven. Zelfde effect als de
        rode knop (naar Afgezegd), plus een mail dat de plek vervallen is."""
        sheet = SheetClient(config, g.pand)
        terug = redirect(url_for("bezichtigingen_overzicht", pand_slug=pand_slug))
        bez = _bezichtiging_uit_form(sheet)
        if bez is None:
            return terug
        if bez["reactie"]:
            flash(f"{bez['naam']} heeft inmiddels zelf gereageerd - niet afgewezen.")
            return terug
        sheet.wijs_bezichtiging_af(bez["id"])
        try:
            mail = bezichtiging.bouw_afwijsmail(g.pand, bez, date.fromisoformat(bez["datum"]))
            kopie = _ontvangers(g.pand.slug, "bezichtigingen", config.email_bcc_beheerder or config.email_bcc)
            verstuur_email(config, bez["email"], mail["onderwerp"], mail["tekst"], bcc=kopie)
            flash(f"{bez['naam']} afgewezen en gemaild dat de plek vervallen is. Het tijdslot is weer vrij.")
        except (ValueError, MailError):
            app.logger.exception("Afwijsmail bezichtiging mislukt (id %s).", bez["id"])
            flash(f"{bez['naam']} staat op Afgezegd, maar de mail is niet verstuurd - controleer het e-mailadres.")
        return terug

    # --- Documenten opvragen bij de gekozen kandidaat (na de bezichtiging) ---

    def _documenten_media(pand=None) -> LokaleMediaClient:
        return LokaleMediaClient(config, pand or g.pand, "documentverzoeken")

    def _upload_url(token: str) -> str:
        return url_for("kandidaat_documenten_upload", token=token, _external=True)

    def _vind_aanmelding_rij(pand, verzoek: dict) -> list[str] | None:
        """Zoekt de aanmelding van deze kandidaat op, via kamer+naam+email -
        dezelfde combinatie waarmee het documentverzoek zelf is aangemaakt
        (zie documentverzoek.maak_sleutel()). None als er geen (meer) te
        vinden is (bv. de aanmeldingenlijst is intussen gewist)."""
        sheet = SheetClient(config, pand)
        return next(
            (r for r in sheet.get_aanmeldingen() if r[1] == verzoek["kamer"] and r[2] == verzoek["naam"] and r[3] == verzoek["email"]),
            None,
        )

    def _studiebewijs_van_aanmelding(pand, verzoek: dict, aanmelding_rij: list[str] | None) -> tuple[str, str, bytes] | None:
        if aanmelding_rij is None or not aanmelding_rij[15]:
            return None
        bestand_id = aanmelding_rij[15].rsplit("/", 1)[-1]
        return _aanmeldingen_media(pand).lees_bestand(verzoek["kamer"], bestand_id)

    def _kopieer_studie_bewijs_naar_drive(pand, verzoek: dict) -> None:
        """Kopieert het eerder aangeleverde bewijs van inschrijving (indien
        aanwezig) ook naar de Drive-map van de kandidaat - zo staan alle
        documenten van deze kandidaat straks bij elkaar, ongeacht wanneer ze
        zijn aangeleverd. Best-effort: een ontbrekende/onvindbare aanmelding
        mag de rest van de upload nooit laten mislukken."""
        try:
            aanmelding_rij = _vind_aanmelding_rij(pand, verzoek)
            gevonden = _studiebewijs_van_aanmelding(pand, verzoek, aanmelding_rij)
            if gevonden is None:
                return
            bestandsnaam, _mimetype, inhoud = gevonden
            drive_sync.upload_bestand(config, pand, verzoek["naam"], bestandsnaam, inhoud)
        except Exception:
            app.logger.exception(
                "Kopiëren van bewijs inschrijving naar Drive is mislukt (pand %s, sleutel %s).",
                pand.slug, verzoek["sleutel"],
            )

    def _genereer_concept_contract_uit_ai_resultaat(pand, pand_slug: str, verzoek: dict, ai_resultaat: dict, aanmelding_rij: list[str] | None) -> str:
        sheet = SheetClient(config, pand)
        kamers = sheet.get_kamers()
        kamer_tenant = next((k for k in kamers if k.kamer == verzoek["kamer"]), None)
        aantal_bewoners = len([k for k in kamers if k.naam]) or len(kamers) or 1

        def _geld(bedrag):
            return f"€{format_bedrag_nl(bedrag)}" if bedrag is not None else ""

        # Bij een directe aanvraag (geen bezichtiging/aanmelding) komen de
        # contractvelden uit de vragenlijst die de huurder zelf op de publieke
        # pagina heeft ingevuld (zie documentverzoek.AANVRAAG_VELDEN); anders uit
        # de aanmelding-rij.
        gegevens = verzoek.get("aanvraag_gegevens") or {}

        def _uit_aanmelding(index: int) -> str:
            return aanmelding_rij[index] if aanmelding_rij else ""

        form_data = {
            "kamer": verzoek["kamer"],
            # De (Engelse) kamernaam is meteen een nette omschrijving voor
            # artikel 1 ("The room, ground floor street side, located at ...").
            "kamer_omschrijving": verzoek["kamer"][:1].lower() + verzoek["kamer"][1:],
            # De naam op het ID-document is leidend voor het contract (dat is
            # de wettelijke naam) - valt terug op de aanmelding/het
            # documentverzoek zelf als de AI geen naam kon uitlezen.
            "huurder_naam": ai_resultaat.get("volledige_naam") or _uit_aanmelding(2) or verzoek["naam"],
            "geboortedatum": ai_resultaat.get("geboortedatum") or "",
            "geboorteplaats": ai_resultaat.get("geboorteplaats") or "",
            "studentnummer": ai_resultaat.get("studentnummer") or _uit_aanmelding(7) or gegevens.get("studentnummer", ""),
            "studierichting": ai_resultaat.get("studierichting") or _uit_aanmelding(6) or gegevens.get("studie", ""),
            "email": verzoek["email"],
            "borgsteller_naam": _uit_aanmelding(16) or gegevens.get("borgsteller_naam", ""),
            "borgsteller_relatie": _uit_aanmelding(17) or gegevens.get("borgsteller_relatie", ""),
            "borgsteller_email": _uit_aanmelding(18) or gegevens.get("borgsteller_email", ""),
            "kale_huurprijs": _geld(kamer_tenant.kale_huurprijs) if kamer_tenant else "",
            "servicekosten": _geld(kamer_tenant.servicekosten) if kamer_tenant else "",
            "huurprijs": _geld(kamer_tenant.verwacht_bedrag) if kamer_tenant else "",
            "borg": "",
            "aantal_bewoners": str(aantal_bewoners),
            "ingangsdatum": _uit_aanmelding(8) or gegevens.get("gewenste_ingangsdatum") or date.today().isoformat(),
            "einddatum": "",
            "bijzonderheden": "",
        }
        return contracts.genereer_contract(pand_slug, pand, ImmutableMultiDict(form_data), config.state_dir)

    def _verwerk_documenten_met_ai(pand, pand_slug: str, verzoek: dict) -> None:
        """De "magie": leest de zojuist geuploade documenten (+ het eerder
        aangeleverde bewijs van inschrijving) met AI uit, vergelijkt dat met
        de aanmelding, en stelt op basis daarvan automatisch een concept-
        huurcontract op - met een bevestigingsmail naar de beheerder. Volledig
        best-effort en op de achtergrond van de uploadaanvraag: als AI niet
        is ingesteld, een document onleesbaar is, of er iets anders misgaat,
        blijft gewoon alles staan zoals het is - de beheerder kan het concept
        dan nog steeds handmatig opstellen via de bestaande "Contract maken"-
        knop bij Aanmeldingen."""
        try:
            aanmelding_rij = _vind_aanmelding_rij(pand, verzoek)
            documenten: list[tuple[str, str, bytes]] = []
            for doc in verzoek["documenten"]:
                gevonden = _documenten_media(pand).lees_bestand(verzoek["sleutel"], doc["bestand_id"])
                if gevonden:
                    documenten.append(gevonden)
            studiebewijs = _studiebewijs_van_aanmelding(pand, verzoek, aanmelding_rij)
            if studiebewijs:
                documenten.append(studiebewijs)

            ai_resultaat = document_ai.lees_documenten_uit(config, documenten)
            mismatches = document_ai.vergelijk_met_aanmelding(
                ai_resultaat, verzoek["naam"],
                aanmelding_rij[6] if aanmelding_rij else "", aanmelding_rij[7] if aanmelding_rij else "",
            )
            bestandsnaam = _genereer_concept_contract_uit_ai_resultaat(pand, pand_slug, verzoek, ai_resultaat, aanmelding_rij)
            documentverzoek.zet_ai_resultaat(pand_slug, verzoek["sleutel"], ai_resultaat, mismatches, bestandsnaam, config.state_dir)

            # Eerst de melding, dan pas het (trage) Drive-werk: draait op een
            # achtergrondthread die bij een herstart (uitrol) gewoon stopt - zo
            # ging er een "concept klaar"-mail verloren (dec 2026).
            contract_url = url_for("contract_mailen", pand_slug=pand_slug, bestandsnaam=bestandsnaam, _external=True)
            mismatch_tekst = ("\n\nLet op, mogelijk afwijkende gegevens:\n- " + "\n- ".join(mismatches)) if mismatches else ""
            # Naar de beheerder uit de env (EMAIL_BCC_BEHEERDER, valt terug op EMAIL_BCC) -
            # geen adres in de code: deze repository is openbaar.
            beheerder_adres = next(iter(config.email_bcc_beheerder or config.email_bcc or []), "")
            try:
                if not beheerder_adres:
                    raise MailError("geen beheerder-adres ingesteld (EMAIL_BCC_BEHEERDER)")
                verstuur_email(
                    config, beheerder_adres,
                    f"Concept-huurcontract klaar - kamer {verzoek['kamer']}, {pand.naam}",
                    f"Het concept-huurcontract voor {verzoek['naam']} (kamer {verzoek['kamer']}, {pand.naam}) "
                    f"staat klaar, automatisch opgesteld op basis van de aangeleverde documenten:\n{contract_url}"
                    f"{mismatch_tekst}",
                    bcc=[],
                )
            except MailError:  # de Drive-map hieronder moet dan toch nog hernoemd worden
                app.logger.exception("Mail 'concept-huurcontract klaar' (sleutel %s) is mislukt.", verzoek["sleutel"])

            # De kandidaat leverde documenten aan onder haar zelf-ingevulde
            # naam; het contract is nu opgesteld met de volledige, wettelijke
            # naam van het ID-bewijs. Verhuis de al aangemaakte documentenmap
            # naar die officiële naam, zodat documenten + concept + straks het
            # getekende contract in één map blijven i.p.v. twee losse mapjes.
            officiele_naam = contracts.lees_metadata(pand_slug, bestandsnaam, config.state_dir).get("huurder_naam", "")
            drive_sync.hernoem_huurder_map(config, pand, verzoek["naam"], officiele_naam)
        except document_ai.DocumentAIError as exc:
            app.logger.warning(
                "AI-uitlezen van documenten is overgeslagen (pand %s, sleutel %s): %s", pand.slug, verzoek["sleutel"], exc
            )
        except Exception:
            app.logger.exception(
                "Automatisch verwerken van documenten (AI + concept-contract) is mislukt (pand %s, sleutel %s).",
                pand.slug, verzoek["sleutel"],
            )

    @app.route("/pand/<pand_slug>/aanmeldingen/bezichtigingen/documenten-verzoeken", methods=["POST"])
    @login_required
    def documentverzoek_voorbeeld(pand_slug: str):
        try:
            rijnummers = [int(r) for r in request.form.getlist("rijnummers")]
        except ValueError:
            flash("Ongeldige aanvraag - probeer opnieuw.")
            return redirect(url_for("bezichtigingen_overzicht", pand_slug=pand_slug))
        if len(rijnummers) != 1:
            flash("Selecteer precies 1 kandidaat om documenten bij op te vragen.")
            return redirect(url_for("bezichtigingen_overzicht", pand_slug=pand_slug))

        sheet = SheetClient(config, g.pand)
        gekozen = next((r for rijnummer, r in sheet.get_bezichtigingen_met_rijnummer() if rijnummer == rijnummers[0]), None)
        if gekozen is None:
            flash("Deze bezichtiging bestaat niet meer.")
            return redirect(url_for("bezichtigingen_overzicht", pand_slug=pand_slug))
        _datum, _tijd_start, _tijd_eind, kamer, naam, email, telefoon, _manier, _bel_nr, _bevestigd_op = gekozen
        if not email:
            flash(f"Geen e-mailadres bekend voor {naam or 'deze kandidaat'} - kan geen documentverzoek versturen.")
            return redirect(url_for("bezichtigingen_overzicht", pand_slug=pand_slug))

        # Het verzoek (en dus de echte, unieke upload-link) wordt al hier
        # aangemaakt zodat het voorbeeldscherm de kloppende link kan tonen -
        # er wordt pas gemaild na bevestiging (zie documentverzoek_versturen).
        verzoek = documentverzoek.start_documentverzoek(pand_slug, kamer, naam, email, telefoon, config.state_dir)
        # Vinkje op het voorbeeldscherm: óók bewijs van inschrijving opvragen (de
        # advertentie stelde studenten niet verplicht, maar deze kandidaat studeert
        # toch). Het vinkje omzetten laadt dit scherm opnieuw met de bijpassende mail.
        vraag_inschrijving = request.form.get("vraag_inschrijving") == "on"
        mail = documentverzoek.bouw_documentverzoek_mail(
            g.pand, kamer, naam, _upload_url(verzoek["token"]), vraag_inschrijving=vraag_inschrijving,
        )
        return render_template(
            "documentverzoek_voorbeeld.html", sleutel=verzoek["sleutel"], kandidaat_naam=naam,
            onderwerp=mail["onderwerp"], tekst=mail["tekst"],
            rijnummer=rijnummers[0], vraag_inschrijving=vraag_inschrijving,
        )

    @app.route("/pand/<pand_slug>/documentverzoek/<sleutel>/versturen", methods=["POST"])
    @login_required
    def documentverzoek_versturen(pand_slug: str, sleutel: str):
        verzoek = documentverzoek.lees_verzoek(pand_slug, sleutel, config.state_dir)
        if verzoek is None:
            abort(404)
        onderwerp = request.form.get("onderwerp", "").strip()
        tekst = request.form.get("tekst", "").strip()
        if not onderwerp or not tekst:
            flash("Onderwerp en tekst zijn verplicht.")
            return redirect(url_for("bezichtigingen_overzicht", pand_slug=pand_slug))
        bcc = _ontvangers(pand_slug, "contracten", config.email_bcc)
        try:
            verstuur_email(config, verzoek["email"], onderwerp, tekst, bcc=bcc)
        except MailError:
            app.logger.exception("Documentverzoek-mail naar %s is mislukt.", verzoek["email"])
            flash("Versturen van het documentverzoek is mislukt - probeer het nog eens.")
            return redirect(url_for("bezichtigingen_overzicht", pand_slug=pand_slug))
        if not verzoek.get("direct"):
            documentverzoek.zet_vraag_inschrijving(
                pand_slug, sleutel, request.form.get("vraag_inschrijving") == "on", config.state_dir,
            )
        documentverzoek.markeer_verzonden(pand_slug, sleutel, config.state_dir)
        flash(f"Documentverzoek verstuurd naar {verzoek['naam'] or verzoek['email']}.")
        return redirect(url_for("documentverzoek_status", pand_slug=pand_slug, sleutel=sleutel))

    @app.route("/pand/<pand_slug>/kamers/<kamer_naam>/directe-aanvraag", methods=["GET", "POST"])
    @login_required
    def directe_aanvraag(pand_slug: str, kamer_naam: str):
        """Nieuwe huurder die rechtstreeks (via-via) gevonden is, zonder
        bezichtiging: je vult haar naam + e-mail in en krijgt één link waarop ze
        zowel haar gegevens invult als haar documenten uploadt (stap 1 + 2
        gecombineerd), zodat het concept-huurcontract opgesteld kan worden zonder
        dat ze eerst als aanmelding in het systeem hoeft te staan."""
        if request.method == "POST":
            # Naam/e-mail zijn optioneel: standaard vult de huurder zelf alles in op de
            # publieke pagina. Vul je ze tóch vast in, dan staan ze voor haar voorgevuld
            # (en kun je de link ook mailen).
            naam = request.form.get("naam", "").strip()
            email = request.form.get("email", "").strip()
            telefoon = request.form.get("telefoon", "").strip()
            verzoek = documentverzoek.start_documentverzoek(
                pand_slug, kamer_naam, naam, email, telefoon, config.state_dir, direct=True
            )
            upload_url = _upload_url(verzoek["token"])
            mail = documentverzoek.bouw_directe_aanvraag_mail(g.pand, kamer_naam, naam, upload_url)
            return render_template(
                "directe_aanvraag_link.html", kamer=kamer_naam, upload_url=upload_url,
                sleutel=verzoek["sleutel"], email=email,
                onderwerp=mail["onderwerp"], tekst=mail["tekst"],
                annuleren_url=url_for("kamer_detail", pand_slug=pand_slug, kamer_naam=kamer_naam),
            )
        return render_template("directe_aanvraag.html", kamer=kamer_naam, naam="", email="", telefoon="")

    @app.route("/pand/<pand_slug>/documentverzoeken")
    @login_required
    def documentverzoeken_overzicht(pand_slug: str):
        return render_template(
            "documentverzoeken_overzicht.html", verzoeken=documentverzoek.list_verzoeken(pand_slug, config.state_dir)
        )

    @app.route("/pand/<pand_slug>/documentverzoek/<sleutel>")
    @login_required
    def documentverzoek_status(pand_slug: str, sleutel: str):
        verzoek = documentverzoek.lees_verzoek(pand_slug, sleutel, config.state_dir)
        if verzoek is None:
            abort(404)
        return render_template("documentverzoek_status.html", verzoek=verzoek)

    @app.route("/pand/<pand_slug>/documentverzoek/<sleutel>/bestand/<bestand_id>")
    @login_required
    def documentverzoek_bestand(pand_slug: str, sleutel: str, bestand_id: str):
        gevonden = _documenten_media().lees_bestand(sleutel, bestand_id)
        if not gevonden:
            abort(404)
        naam, mimetype, inhoud = gevonden
        return Response(inhoud, mimetype=mimetype, headers={"Content-Disposition": f'inline; filename="{naam}"'})

    @app.route("/documenten/<token>", methods=["GET", "POST"])
    def kandidaat_documenten_upload(token: str):
        """Publieke uploadpagina (geen login) waarop de kandidaat-huurder,
        via de link uit het documentverzoek, een kopie van ID/paspoort en
        bewijs van inkomen/garantsteller kan aanleveren."""
        gevonden = documentverzoek.zoek_via_token(token, config.state_dir)
        if gevonden is None:
            abort(404)
        pand_slug, verzoek = gevonden
        pand = find_pand(_properties(), pand_slug)
        if pand is None:
            abort(404)

        if request.method == "POST":
            # Bij een directe aanvraag vult de huurder hier ook de vragenlijst in
            # (er is geen aanmelding in het systeem) - meteen bewaren, ook als de
            # bestand-upload daarna eventueel misgaat.
            if verzoek.get("direct"):
                # De huurder vult zelf haar contactgegevens in (blanco link). Die
                # overnemen op het verzoek zodat de Drive-map + het concept-contract
                # kloppen (alleen niet-lege waarden overschrijven, zodat een vooraf
                # ingevulde link blijft werken). Naam + e-mail moeten uiteindelijk
                # bekend zijn (uit het formulier of al op het verzoek).
                verzoek = documentverzoek.zet_huurder_contact(
                    pand_slug, verzoek["sleutel"],
                    request.form.get("naam", "").strip(),
                    request.form.get("email", "").strip(),
                    request.form.get("telefoon", "").strip(), config.state_dir)
                if not verzoek.get("naam") or not verzoek.get("email"):
                    return render_template(
                        "documenten_upload.html", pand=pand, verzoek=verzoek,
                        aanvraag_velden=documentverzoek.AANVRAAG_VELDEN,
                        fout="Please fill in at least your name and email address.",
                    ), 400
                gegevens = {key: request.form.get(key, "").strip() for key, _label in documentverzoek.AANVRAAG_VELDEN}
                verzoek = documentverzoek.zet_aanvraag_gegevens(pand_slug, verzoek["sleutel"], gegevens, config.state_dir)

            categorieen = {
                "id_bestanden": "Copy of ID or passport",
                "inkomen_bestanden": "Proof of income or guarantor",
                "inschrijving_bestanden": "Proof of enrolment",
            }
            geuploade_documenten = []
            try:
                for veldnaam, categorie_label in categorieen.items():
                    for bestand in request.files.getlist(veldnaam):
                        if not bestand or not bestand.filename:
                            continue
                        bestandsnaam = f"{categorie_label} - {bestand.filename}"
                        inhoud = bestand.read()
                        bestand_id = _documenten_media(pand).upload_bestand(
                            verzoek["sleutel"], bestandsnaam, bestand.mimetype, inhoud
                        )
                        geuploade_documenten.append({
                            "categorie": categorie_label, "bestand_id": bestand_id,
                            "naam": bestandsnaam, "mimetype": bestand.mimetype or "application/octet-stream",
                            "inhoud": inhoud,
                        })
            except Exception:
                app.logger.exception("Uploaden van documenten is mislukt (pand %s, sleutel %s).", pand_slug, verzoek["sleutel"])
                return render_template(
                    "documenten_upload.html", pand=pand, verzoek=verzoek,
                    aanvraag_velden=documentverzoek.AANVRAAG_VELDEN,
                    fout="Sorry, uploading your documents failed. Please try again with smaller files, or contact us directly.",
                ), 500
            if not geuploade_documenten:
                return render_template(
                    "documenten_upload.html", pand=pand, verzoek=verzoek,
                    aanvraag_velden=documentverzoek.AANVRAAG_VELDEN,
                    fout="Please select at least one file to upload.",
                ), 400
            verzoek = documentverzoek.voeg_documenten_toe(
                pand_slug, verzoek["sleutel"],
                [{k: v for k, v in d.items() if k != "inhoud"} for d in geuploade_documenten],
                config.state_dir,
            )

            # De rest - Drive-kopieen, AI-uitlezen en het opstellen van het
            # concept-huurcontract - kan makkelijk 10+ seconden duren (Drive-
            # uploads + Claude-aanroepen). Dat op de achtergrond doen zodat de
            # kandidaat meteen de bevestiging ziet, i.p.v. een hangende pagina
            # die uitnodigt om nog een paar keer op "Upload" te klikken (met
            # dubbel aangeleverde documenten tot gevolg).
            basis_url = request.url_root

            def _verwerk_op_achtergrond() -> None:
                with app.test_request_context(base_url=basis_url):
                    # Meldingsmail aan de beheerder(s) EERST (best-effort, mag een
                    # geslaagde upload nooit laten mislukken): deze thread stopt bij
                    # een herstart van de app, en Drive + AI duren samen een halve
                    # minuut - zo ging er bij een uitrol eens een melding verloren.
                    ontvangers = _ontvangers(pand_slug, "contracten", config.email_bcc)
                    if ontvangers:
                        status_url = url_for(
                            "documentverzoek_status", pand_slug=pand_slug, sleutel=verzoek["sleutel"], _external=True
                        )
                        try:
                            verstuur_email(
                                config, ", ".join(ontvangers),
                                f"Documents received - {pand.naam}, {verzoek['kamer']}",
                                f"{verzoek['naam']} heeft documenten aangeleverd voor kamer {verzoek['kamer']} "
                                f"({pand.naam}):\n{status_url}",
                                bcc=[],
                            )
                        except MailError:
                            app.logger.exception("Melding van geuploade documenten (sleutel %s) is mislukt.", verzoek["sleutel"])
                    for doc in geuploade_documenten:
                        drive_sync.upload_bestand(config, pand, verzoek["naam"], doc["naam"], doc["inhoud"])
                    _kopieer_studie_bewijs_naar_drive(pand, verzoek)
                    _verwerk_documenten_met_ai(pand, pand_slug, verzoek)

            if app.testing:
                # Synchroon in tests, zodat die niet op een achtergrondthread
                # hoeven te wachten om de effecten (mails, Drive-uploads,
                # concept-contract) te kunnen verifieren.
                _verwerk_op_achtergrond()
            else:
                threading.Thread(target=_verwerk_op_achtergrond, daemon=True).start()
            return render_template("documenten_upload_bedankt.html", pand=pand, verzoek=verzoek)

        return render_template(
            "documenten_upload.html", pand=pand, verzoek=verzoek, fout=None,
            aanvraag_velden=documentverzoek.AANVRAAG_VELDEN,
        )

    def _licht_huurders_in_redirect(pand_slug: str, datum_iso: str, afspraken_op_datum: list[dict]):
        datum = date.fromisoformat(datum_iso)
        tijd_vanaf = min(a["tijd_start"] for a in afspraken_op_datum)
        tijd_tot = max(a["tijd_eind"] for a in afspraken_op_datum)
        mail = bezichtiging.bouw_huurders_inlichten_mail(datum, tijd_vanaf, tijd_tot)
        return redirect(
            url_for("huishouden_mailen", pand_slug=pand_slug, onderwerp=mail["onderwerp"], tekst=mail["tekst"])
        )

    def _bewoners_inlichten_redirect(pand_slug: str, datum_iso: str, afspraken_op_datum: list[dict], tenants: list):
        """Bouwt de voorgevulde 'huisgenoten inlichten'-mail (met de naam van de
        vertrekkende huurder(s) van de bezichtigde kamer(s)) en stuurt door naar
        het bewerkbare 'Mail het hele huishouden'-scherm."""
        datum = date.fromisoformat(datum_iso)
        tijd_vanaf = min(a["tijd_start"] for a in afspraken_op_datum)
        tijd_tot = max(a["tijd_eind"] for a in afspraken_op_datum)
        aantal = len(afspraken_op_datum)
        # Unieke bezichtigde kamers in volgorde van eerste voorkomen -> huidige
        # huurder (de vertrekker) van die kamer opzoeken voor naam + einddatum.
        huidige_per_kamer = {}
        for t in tenants:
            if (t.naam or "").strip() and t.kamer not in huidige_per_kamer:
                huidige_per_kamer[t.kamer] = t
        vertrekkers = []
        for kamer in dict.fromkeys(a["kamer"] for a in afspraken_op_datum):
            t = huidige_per_kamer.get(kamer)
            if t is not None:
                vertrekkers.append({"naam": t.naam, "vertrekdatum": t.contract_einddatum})
        mail = bezichtiging.bouw_bewoners_inlichten_mail(datum, tijd_vanaf, tijd_tot, aantal, vertrekkers)
        return redirect(
            url_for("huishouden_mailen", pand_slug=pand_slug, onderwerp=mail["onderwerp"], tekst=mail["tekst"])
        )

    @app.route("/pand/<pand_slug>/aanmeldingen/bezichtigingen/bewoners-inlichten", methods=["POST"])
    @login_required
    def bewoners_inlichten(pand_slug: str):
        """Knop op de Ingeplande-bezichtigingen-pagina: licht de huidige bewoners
        in over de bezichtigingen van een bepaalde dag (met de naam van de
        vertrekkende huurder). Voert naar het bewerkbare huishouden-mailscherm."""
        sheet = SheetClient(config, g.pand)
        lijsten = bezichtiging.groepeer_actief_per_datum(sheet.get_bezichtigingen_rijk())
        datum_iso = request.form.get("datum", "").strip()
        afspraken = lijsten.get(datum_iso)
        if not afspraken:
            flash("Geen actieve bezichtigingen op die datum om de bewoners over in te lichten.")
            return redirect(url_for("bezichtigingen_overzicht", pand_slug=pand_slug))
        return _bewoners_inlichten_redirect(pand_slug, datum_iso, afspraken, sheet.get_tenants())

    @app.route("/pand/<pand_slug>/aanmeldingen/huurders-inlichten")
    @login_required
    def licht_huurders_in(pand_slug: str):
        sheet = SheetClient(config, g.pand)
        lijsten = bezichtiging.groepeer_actief_per_datum(sheet.get_bezichtigingen_rijk())
        if not lijsten:
            flash("Nog geen bezichtiging ingepland om huurders over in te lichten.")
            return redirect(url_for("aanmeldingen_overzicht", pand_slug=pand_slug))
        if len(lijsten) == 1:
            datum_iso, afspraken = next(iter(lijsten.items()))
            return _licht_huurders_in_redirect(pand_slug, datum_iso, afspraken)
        return render_template("licht_huurders_in_kies_lijst.html", lijsten=lijsten)

    @app.route("/pand/<pand_slug>/aanmeldingen/huurders-inlichten/kies", methods=["POST"])
    @login_required
    def licht_huurders_in_kies(pand_slug: str):
        sheet = SheetClient(config, g.pand)
        lijsten = bezichtiging.groepeer_actief_per_datum(sheet.get_bezichtigingen_rijk())
        datum_iso = request.form.get("datum", "").strip()
        afspraken = lijsten.get(datum_iso)
        if afspraken is None:
            flash("Deze lijst bestaat niet (meer) - kies opnieuw.")
            return redirect(url_for("aanmeldingen_overzicht", pand_slug=pand_slug))
        return _licht_huurders_in_redirect(pand_slug, datum_iso, afspraken)

    # --- Bezichtiging inplannen (voor geselecteerde aanmelders) ---

    def _aanmelders_of_terug(pand_slug: str, ruwe_aanmelders: list[str]):
        """Parseert de aangevinkte aanmelders, of stuurt terug naar het
        aanmeldingenoverzicht met een foutmelding - gedeeld door alle
        bezichtiging-routes die met dezelfde checkbox-selectie beginnen."""
        if not ruwe_aanmelders:
            flash("Selecteer minstens 1 aanmelder om een bezichtiging voor in te plannen.")
            return None, redirect(url_for("aanmeldingen_overzicht", pand_slug=pand_slug))
        try:
            return [bezichtiging.parse_aanmelder(r) for r in ruwe_aanmelders], None
        except bezichtiging.BezichtigingFout as exc:
            flash(str(exc))
            return None, redirect(url_for("aanmeldingen_overzicht", pand_slug=pand_slug))

    @app.route("/pand/<pand_slug>/aanmeldingen/bezichtiging", methods=["POST"])
    @login_required
    def bezichtiging_formulier(pand_slug: str):
        aanmelders, foutrespons = _aanmelders_of_terug(pand_slug, request.form.getlist("aanmelders"))
        if foutrespons is not None:
            return foutrespons
        return render_template(
            "bezichtiging_plannen.html", aanmelders=aanmelders, ruwe_aanmelders=request.form.getlist("aanmelders"),
            datum="", tijd_vanaf="", tijd_tot="", duur_minuten="15", toevoegen_aan_datum=None,
        )

    @app.route("/pand/<pand_slug>/aanmeldingen/bezichtiging/toevoegen", methods=["POST"])
    @login_required
    def bezichtiging_toevoegen_formulier(pand_slug: str):
        ruwe_aanmelders = request.form.getlist("aanmelders")
        aanmelders, foutrespons = _aanmelders_of_terug(pand_slug, ruwe_aanmelders)
        if foutrespons is not None:
            return foutrespons

        sheet = SheetClient(config, g.pand)
        lijsten = bezichtiging.groepeer_actief_per_datum(sheet.get_bezichtigingen_rijk())
        if not lijsten:
            flash(
                "Nog geen eerdere bezichtigingslijst gevonden voor dit pand - gebruik "
                "'Plan bezichtiging in' om een nieuwe lijst te starten."
            )
            return redirect(url_for("aanmeldingen_overzicht", pand_slug=pand_slug))
        if len(lijsten) == 1:
            datum_iso, afspraken_op_datum = next(iter(lijsten.items()))
            return _bezichtiging_plannen_response(aanmelders, ruwe_aanmelders, datum_iso, afspraken_op_datum)
        return render_template(
            "bezichtiging_kies_lijst.html", lijsten=lijsten, ruwe_aanmelders=ruwe_aanmelders,
        )

    @app.route("/pand/<pand_slug>/aanmeldingen/bezichtiging/toevoegen/kies", methods=["POST"])
    @login_required
    def bezichtiging_toevoegen_kies(pand_slug: str):
        ruwe_aanmelders = request.form.getlist("aanmelders")
        aanmelders, foutrespons = _aanmelders_of_terug(pand_slug, ruwe_aanmelders)
        if foutrespons is not None:
            return foutrespons

        sheet = SheetClient(config, g.pand)
        lijsten = bezichtiging.groepeer_actief_per_datum(sheet.get_bezichtigingen_rijk())
        datum_iso = request.form.get("datum", "").strip()
        afspraken_op_datum = lijsten.get(datum_iso)
        if afspraken_op_datum is None:
            flash("Deze lijst bestaat niet (meer) - kies opnieuw.")
            return redirect(url_for("aanmeldingen_overzicht", pand_slug=pand_slug))
        return _bezichtiging_plannen_response(aanmelders, ruwe_aanmelders, datum_iso, afspraken_op_datum)

    def _bezichtiging_plannen_response(aanmelders, ruwe_aanmelders, datum_iso: str, afspraken_op_datum: list[dict]):
        """Rendert het inplanformulier, voorgevuld om aan te sluiten op het
        laatste tijdslot van een al bestaande lijst voor deze datum."""
        laatste = afspraken_op_datum[-1]
        return render_template(
            "bezichtiging_plannen.html", aanmelders=aanmelders, ruwe_aanmelders=ruwe_aanmelders,
            datum=datum_iso, tijd_vanaf=laatste["tijd_eind"], tijd_tot="",
            duur_minuten=str(bezichtiging.duur_minuten_van(laatste)), toevoegen_aan_datum=datum_iso,
        )

    @app.route("/pand/<pand_slug>/aanmeldingen/bezichtiging/voorstel", methods=["POST"])
    @login_required
    def bezichtiging_voorstel(pand_slug: str):
        ruwe_aanmelders = request.form.getlist("aanmelders")
        datum_ruw = request.form.get("datum", "").strip()
        tijd_vanaf_ruw = request.form.get("tijd_vanaf", "").strip()
        tijd_tot_ruw = request.form.get("tijd_tot", "").strip()
        duur_ruw = request.form.get("duur_minuten", "").strip()
        toevoegen_aan_datum = request.form.get("toevoegen_aan_datum", "").strip() or None

        def _terug_naar_formulier(foutmelding: str):
            flash(foutmelding)
            try:
                aanmelders = [bezichtiging.parse_aanmelder(r) for r in ruwe_aanmelders]
            except bezichtiging.BezichtigingFout:
                return redirect(url_for("aanmeldingen_overzicht", pand_slug=pand_slug))
            return render_template(
                "bezichtiging_plannen.html", aanmelders=aanmelders, ruwe_aanmelders=ruwe_aanmelders,
                datum=datum_ruw, tijd_vanaf=tijd_vanaf_ruw, tijd_tot=tijd_tot_ruw, duur_minuten=duur_ruw,
                toevoegen_aan_datum=toevoegen_aan_datum,
            )

        if not ruwe_aanmelders:
            flash("Selecteer minstens 1 aanmelder om een bezichtiging voor in te plannen.")
            return redirect(url_for("aanmeldingen_overzicht", pand_slug=pand_slug))
        try:
            aanmelders = [bezichtiging.parse_aanmelder(r) for r in ruwe_aanmelders]
        except bezichtiging.BezichtigingFout as exc:
            flash(str(exc))
            return redirect(url_for("aanmeldingen_overzicht", pand_slug=pand_slug))
        try:
            datum = date.fromisoformat(datum_ruw)
        except ValueError:
            return _terug_naar_formulier("Vul een geldige datum in.")
        try:
            tijd_vanaf = time.fromisoformat(tijd_vanaf_ruw)
        except ValueError:
            return _terug_naar_formulier("Vul een geldige begintijd in.")
        # Eindtijd is optioneel: met begintijd + duur per ronde ligt de planning al
        # vast (aantal aanmelders x duur). Een ingevulde eindtijd is alleen een
        # extra controle/waarschuwing.
        tijd_tot = None
        if tijd_tot_ruw:
            try:
                tijd_tot = time.fromisoformat(tijd_tot_ruw)
            except ValueError:
                return _terug_naar_formulier("Vul een geldige eindtijd in, of laat 'm leeg.")
            if tijd_tot <= tijd_vanaf:
                return _terug_naar_formulier("De eindtijd moet na de begintijd liggen.")
        try:
            duur_minuten = int(duur_ruw)
        except ValueError:
            duur_minuten = 0
        if duur_minuten <= 0:
            return _terug_naar_formulier("Vul een tijdsduur per bezichtiging in van minstens 1 minuut.")

        afspraken = bezichtiging.bereken_planning(aanmelders, tijd_vanaf, duur_minuten)
        ruwe_afspraken = [bezichtiging.serialiseer_afspraak(a) for a in afspraken]
        for a in afspraken:
            a["bel_nummer"] = bezichtiging.bel_nummer(a)
        if tijd_tot is not None and afspraken[-1]["tijd_eind"] > tijd_tot.strftime("%H:%M"):
            flash(
                f"Let op: dit past niet allemaal tussen {tijd_vanaf.strftime('%H:%M')} en "
                f"{tijd_tot.strftime('%H:%M')} - de laatste bezichtiging eindigt om {afspraken[-1]['tijd_eind']}."
            )
        sheet = SheetClient(config, g.pand)
        bestaande_emails = {b[5] for b in sheet.get_bezichtigingen()}
        dubbele_emails = bezichtiging.vind_dubbele_emails(afspraken, bestaande_emails)
        return render_template(
            "bezichtiging_voorstel.html", afspraken=afspraken, datum=datum, ruwe_afspraken=ruwe_afspraken,
            dubbele_emails=dubbele_emails,
        )

    @app.route("/pand/<pand_slug>/aanmeldingen/bezichtiging/bevestigen", methods=["POST"])
    @login_required
    def bezichtiging_bevestigen(pand_slug: str):
        try:
            datum = date.fromisoformat(request.form.get("datum", ""))
            afspraken = [bezichtiging.parse_afspraak(r) for r in request.form.getlist("afspraken")]
        except (ValueError, bezichtiging.BezichtigingFout):
            flash("Ongeldige aanvraag - probeer opnieuw vanaf de aanmeldingenlijst.")
            return redirect(url_for("aanmeldingen_overzicht", pand_slug=pand_slug))
        if not afspraken:
            flash("Geen bezichtigingen om te bevestigen.")
            return redirect(url_for("aanmeldingen_overzicht", pand_slug=pand_slug))

        sheet = SheetClient(config, g.pand)
        datum_iso = datum.isoformat()
        for afspraak in afspraken:
            afspraak["bel_nummer"] = bezichtiging.bel_nummer(afspraak)
            # Niet te raden sleutel voor de bevestig/afzeg-knoppen in de mail.
            afspraak["token"] = secrets.token_urlsafe(24)
            try:
                sheet.add_bezichtiging(datum_iso, afspraak, token=afspraak["token"])
            except Exception:
                app.logger.exception("Bezichtiging wegschrijven naar de sheet mislukt voor %s.", afspraak["naam"])

        beheerder_bcc = _ontvangers(g.pand.slug, "bezichtigingen", config.email_bcc_beheerder or config.email_bcc)
        mislukt = []
        for afspraak in afspraken:
            bevestig_url = url_for(
                "bezichtiging_reactie", pand_slug=pand_slug, token=afspraak["token"],
                actie="bevestigen", _external=True,
            )
            afzeg_url = url_for(
                "bezichtiging_reactie", pand_slug=pand_slug, token=afspraak["token"],
                actie="afzeggen", _external=True,
            )
            mail = bezichtiging.bouw_bevestigingsmail(g.pand, afspraak, datum, bevestig_url, afzeg_url)
            try:
                verstuur_email(
                    config, afspraak["email"], mail["onderwerp"], mail["tekst"],
                    bcc=beheerder_bcc, html=mail.get("html"),
                )
            except MailError:
                app.logger.exception("Bevestigingsmail bezichtiging mislukt voor %s.", afspraak["email"])
                mislukt.append(afspraak["naam"])

        alle_beheerders = _ontvangers(g.pand.slug, "bezichtigingen", list(dict.fromkeys(config.email_bcc + g.pand.extra_bcc)))
        if alle_beheerders:
            # De volledige, actuele lijst voor deze datum (dus incl. eerder al
            # bevestigde bezichtigingen als dit een aanvulling was) - niet
            # alleen de net toegevoegde afspraken.
            volledige_lijst = bezichtiging.groepeer_actief_per_datum(sheet.get_bezichtigingen_rijk()).get(datum_iso, afspraken)
            overzicht = bezichtiging.bouw_overzichtsmail_beheerders(g.pand, volledige_lijst, datum)
            try:
                verstuur_email(
                    config, ", ".join(alle_beheerders), overzicht["onderwerp"], overzicht["tekst"], bcc=[],
                )
            except MailError:
                app.logger.exception("Overzichtsmail bezichtigingen naar beheerders mislukt.")

        gelukt = len(afspraken) - len(mislukt)
        flash(f"Bezichtiging ingepland en bevestigingsmail verstuurd naar {gelukt} van {len(afspraken)} aanmelder(s).")
        if mislukt:
            flash("Mislukt voor: " + ", ".join(mislukt) + " - controleer het e-mailadres en probeer het opnieuw.")
        return redirect(url_for("aanmeldingen_overzicht", pand_slug=pand_slug))

    # --- Afwijzing sturen (voor aanmelders die niet uitgenodigd worden) ---

    @app.route("/pand/<pand_slug>/aanmeldingen/afwijzen", methods=["POST"])
    @login_required
    def afwijzing_formulier(pand_slug: str):
        ruwe_aanmelders = request.form.getlist("aanmelders")
        aanmelders, foutrespons = _aanmelders_of_terug(pand_slug, ruwe_aanmelders)
        if foutrespons is not None:
            return foutrespons
        standaard = afwijzing.standaard_afwijzingsmail(g.pand)
        return render_template(
            "afwijzing_versturen.html", aanmelders=aanmelders, ruwe_aanmelders=ruwe_aanmelders,
            onderwerp=standaard["onderwerp"], tekst=standaard["tekst"],
        )

    @app.route("/pand/<pand_slug>/aanmeldingen/afwijzen/versturen", methods=["POST"])
    @login_required
    def afwijzing_versturen(pand_slug: str):
        ruwe_aanmelders = request.form.getlist("aanmelders")
        onderwerp = request.form.get("onderwerp", "").strip()
        tekst = request.form.get("tekst", "").strip()
        aanmelders, foutrespons = _aanmelders_of_terug(pand_slug, ruwe_aanmelders)
        if foutrespons is not None:
            return foutrespons
        if not onderwerp or not tekst:
            flash("Vul een onderwerp en tekst in.")
            return render_template(
                "afwijzing_versturen.html", aanmelders=aanmelders, ruwe_aanmelders=ruwe_aanmelders,
                onderwerp=onderwerp, tekst=tekst,
            )

        beheerder_bcc = _ontvangers(g.pand.slug, "bezichtigingen", config.email_bcc_beheerder or config.email_bcc)
        mislukt = []
        for aanmelder in aanmelders:
            try:
                verstuur_email(config, aanmelder["email"], onderwerp, tekst, bcc=beheerder_bcc)
            except MailError:
                app.logger.exception("Afwijzingsmail mislukt voor %s.", aanmelder["email"])
                mislukt.append(aanmelder["naam"])

        gelukt = len(aanmelders) - len(mislukt)
        flash(f"Afwijzingsmail verstuurd naar {gelukt} van {len(aanmelders)} aanmelder(s).")
        if mislukt:
            flash("Mislukt voor: " + ", ".join(mislukt) + " - controleer het e-mailadres en probeer het opnieuw.")
        return redirect(url_for("aanmeldingen_overzicht", pand_slug=pand_slug))

    # --- Verwarming (Tado-monitoring + terugschakeling) ---

    def _verwarming_kamers(pand) -> list:
        """Kamernamen van een pand (voor het koppelscherm). Faalt de sheet, dan
        een lege lijst - koppelen kan dan nog met vrije tekst."""
        try:
            return [k.kamer for k in SheetClient(config, pand).get_kamers()]
        except Exception:
            app.logger.exception("Kamers ophalen voor verwarming-koppeling mislukt (%s).", pand.slug)
            return []

    def _verwarming_spark(hist, breedte=680, hoogte=180, marge=30, kort=True) -> dict:
        """Bouwt de twee polyline-puntenreeksen (binnentemp + setpoint) + tijd-ticks
        voor een mini-grafiekje. Puur reken-, geen template-werk. `kort`=True toont
        klok-tijden op de as (24u-venster), anders datums (langere vensters)."""
        waarden = [h for h in hist if h["inside"] is not None or h["setpoint"] is not None]
        if len(waarden) < 2:
            return {"heeft": False}
        alle = [h["inside"] for h in waarden if h["inside"] is not None]
        alle += [h["setpoint"] for h in waarden if h["setpoint"] is not None]
        lo, hi = min(alle), max(alle)
        span = (hi - lo) or 1
        n = len(waarden)
        stap = (breedte - 2 * marge) / (n - 1)

        def x(i):
            return round(marge + i * stap, 1)

        def y(v):
            return round(hoogte - marge - ((v - lo) / span) * (hoogte - 2 * marge), 1)

        def _label(ts):
            try:
                d = datetime.fromisoformat(ts)
            except Exception:
                return (ts or "")[:16]
            return d.strftime("%H:%M") if kort else d.strftime("%d-%m")

        inside = " ".join("%s,%s" % (x(i), y(h["inside"])) for i, h in enumerate(waarden) if h["inside"] is not None)
        setp = " ".join("%s,%s" % (x(i), y(h["setpoint"])) for i, h in enumerate(waarden) if h["setpoint"] is not None)
        aantal_ticks = min(6, n)
        ticks = []
        for k in range(aantal_ticks):
            i = round(k * (n - 1) / (aantal_ticks - 1)) if aantal_ticks > 1 else 0
            ticks.append({"x": x(i), "label": _label(waarden[i]["ts"])})
        return {"heeft": True, "inside": inside, "setpoint": setp, "breedte": breedte,
                "hoogte": hoogte, "marge": marge, "lo": round(lo, 1), "hi": round(hi, 1),
                "ticks": ticks, "van": waarden[0]["ts"], "tot": waarden[-1]["ts"]}

    def _verwarming_vocht_spark(hist, breedte=680, hoogte=160, marge=30, kort=True) -> dict:
        """Eén polyline voor de luchtvochtigheid (%) over de tijd, zelfde tijd-as-opzet
        als de temperatuurgrafiek. Alleen zinvol voor providers die vocht meten (Tado);
        bij geen enkele meting -> {'heeft': False}."""
        waarden = [h for h in hist if h["humidity"] is not None]
        if len(waarden) < 2:
            return {"heeft": False}
        alle = [h["humidity"] for h in waarden]
        lo, hi = min(alle), max(alle)
        # iets lucht boven/onder zodat een vlakke lijn niet tegen de rand plakt
        lo, hi = max(0.0, lo - 2), min(100.0, hi + 2)
        span = (hi - lo) or 1
        n = len(waarden)
        stap = (breedte - 2 * marge) / (n - 1)

        def x(i):
            return round(marge + i * stap, 1)

        def y(v):
            return round(hoogte - marge - ((v - lo) / span) * (hoogte - 2 * marge), 1)

        def _label(ts):
            try:
                d = datetime.fromisoformat(ts)
            except Exception:
                return (ts or "")[:16]
            return d.strftime("%H:%M") if kort else d.strftime("%d-%m")

        punten = " ".join("%s,%s" % (x(i), y(h["humidity"])) for i, h in enumerate(waarden))
        aantal_ticks = min(6, n)
        ticks = []
        for k in range(aantal_ticks):
            i = round(k * (n - 1) / (aantal_ticks - 1)) if aantal_ticks > 1 else 0
            ticks.append({"x": x(i), "label": _label(waarden[i]["ts"])})
        return {"heeft": True, "punten": punten, "breedte": breedte, "hoogte": hoogte,
                "marge": marge, "lo": round(lo), "hi": round(hi),
                "ticks": ticks, "van": waarden[0]["ts"], "tot": waarden[-1]["ts"]}

    _VERWARMING_BEREIKEN = {"24u": (1, "24 uur"), "5d": (5, "5 dagen"), "maand": (30, "maand")}

    def _bereik_sinds(bereik: str):
        dagen = _VERWARMING_BEREIKEN.get(bereik, _VERWARMING_BEREIKEN["5d"])[0]
        sinds = datetime.now(timezone.utc) - timedelta(days=dagen)
        return sinds.isoformat(timespec="seconds"), dagen

    def _verwarming_aanwezigheid(db, z) -> dict:
        """Aanwezigheidsstatus (thuis/onzeker/afwezig) + laatste interactie voor een zone,
        geschat uit de thermostaat-interactie (Fase 1)."""
        aanw = verwarming_db.lees_aanwezigheid(db, z["provider"], z["home_id"], z["zone_id"])
        li = None
        if aanw and aanw["laatste_interactie"]:
            try:
                li = datetime.fromisoformat(aanw["laatste_interactie"])
            except ValueError:
                li = None
        return {"status": aanwezigheid.status(li, datetime.now(timezone.utc)),
                "laatste_interactie": aanw["laatste_interactie"] if aanw else None}

    @app.route("/pand/<pand_slug>/verwarming")
    @login_required
    def verwarming_overzicht(pand_slug: str):
        db = _verwarming_db()
        rijen = []
        for z in verwarming_db.lijst_zones(db, pand_slug):
            laatste = verwarming_db.laatste_sample(db, z["provider"], z["home_id"], z["zone_id"])
            rijen.append({"zone": z, "laatste": laatste,
                          "aanwezig": _verwarming_aanwezigheid(db, z)})
        ongekoppeld = [z for z in verwarming_db.lijst_zones(db) if not z["pand_slug"]]
        tado_ingelogd = Path(config.tado_token_pad()).exists()
        return render_template("verwarming_overzicht.html", rijen=rijen,
                               ongekoppeld=ongekoppeld, tado_ingelogd=tado_ingelogd)

    @app.route("/pand/<pand_slug>/verwarming/koppelen", methods=["GET", "POST"])
    @login_required
    def verwarming_koppelen(pand_slug: str):
        db = _verwarming_db()
        if request.method == "POST":
            for z in verwarming_db.lijst_zones(db, pand_slug, inclusief_ongekoppeld=True):
                sleutel = "%s|%s|%s" % (z["provider"], z["home_id"], z["zone_id"])
                if ("kamer__" + sleutel) not in request.form and ("pand__" + sleutel) not in request.form:
                    continue
                bij_dit_pand = request.form.get("pand__" + sleutel) == "on"
                kamer = request.form.get("kamer__" + sleutel, "").strip()
                if bij_dit_pand:
                    verwarming_db.zet_koppeling(db, z["provider"], z["home_id"], z["zone_id"], pand_slug, kamer or None)
                elif z["pand_slug"] == pand_slug:
                    verwarming_db.zet_koppeling(db, z["provider"], z["home_id"], z["zone_id"], None, None)
            flash("Koppeling opgeslagen.")
            return redirect(url_for("verwarming_overzicht", pand_slug=pand_slug))
        zones = verwarming_db.lijst_zones(db, pand_slug, inclusief_ongekoppeld=True)
        return render_template("verwarming_koppelen.html", zones=zones, kamers=_verwarming_kamers(g.pand))

    @app.route("/pand/<pand_slug>/verwarming/zone/<provider>/<home_id>/<int:zone_id>")
    @login_required
    def verwarming_zone(pand_slug: str, provider: str, home_id: str, zone_id: int):
        db = _verwarming_db()
        z = verwarming_db.zone(db, provider, home_id, zone_id)
        if z is None:
            abort(404, "Zone niet gevonden.")
        bereik = request.args.get("bereik", "5d")
        if bereik not in _VERWARMING_BEREIKEN:
            bereik = "5d"
        sinds, dagen = _bereik_sinds(bereik)
        hist = verwarming_db.historie(db, provider, home_id, zone_id, sinds=sinds, limiet=3000)
        concl = verwarming_db.conclusies(db, provider, home_id, zone_id, sinds=sinds)
        return render_template(
            "verwarming_zone.html", z=z, hist=list(reversed(hist)), concl=concl,
            spark=_verwarming_spark(hist, kort=(bereik == "24u")),
            vocht_spark=_verwarming_vocht_spark(hist, kort=(bereik == "24u")),
            std=verwarming_regels.Regel(), setback_std=aanwezigheid.SetbackRegel(),
            aanwezig=_verwarming_aanwezigheid(db, z),
            bereik=bereik, bereiken=_VERWARMING_BEREIKEN)

    @app.route("/pand/<pand_slug>/verwarming/zone/<provider>/<home_id>/<int:zone_id>/regel", methods=["POST"])
    @login_required
    def verwarming_regel_opslaan(pand_slug: str, provider: str, home_id: str, zone_id: int):
        db = _verwarming_db()
        f = request.form

        def _num(key):
            v = f.get(key, "").strip().replace(",", ".")
            return float(v) if v else None

        def _int(key):
            v = f.get(key, "").strip()
            return int(v) if v else None

        verwarming_db.zet_regel(
            db, provider, home_id, zone_id,
            regel_actief=f.get("regel_actief") == "on",
            max_temp=_num("max_temp"), stap=_num("stap"), interval_min=_int("interval_min"),
            vloer_temp=_num("vloer_temp"), na_uren=_int("na_uren"), nacht_temp=_num("nacht_temp"),
        )
        flash("Terugschakel-regel opgeslagen.")
        return redirect(url_for("verwarming_zone", pand_slug=pand_slug, provider=provider,
                                home_id=home_id, zone_id=zone_id))

    @app.route("/pand/<pand_slug>/verwarming/zone/<provider>/<home_id>/<int:zone_id>/setback", methods=["POST"])
    @login_required
    def verwarming_setback_opslaan(pand_slug: str, provider: str, home_id: str, zone_id: int):
        db = _verwarming_db()
        f = request.form

        def _num(key):
            v = f.get(key, "").strip().replace(",", ".")
            return float(v) if v else None

        verwarming_db.zet_setback_regel(
            db, provider, home_id, zone_id,
            setback_actief=f.get("setback_actief") == "on",
            na_dagen=_num("setback_na_dagen"), drempel=_num("setback_drempel"),
            setback_temp=_num("setback_temp"),
        )
        flash("Afwezigheid-setback opgeslagen.")
        return redirect(url_for("verwarming_zone", pand_slug=pand_slug, provider=provider,
                                home_id=home_id, zone_id=zone_id))

    # --- Contracten ---

    def _schrijf_contract_terug_naar_sheet(sheet: SheetClient, kamers, kamer_naam: str, velden) -> None:
        """Schrijft contractgegevens terug naar de Huurders-sheet voor deze
        kamer (archiveert eerst de vertrekkende huurder als de naam wijzigt) -
        `velden` ondersteunt .get() net als request.form (huurder_naam, email,
        kale_huurprijs, servicekosten, borg, geboortedatum, geboorteplaats,
        studentnummer, studierichting, borgsteller_naam, borgsteller_relatie,
        ingangsdatum, einddatum). Gebruikt door zowel het genereren van een
        nieuw contract als het verzoek tot tekenen (met gegevens uit de
        contractmetadata i.p.v. een live formulier), zodat een proefcontract
        dat pas bij het tekenverzoek definitief wordt alsnog kan worden
        teruggeschreven. Doet niets als de kamer niet (meer) bestaat."""
        bestaande = next((k for k in kamers if k.kamer == kamer_naam), None)
        if bestaande is None:
            return
        nieuwe_naam = velden.get("huurder_naam", "").strip()
        if bestaande.naam and bestaande.naam != nieuwe_naam:
            # een andere huurder komt voor deze kamer in de plaats - bewaar de
            # vertrekkende huurder nog even (zie Huurders-pagina).
            sheet.archiveer_vertrokken_huurder(bestaande)
            drive_sync.verhuis_naar_oude_huurders(config, g.pand, bestaande.naam)
        nieuwe_huurder = bool(nieuwe_naam) and nieuwe_naam != bestaande.naam
        if nieuwe_huurder:
            drive_sync.maak_huurder_map(config, g.pand, nieuwe_naam)
        kale = velden.get("kale_huurprijs", "").strip()
        service = velden.get("servicekosten", "").strip()
        borg = velden.get("borg", "").strip()
        # Einddatum consistent wegschrijven als dd-mm-jjjj (canoniek formaat van
        # kolom F; zo kan de aanzeg-/"kamer komt leeg"-logica 'm parsen). De HTML
        # date-input levert "jjjj-mm-dd"; contractmetadata is al omgezet -
        # _datum_lang is idempotent, dus beide paden kloppen.
        # Formulier levert "ingangsdatum"/"einddatum", de contractmetadata (verzoek
        # tot tekenen) "ingangsdatum_iso"/"einddatum_iso" - beide accepteren, anders
        # gingen de datums bij het tekenverzoek stilletjes verloren (en daarmee de
        # pro-rata eerste maand in de betaalcontrole).
        def _veld(*namen: str) -> str:
            return next((str(velden.get(n) or "").strip() for n in namen if str(velden.get(n) or "").strip()), "")

        einddatum_in = contracts._datum_lang(_veld("einddatum", "einddatum_iso"))
        ingangsdatum_in = contracts._datum_lang(_veld("ingangsdatum", "ingangsdatum_iso"))
        # Huur uit het contract (kale huur + servicekosten) is wat er vanaf nu
        # binnen moet komen; zonder beide bedragen de totale huurprijs.
        nieuw_verwacht = None
        try:
            if kale and service:
                nieuw_verwacht = parse_bedrag(kale) + parse_bedrag(service)
            elif _veld("huurprijs"):
                nieuw_verwacht = parse_bedrag(_veld("huurprijs"))
        except Exception:  # noqa: BLE001 - onleesbaar bedrag: bestaande huur houden
            nieuw_verwacht = None
        if nieuwe_huurder:
            # Nieuwe huurder in deze kamer: de einddatum van de vertrokken huurder
            # mag NIET blijven staan, anders blijft de "kamer komt leeg"-aanzegging
            # onterecht afgaan. Leeg = onbepaalde tijd -> kolom F wordt geleegd.
            nieuwe_einddatum = einddatum_in
        else:
            nieuwe_einddatum = einddatum_in or bestaande.contract_einddatum
        sheet.update_kamer(
            row_index=bestaande.row_index,
            naam=nieuwe_naam or bestaande.naam,
            kamer=kamer_naam,
            verwacht_bedrag=nieuw_verwacht or bestaande.verwacht_bedrag,
            # Nieuwe huurder: IBAN/zoekwoord van de vorige huurder NIET overnemen
            # (die staan nu bij de vertrokken huurder) - anders telt de betaling van
            # de oude huurder als die van de nieuwe en blijft die van de nieuwe los.
            iban=None if nieuwe_huurder else bestaande.iban,
            zoekwoord=None if nieuwe_huurder else bestaande.zoekwoord,
            kale_huurprijs=parse_bedrag(kale) if kale else bestaande.kale_huurprijs,
            servicekosten=parse_bedrag(service) if service else bestaande.servicekosten,
            contract_einddatum=nieuwe_einddatum,
            opmerking=bestaande.opmerking,
            email=velden.get("email", "").strip() or bestaande.email,
            telefoonnummer=bestaande.telefoonnummer,
            geboortedatum=velden.get("geboortedatum", "").strip() or bestaande.geboortedatum,
            geboorteplaats=velden.get("geboorteplaats", "").strip() or bestaande.geboorteplaats,
            studentnummer=velden.get("studentnummer", "").strip() or bestaande.studentnummer,
            studierichting=velden.get("studierichting", "").strip() or bestaande.studierichting,
            borgsteller_naam=velden.get("borgsteller_naam", "").strip() or bestaande.borgsteller_naam,
            borgsteller_relatie=velden.get("borgsteller_relatie", "").strip() or bestaande.borgsteller_relatie,
            contract_startdatum=ingangsdatum_in or bestaande.contract_startdatum,
            borg_bedrag=parse_bedrag(borg) if borg else bestaande.borg_bedrag,
        )

    def _bevestiging_metadata(pand_slug: str, getekend_bestandsnaam: str, sheet_kamers) -> dict:
        """Metadata (huurder_naam, kamer, email) voor de bevestigingsmail bij
        een volledig ondertekend contract - normaal gewoon de metadata die bij
        het afronden automatisch is meegekopieerd naar de getekende versie
        zelf (zie contracts.genereer_getekend_contract()). Voor oudere, al
        vóór die aanpassing getekende contracten (waarvan het concept en dus
        de eigen metadata inmiddels verwijderd kan zijn, zie
        contracts.verwijder_contract()) valt dit terug op de ondertekenronde
        (naam/mail van de huurder) en - voor de kamer - een zoekopdracht in de
        sheet op die naam. `sheet_kamers` is een lazy callable (géén directe
        SheetClient-aanroep) zodat de sheet alleen bevraagd wordt als deze
        terugvalroute daadwerkelijk nodig is."""
        metadata = contracts.lees_metadata(pand_slug, getekend_bestandsnaam, config.state_dir)
        if metadata.get("email") and metadata.get("kamer"):
            return metadata
        origineel = contracts.origineel_bestandsnaam(getekend_bestandsnaam)
        metadata = {**contracts.lees_metadata(pand_slug, origineel, config.state_dir), **metadata}
        ronde = ondertekenen.lees_ondertekenronde(pand_slug, origineel, config.state_dir)
        if ronde:
            huurder = next((o for o in ronde["ondertekenaars"] if o["rol"] == "huurder"), None)
            if huurder:
                metadata.setdefault("huurder_naam", huurder["naam"])
                metadata.setdefault("email", huurder["email"])
        if not metadata.get("kamer") and metadata.get("huurder_naam"):
            kamer = next((k for k in sheet_kamers() if k.naam == metadata["huurder_naam"]), None)
            if kamer:
                metadata["kamer"] = kamer.kamer
        return metadata

    @app.route("/pand/<pand_slug>/contracten")
    @login_required
    def contracten_overzicht(pand_slug: str):
        cache = state.load(pand_slug, config.state_dir)
        kamers_cache: list | None = None

        def _sheet_kamers():
            nonlocal kamers_cache
            if kamers_cache is None:
                kamers_cache = SheetClient(config, g.pand).get_kamers()
            return kamers_cache

        contracten = []
        for bestandsnaam in contracts.list_contracten(pand_slug, config.state_dir):
            getekend = contracts.is_getekend_contract(bestandsnaam)
            kan_bevestiging_mailen = False
            if getekend:
                # het bestaan van de getekende versie bewijst op zich al dat
                # volledig ondertekend is - alleen de betaling nog checken.
                metadata = _bevestiging_metadata(pand_slug, bestandsnaam, _sheet_kamers)
                if metadata.get("email"):
                    status = state.status_voor_kamer(cache, metadata.get("kamer", ""))
                    kan_bevestiging_mailen = bool(status and status["status"] == Status.BETAALD.value)
            ronde = ondertekenen.lees_ondertekenronde(pand_slug, bestandsnaam, config.state_dir)
            contracten.append({
                "bestandsnaam": bestandsnaam,
                "getekend": getekend,
                # alleen tonen als het ondertekenverzoek ook echt verstuurd is
                # (niet bij een geopend maar niet bevestigd voorbeeldscherm)
                "ronde": ronde if ronde and ronde.get("verzonden_op") else None,
                # "Mail bevestiging"-knop pas als zowel volledig ondertekend
                # is als de betaling (incl. borg) van de kamer binnen is - zie
                # contract_bevestiging() hieronder.
                "kan_bevestiging_mailen": kan_bevestiging_mailen,
            })
        return render_template("contracten.html", contracten=contracten, kamers=_sheet_kamers())

    @app.route("/pand/<pand_slug>/contracten/<bestandsnaam>/naar-drive", methods=["POST"])
    @login_required
    def contract_naar_drive(pand_slug: str, bestandsnaam: str):
        """Zet een getekend contract (opnieuw) als PDF in de Drive-map van de
        huurder - voor als dat bij het afronden van de ondertekening mislukte.
        Overschrijft een eventueel al aanwezige versie (zelfde bestandsnaam)."""
        if not contracts.is_getekend_contract(bestandsnaam):
            flash("Alleen een getekend contract kan naar Drive gezet worden.")
            return redirect(url_for("contracten_overzicht", pand_slug=pand_slug))
        try:
            contracts.lees_contract(pand_slug, bestandsnaam, config.state_dir)
        except FileNotFoundError:
            abort(404)
        try:
            gelukt, huurder_naam = _getekend_contract_naar_drive(g.pand, pand_slug, bestandsnaam)
        except contracts.PdfGenerationError:
            app.logger.exception("PDF-generatie van %s voor Drive is mislukt.", bestandsnaam)
            flash("De PDF van dit contract kon niet worden gemaakt - niets naar Drive gezet.")
            return redirect(url_for("contracten_overzicht", pand_slug=pand_slug))
        if gelukt:
            flash(f"Getekend contract staat in Drive: Huidige huurders/{huurder_naam}.")
        else:
            flash("Uploaden naar Drive is mislukt - is de Drive-koppeling (rclone) in orde? Probeer het later opnieuw.")
        return redirect(url_for("contracten_overzicht", pand_slug=pand_slug))

    @app.route("/pand/<pand_slug>/huurder-gegevens-opvragen", methods=["POST"])
    @login_required
    def huurder_gegevens_opvragen(pand_slug: str):
        """Shortcut vanaf de Contracten-pagina naar de 'directe aanvraag': de link
        waarmee een nieuwe huurder (via-via, zonder bezichtiging) in één keer al haar
        gegevens invult en documenten uploadt, zodat het concept-huurcontract ontstaat.
        Je kiest hier alleen de kamer; de rest loopt via de bestaande directe-aanvraag
        (die stond voorheen alleen op de kamer-detailpagina)."""
        kamer = request.form.get("kamer", "").strip()
        if not kamer:
            flash("Kies eerst een kamer voor de nieuwe huurder.")
            return redirect(url_for("contracten_overzicht", pand_slug=pand_slug))
        return redirect(url_for("directe_aanvraag", pand_slug=pand_slug, kamer_naam=kamer))

    @app.route("/pand/<pand_slug>/contracten/<bestandsnaam>/bevestiging", methods=["GET", "POST"])
    @login_required
    def contract_bevestiging(pand_slug: str, bestandsnaam: str):
        if not contracts.is_getekend_contract(bestandsnaam):
            flash("Dit contract is nog niet volledig ondertekend door alle partijen.")
            return redirect(url_for("contracten_overzicht", pand_slug=pand_slug))
        metadata = _bevestiging_metadata(
            pand_slug, bestandsnaam, lambda: SheetClient(config, g.pand).get_kamers()
        )
        if not metadata.get("email"):
            flash("Geen e-mailadres van de huurder bekend voor dit contract.")
            return redirect(url_for("contracten_overzicht", pand_slug=pand_slug))
        status = state.status_voor_kamer(state.load(pand_slug, config.state_dir), metadata.get("kamer", ""))
        if not status or status["status"] != Status.BETAALD.value:
            flash("De betaling (inclusief borg) voor deze kamer is nog niet volledig ontvangen.")
            return redirect(url_for("contracten_overzicht", pand_slug=pand_slug))

        if request.method == "POST":
            onderwerp = request.form.get("onderwerp", "").strip()
            tekst = request.form.get("tekst", "").strip()
            if not onderwerp or not tekst:
                flash("Onderwerp en tekst zijn verplicht.")
                return redirect(url_for(
                    "contract_bevestiging", pand_slug=pand_slug, bestandsnaam=bestandsnaam,
                ))
            bcc = _ontvangers(g.pand.slug, "contracten", list(dict.fromkeys(config.email_bcc + g.pand.extra_bcc)))
            try:
                verstuur_email(config, metadata["email"], onderwerp, tekst, bcc=bcc)
            except MailError:
                app.logger.exception("Bevestigingsmail naar %s is mislukt.", metadata["email"])
                flash("Versturen van de bevestigingsmail is mislukt.")
            else:
                flash(f"Bevestigingsmail verstuurd naar {metadata.get('huurder_naam') or metadata['email']}.")
            return redirect(url_for("contracten_overzicht", pand_slug=pand_slug))

        if g.pand.heeft_bold_slot:
            bold_link = request.args.get("bold_link", "").strip()
            if not bold_link:
                return render_template("contract_bevestiging_bold_link.html", bestandsnaam=bestandsnaam)
            mail = contracts.bouw_bevestigingsmail(g.pand, metadata, bold_link)
        else:
            mail = contracts.bouw_bevestigingsmail(g.pand, metadata)

        return render_template(
            "contract_bevestiging.html", bestandsnaam=bestandsnaam,
            onderwerp=mail["onderwerp"], tekst=mail["tekst"],
        )

    @app.route("/pand/<pand_slug>/contracten/nieuw", methods=["GET", "POST"])
    @login_required
    def contract_nieuw(pand_slug: str):
        sheet = SheetClient(config, g.pand)
        kamers = sheet.get_kamers()
        if request.method == "POST":
            bestandsnaam = contracts.genereer_contract(pand_slug, g.pand, request.form, config.state_dir)
            # Gegevens ook terugschrijven naar de Huurders-sheet, zodat ze bij een
            # volgend contract (of op de Huurders-pagina) meteen weer klaarstaan -
            # optioneel, sommige contracten zijn een proefversie waarvoor dat nog
            # niet gewenst is (zie het vinkje op het formulier).
            kamer_naam = request.form.get("kamer", "").strip()
            if request.form.get("schrijf_terug_naar_sheet") == "on":
                _schrijf_contract_terug_naar_sheet(sheet, kamers, kamer_naam, request.form)
            return redirect(url_for("contract_mailen", pand_slug=pand_slug, bestandsnaam=bestandsnaam))
        aantal_bewoners = len([k for k in kamers if k.naam]) or len(kamers) or 1
        # Query-param -> JS-attribuutnaam (zie de "velden"-map in contract_nieuw.html) van
        # velden die al zijn vooringevuld vanuit een aanmelding (Aanmeldingen > "Contract
        # maken") - die mogen niet worden overschreven door de gegevens van de kamer zelf.
        param_naar_attr = {
            "huurder_naam": "naam", "studentnummer": "studentnummer", "studierichting": "studierichting",
            "email": "email", "borgsteller_naam": "borgstellernaam", "borgsteller_relatie": "borgstellerrelatie",
            "ingangsdatum": "startdatum",
        }
        vooringevulde_velden = [attr for param, attr in param_naar_attr.items() if request.args.get(param, "").strip()]
        return render_template(
            "contract_nieuw.html", kamers=kamers, vandaag=date.today(), aantal_bewoners=aantal_bewoners,
            vooringevulde_velden=vooringevulde_velden,
        )

    @app.route("/pand/<pand_slug>/contracten/<bestandsnaam>/bewerken", methods=["GET", "POST"])
    @login_required
    def contract_bewerken(pand_slug: str, bestandsnaam: str):
        if contracts.is_getekend_contract(bestandsnaam):
            flash("Een al ondertekend contract kan niet meer bewerkt worden.")
            return redirect(url_for("contracten_overzicht", pand_slug=pand_slug))
        try:
            contracts.lees_contract(pand_slug, bestandsnaam, config.state_dir)
        except FileNotFoundError:
            abort(404)
        if request.method == "POST":
            oude_naam = contracts.lees_metadata(pand_slug, bestandsnaam, config.state_dir).get("huurder_naam", "")
            contracts.bewerk_contract(pand_slug, g.pand, bestandsnaam, request.form, config.state_dir)
            # Corrigeert de beheerder hier de naam (bv. een fout uitgelezen
            # ID-naam), dan de al aangemaakte Drive-map meeverhuizen zodat
            # documenten en contract in dezelfde, juist benoemde map blijven.
            nieuwe_naam = contracts.lees_metadata(pand_slug, bestandsnaam, config.state_dir).get("huurder_naam", "")
            drive_sync.hernoem_huurder_map(config, g.pand, oude_naam, nieuwe_naam)
            flash("Concept-huurcontract bijgewerkt.")
            return redirect(url_for("contracten_overzicht", pand_slug=pand_slug))
        metadata = contracts.lees_metadata(pand_slug, bestandsnaam, config.state_dir)
        return render_template("contract_bewerken.html", bestandsnaam=bestandsnaam, metadata=metadata)

    @app.route("/pand/<pand_slug>/contracten/<bestandsnaam>")
    @login_required
    def contract_bekijken(pand_slug: str, bestandsnaam: str):
        try:
            html = contracts.lees_contract(pand_slug, bestandsnaam, config.state_dir)
        except FileNotFoundError:
            abort(404)
        return Response(html, mimetype="text/html")

    @app.route("/pand/<pand_slug>/contracten/<bestandsnaam>/pdf")
    @login_required
    def contract_pdf(pand_slug: str, bestandsnaam: str):
        try:
            pdf = contracts.genereer_pdf(pand_slug, bestandsnaam, config.state_dir)
        except FileNotFoundError:
            abort(404)
        except contracts.PdfGenerationError:
            flash("PDF-generatie is mislukt voor dit contract.")
            return redirect(url_for("contracten_overzicht", pand_slug=pand_slug))
        pdf_bestandsnaam = Path(bestandsnaam).with_suffix(".pdf").name
        return Response(
            pdf, mimetype="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{pdf_bestandsnaam}"'},
        )

    @app.route("/pand/<pand_slug>/contracten/<bestandsnaam>/mailen", methods=["GET", "POST"])
    @login_required
    def contract_mailen(pand_slug: str, bestandsnaam: str):
        try:
            contracts.lees_contract(pand_slug, bestandsnaam, config.state_dir)
        except FileNotFoundError:
            abort(404)
        metadata = contracts.lees_metadata(pand_slug, bestandsnaam, config.state_dir)
        bcc_adressen = _ontvangers(g.pand.slug, "contracten", list(dict.fromkeys(config.email_bcc + g.pand.extra_bcc)))

        if request.method == "POST":
            aan = request.form.get("aan", "").strip()
            onderwerp = request.form.get("onderwerp", "").strip()
            tekst = request.form.get("tekst", "").strip()
            if not aan:
                flash("Vul een e-mailadres van de huurder in.")
                return render_template(
                    "contract_mailen.html", bestandsnaam=bestandsnaam,
                    aan=aan, onderwerp=onderwerp, tekst=tekst, bcc_adressen=bcc_adressen,
                )
            try:
                pdf = contracts.genereer_pdf(pand_slug, bestandsnaam, config.state_dir)
            except contracts.PdfGenerationError:
                flash("PDF-generatie is mislukt - het contract is niet gemaild.")
                return render_template(
                    "contract_mailen.html", bestandsnaam=bestandsnaam,
                    aan=aan, onderwerp=onderwerp, tekst=tekst, bcc_adressen=bcc_adressen,
                )
            pdf_bestandsnaam = Path(bestandsnaam).with_suffix(".pdf").name
            bijlagen = [(pdf_bestandsnaam, "application/pdf", pdf)]

            # Naast het huurcontract hoort het per-kamer WWSO-rapport uit de
            # Drive (wwso/<jaar>/<kamernaam>.pdf) - onderin het contract wordt
            # ernaar verwezen. Lukt het bijvoegen niet, dan waarschuwen we
            # vóór het mailen zodat de beheerder het eerst kan rechtzetten;
            # met het vinkje "toch zonder" gaat de mail bewust zonder mee.
            toch_zonder_wwso = bool(request.form.get("toch_zonder_wwso"))
            if not toch_zonder_wwso:
                try:
                    bijlagen.append(
                        wwso.haal_wwso_bijlage(
                            config, g.pand, metadata.get("kamer", ""),
                            wwso.wwso_jaar(metadata),
                        )
                    )
                except wwso.WwsoOntbreekt as exc:
                    return render_template(
                        "contract_mailen.html", bestandsnaam=bestandsnaam,
                        aan=aan, onderwerp=onderwerp, tekst=tekst, bcc_adressen=bcc_adressen,
                        wwso_waarschuwing=str(exc),
                    )
            try:
                verstuur_email(
                    config, aan, onderwerp, tekst, bcc=bcc_adressen,
                    bijlagen=bijlagen,
                )
            except MailError as exc:
                flash(str(exc))
                return render_template(
                    "contract_mailen.html", bestandsnaam=bestandsnaam,
                    aan=aan, onderwerp=onderwerp, tekst=tekst, bcc_adressen=bcc_adressen,
                )
            if toch_zonder_wwso:
                flash(f"Concept-huurcontract gemaild naar {aan} - zónder WWSO-rapport.")
            else:
                flash(f"Concept-huurcontract + WWSO-rapport gemaild naar {aan}.")
            return redirect(url_for("contracten_overzicht", pand_slug=pand_slug))

        opgesteld = contracts.bouw_concept_email(g.pand, metadata)
        return render_template(
            "contract_mailen.html", bestandsnaam=bestandsnaam,
            aan=metadata.get("email", ""), onderwerp=opgesteld["onderwerp"], tekst=opgesteld["tekst"],
            bcc_adressen=bcc_adressen,
        )

    @app.route("/pand/<pand_slug>/contracten/<bestandsnaam>/verwijderen", methods=["POST"])
    @login_required
    def contract_verwijderen(pand_slug: str, bestandsnaam: str):
        contracts.verwijder_contract(pand_slug, bestandsnaam, config.state_dir)
        flash(f"Contract '{bestandsnaam}' verwijderd.")
        return redirect(url_for("contracten_overzicht", pand_slug=pand_slug))

    # --- Elektronisch ondertekenen ---

    def _teken_url(token: str) -> str:
        return url_for("tekenen", token=token, _external=True)

    def _betaalverzoek_uit_metadata(metadata: dict) -> dict:
        huurprijs = parse_bedrag(metadata.get("huurprijs"))
        borg = parse_bedrag(metadata.get("borg"))
        try:
            ingangsdatum = date.fromisoformat(metadata.get("ingangsdatum_iso") or "")
        except ValueError:
            ingangsdatum = date.today()
        return ondertekenen.bereken_betaalverzoek(huurprijs, borg, ingangsdatum)

    def _bouw_huurder_tekenmail(metadata: dict, teken_url: str) -> dict[str, str]:
        betaalverzoek = _betaalverzoek_uit_metadata(metadata)
        return ondertekenen.bouw_betaal_en_tekenmail(g.pand, metadata, teken_url, betaalverzoek)

    def _verstuur_tekenverzoek_mails(ronde: dict, metadata: dict, huurder_override: dict | None = None) -> list[str]:
        """Mailt (opnieuw) elke nog niet getekende ondertekenaar in `ronde` -
        de huurder krijgt het betaalverzoek + tekenlink (desgewenst met een
        aangepaste onderwerp/tekst uit het voorbeeldscherm), de rest alleen
        de tekenlink. Geeft de e-mailadressen terug waarvoor het versturen
        mislukte (best-effort, net als bij 'mail het hele huishouden')."""
        mislukt = []
        bcc = _ontvangers(g.pand.slug, "contracten", config.email_bcc)
        for o in ronde["ondertekenaars"]:
            if not o["email"] or o["ondertekend_op"]:
                continue
            teken_url = _teken_url(o["token"])
            if o["rol"] == "huurder":
                mail = huurder_override or _bouw_huurder_tekenmail(metadata, teken_url)
            else:
                mail = ondertekenen.bouw_tekenmail_overig(o["rol"], o["naam"], g.pand, metadata, teken_url)
            try:
                verstuur_email(config, o["email"], mail["onderwerp"], mail["tekst"], bcc=bcc)
            except MailError:
                app.logger.exception("Ondertekenverzoek-mail naar %s is mislukt.", o["email"])
                mislukt.append(o["email"])
        return mislukt

    def _getekend_contract_naar_drive(pand, pand_slug: str, getekend_bestandsnaam: str) -> tuple[bool, str]:
        """Maakt de PDF van een getekend contract en zet die in de Drive-map van de
        huurder (Huidige huurders/<naam>). Geeft (gelukt, huurder_naam) terug."""
        metadata = contracts.lees_metadata(pand_slug, getekend_bestandsnaam, config.state_dir)
        huurder_naam = metadata.get("huurder_naam") or "Onbekend"
        pdf = contracts.genereer_pdf(pand_slug, getekend_bestandsnaam, config.state_dir)
        pdf_bestandsnaam = Path(getekend_bestandsnaam).with_suffix(".pdf").name
        return drive_sync.upload_bestand(config, pand, huurder_naam, pdf_bestandsnaam, pdf), huurder_naam

    def _meld_drive_probleem(pand, pand_slug: str, getekend_bestandsnaam: str, huurder_naam: str, wat: str) -> None:
        """Seintje aan de beheerder(s) als een getekend contract niet in Drive is
        gekomen, met de link naar het contractenoverzicht (knop "Naar Drive zetten").
        Best-effort: mag het afronden van de ondertekening nooit laten mislukken."""
        ontvangers = _ontvangers(pand_slug, "contracten", config.email_bcc)
        if not ontvangers:
            return
        overzicht_url = url_for("contracten_overzicht", pand_slug=pand_slug, _external=True)
        try:
            verstuur_email(
                config, ontvangers[0],
                f"Let op: getekend contract niet in Drive - {huurder_naam}, {pand.naam}",
                f"Het contract van {huurder_naam} ({pand.naam}) is volledig ondertekend, maar {wat}.\n\n"
                f"Het getekende contract staat wel veilig op de server ({getekend_bestandsnaam}). "
                f"Zet het alsnog in Drive via de knop \"Naar Drive zetten\" bij dit contract:\n{overzicht_url}",
                bcc=ontvangers[1:],
            )
        except MailError:
            app.logger.exception("Melding 'getekend contract niet in Drive' kon niet worden gemaild.")

    def _rond_ondertekening_af(pand_slug: str, bestandsnaam: str, pand) -> None:
        """Wordt aangeroepen zodra de laatste partij getekend heeft: maakt de
        definitieve, ondertekende contractversie en mailt die (als PDF) naar
        iedereen die getekend heeft."""
        ronde = ondertekenen.lees_ondertekenronde(pand_slug, bestandsnaam, config.state_dir)
        handtekeningen_html = ondertekenen.bouw_handtekeningen_html(ronde)
        getekend_bestandsnaam = contracts.genereer_getekend_contract(
            pand_slug, bestandsnaam, handtekeningen_html, config.state_dir
        )
        ondertekenen.markeer_afgerond(pand_slug, bestandsnaam, config.state_dir, getekend_bestandsnaam)
        metadata = contracts.lees_metadata(pand_slug, bestandsnaam, config.state_dir)
        huurder_naam = metadata.get("huurder_naam") or "Onbekend"
        try:
            pdf = contracts.genereer_pdf(pand_slug, getekend_bestandsnaam, config.state_dir)
        except contracts.PdfGenerationError:
            app.logger.exception("PDF-generatie van het ondertekende contract %s is mislukt.", getekend_bestandsnaam)
            _meld_drive_probleem(pand, pand_slug, getekend_bestandsnaam, huurder_naam,
                                 "de PDF van het getekende contract kon niet worden gemaakt")
            return
        pdf_bestandsnaam = Path(getekend_bestandsnaam).with_suffix(".pdf").name
        if not drive_sync.upload_bestand(config, pand, huurder_naam, pdf_bestandsnaam, pdf) and config.rclone_remote:
            # Voorheen faalde dit stil (alleen een logregel) - zo raakte een getekend
            # contract ongemerkt kwijt voor Drive. Nu krijg je een seintje met de
            # knop om het opnieuw te proberen.
            _meld_drive_probleem(pand, pand_slug, getekend_bestandsnaam, huurder_naam,
                                 "de upload naar Google Drive is mislukt")
        documenten_url = _documenten_url(pand_slug, f"Huidige huurders/{huurder_naam}", extern=True)
        bcc = _ontvangers(pand_slug, "contracten", config.email_bcc)
        for o in ronde["ondertekenaars"]:
            if not o["email"]:
                continue
            mail = ondertekenen.bouw_getekend_contract_mail(
                pand, metadata, o["rol"], o["getekende_naam"] or o["naam"],
                documenten_url=documenten_url if o["rol"] == "verhuurder" else None,
            )
            try:
                verstuur_email(
                    config, o["email"], mail["onderwerp"], mail["tekst"], bcc=bcc,
                    bijlagen=[(pdf_bestandsnaam, "application/pdf", pdf)],
                )
            except MailError:
                app.logger.exception("Mail met ondertekend contract naar %s is mislukt.", o["email"])

    @app.route("/pand/<pand_slug>/contracten/<bestandsnaam>/tekenverzoek", methods=["GET", "POST"])
    @login_required
    def contract_tekenverzoek(pand_slug: str, bestandsnaam: str):
        if contracts.is_getekend_contract(bestandsnaam):
            flash("Dit is al een ondertekend contract.")
            return redirect(url_for("contracten_overzicht", pand_slug=pand_slug))
        try:
            contracts.lees_contract(pand_slug, bestandsnaam, config.state_dir)
        except FileNotFoundError:
            abort(404)
        bestaande_ronde = ondertekenen.lees_ondertekenronde(pand_slug, bestandsnaam, config.state_dir)
        if bestaande_ronde is not None and bestaande_ronde.get("verzonden_op"):
            flash("Er loopt al een ondertekenverzoek voor dit contract.")
            return redirect(url_for("contract_ondertekenstatus", pand_slug=pand_slug, bestandsnaam=bestandsnaam))
        metadata = contracts.lees_metadata(pand_slug, bestandsnaam, config.state_dir)
        if not metadata.get("email"):
            flash("Geen e-mailadres van de huurder bekend voor dit contract - kan geen ondertekenverzoek versturen.")
            return redirect(url_for("contracten_overzicht", pand_slug=pand_slug))

        # De ronde (en dus de echte, unieke tekenlinks) wordt al hier
        # aangemaakt zodat het voorbeeldscherm de kloppende link kan tonen -
        # er wordt pas gemaild na bevestiging hieronder (zie verzonden_op).
        verhuurder_emails = list(dict.fromkeys(config.email_bcc + g.pand.extra_bcc))
        ronde = ondertekenen.start_ondertekenronde(
            g.pand, pand_slug, bestandsnaam, metadata, verhuurder_emails, config.state_dir
        )
        huurder = next(o for o in ronde["ondertekenaars"] if o["rol"] == "huurder")
        zonder_adres = ondertekenen.verhuurders_zonder_adres(g.pand, verhuurder_emails)
        if zonder_adres and request.method == "GET":
            flash("Geen e-mailadres bekend voor verhuurder " + ", ".join(zonder_adres)
                  + ": die krijgt geen tekenverzoek. Vul het adres in bij Panden beheren "
                  "(Verhuurder(s): \"Naam | Adres | e-mail\") en open dit scherm opnieuw.")

        if request.method == "POST":
            if request.form.get("schrijf_terug_naar_sheet") == "on":
                sheet = SheetClient(config, g.pand)
                _schrijf_contract_terug_naar_sheet(sheet, sheet.get_kamers(), metadata.get("kamer", ""), metadata)
            onderwerp = request.form.get("onderwerp", "").strip()
            tekst = request.form.get("tekst", "").strip()
            huurder_override = {"onderwerp": onderwerp, "tekst": tekst} if onderwerp and tekst else None
            mislukt = _verstuur_tekenverzoek_mails(ronde, metadata, huurder_override)
            ondertekenen.markeer_verzonden(pand_slug, bestandsnaam, config.state_dir)
            if mislukt:
                flash(f"Ondertekenverzoek verstuurd, maar mislukt voor: {', '.join(mislukt)}.")
            else:
                flash("Ondertekenverzoek verstuurd naar alle partijen.")
            return redirect(url_for("contract_ondertekenstatus", pand_slug=pand_slug, bestandsnaam=bestandsnaam))

        mail = _bouw_huurder_tekenmail(metadata, _teken_url(huurder["token"]))
        overige_ontvangers = [o for o in ronde["ondertekenaars"] if o["rol"] != "huurder"]
        return render_template(
            "contract_tekenverzoek.html", bestandsnaam=bestandsnaam,
            onderwerp=mail["onderwerp"], tekst=mail["tekst"], overige_ontvangers=overige_ontvangers,
        )

    @app.route("/pand/<pand_slug>/contracten/<bestandsnaam>/opnieuw-tekenen", methods=["POST"])
    @login_required
    def contract_opnieuw_tekenen(pand_slug: str, bestandsnaam: str):
        """Maakt een vers concept met dezelfde inhoud (nieuwe tekendatum straks)
        en stuurt door naar het tekenverzoek-scherm. Voor als een al getekend
        contract opnieuw ondertekend moet worden - bv. een gemeente eist een
        handtekening van < 3 maanden oud - zonder de afspraken te wijzigen."""
        try:
            contracts.lees_contract(pand_slug, bestandsnaam, config.state_dir)
        except FileNotFoundError:
            abort(404)
        # De metadata náást een (ouder) getekend contract kan leeg zijn; haal de
        # gegevens daarom terug via _bevestiging_metadata (oorspronkelijke concept-
        # metadata + ondertekenronde) en val als laatste terug op de Huurders-sheet.
        kamers_cache: list | None = None

        def _kamers():
            nonlocal kamers_cache
            if kamers_cache is None:
                kamers_cache = SheetClient(config, g.pand).get_kamers()
            return kamers_cache

        meta = dict(_bevestiging_metadata(pand_slug, bestandsnaam, _kamers))
        if not meta.get("email"):
            tenant = next((k for k in _kamers() if k.naam and
                           (k.naam == meta.get("huurder_naam") or k.kamer == meta.get("kamer"))), None)
            if tenant and tenant.email:
                meta["email"] = tenant.email
                meta.setdefault("huurder_naam", tenant.naam)
                meta.setdefault("kamer", tenant.kamer)
        if not meta.get("email"):
            flash("Geen e-mailadres van deze huurder bekend - kan geen nieuw ondertekenverzoek starten.")
            return redirect(url_for("contracten_overzicht", pand_slug=pand_slug))
        try:
            nieuw = contracts.hergebruik_als_nieuw_concept(
                pand_slug, g.pand, bestandsnaam, config.state_dir,
                extra_metadata={k: v for k, v in meta.items() if v},
            )
        except FileNotFoundError:
            flash("Het oorspronkelijke contract is niet meer beschikbaar; maak een nieuw huurcontract aan.")
            return redirect(url_for("contracten_overzicht", pand_slug=pand_slug))
        flash("Vers concept met dezelfde inhoud aangemaakt - verstuur hieronder het ondertekenverzoek "
              "(ingangsdatum en afspraken blijven gelijk, alleen de tekendatum wordt nieuw).")
        return redirect(url_for("contract_tekenverzoek", pand_slug=pand_slug, bestandsnaam=nieuw))

    @app.route("/pand/<pand_slug>/contracten/<bestandsnaam>/ondertekenstatus")
    @login_required
    def contract_ondertekenstatus(pand_slug: str, bestandsnaam: str):
        ronde = ondertekenen.lees_ondertekenronde(pand_slug, bestandsnaam, config.state_dir)
        if ronde is None:
            abort(404)
        return render_template("contract_ondertekenstatus.html", bestandsnaam=bestandsnaam, ronde=ronde)

    @app.route(
        "/pand/<pand_slug>/contracten/<bestandsnaam>/ondertekenstatus/<ondertekenaar_id>/opnieuw-mailen",
        methods=["GET", "POST"],
    )
    @login_required
    def contract_tekenverzoek_opnieuw(pand_slug: str, bestandsnaam: str, ondertekenaar_id: str):
        ronde = ondertekenen.lees_ondertekenronde(pand_slug, bestandsnaam, config.state_dir)
        if ronde is None:
            abort(404)
        doelwit = next((o for o in ronde["ondertekenaars"] if o["id"] == ondertekenaar_id), None)
        if doelwit is None:
            abort(404)
        if doelwit["ondertekend_op"]:
            flash(f"{doelwit['naam']} had al getekend.")
            return redirect(url_for("contract_ondertekenstatus", pand_slug=pand_slug, bestandsnaam=bestandsnaam))
        if not doelwit["email"]:
            flash(f"Geen e-mailadres bekend voor {doelwit['naam']}.")
            return redirect(url_for("contract_ondertekenstatus", pand_slug=pand_slug, bestandsnaam=bestandsnaam))

        metadata = contracts.lees_metadata(pand_slug, bestandsnaam, config.state_dir)
        teken_url = _teken_url(doelwit["token"])
        is_huurder = doelwit["rol"] == "huurder"

        if request.method == "POST":
            onderwerp = request.form.get("onderwerp", "").strip()
            tekst = request.form.get("tekst", "").strip()
            if not onderwerp or not tekst:
                flash("Onderwerp en tekst zijn verplicht.")
                return redirect(url_for(
                    "contract_tekenverzoek_opnieuw", pand_slug=pand_slug,
                    bestandsnaam=bestandsnaam, ondertekenaar_id=ondertekenaar_id,
                ))
            # Bewust een smallere BCC dan de rest van de app (config.email_bcc,
            # alle mede-eigenaren) - deze herinneringen gaan alleen naar de
            # beheerder, zie EMAIL_BCC_BEHEERDER in config.py.
            bcc = _ontvangers(pand_slug, "contracten", config.email_bcc_beheerder or config.email_bcc)
            try:
                verstuur_email(config, doelwit["email"], onderwerp, tekst, bcc=bcc)
            except MailError:
                app.logger.exception("Herinneringsmail naar %s is mislukt.", doelwit["email"])
                flash(f"Mail naar {doelwit['naam']} is mislukt.")
            else:
                flash(f"Opnieuw gemaild naar {doelwit['naam']}.")
            return redirect(url_for("contract_ondertekenstatus", pand_slug=pand_slug, bestandsnaam=bestandsnaam))

        onderteken_herinnering = request.args.get("onderteken", "1") == "1"
        betaal_herinnering = request.args.get("betaal", "1") == "1"
        if is_huurder:
            if not onderteken_herinnering and not betaal_herinnering:
                onderteken_herinnering = True
            betaalverzoek = _betaalverzoek_uit_metadata(metadata)
            mail = ondertekenen.bouw_huurder_herinnering(
                g.pand, metadata, teken_url, betaalverzoek, onderteken_herinnering, betaal_herinnering
            )
        else:
            mail = ondertekenen.bouw_tekenmail_overig_herinnering(
                doelwit["rol"], doelwit["naam"], g.pand, metadata, teken_url
            )

        return render_template(
            "contract_tekenverzoek_opnieuw.html", bestandsnaam=bestandsnaam, doelwit=doelwit,
            is_huurder=is_huurder, onderteken_herinnering=onderteken_herinnering,
            betaal_herinnering=betaal_herinnering, onderwerp=mail["onderwerp"], tekst=mail["tekst"],
        )

    @app.route("/tekenen/<token>", methods=["GET", "POST"])
    def tekenen(token: str):
        gevonden = ondertekenen.zoek_via_token(token, config.state_dir)
        if gevonden is None:
            abort(404)
        pand_slug, bestandsnaam, ondertekenaar = gevonden
        pand = find_pand(_properties(), pand_slug)
        if pand is None:
            abort(404)

        if ondertekenaar["ondertekend_op"]:
            return render_template("tekenen_getekend.html", ondertekenaar=ondertekenaar)

        if request.method == "POST":
            getekende_naam = request.form.get("getekende_naam", "").strip()
            akkoord = request.form.get("akkoord") == "on"
            handtekening = ondertekenen.handtekening_base64_uit_data_url(
                request.form.get("handtekening_data_url", "")
            )
            if not getekende_naam or not akkoord or not handtekening:
                flash("Please fill in your full name, draw your signature, and tick the checkbox to sign.")
                return render_template("tekenen.html", pand=pand, bestandsnaam=bestandsnaam, ondertekenaar=ondertekenaar)
            ronde = ondertekenen.markeer_ondertekend(
                pand_slug, bestandsnaam, ondertekenaar["id"], config.state_dir,
                request.remote_addr or "", request.user_agent.string or "", getekende_naam, handtekening,
            )
            if ondertekenen.alles_getekend(ronde):
                _rond_ondertekening_af(pand_slug, bestandsnaam, pand)
            bijgewerkt = next(o for o in ronde["ondertekenaars"] if o["id"] == ondertekenaar["id"])
            return render_template("tekenen_getekend.html", ondertekenaar=bijgewerkt)

        return render_template("tekenen.html", pand=pand, bestandsnaam=bestandsnaam, ondertekenaar=ondertekenaar)

    @app.route("/tekenen/<token>/contract")
    def tekenen_contract(token: str):
        """De volledige contracttekst, om in een iframe te tonen op de
        ondertekenpagina - publiek (geen login), maar alleen bereikbaar met
        een geldige, niet te raden token."""
        gevonden = ondertekenen.zoek_via_token(token, config.state_dir)
        if gevonden is None:
            abort(404)
        pand_slug, bestandsnaam, _ondertekenaar = gevonden
        try:
            html_inhoud = contracts.lees_contract(pand_slug, bestandsnaam, config.state_dir)
        except FileNotFoundError:
            abort(404)
        resp = Response(html_inhoud, mimetype="text/html")
        # Deze response wordt in een iframe getoond op de ondertekenpagina
        # (tekenen.html, zelfde origin). De globale X-Frame-Options: DENY uit
        # _beveiligingsheaders zou dat blokkeren ("steenhub.nl heeft de
        # verbinding geweigerd"), dus hier expliciet SAMEORIGIN zetten - de
        # after_request-setdefault laat een reeds gezette waarde staan.
        resp.headers["X-Frame-Options"] = "SAMEORIGIN"
        return resp

    @app.route("/tekenen/<token>/pdf")
    def tekenen_pdf(token: str):
        """Download-als-PDF van het te tekenen contract - publiek (geen login),
        alleen bereikbaar met een geldige token (zelfde als tekenen_contract),
        zodat de ondertekenaar het contract ook als PDF kan bewaren."""
        gevonden = ondertekenen.zoek_via_token(token, config.state_dir)
        if gevonden is None:
            abort(404)
        pand_slug, bestandsnaam, _ondertekenaar = gevonden
        try:
            pdf = contracts.genereer_pdf(pand_slug, bestandsnaam, config.state_dir)
        except FileNotFoundError:
            abort(404)
        except contracts.PdfGenerationError:
            abort(500)
        pdf_bestandsnaam = Path(bestandsnaam).with_suffix(".pdf").name
        return Response(
            pdf, mimetype="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{pdf_bestandsnaam}"'},
        )

    # ---------------------------------------------------------------- Tekenportaal
    # Los (niet pand-gebonden) ondertekenportaal: zelf een PDF uploaden, zelf de
    # handtekeningplekken aanwijzen en per plek een mailadres koppelen. Getekende
    # documenten gaan naar de Drive-map "Steenhub getekende documenten". Staat los
    # van de pand-specifieke huurcontract-ondertekening hierboven.

    def _verstuur_tekenportaal_verzoeken(meta: dict) -> int:
        verstuurd = 0
        for o in meta["ondertekenaars"]:
            if not o["email"]:
                continue
            teken_url = url_for("document_tekenen", token=o["token"], _external=True)
            onderwerp = f"Tekenverzoek: {meta['titel']}"
            tekst = (
                f"Beste {o['naam'] or ''},\n\n"
                f'Je wordt gevraagd om het document "{meta["titel"]}" digitaal te ondertekenen.\n\n'
                f"Open deze link om het document te bekijken en te tekenen:\n{teken_url}\n\n"
                f"Met vriendelijke groet,\nSteenhub"
            )
            try:
                verstuur_email(config, o["email"], onderwerp, tekst, bcc=config.email_bcc)
                verstuurd += 1
            except MailError:
                app.logger.exception("Tekenverzoek naar %s is mislukt.", o["email"])
        return verstuurd

    def _rond_document_tekenen_af(doc_id: str) -> None:
        """Zodra iedereen getekend heeft: getekende PDF maken (handtekeningen op
        hun plek + ondertekeningsverklaring), naar Drive wegschrijven en als
        bijlage naar alle partijen mailen."""
        meta = tekenportaal.lees_meta(config.state_dir, doc_id)
        if meta is None or meta["status"] == "afgerond" or not tekenportaal.alles_getekend(meta):
            return
        try:
            bestandsnaam, pdf = tekenportaal.genereer_getekend_pdf(config.state_dir, doc_id)
        except Exception:
            app.logger.exception("Genereren van het getekende document %s is mislukt.", doc_id)
            return
        drive_sync.upload_getekend_document(config, bestandsnaam, pdf)
        meta = tekenportaal.lees_meta(config.state_dir, doc_id)
        for o in meta["ondertekenaars"]:
            if not o["email"]:
                continue
            onderwerp = f"Getekend document: {meta['titel']}"
            tekst = (
                f"Beste {o['getekende_naam'] or o['naam'] or ''},\n\n"
                f'Hierbij het volledig ondertekende document "{meta["titel"]}" - alle partijen hebben nu getekend.\n\n'
                f"Met vriendelijke groet,\nSteenhub"
            )
            try:
                verstuur_email(
                    config, o["email"], onderwerp, tekst, bcc=config.email_bcc,
                    bijlagen=[(bestandsnaam, "application/pdf", pdf)],
                )
            except MailError:
                app.logger.exception("Mail met getekend document naar %s is mislukt.", o["email"])

    @app.route("/documenten-tekenen")
    @login_required
    def tekenportaal_overzicht():
        return render_template(
            "tekenportaal_overzicht.html", documenten=tekenportaal.lijst_documenten(config.state_dir)
        )

    @app.route("/documenten-tekenen/nieuw", methods=["GET", "POST"])
    @login_required
    def tekenportaal_nieuw():
        if request.method == "POST":
            bestand = request.files.get("pdf")
            titel = request.form.get("titel", "").strip()
            if bestand is None or not bestand.filename:
                flash("Kies een PDF-bestand.")
                return redirect(url_for("tekenportaal_nieuw"))
            try:
                meta = tekenportaal.maak_document(
                    config.state_dir, titel, bestand.read(), bestand.filename, current_user.id
                )
            except ValueError as exc:
                flash(str(exc))
                return redirect(url_for("tekenportaal_nieuw"))
            flash("Document geüpload. Plaats nu de handtekeningvelden.")
            return redirect(url_for("tekenportaal_velden", doc_id=meta["doc_id"]))
        return render_template("tekenportaal_nieuw.html")

    @app.route("/documenten-tekenen/<doc_id>/velden", methods=["GET", "POST"])
    @login_required
    def tekenportaal_velden(doc_id: str):
        meta = tekenportaal.lees_meta(config.state_dir, doc_id)
        if meta is None:
            abort(404)
        if meta["status"] != "concept":
            flash("Dit document is al verstuurd; de velden kunnen niet meer gewijzigd worden.")
            return redirect(url_for("tekenportaal_status", doc_id=doc_id))
        if request.method == "POST":
            try:
                velden = json.loads(request.form.get("velden_json", "[]"))
                tekenportaal.zet_velden(config.state_dir, doc_id, velden)
            except json.JSONDecodeError:
                flash("Ongeldige veldgegevens.")
                return redirect(url_for("tekenportaal_velden", doc_id=doc_id))
            except ValueError as exc:
                flash(str(exc))
                return redirect(url_for("tekenportaal_velden", doc_id=doc_id))
            if request.form.get("actie") == "versturen":
                meta = tekenportaal.bereid_verzending_voor(config.state_dir, doc_id)
                aantal = _verstuur_tekenportaal_verzoeken(meta)
                flash(f"Tekenverzoeken verstuurd naar {aantal} ondertekenaar(s).")
                return redirect(url_for("tekenportaal_status", doc_id=doc_id))
            flash("Velden opgeslagen.")
            return redirect(url_for("tekenportaal_velden", doc_id=doc_id))
        return render_template(
            "tekenportaal_velden.html", meta=meta,
            pagina_aantal=tekenportaal.pagina_aantal(config.state_dir, doc_id),
        )

    @app.route("/documenten-tekenen/<doc_id>")
    @login_required
    def tekenportaal_status(doc_id: str):
        meta = tekenportaal.lees_meta(config.state_dir, doc_id)
        if meta is None:
            abort(404)
        if meta["status"] == "concept":
            return redirect(url_for("tekenportaal_velden", doc_id=doc_id))
        return render_template("tekenportaal_status.html", meta=meta)

    @app.route("/documenten-tekenen/<doc_id>/pagina/<int:pagina>.png")
    @login_required
    def tekenportaal_pagina(doc_id: str, pagina: int):
        if tekenportaal.lees_meta(config.state_dir, doc_id) is None:
            abort(404)
        try:
            png = tekenportaal.render_pagina_png(config.state_dir, doc_id, pagina)
        except (ValueError, FileNotFoundError):
            abort(404)
        return Response(png, mimetype="image/png")

    @app.route("/documenten-tekenen/<doc_id>/pdf")
    @login_required
    def tekenportaal_pdf(doc_id: str):
        meta = tekenportaal.lees_meta(config.state_dir, doc_id)
        if meta is None:
            abort(404)
        pdf = tekenportaal.lees_getekend_pdf(config.state_dir, doc_id)
        if pdf is None:
            abort(404)
        return Response(
            pdf, mimetype="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{meta["getekend_bestandsnaam"]}"'},
        )

    # --- Publieke ondertekenpagina voor het tekenportaal (token, geen login) ---

    @app.route("/document-tekenen/<token>", methods=["GET", "POST"])
    def document_tekenen(token: str):
        gevonden = tekenportaal.zoek_via_token(config.state_dir, token)
        if gevonden is None:
            abort(404)
        meta, ondertekenaar = gevonden
        if ondertekenaar["ondertekend_op"]:
            return render_template("document_getekend.html", meta=meta, ondertekenaar=ondertekenaar)
        velden = tekenportaal.velden_voor_email(meta, ondertekenaar["email"])
        tekst_velden = tekenportaal.tekstvelden(meta)
        pagina_aantal = tekenportaal.pagina_aantal(config.state_dir, meta["doc_id"])
        if request.method == "POST":
            getekende_naam = request.form.get("getekende_naam", "").strip()
            akkoord = request.form.get("akkoord") == "on"
            handtekening = tekenportaal.handtekening_base64_uit_data_url(
                request.form.get("handtekening_data_url", "")
            )
            if not getekende_naam or not akkoord or not handtekening:
                flash("Vul je naam in, teken je handtekening en vink het vakje aan om te ondertekenen.")
                return render_template(
                    "document_tekenen.html", meta=meta, ondertekenaar=ondertekenaar,
                    velden=velden, tekstvelden=tekst_velden, pagina_aantal=pagina_aantal,
                )
            tekenportaal.markeer_getekend(
                config.state_dir, meta["doc_id"], ondertekenaar["email"],
                request.remote_addr or "", request.user_agent.string or "", getekende_naam, handtekening,
            )
            if tekenportaal.alles_getekend(tekenportaal.lees_meta(config.state_dir, meta["doc_id"])):
                _rond_document_tekenen_af(meta["doc_id"])
            meta = tekenportaal.lees_meta(config.state_dir, meta["doc_id"])
            bijgewerkt = next(o for o in meta["ondertekenaars"] if o["token"] == token)
            return render_template("document_getekend.html", meta=meta, ondertekenaar=bijgewerkt)
        return render_template(
            "document_tekenen.html", meta=meta, ondertekenaar=ondertekenaar,
            velden=velden, tekstvelden=tekst_velden, pagina_aantal=pagina_aantal,
        )

    @app.route("/document-tekenen/<token>/pagina/<int:pagina>.png")
    def document_tekenen_pagina(token: str, pagina: int):
        gevonden = tekenportaal.zoek_via_token(config.state_dir, token)
        if gevonden is None:
            abort(404)
        meta, _ = gevonden
        try:
            png = tekenportaal.render_pagina_png(config.state_dir, meta["doc_id"], pagina)
        except (ValueError, FileNotFoundError):
            abort(404)
        return Response(png, mimetype="image/png")

    @app.route("/document-tekenen/<token>/pdf")
    def document_tekenen_pdf(token: str):
        gevonden = tekenportaal.zoek_via_token(config.state_dir, token)
        if gevonden is None:
            abort(404)
        meta, _ = gevonden
        pdf = tekenportaal.lees_origineel_pdf(config.state_dir, meta["doc_id"])
        if pdf is None:
            abort(404)
        return Response(
            pdf, mimetype="application/pdf",
            headers={"Content-Disposition": f'inline; filename="{meta["origineel_bestandsnaam"]}"'},
        )

    # --- Documenten (dezelfde automatisch aangemaakte "Steenhub <pandnaam>"-
    # Drive-map als drive_sync.py, doorbladerd via rclone - zie drive_browse.py) ---

    def _documenten_url(pand_slug: str, pad: str, extern: bool = False):
        if pad:
            return url_for("documenten", pand_slug=pand_slug, pad=pad, _external=extern)
        return url_for("documenten", pand_slug=pand_slug, _external=extern)

    def _documenten_kruimels(pad: str) -> list[tuple[str, str]]:
        """(naam, cumulatief-pad) voor elk segment van `pad`, voor het
        broodkruimelpad op de Documenten-pagina."""
        if not pad:
            return []
        cumulatief = []
        kruimels = []
        for deel in pad.strip("/").split("/"):
            cumulatief.append(deel)
            kruimels.append((deel, "/".join(cumulatief)))
        return kruimels

    @app.route("/pand/<pand_slug>/documenten")
    @app.route("/pand/<pand_slug>/documenten/<path:pad>")
    @login_required
    def documenten(pand_slug: str, pad: str = ""):
        if not drive_browse.is_ingesteld(config):
            return render_template("documenten.html", ingesteld=False, bestanden=[], kruimels=[], pad="")
        try:
            bestanden = drive_browse.list_bestanden(config, g.pand, pad)
        except drive_browse.DriveBrowseError as exc:
            flash(str(exc))
            bestanden = []
        return render_template(
            "documenten.html", ingesteld=True, bestanden=bestanden,
            kruimels=_documenten_kruimels(pad), pad=pad,
        )

    @app.route("/pand/<pand_slug>/documenten/upload", methods=["POST"])
    @login_required
    def documenten_upload(pand_slug: str):
        pad = request.form.get("pad", "")
        if not drive_browse.is_ingesteld(config):
            flash("Documenten zijn nog niet ingesteld (RCLONE_REMOTE ontbreekt, zie README).")
            return redirect(_documenten_url(pand_slug, pad))
        aantal = 0
        mislukt = False
        for bestand in request.files.getlist("bestand"):
            if bestand and bestand.filename:
                try:
                    drive_browse.upload_bestand(config, g.pand, pad, bestand.filename, bestand.read())
                    aantal += 1
                except drive_browse.DriveBrowseError:
                    app.logger.exception("Uploaden van een document is mislukt (pand %s).", pand_slug)
                    mislukt = True
        if mislukt:
            flash("Uploaden van (een deel van) de bestanden is helaas mislukt - probeer het opnieuw.")
        else:
            flash(f"{aantal} bestand(en) geupload." if aantal else "Geen bestand geselecteerd.")
        return redirect(_documenten_url(pand_slug, pad))

    @app.route("/pand/<pand_slug>/documenten/nieuwe-map", methods=["POST"])
    @login_required
    def documenten_nieuwe_map(pand_slug: str):
        pad = request.form.get("pad", "")
        if not drive_browse.is_ingesteld(config):
            flash("Documenten zijn nog niet ingesteld (RCLONE_REMOTE ontbreekt, zie README).")
            return redirect(_documenten_url(pand_slug, pad))
        naam = request.form.get("naam", "").strip()
        if naam:
            try:
                drive_browse.maak_map(config, g.pand, pad, naam)
                flash(f"Map '{naam}' aangemaakt.")
            except drive_browse.DriveBrowseError:
                app.logger.exception("Aanmaken van een map is mislukt (pand %s).", pand_slug)
                flash("Aanmaken van de map is helaas mislukt.")
        return redirect(_documenten_url(pand_slug, pad))

    @app.route("/pand/<pand_slug>/documenten/bestand/<path:pad>")
    @login_required
    def documenten_download(pand_slug: str, pad: str):
        try:
            inhoud = drive_browse.lees_bestand(config, g.pand, pad)
        except drive_browse.DriveBrowseError:
            abort(404)
        naam = pad.rsplit("/", 1)[-1]
        mimetype, _ = mimetypes.guess_type(naam)
        return Response(
            inhoud, mimetype=mimetype or "application/octet-stream",
            headers={"Content-Disposition": f'attachment; filename="{naam}"'},
        )

    # --- Publieke aanbodpagina (geen login, Engelstalig - vooral voor expats) ---

    def _publiek_zichtbaar(kamer: Tenant) -> bool:
        """Op de publieke aanbodpagina te zien: ofwel te huur (beschikbaar), ofwel
        bewust als VERHUURD getoond (aanbod_verhuurd). Een VERHUURD-kamer is wel te
        bekijken maar niet te reageren - zie aanbod_apply."""
        return bool(kamer.beschikbaar or kamer.aanbod_verhuurd)

    def _beschikbare_kamer_of_404(sheet: SheetClient, kamer_naam: str) -> Tenant:
        kamer = _kamer_of_404(sheet, kamer_naam)
        if not _publiek_zichtbaar(kamer):
            abort(404)
        return kamer

    def _eerste_foto(media_client: LokaleMediaClient, kamer_naam: str):
        return next((b for b in media_client.list_bestanden(kamer_naam) if b.mimetype.startswith("image/")), None)

    @app.route("/aanbod")
    def aanbod_overzicht():
        kaarten = []
        for pand in _properties():
            sheet = SheetClient(config, pand)
            media_client = _aanbod_media(pand)
            for kamer in sheet.get_kamers():
                if not _publiek_zichtbaar(kamer):
                    continue
                foto = _eerste_foto(media_client, kamer.kamer)
                kaarten.append({"pand": pand, "kamer": kamer, "foto": foto, "verhuurd": kamer.aanbod_verhuurd,
                                "optie": kamer.aanbod_optie and not kamer.aanbod_verhuurd})
        # Beschikbare kamers eerst, dan in optie, verhuurde onderaan (het aanbod oogt
        # voller, maar de echt-te-huur kamers staan bovenaan).
        kaarten.sort(key=lambda k: (k["verhuurd"], k["optie"]))
        return render_template("aanbod_overzicht.html", kaarten=kaarten)

    @app.route("/aanbod/<pand_slug>/<kamer_naam>")
    def aanbod_detail(pand_slug: str, kamer_naam: str):
        sheet = SheetClient(config, g.pand)
        kamer = _beschikbare_kamer_of_404(sheet, kamer_naam)
        media = _aanbod_media().list_bestanden(kamer_naam)
        omschrijving = kamer.advertentie_omschrijving or ads.genereer_advertentie(g.pand, kamer)["beschrijving"]
        return render_template("aanbod_detail.html", kamer=kamer, media=media, omschrijving=omschrijving)

    @app.route("/aanbod/<pand_slug>/<kamer_naam>/media/<file_id>")
    def aanbod_media(pand_slug: str, kamer_naam: str, file_id: str):
        sheet = SheetClient(config, g.pand)
        _beschikbare_kamer_of_404(sheet, kamer_naam)
        return _serveer_media(_aanbod_media(), kamer_naam, file_id)

    @app.route("/aanbod/<pand_slug>/<kamer_naam>/apply", methods=["GET", "POST"])
    def aanbod_apply(pand_slug: str, kamer_naam: str):
        sheet = SheetClient(config, g.pand)
        kamer = _beschikbare_kamer_of_404(sheet, kamer_naam)
        if kamer.aanbod_verhuurd:
            abort(404)  # alleen tonen (VERHUURD), niet op te reageren
        if request.method == "POST":
            bestand = request.files.get("study_proof")
            heeft_bestand = bool(bestand and bestand.filename)
            try:
                aanmelding = valideer_en_bouw(
                    request.form, heeft_bestand=heeft_bestand,
                    studenten_verplicht=kamer.studenten_verplicht,
                )
            except AanmeldingFout as exc:
                return render_template("aanbod_apply.html", kamer=kamer, fout=str(exc)), 400
            # Alleen een inschrijvingsbewijs verwerken als er echt een bestand is
            # meegestuurd: een niet-student (op een kamer zonder studenteneis)
            # hoeft er geen te uploaden.
            if heeft_bestand:
                media_client = _aanmeldingen_media()
                try:
                    bestandsnaam = f"{date.today():%Y-%m-%d} - {aanmelding.naam} - bewijs inschrijving - {bestand.filename}"
                    file_id = media_client.upload_bestand(kamer_naam, bestandsnaam, bestand.mimetype, bestand.read())
                except Exception:
                    app.logger.exception("Uploaden van bewijs inschrijving is mislukt (pand %s, kamer %s).", pand_slug, kamer_naam)
                    return render_template(
                        "aanbod_apply.html", kamer=kamer,
                        fout="Sorry, uploading your file failed. Please try again with a smaller file, or contact us directly.",
                    ), 500
                aanmelding = dataclasses.replace(
                    aanmelding,
                    bewijs_inschrijving_link=url_for(
                        "aanmelding_bewijs_bekijken", pand_slug=pand_slug, kamer_naam=kamer_naam, file_id=file_id
                    ),
                )
            sheet.add_aanmelding(kamer_naam, aanmelding)
            # Meldingsmail (best-effort, mag een geslaagde aanmelding nooit
            # laten mislukken) - bewust alleen naar de beheerder(s) uit
            # EMAIL_BCC_BEHEERDER (standaard alleen het eigen adres van de beheerder),
            # niet naar alle mede-eigenaren uit EMAIL_BCC.
            ontvangers = _ontvangers(pand_slug, "aanmeldingen", config.email_bcc_beheerder or config.email_bcc)
            if ontvangers:
                mail = bouw_nieuwe_aanmelding_mail(
                    g.pand, kamer_naam, aanmelding,
                    url_for("aanmeldingen_overzicht", pand_slug=pand_slug, _external=True),
                )
                try:
                    verstuur_email(config, ", ".join(ontvangers), mail["onderwerp"], mail["tekst"], bcc=[])
                except MailError:
                    app.logger.exception(
                        "Melding van nieuwe aanmelding (kamer %s, pand %s) is mislukt.", kamer_naam, pand_slug
                    )
            # Bevestigingsmail gaat ALTIJD naar de aanmelder zelf (best-effort).
            # De mailvoorkeur "aanmelding_bevestiging" bepaalt alléén of de
            # beheerder(s) een CC krijgen - uitvinken haalt je uit de CC, maar de
            # aanmelder krijgt de bevestiging gewoon.
            if aanmelding.email:
                bevestiging_cc = _ontvangers(
                    pand_slug, "aanmelding_bevestiging", config.email_bcc_beheerder or config.email_bcc
                )
                bevestiging = bouw_aanmelding_bevestigingsmail(g.pand, kamer_naam, aanmelding)
                try:
                    verstuur_email(
                        config, aanmelding.email, bevestiging["onderwerp"], bevestiging["tekst"],
                        cc=bevestiging_cc or None, bcc=[],
                    )
                except MailError:
                    app.logger.exception(
                        "Bevestigingsmail naar aanmelder (kamer %s, pand %s) is mislukt.", kamer_naam, pand_slug
                    )
            return redirect(url_for("aanbod_apply_bedankt", pand_slug=pand_slug, kamer_naam=kamer_naam))
        return render_template("aanbod_apply.html", kamer=kamer, fout=None)

    @app.route("/pand/<pand_slug>/aanmeldingen/bewijs/<kamer_naam>/<file_id>")
    @login_required
    def aanmelding_bewijs_bekijken(pand_slug: str, kamer_naam: str, file_id: str):
        """Bewijs van inschrijving bij een aanmelding - alleen voor
        ingelogde beheerders van dit pand, geen publieke link (bevat
        persoonsgegevens)."""
        gevonden = _aanmeldingen_media().lees_bestand(kamer_naam, file_id)
        if not gevonden:
            abort(404)
        naam, mimetype, inhoud = gevonden
        return Response(inhoud, mimetype=mimetype, headers={"Content-Disposition": f'inline; filename="{naam}"'})

    @app.route("/aanbod/<pand_slug>/<kamer_naam>/apply/thanks")
    def aanbod_apply_bedankt(pand_slug: str, kamer_naam: str):
        sheet = SheetClient(config, g.pand)
        kamer = _beschikbare_kamer_of_404(sheet, kamer_naam)
        return render_template("aanbod_bedankt.html", kamer=kamer)

    return app


if __name__ == "__main__":
    create_app().run(host="127.0.0.1", port=5000, debug=False)
