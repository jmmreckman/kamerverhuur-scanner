"""Integratietest voor het bewerkbare huurders-grid (/pand/<slug>/huurders/grid).
Draait tegen de ECHTE DbClient (SQLite in tmp_path) - geen nep-sheet, want het
grid is juist de nieuwe, database-gestuurde bewerkweg. Vereist webapp.app, dus
draait in CI (niet in de kale sandbox zonder bunq_sdk/xhtml2pdf)."""
import json
from decimal import Decimal

import pytest
from werkzeug.security import generate_password_hash

from kamerverhuur_scanner import db
from kamerverhuur_scanner.config import Config
from kamerverhuur_scanner.db_client import DbClient
from kamerverhuur_scanner.models import Pand
from webapp.app import create_app


def _pand() -> Pand:
    return Pand(
        slug="mahoniestraat", naam="Mahoniestraat 15", google_sheet_id="",
        google_sheet_worksheet="Huurders", history_worksheet="Historie",
        bunq_rekening_iban="NL55BUNQ2000000001",
    )


@pytest.fixture
def ctx(tmp_path):
    users_file = tmp_path / "users.json"
    users_file.write_text(json.dumps({
        "beheerder": {"wachtwoord_hash": generate_password_hash("geheim123"), "alle_panden": True, "panden": []},
    }))
    props = tmp_path / "properties.json"
    props.write_text("[]")
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    config = Config(
        google_service_account_file="fake.json", properties_file=str(props),
        bunq_conf_file="fake.conf", bunq_environment="PRODUCTION", bunq_api_key=None,
        users_file=str(users_file), flask_secret_key="test-secret",
        bedrag_tolerantie=Decimal("0.01"), vooruitbetaling_dagen=14, state_dir=str(state_dir),
    )
    db.zet_pand(config, "mahoniestraat", {
        "naam": "Mahoniestraat 15", "google_sheet_id": "", "bunq_rekening_iban": "NL55BUNQ2000000001",
    })
    app = create_app(config)
    app.testing = True
    return app.test_client(), config


def _login(c):
    c.post("/login", data={"username": "beheerder", "password": "geheim123"})


def test_grid_toont_pagina(ctx):
    c, config = ctx
    DbClient(config, _pand()).voeg_kamer_toe("Kamer 1", "Jan")
    _login(c)
    resp = c.get("/pand/mahoniestraat/huurders/grid")
    assert resp.status_code == 200
    assert b"Kamer 1" in resp.data


def test_huurders_grid_bewerkt_en_behoudt_overige_velden(ctx):
    c, config = ctx
    client = DbClient(config, _pand())
    rid = client.voeg_kamer_toe("Kamer 1", "Jan")
    client.update_kamer(row_index=rid, naam="Jan", kamer="Kamer 1",
                        verwacht_bedrag=Decimal("500"), iban=None, zoekwoord=None,
                        studentnummer="s123456", email="jan@example.com")
    _login(c)
    c.post("/pand/mahoniestraat/huurders/grid", data={
        f"r_{rid}_naam": "Jan", f"r_{rid}_verwacht_bedrag": "600",
        f"r_{rid}_iban": "nl55 bunq 2000 0000 01", f"r_{rid}_geboorteplaats": "Rotterdam",
    }, follow_redirects=True)
    k = DbClient(config, _pand()).get_kamers()[0]
    assert k.verwacht_bedrag == Decimal("600.00")
    assert k.iban == "NL55BUNQ2000000001"
    assert k.geboorteplaats == "Rotterdam"  # contractveld nu ook in het grid
    assert k.studentnummer == "s123456" and k.email == "jan@example.com"  # niet meegestuurd = bewaard


