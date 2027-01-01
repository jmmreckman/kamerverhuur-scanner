"""Na de bezichtiging per persoon vragen "wil je huren?": groene knop (met
opmerking, daarna automatisch het documentverzoek) en rode knop."""
import json
from decimal import Decimal

import pytest
from werkzeug.security import generate_password_hash

from kamerverhuur_scanner.config import Config
from kamerverhuur_scanner.db_client import DbClient
from kamerverhuur_scanner.models import Pand
from webapp import bezichtiging, documentverzoek
from webapp.app import create_app


def _afspraak(naam):
    return {"tijd_start": "18:00", "tijd_eind": "18:15", "kamer": "Attic", "naam": naam,
            "email": f"{naam.lower()}@example.com", "telefoon": "0600000000",
            "bezichtiging": "In person", "bel_nummer": ""}


@pytest.fixture
def opzet(tmp_path, monkeypatch):
    import webapp.app as appmodule
    verstuurd = []
    monkeypatch.setattr(appmodule, "verstuur_email",
                        lambda config, aan, onderwerp, tekst, **kw: verstuurd.append((aan, onderwerp, tekst, kw)))
    properties_file = tmp_path / "properties.json"
    properties_file.write_text(json.dumps([
        {"slug": "mahoniestraat", "naam": "Mahoniestraat 15", "google_sheet_id": "fake",
         "bunq_rekening_iban": "NL55BUNQ2000000001"},
    ]))
    users_file = tmp_path / "users.json"
    users_file.write_text(json.dumps({
        "beheerder": {"wachtwoord_hash": generate_password_hash("geheim123"), "alle_panden": True, "panden": []},
    }))
    config = Config(
        google_service_account_file="fake.json", properties_file=str(properties_file),
        bunq_conf_file="fake.conf", bunq_environment="PRODUCTION", bunq_api_key=None,
        users_file=str(users_file), flask_secret_key="test-secret",
        bedrag_tolerantie=Decimal("0.01"), vooruitbetaling_dagen=14, state_dir=str(tmp_path),
        email_bcc=["beheer@example.com"],
    )
    pand = Pand(slug="mahoniestraat", naam="Mahoniestraat 15", google_sheet_id="fake",
                google_sheet_worksheet="Huurders", history_worksheet="Historie",
                bunq_rekening_iban="NL55BUNQ2000000001")
    db = DbClient(config, pand)
    db.add_bezichtiging("2026-01-10", _afspraak("Kees"), token="kees-token")
    db.add_bezichtiging("2026-01-10", _afspraak("Lisa"), token="lisa-token")
    app = create_app(config)
    app.testing = True
    return app.test_client(), config, db, verstuurd


def test_knop_per_persoon_voorbeeld_en_versturen(opzet):
    client, _config, db, verstuurd = opzet
    client.post("/login", data={"username": "beheerder", "password": "geheim123"})
    overzicht = client.get("/pand/mahoniestraat/aanmeldingen/bezichtigingen").get_data(as_text=True)
    assert overzicht.count("Vragen: wil je huren?") == 2
    kees = next(b for b in db.get_bezichtigingen_rijk() if b["naam"] == "Kees")
    voorbeeld = client.post("/pand/mahoniestraat/aanmeldingen/bezichtigingen/interesse",
                            data={"bezichtiging_id": kees["id"]}).get_data(as_text=True)
    assert "Dear Kees" in voorbeeld and "kees@example.com" in voorbeeld and "lisa@" not in voorbeeld
    client.post("/pand/mahoniestraat/aanmeldingen/bezichtigingen/interesse/versturen",
                data={"bezichtiging_id": kees["id"], "onderwerp": "Huren?", "tekst": "Dear Kees,\n\nEigen tekst"})
    assert len(verstuurd) == 1
    aan, onderwerp, tekst, kw = verstuurd[0]
    assert aan == "kees@example.com" and "Eigen tekst" in tekst
    assert "/interesse/kees-token/ja" in kw["html"] and "/interesse/kees-token/nee" in kw["html"]
    assert db.get_bezichtiging(kees["id"])["interesse_gevraagd_op"]


def test_groene_knop_met_opmerking_stuurt_documentverzoek(opzet):
    client, config, db, verstuurd = opzet
    formulier = client.get("/pand/mahoniestraat/interesse/kees-token/ja")
    assert formulier.status_code == 200 and 'name="opmerking"' in formulier.get_data(as_text=True)
    assert db.get_bezichtiging_via_token("kees-token")["interesse"] == ""  # nog niet definitief
    client.post("/pand/mahoniestraat/interesse/kees-token/ja", data={"opmerking": "Start 1 februari"})
    bez = db.get_bezichtiging_via_token("kees-token")
    assert bez["interesse"] == "ja" and bez["interesse_opmerking"] == "Start 1 februari"
    aan_kees = [v for v in verstuurd if v[0] == "kees@example.com"]
    assert len(aan_kees) == 1 and "/documenten/" in aan_kees[0][2]
    assert any(v[0] == "beheer@example.com" and "Start 1 februari" in v[2] for v in verstuurd)
    sleutel = documentverzoek.maak_sleutel("Attic", "Kees", "kees@example.com")
    assert documentverzoek.lees_verzoek("mahoniestraat", sleutel, config.state_dir)["verzonden_op"]
    # nogmaals bevestigen: geen tweede documentverzoek
    client.post("/pand/mahoniestraat/interesse/kees-token/ja", data={"opmerking": "Toch 15 februari"})
    assert len([v for v in verstuurd if v[0] == "kees@example.com"]) == 1


def test_rode_knop_en_onbekende_token(opzet):
    client, _config, db, verstuurd = opzet
    assert client.get("/pand/mahoniestraat/interesse/lisa-token/nee").status_code == 200
    assert db.get_bezichtiging_via_token("lisa-token")["interesse"] == "nee"
    assert verstuurd == []
    assert client.get("/pand/mahoniestraat/interesse/onzin/ja").status_code == 404


def test_interessemail_vult_naam_en_kamer_in():
    mail = bezichtiging.interessemail_per_ontvanger(
        "Room {kamer}", "Dear {naam},\n\nHi", {"naam": "Kees", "kamer": "Attic"}, "https://j", "https://n")
    assert mail["onderwerp"] == "Room Attic" and "Dear Kees" in mail["tekst"] and "https://j" in mail["html"]
    assert "&lt;br&gt;" not in mail["html"] and "Dear Kees,</p>" in mail["html"]
