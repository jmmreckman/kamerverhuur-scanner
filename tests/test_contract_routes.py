"""Tests voor de contractroutes: nieuw contract genereren (incl. terugschrijven
naar de Huurders-sheet), PDF-download en het mailen van het concept-contract."""
import json
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest
from werkzeug.security import generate_password_hash

from kamerverhuur_scanner.config import Config
from kamerverhuur_scanner.models import Tenant
from webapp.app import create_app

KAMER_1 = Tenant(row_index=2, naam="Pieter Brouwer", kamer="1", verwacht_bedrag=Decimal("919.00"))


class FakeSheetClient:
    laatste_update = None
    archiveer_aangeroepen_met = None

    def __init__(self, _config, _pand):
        pass

    def get_kamers(self):
        return [KAMER_1]

    def get_tenants(self):
        return [KAMER_1]

    def update_kamer(self, **kwargs):
        FakeSheetClient.laatste_update = kwargs

    def archiveer_vertrokken_huurder(self, kamer):
        FakeSheetClient.archiveer_aangeroepen_met = kamer

    def get_recent_vertrokken_huurders(self):
        return []


@pytest.fixture
def app_client(tmp_path, monkeypatch):
    import webapp.app as appmodule
    monkeypatch.setattr(appmodule, "SheetClient", FakeSheetClient)
    monkeypatch.chdir(tmp_path)

    properties_file = tmp_path / "properties.json"
    properties_file.write_text(json.dumps([
        {"slug": "mahoniestraat", "naam": "Mahoniestraat 15", "google_sheet_id": "fake",
         "bunq_rekening_iban": "NL55BUNQ2000000001",
         "postcode": "3077WD", "plaats": "Rotterdam", "rekeninghouder_naam": "JMM Hendriks",
         "gedeelde_ruimtes": "keuken, badkamer, tuin", "extra_bcc": ["bram@example.com"],
         "verhuurders": [{"naam": "Joost Hendriks", "adres": "Testplantsoen 33, Haarlem"}]},
    ]))
    users_file = tmp_path / "users.json"
    users_file.write_text(json.dumps({
        "beheerder": {"wachtwoord_hash": generate_password_hash("geheim123"), "alle_panden": True, "panden": []},
    }))
    config = Config(
        google_service_account_file="fake.json", properties_file=str(properties_file),
        bunq_conf_file="fake.conf", bunq_environment="PRODUCTION", bunq_api_key=None,
        users_file=str(users_file), flask_secret_key="test-secret",
        bedrag_tolerantie=Decimal("0.01"), vooruitbetaling_dagen=14,
        smtp_host="smtp.example.com", smtp_port=587, smtp_username="info@steenhub.nl",
        smtp_password="geheim", smtp_from_email="info@steenhub.nl", smtp_from_naam="Steenhub",
        email_bcc=["joost@example.com"],
    )
    app = create_app(config)
    app.testing = True
    client = app.test_client()
    client.post("/login", data={"username": "beheerder", "password": "geheim123"})
    return client


def test_contract_nieuw_toont_kamerselectie(app_client):
    resp = app_client.get("/pand/mahoniestraat/contracten/nieuw")
    assert resp.status_code == 200
    assert "Kamer 1" in resp.get_data(as_text=True)