def test_huurders_grid_toont_contractvelden_per_kolom(ctx):
    c, config = ctx
    rid = DbClient(config, _pand()).voeg_kamer_toe("Kamer 1", "Jan")
    _login(c)
    body = c.get("/pand/mahoniestraat/huurders/grid").get_data(as_text=True)
    assert f'id="k-{rid}"' in body and f'name="r_{rid}_studentnummer"' in body
    assert "Gegevens voor het contract" in body


def test_huurders_grid_naamwijziging_is_huurderwissel(ctx, monkeypatch):
    import webapp.app as appmodule
    verhuisd = []
    monkeypatch.setattr(appmodule.drive_sync, "verhuis_naar_oude_huurders", lambda cfg, p, n: verhuisd.append(n))
    monkeypatch.setattr(appmodule.drive_sync, "maak_huurder_map", lambda cfg, p, n: True)
    c, config = ctx
    rid = DbClient(config, _pand()).voeg_kamer_toe("Kamer 1", "Jan")
    _login(c)
    c.post("/pand/mahoniestraat/huurders/grid", data={f"r_{rid}_naam": "Piet", f"r_{rid}_verwacht_bedrag": "600"})
    db_client = DbClient(config, _pand())
    assert db_client.get_kamers()[0].naam == "Piet"
    assert verhuisd == ["Jan"]
    assert [v.naam for v in db_client.get_alle_vertrokken_huurders()] == ["Jan"]


def test_kamers_grid_toevoegen_hernoemen_aanbod_en_verwijderen(ctx, monkeypatch):
    import webapp.app as appmodule
    hernoemd = []
    monkeypatch.setattr(appmodule.kamer_hernoemen, "hernoem_kamer",
                        lambda cfg, slug, naam, oud, nieuw: hernoemd.append((oud, nieuw)))
    c, config = ctx
    client = DbClient(config, _pand())
    bewoond = client.voeg_kamer_toe("Kamer 1", "Jan")
    leeg = client.voeg_kamer_toe("Kamer 2")
    _login(c)
    body = c.get("/pand/mahoniestraat/kamers/grid").get_data(as_text=True)
    assert f'name="k_{bewoond}_status"' in body and "+ Kamer toevoegen" in body
    c.post("/pand/mahoniestraat/kamers/grid", data={
        "kolommen": f"{bewoond},{leeg},new0",
        f"k_{bewoond}_kamer": "Attic", f"k_{bewoond}_status": "optie", f"k_{bewoond}_kale": "600",
        f"k_{bewoond}_service": "125",
        f"k_{bewoond}_oppervlakte": "18 m²",
        f"k_{leeg}_kamer": "Kamer 2", f"k_{leeg}_verwijder": "on",
        "k_new0_kamer": "Kamer 3", "k_new0_status": "beschikbaar", "k_new0_studenten": "on",
    })
    kamers = {k.kamer: k for k in DbClient(config, _pand()).get_kamers()}
    assert set(kamers) == {"Attic", "Kamer 3"}  # lege kamer verwijderd
    assert hernoemd == [("Kamer 1", "Attic")]
    a = kamers["Attic"]
    assert a.naam == "Jan" and a.aanbod_optie and a.beschikbaar and a.advertentie_prijs == Decimal("725.00")
    assert a.kamer_kale_huurprijs == Decimal("600.00") and a.kamer_servicekosten == Decimal("125.00")
    assert a.vraag_totaal == Decimal("725.00") and a.vraag_borg == Decimal("1200.00")
    assert a.advertentie_borg == Decimal("1200.00")
    assert a.advertentie_oppervlakte == "18 m²"
    assert kamers["Kamer 3"].beschikbaar and kamers["Kamer 3"].studenten_verplicht