def test_contract_nieuw_vult_gegevens_van_aanmelding_vooraf_in(app_client):
    # KAMER_1 heeft zelf geen huurder-data (naam "Pieter Brouwer" komt van een
    # eerdere/huidige huurder) - komt iemand net binnen via een aanmelding
    # (zie Aanmeldingen > "Contract maken"), dan moeten diens eigen gegevens
    # in het formulier staan, niet die van de huidige/vorige huurder.
    resp = app_client.get(
        "/pand/mahoniestraat/contracten/nieuw",
        query_string={
            "kamer": "1", "huurder_naam": "Jane Doe", "studentnummer": "123456",
            "studierichting": "Computer Science", "email": "jane@example.com",
            "ingangsdatum": "2026-09-01", "borgsteller_naam": "John Doe",
            "borgsteller_relatie": "Father", "borgsteller_email": "john@example.com",
        },
    )
    body = resp.get_data(as_text=True)
    assert resp.status_code == 200
    assert 'value="Jane Doe"' in body
    assert 'value="123456"' in body
    assert 'value="Computer Science"' in body
    assert 'value="jane@example.com"' in body
    assert 'value="2026-09-01"' in body
    assert 'value="John Doe"' in body
    assert 'value="Father"' in body
    assert 'value="john@example.com"' in body
    # De JS mag deze velden niet overschrijven met de gegevens van kamer 1 zelf
    vergrendeld_json = body.split("vergrendeld = ")[1].split(";")[0]
    vergrendeld = json.loads(vergrendeld_json)
    assert set(vergrendeld) == {
        "naam", "studentnummer", "studierichting", "email",
        "borgstellernaam", "borgstellerrelatie", "startdatum",
    }


def test_contract_nieuw_zonder_aanmelding_vergrendelt_niets(app_client):
    resp = app_client.get("/pand/mahoniestraat/contracten/nieuw", query_string={"kamer": "1"})
    body = resp.get_data(as_text=True)
    assert "vergrendeld = []" in body


def test_contract_genereren_schrijft_gegevens_terug_naar_sheet(app_client):
    FakeSheetClient.archiveer_aangeroepen_met = None
    resp = app_client.post(
        "/pand/mahoniestraat/contracten/nieuw",
        data={
            "kamer": "1", "huurder_naam": "Pieter Brouwer", "geboortedatum": "27-11-2000",
            "geboorteplaats": "Tatabánya, Hungary", "studentnummer": "1124601",
            "studierichting": "Consultancy", "borgsteller_naam": "Zoltán Brouwer",
            "borgsteller_relatie": "Vader", "kale_huurprijs": "711,49", "servicekosten": "207,51",
            "huurprijs": "919,00", "borg": "1000,00", "aantal_bewoners": "6",
            "ingangsdatum": "2026-07-01", "einddatum": "2028-07-01", "bijzonderheden": "",
            "schrijf_terug_naar_sheet": "on",
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    update = FakeSheetClient.laatste_update
    assert update["row_index"] == 2
    assert update["geboortedatum"] == "27-11-2000"
    assert update["studentnummer"] == "1124601"
    assert update["borgsteller_naam"] == "Zoltán Brouwer"
    assert update["contract_startdatum"] == "01-07-2026"  # canoniek dd-mm-jjjj, net als de einddatum
    # zelfde huurder, alleen bijgewerkte gegevens - geen "vertrokken huurder" archivering
    assert FakeSheetClient.archiveer_aangeroepen_met is None


def test_contract_genereren_voor_andere_huurder_archiveert_de_vertrekkende(app_client):
    FakeSheetClient.archiveer_aangeroepen_met = None
    resp = app_client.post(
        "/pand/mahoniestraat/contracten/nieuw",
        data={
            "kamer": "1", "huurder_naam": "Nieuwe Huurder", "huurprijs": "919,00",
            "ingangsdatum": "2026-07-01", "schrijf_terug_naar_sheet": "on",
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    gearchiveerd = FakeSheetClient.archiveer_aangeroepen_met
    assert gearchiveerd is not None
    assert gearchiveerd.naam == "Pieter Brouwer"  # de oude huurder van kamer 1, niet de nieuwe


def test_contract_genereren_voor_andere_huurder_verhuist_en_maakt_drive_map(app_client, monkeypatch):
    import webapp.app as appmodule

    calls = {"verhuisd": [], "map_aangemaakt": []}
    monkeypatch.setattr(
        appmodule.drive_sync, "verhuis_naar_oude_huurders",
        lambda config, pand, naam: calls["verhuisd"].append(naam),
    )
    monkeypatch.setattr(
        appmodule.drive_sync, "maak_huurder_map",
        lambda config, pand, naam: calls["map_aangemaakt"].append(naam),
    )
    resp = app_client.post(
        "/pand/mahoniestraat/contracten/nieuw",
        data={
            "kamer": "1", "huurder_naam": "Nieuwe Huurder", "huurprijs": "919,00",
            "ingangsdatum": "2026-07-01", "schrijf_terug_naar_sheet": "on",
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert calls["verhuisd"] == ["Pieter Brouwer"]
    assert calls["map_aangemaakt"] == ["Nieuwe Huurder"]


def test_contract_genereren_zonder_vinkje_laat_sheet_ongemoeid(app_client):
    FakeSheetClient.laatste_update = None
    resp = app_client.post(
        "/pand/mahoniestraat/contracten/nieuw",
        data={
            "kamer": "1", "huurder_naam": "Pieter Brouwer", "huurprijs": "919,00",
            "ingangsdatum": "2026-07-01",
            # geen "schrijf_terug_naar_sheet" veld - alsof het vinkje is uitgezet
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert FakeSheetClient.laatste_update is None


def test_contract_bekijken_en_pdf_downloaden(app_client):
    app_client.post(
        "/pand/mahoniestraat/contracten/nieuw",
        data={
            "kamer": "1", "huurder_naam": "Pieter Brouwer", "huurprijs": "919,00",
            "ingangsdatum": "2026-07-01",
        },
    )
    resp = app_client.get("/pand/mahoniestraat/contracten")
    body = resp.get_data(as_text=True)
    assert ">PDF</a>" not in body  # PDF-knop bewust weg

    # bestandsnaam uit de link halen
    import re
    match = re.search(r'contracten/([^/"]+\.html)/bevestiging', body)
    assert match, body
    bestandsnaam = match.group(1)

    pdf_resp = app_client.get(f"/pand/mahoniestraat/contracten/{bestandsnaam}/pdf")
    assert pdf_resp.status_code == 200
    assert pdf_resp.mimetype == "application/pdf"
    assert pdf_resp.data.startswith(b"%PDF")


def _genereer_en_haal_bestandsnaam(app_client, **overrides):
    data = {
        "kamer": "1", "huurder_naam": "Pieter Brouwer", "huurprijs": "919,00",
        "ingangsdatum": "2026-07-01", "borg": "1000,00", "email": "pieter@example.com",
    }
    data.update(overrides)
    app_client.post("/pand/mahoniestraat/contracten/nieuw", data=data)
    resp = app_client.get("/pand/mahoniestraat/contracten")
    import re
    match = re.search(r'contracten/([^/"]+\.html)/bevestiging', resp.get_data(as_text=True))
    assert match
    return match.group(1)


def test_contract_genereren_stuurt_direct_door_naar_mailen(app_client):
    resp = app_client.post(
        "/pand/mahoniestraat/contracten/nieuw",
        data={
            "kamer": "1", "huurder_naam": "Pieter Brouwer", "huurprijs": "919,00",
            "ingangsdatum": "2026-07-01", "email": "pieter@example.com",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 302
    assert "/mailen" in resp.headers["Location"]


def test_contract_mailen_vult_emailadres_en_engelse_tekst_voor(app_client):
    bestandsnaam = _genereer_en_haal_bestandsnaam(app_client)
    resp = app_client.get(f"/pand/mahoniestraat/contracten/{bestandsnaam}/mailen")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert 'value="pieter@example.com"' in body
    assert "sign the agreement electronically" in body
    assert "Bold" in body


@patch("webapp.wwso.haal_wwso_bijlage", return_value=("1.pdf", "application/pdf", b"%PDF-wwso"))
@patch("kamerverhuur_scanner.mailer.smtplib.SMTP")
def test_contract_mailen_verstuurt_met_pdf_bijlage_en_bcc(mock_smtp_cls, mock_wwso, app_client):
    smtp_instance = MagicMock()
    mock_smtp_cls.return_value.__enter__.return_value = smtp_instance
    bestandsnaam = _genereer_en_haal_bestandsnaam(app_client)

    resp = app_client.post(
        f"/pand/mahoniestraat/contracten/{bestandsnaam}/mailen",
        data={"aan": "pieter@example.com", "onderwerp": "Draft rental agreement", "tekst": "Dear Pieter, ..."},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert "gemaild naar pieter@example.com" in resp.get_data(as_text=True)

    verzonden_bericht = smtp_instance.send_message.call_args[0][0]
    assert verzonden_bericht["To"] == "pieter@example.com"
    # zowel het pand-specifieke extra_bcc (Bram) als het algemene EMAIL_BCC
    # (Joost) horen blind (BCC) meegenomen te worden - niet zichtbaar voor de huurder.
    assert verzonden_bericht["Bcc"] == "joost@example.com, bram@example.com"
    assert verzonden_bericht["Cc"] is None
    bijlagen = list(verzonden_bericht.iter_attachments())
    # naast het contract hoort het per-kamer WWSO-rapport meegestuurd te worden.
    assert len(bijlagen) == 2
    assert bijlagen[0].get_content_type() == "application/pdf"
    assert bijlagen[0].get_content().startswith(b"%PDF")
    # het WWSO-rapport uit de Drive is met de juiste kamer en jaar opgevraagd.
    args = mock_wwso.call_args[0]
    assert args[2] == "1"  # kamer
    assert args[3] == 2026  # jaar van de ingangsdatum


@patch("kamerverhuur_scanner.mailer.smtplib.SMTP")
def test_contract_mailen_waarschuwt_en_verstuurt_niet_als_wwso_ontbreekt(mock_smtp_cls, app_client):
    # In de testconfig is geen Drive-koppeling (RCLONE_REMOTE) ingesteld, dus het
    # WWSO-rapport kan niet opgehaald worden: er hoort een waarschuwing te komen
    # en er mag NIETS verstuurd worden.
    smtp_instance = MagicMock()
    mock_smtp_cls.return_value.__enter__.return_value = smtp_instance
    bestandsnaam = _genereer_en_haal_bestandsnaam(app_client)

    resp = app_client.post(
        f"/pand/mahoniestraat/contracten/{bestandsnaam}/mailen",
        data={"aan": "pieter@example.com", "onderwerp": "Draft", "tekst": "Dear Pieter, ..."},
    )
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "WWSO-rapport kon niet bijgevoegd worden" in body
    assert "toch_zonder_wwso" in body
    smtp_instance.send_message.assert_not_called()


@patch("kamerverhuur_scanner.mailer.smtplib.SMTP")
def test_contract_mailen_toch_zonder_wwso_verstuurt_alleen_contract(mock_smtp_cls, app_client):
    smtp_instance = MagicMock()
    mock_smtp_cls.return_value.__enter__.return_value = smtp_instance
    bestandsnaam = _genereer_en_haal_bestandsnaam(app_client)

    resp = app_client.post(
        f"/pand/mahoniestraat/contracten/{bestandsnaam}/mailen",
        data={"aan": "pieter@example.com", "onderwerp": "Draft", "tekst": "Dear Pieter, ...",
              "toch_zonder_wwso": "1"},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert "zónder WWSO-rapport" in resp.get_data(as_text=True)
    verzonden_bericht = smtp_instance.send_message.call_args[0][0]
    bijlagen = list(verzonden_bericht.iter_attachments())
    assert len(bijlagen) == 1
    assert bijlagen[0].get_content().startswith(b"%PDF")


def test_contract_mailen_zonder_emailadres_geeft_foutmelding(app_client):
    bestandsnaam = _genereer_en_haal_bestandsnaam(app_client)
    resp = app_client.post(
        f"/pand/mahoniestraat/contracten/{bestandsnaam}/mailen",
        data={"aan": "", "onderwerp": "Onderwerp", "tekst": "Tekst"},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert "vul een e-mailadres" in resp.get_data(as_text=True).lower()


def test_contract_mailen_onbekend_bestand_geeft_404(app_client):
    resp = app_client.get("/pand/mahoniestraat/contracten/bestaat-niet.html/mailen")
    assert resp.status_code == 404


def test_contract_verwijderen_haalt_hem_uit_het_overzicht(app_client):
    bestandsnaam = _genereer_en_haal_bestandsnaam(app_client)
    overzicht = app_client.get("/pand/mahoniestraat/contracten")
    assert bestandsnaam in overzicht.get_data(as_text=True)

    resp = app_client.post(
        f"/pand/mahoniestraat/contracten/{bestandsnaam}/verwijderen", follow_redirects=True
    )
    assert resp.status_code == 200
    assert "verwijderd" in resp.get_data(as_text=True).lower()

    overzicht = app_client.get("/pand/mahoniestraat/contracten")
    assert bestandsnaam not in overzicht.get_data(as_text=True)
    # en is echt weg, niet alleen uit de lijst
    bekijk_resp = app_client.get(f"/pand/mahoniestraat/contracten/{bestandsnaam}")
    assert bekijk_resp.status_code == 404


def test_contract_verwijderen_van_onbekend_bestand_geeft_geen_fout(app_client):
    resp = app_client.post(
        "/pand/mahoniestraat/contracten/bestaat-niet.html/verwijderen", follow_redirects=True
    )
    assert resp.status_code == 200


# --- Contractsjabloon aanpassen (alleen voor beheerders met alle_panden) ---


def test_contractsjabloon_bewerken_toont_standaardtekst(app_client):
    import webapp.contracts as contracts
    resp = app_client.get("/beheer/contractsjabloon")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "Article 1" in body  # uit de standaardtekst
    assert "Terugzetten naar standaardtekst" not in body  # nog geen aanpassing actief


def test_contractsjabloon_opslaan_en_gebruikt_bij_nieuw_contract(app_client):
    resp = app_client.post(
        "/beheer/contractsjabloon",
        data={"sjabloon": "<p>Speciaal artikel voor {{ huurder_naam }}, kamer {{ kamer }}</p>"},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert "opgeslagen" in resp.get_data(as_text=True).lower()

    # een nieuw contract gebruikt nu meteen het aangepaste sjabloon
    bestandsnaam = _genereer_en_haal_bestandsnaam(app_client)
    contract_resp = app_client.get(f"/pand/mahoniestraat/contracten/{bestandsnaam}")
    assert "Speciaal artikel voor Pieter Brouwer, kamer 1" in contract_resp.get_data(as_text=True)

    # en het bewerkscherm toont nu de "terugzetten"-optie
    bewerk_resp = app_client.get("/beheer/contractsjabloon")
    assert "Terugzetten naar standaardtekst" in bewerk_resp.get_data(as_text=True)


def test_contractsjabloon_ongeldige_syntax_wordt_niet_opgeslagen(app_client):
    resp = app_client.post(
        "/beheer/contractsjabloon",
        data={"sjabloon": "<p>{% if kapot %}geen endif</p>"},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert "ongeldige" in resp.get_data(as_text=True).lower()

    bewerk_resp = app_client.get("/beheer/contractsjabloon")
    assert "Terugzetten naar standaardtekst" not in bewerk_resp.get_data(as_text=True)


def test_contractsjabloon_terugzetten(app_client):
    app_client.post("/beheer/contractsjabloon", data={"sjabloon": "<p>Aangepast</p>"})
    resp = app_client.post("/beheer/contractsjabloon/terugzetten", follow_redirects=True)
    assert resp.status_code == 200
    assert "teruggezet" in resp.get_data(as_text=True).lower()
    bewerk_resp = app_client.get("/beheer/contractsjabloon")
    assert "Terugzetten naar standaardtekst" not in bewerk_resp.get_data(as_text=True)


def test_contractsjabloon_vereist_alle_panden_toegang(app_client, tmp_path):
    users_file = tmp_path / "users.json"
    users_file.write_text(json.dumps({
        "beheerder": {"wachtwoord_hash": generate_password_hash("geheim123"), "alle_panden": True, "panden": []},
        "bram": {"wachtwoord_hash": generate_password_hash("geheim123"), "alle_panden": False, "panden": ["mahoniestraat"]},
    }))
    app_client.get("/logout")
    app_client.post("/login", data={"username": "bram", "password": "geheim123"})
    resp = app_client.get("/beheer/contractsjabloon", follow_redirects=True)
    assert "geen toegang" in resp.get_data(as_text=True).lower()


# --- Concept-huurcontract bewerken (na generatie, ook via het documentverzoek) ---


def test_contract_bewerken_toont_ingevulde_velden(app_client):
    # Kandidaat staat (nog) niet op de kamer: gegevens uit het concept zelf.
    bestandsnaam = _genereer_en_haal_bestandsnaam(app_client, huurder_naam="Anna de Vries",
                                                  geboorteplaats="Rotterdam", studentnummer="123456")
    resp = app_client.get(f"/pand/mahoniestraat/contracten/{bestandsnaam}/bewerken")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert 'value="Anna de Vries"' in body
    assert 'value="Rotterdam"' in body
    assert 'value="123456"' in body
    assert 'value="2026-07-01"' in body  # ingangsdatum


def test_contract_bewerken_kamer_kiezen_uit_kamers_van_het_huis(app_client, monkeypatch):
    from dataclasses import replace
    tweede = replace(KAMER_1, row_index=3, kamer="Attic", naam="")
    monkeypatch.setattr(FakeSheetClient, "get_kamers", lambda self: [KAMER_1, tweede])
    bestandsnaam = _genereer_en_haal_bestandsnaam(app_client)
    body = app_client.get(f"/pand/mahoniestraat/contracten/{bestandsnaam}/bewerken").get_data(as_text=True)
    assert '<select name="kamer"' in body
    assert '<option value="Attic"' in body

    app_client.post(
        f"/pand/mahoniestraat/contracten/{bestandsnaam}/bewerken",
        data={"kamer": "Attic", "huurder_naam": "Pieter Brouwer", "huurprijs": "930,00",
              "ingangsdatum": "2026-07-10", "borg": "1000,00", "email": "pieter@example.com"},
    )
    from webapp import contracts
    nieuw = bestandsnaam.split("_", 1)[0] + "_attic-pieter-brouwer.html"
    assert contracts.lees_metadata("mahoniestraat", nieuw, ".")["kamer"] == "Attic"
    overzicht = app_client.get("/pand/mahoniestraat/contracten").get_data(as_text=True)
    assert f"contracten/{nieuw}/bevestiging" in overzicht
    assert f"contracten/{bestandsnaam}/pdf" not in overzicht


def test_contract_bewerken_post_werkt_gegevens_bij_zonder_sheet_te_raken(app_client):
    bestandsnaam = _genereer_en_haal_bestandsnaam(app_client, huurder_naam="Anna de Vries")
    FakeSheetClient.laatste_update = None
    resp = app_client.post(
        f"/pand/mahoniestraat/contracten/{bestandsnaam}/bewerken",
        data={
            "kamer": "1", "huurder_naam": "Anna de Vries - gecorrigeerd", "huurprijs": "919,00",
            "ingangsdatum": "2026-08-01", "borg": "1000,00", "email": "pieter@example.com",
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert "bijgewerkt" in resp.get_data(as_text=True).lower()

    bestandsnaam = bestandsnaam.replace("anna-de-vries", "anna-de-vries-gecorrigeerd")
    contract_resp = app_client.get(f"/pand/mahoniestraat/contracten/{bestandsnaam}")
    body = contract_resp.get_data(as_text=True)
    assert "Anna de Vries - gecorrigeerd" in body
    assert "01-08-2026" in body  # nieuwe ingangsdatum

    # De sheet wordt hierbij niet aangeraakt - dat gebeurt pas bij "Verzoek tot tekenen"
    assert FakeSheetClient.laatste_update is None

    # geen nieuw/dubbel contract aangemaakt - nog steeds precies 1 in de lijst
    import re as _re
    overzicht = app_client.get("/pand/mahoniestraat/contracten").get_data(as_text=True)
    bestandsnamen = set(_re.findall(r'contracten/([^/"]+\.html)/bevestiging', overzicht))
    assert bestandsnamen == {bestandsnaam}


def test_contract_bewerken_gecorrigeerde_naam_hernoemt_drive_map(app_client, monkeypatch):
    # Corrigeert de beheerder de (fout uitgelezen) huurdersnaam, dan hoort de
    # al aangemaakte Drive-map mee te verhuizen i.p.v. een tweede mapje.
    import webapp.app as appmodule
    hernoemingen = []
    monkeypatch.setattr(
        appmodule.drive_sync, "hernoem_huurder_map",
        lambda config, pand, oude, nieuwe: hernoemingen.append((oude, nieuwe)) or True,
    )
    bestandsnaam = _genereer_en_haal_bestandsnaam(app_client, huurder_naam="Anna de Vries")
    app_client.post(
        f"/pand/mahoniestraat/contracten/{bestandsnaam}/bewerken",
        data={
            "kamer": "1", "huurder_naam": "Anna Maria de Vries", "huurprijs": "919,00",
            "ingangsdatum": "2026-07-01", "borg": "1000,00", "email": "anna@example.com",
        },
        follow_redirects=True,
    )
    assert ("Anna de Vries", "Anna Maria de Vries") in hernoemingen


def test_contract_bewerken_van_getekend_contract_wordt_geweigerd(app_client):
    resp = app_client.get(
        "/pand/mahoniestraat/contracten/2026-01-01_1-iemand-getekend.html/bewerken", follow_redirects=True
    )
    assert resp.status_code == 200
    assert "niet meer bewerkt" in resp.get_data(as_text=True).lower()


def test_contract_bewerken_onbekend_bestand_geeft_404(app_client):
    resp = app_client.get("/pand/mahoniestraat/contracten/onbekend.html/bewerken")
    assert resp.status_code == 404


def test_contract_bedragen_zonder_dubbele_valuta(app_client, monkeypatch):
    from dataclasses import replace
    kamer = replace(KAMER_1, kamer_kale_huurprijs=Decimal("700"), kamer_servicekosten=Decimal("230"))
    monkeypatch.setattr(FakeSheetClient, "get_kamers", lambda self: [kamer])
    # Ook als er andere bedragen worden ingestuurd: de Kamers-grid is de bron.
    bestandsnaam = _genereer_en_haal_bestandsnaam(
        app_client, kale_huurprijs="€1,00", servicekosten="€2,00", huurprijs="€3,00", borg="€4,00")
    body = app_client.get(f"/pand/mahoniestraat/contracten/{bestandsnaam}").get_data(as_text=True)
    assert "EUR 700,00" in body and "EUR 230,00" in body and "EUR 930,00" in body and "EUR 1.400,00" in body
    assert "EUR €" not in body



def test_concept_van_kandidaat_op_de_kamer_volgt_de_grids(app_client, monkeypatch):
    from dataclasses import replace
    kamer = replace(KAMER_1, email="pieter@example.com", contract_startdatum="01-09-2026",
                    kamer_kale_huurprijs=Decimal("700"), kamer_servicekosten=Decimal("230"))
    monkeypatch.setattr(FakeSheetClient, "get_kamers", lambda self: [kamer])
    bestandsnaam = _genereer_en_haal_bestandsnaam(app_client)  # Pieter Brouwer = huurder op kamer 1
    body = app_client.get(f"/pand/mahoniestraat/contracten/{bestandsnaam}/bewerken").get_data(as_text=True)
    assert 'name="huurder_naam" readonly' in body and 'name="borg" readonly' in body
    assert 'value="2026-09-01"' in body  # begin huur uit de Huurders-grid
    # Ingestuurde huurdergegevens en bedragen tellen niet: de grids zijn de bron.
    app_client.post(f"/pand/mahoniestraat/contracten/{bestandsnaam}/bewerken", data={
        "kamer": "1", "huurder_naam": "Iemand Anders", "huurprijs": "1,00", "borg": "1,00",
        "ingangsdatum": "2030-01-01", "bijzonderheden": "Fiets in de schuur",
    })
    from webapp import contracts
    meta = contracts.lees_metadata("mahoniestraat", bestandsnaam, ".")
    assert meta["huurder_naam"] == "Pieter Brouwer" and meta["ingangsdatum_iso"] == "2026-09-01"
    assert meta["huurprijs"] == "930,00" and meta["borg"] == "1.400,00"
    assert meta["bijzonderheden"] == "Fiets in de schuur"


def test_nieuwe_huurder_komt_in_google_contacten(app_client, monkeypatch):
    import webapp.app as appmodule
    from kamerverhuur_scanner import google_contacten

    class DirectThread:
        def __init__(self, target, daemon=None):
            self.target = target

        def start(self):
            self.target()

    aangeroepen = []
    monkeypatch.setattr(appmodule.threading, "Thread", DirectThread)
    monkeypatch.setattr(google_contacten, "is_ingesteld", lambda: True)
    monkeypatch.setattr(google_contacten, "is_gekoppeld", lambda _sd: True)
    monkeypatch.setattr(google_contacten, "zet_contacten", lambda _sd, c: aangeroepen.extend(c))
    monkeypatch.setattr(FakeSheetClient, "get_bezichtigingen_rijk", lambda self: [
        {"naam": "Jan Jansen", "email": "jij@example.com", "bel_nummer": "06 12345678", "telefoon": ""},
    ], raising=False)
    monkeypatch.setattr(FakeSheetClient, "get_aanmeldingen", lambda self: [], raising=False)
    app_client.post("/pand/mahoniestraat/contracten/nieuw", data={
        "kamer": "1", "huurder_naam": "Jan Jansen", "huurprijs": "919,00", "ingangsdatum": "2026-07-01",
        "borg": "1000,00", "email": "jij@example.com", "schrijf_terug_naar_sheet": "on",
    })
    assert aangeroepen == [("RDAM MAH Jan 1", "+31612345678", "jij@example.com")]
    assert FakeSheetClient.laatste_update["telefoonnummer"] == "+31612345678"


def test_zittende_huurder_zonder_nummer_krijgt_nummer_uit_aanmelding(app_client, monkeypatch):
    monkeypatch.setattr(FakeSheetClient, "get_bezichtigingen_rijk", lambda self: [], raising=False)
    rij = [""] * 15
    rij[2], rij[3], rij[4], rij[14] = "pieter  brouwer", "", "0612345678", ""
    monkeypatch.setattr(FakeSheetClient, "get_aanmeldingen", lambda self: [rij], raising=False)
    app_client.post("/pand/mahoniestraat/contracten/nieuw", data={
        "kamer": "1", "huurder_naam": "Pieter Brouwer", "huurprijs": "919,00", "ingangsdatum": "2026-07-01",
        "borg": "1000,00", "schrijf_terug_naar_sheet": "on",
    })
    assert FakeSheetClient.laatste_update["telefoonnummer"] == "+31612345678"


def test_google_contacten_pagina(app_client):
    body = app_client.get("/google-contacten").get_data(as_text=True)
    assert "Nog niet ingesteld" in body