def test_kamerhuur_valt_terug_op_advertentie_en_huidige_huurder():
    from kamerverhuur_scanner.models import Tenant
    k = Tenant(row_index=1, naam="Jan", kamer="Attic", verwacht_bedrag=Decimal("900"),
               kale_huurprijs=Decimal("700"), servicekosten=Decimal("200"))
    assert (k.vraag_kale_huurprijs, k.vraag_totaal, k.vraag_borg) == (Decimal("700"), Decimal("900"), Decimal("1400"))
    from dataclasses import replace
    k = replace(k, advertentie_prijs=Decimal("950"))  # geadverteerde prijs wint van de huidige huurder
    assert (k.vraag_kale_huurprijs, k.vraag_totaal, k.vraag_borg) == (Decimal("750"), Decimal("950"), Decimal("1500"))
    k = replace(k, kamer_kale_huurprijs=Decimal("800"), kamer_servicekosten=Decimal("210"))  # invulbasis wint
    assert (k.vraag_totaal, k.vraag_borg) == (Decimal("1010"), Decimal("1600"))


def test_nieuw_contract_vult_kamerhuur_en_borg_voor(ctx):
    c, config = ctx
    client = DbClient(config, _pand())
    rid = client.voeg_kamer_toe("Attic")
    client.zet_kamer_huur(rid, Decimal("600"), Decimal("125"))
    _login(c)
    body = c.get("/pand/mahoniestraat/contracten/nieuw").get_data(as_text=True)
    assert 'data-kale="€600,00"' in body and 'data-service="€125,00"' in body
    assert 'data-totaal="€725,00"' in body and 'data-borg="€1.200,00"' in body


def test_concept_volgt_kamers_en_huurders_grid(ctx, monkeypatch):
    """Concept maken zet de kandidaat op de kamer; opslaan van Kamers (huur) of
    Huurders (begin huur) werkt het open concept direct bij."""
    import webapp.app as appmodule
    from webapp import contracts
    monkeypatch.setattr(appmodule.drive_sync, "maak_huurder_map", lambda *a, **k: None)
    c, config = ctx
    client = DbClient(config, _pand())
    rid = client.voeg_kamer_toe("Attic")
    client.zet_kamer_huur(rid, Decimal("600"), Decimal("125"))
    _login(c)
    c.post("/pand/mahoniestraat/contracten/nieuw", data={
        "kamer": "Attic", "huurder_naam": "Jan Jansen", "email": "jij@example.com",
        "ingangsdatum": "2027-02-01", "huurprijs": "1", "schrijf_terug_naar_sheet": "on",
    })
    kamer = DbClient(config, _pand()).get_kamers()[0]
    assert kamer.naam == "Jan Jansen" and kamer.contract_startdatum == "01-02-2027"
    assert kamer.verwacht_bedrag == Decimal("725.00") and kamer.borg_bedrag == Decimal("1200.00")
    (bestand,) = [b for b in contracts.list_contracten("mahoniestraat", config.state_dir)]

    c.post("/pand/mahoniestraat/kamers/grid", data={
        "kolommen": str(rid), f"k_{rid}_kamer": "Attic", f"k_{rid}_status": "verborgen",
        f"k_{rid}_kale": "650", f"k_{rid}_service": "125", f"k_{rid}_start": "01-03-2027", f"k_{rid}_eind": "",
    })
    meta = contracts.lees_metadata("mahoniestraat", bestand, config.state_dir)
    assert meta["kale_huurprijs"] == "€650,00" and meta["borg"] == "1.300,00" and meta["huurprijs"] == "775,00"
    assert meta["ingangsdatum_iso"] == "2027-03-01"
    kamer = DbClient(config, _pand()).get_kamers()[0]
    assert kamer.verwacht_bedrag == Decimal("775.00") and kamer.contract_startdatum == "01-03-2027"

    c.post("/pand/mahoniestraat/huurders/grid", data={
        f"r_{rid}_naam": "Jan Jansen", f"r_{rid}_contract_startdatum": "15-03-2027",
        f"r_{rid}_studentnummer": "123456",
    })
    meta = contracts.lees_metadata("mahoniestraat", bestand, config.state_dir)
    assert meta["ingangsdatum_iso"] == "2027-03-15" and meta["studentnummer"] == "123456"
