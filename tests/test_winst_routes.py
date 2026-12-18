"""Tests voor de winstberekeningspagina (per pand), de gecombineerde
"totale winst alle panden"-pagina, en de dashboard-/pandkiezertegel."""
import json
from datetime import date
from decimal import Decimal

import pytest
from werkzeug.security import generate_password_hash

from kamerverhuur_scanner import state
from kamerverhuur_scanner.config import Config
from kamerverhuur_scanner.models import Payment, Tenant
from webapp.app import create_app


class FakeSheetClient:
    kamers = [Tenant(row_index=2, naam="Jan", kamer="1", verwacht_bedrag=Decimal("650.00"))]

    def __init__(self, _config, _pand):
        pass

    def get_kamers(self):
        return FakeSheetClient.kamers


class FakeBunqClient:
    def __init__(self, _config):
        pass

    def get_incoming_payments(self, pand, since):
        return []

    def get_outgoing_payments(self, pand, since):
        return [
            Payment(bedrag=Decimal("100.00"), valuta="EUR", tegenpartij_naam="Energieleverancier",
                    tegenpartij_iban="NL91ABNA0417164300", omschrijving="Energie", datum=date(2026, 4, 3)),
            Payment(bedrag=Decimal("100.00"), valuta="EUR", tegenpartij_naam="Energieleverancier",
                    tegenpartij_iban="NL91ABNA0417164300", omschrijving="Energie", datum=date(2026, 5, 3)),
            Payment(bedrag=Decimal("100.00"), valuta="EUR", tegenpartij_naam="Energieleverancier",
                    tegenpartij_iban="NL91ABNA0417164300", omschrijving="Energie", datum=date(2026, 6, 3)),
        ]


@pytest.fixture
def opzet(tmp_path, monkeypatch):
    import webapp.app as appmodule
    import kamerverhuur_scanner.runner as runner_module
    monkeypatch.setattr(appmodule, "SheetClient", FakeSheetClient)
    monkeypatch.setattr(runner_module, "BunqClient", FakeBunqClient)
    FakeSheetClient.kamers = [Tenant(row_index=2, naam="Jan", kamer="1", verwacht_bedrag=Decimal("650.00"))]

    properties_file = tmp_path / "properties.json"
    properties_file.write_text(json.dumps([
        {"slug": "mahoniestraat", "naam": "Mahoniestraat 15", "google_sheet_id": "fake",
         "bunq_rekening_iban": "NL55BUNQ2000000001", "onderhoud_reserve_per_maand": "60.00"},
        {"slug": "baumannlaan", "naam": "Burgemeester Baumannlaan 70b", "google_sheet_id": "fake2",
         "bunq_rekening_iban": "NL12BUNQ2012345678"},
    ]))
    users_file = tmp_path / "users.json"
    users_file.write_text(json.dumps({
        "beheerder": {"wachtwoord_hash": generate_password_hash("geheim123"), "alle_panden": True, "panden": []},
        "bram": {
            "wachtwoord_hash": generate_password_hash("geheim123"), "alle_panden": False,
            "panden": ["mahoniestraat"],
        },
    }))
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    config = Config(
        google_service_account_file="fake.json", properties_file=str(properties_file),
        bunq_conf_file="fake.conf", bunq_environment="PRODUCTION", bunq_api_key=None,
        users_file=str(users_file), flask_secret_key="test-secret",
        bedrag_tolerantie=Decimal("0.01"), vooruitbetaling_dagen=14, state_dir=str(state_dir),
    )
    app = create_app(config)
    app.testing = True
    client = app.test_client()
    client.post("/login", data={"username": "beheerder", "password": "geheim123"})
    return client, config


def test_winstberekening_toont_inkomsten_lasten_en_winst(opzet):
    client, _config = opzet
    resp = client.get("/pand/mahoniestraat/winst")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "Energieleverancier" in body
    # 650 inkomsten - 100 (last) - 75 (belasting) - 60 (onderhoud) = 415 winst
    assert "415,00" in body
    assert "60,00" in body  # onderhoudsreserve
    assert "75,00" in body  # belasting


def test_winstberekening_legt_snapshot_vast(opzet):
    client, config = opzet
    assert state.laad_winst_geschiedenis("mahoniestraat", config.state_dir) == []
    client.get("/pand/mahoniestraat/winst")
    geschiedenis = state.laad_winst_geschiedenis("mahoniestraat", config.state_dir)
    assert len(geschiedenis) == 1


def test_dashboard_heeft_geen_winsttegel_meer(opzet):
    # Op verzoek weggehaald van het pand-dashboard; winst staat nog in het menu.
    client, _config = opzet
    client.get("/pand/mahoniestraat/winst")  # legt een snapshot vast
    body = client.get("/pand/mahoniestraat/").get_data(as_text=True)
    assert 'stat-label">winstberekening' not in body


def test_winst_overzicht_combineert_meerdere_panden(opzet):
    client, config = opzet
    state.voeg_winst_snapshot_toe("mahoniestraat", Decimal("1000.00"), config.state_dir)
    state.voeg_winst_snapshot_toe("baumannlaan", Decimal("500.00"), config.state_dir)

    resp = client.get("/winst-overzicht")
    assert resp.status_code == 200


def test_winst_overzicht_toont_optelsom_per_pand(opzet):
    client, config = opzet
    # bram heeft ook toegang tot mahoniestraat -> 2 beheerders, dus 1000/2 = 500 "jouw deel"
    state.voeg_winst_snapshot_toe("mahoniestraat", Decimal("1000.00"), config.state_dir)
    state.voeg_winst_snapshot_toe("baumannlaan", Decimal("500.00"), config.state_dir)

    resp = client.get("/winst-overzicht")
    body = resp.get_data(as_text=True)
    assert "Mahoniestraat 15" in body
    assert "Burgemeester Baumannlaan 70b" in body
    assert "1.000,00" in body  # laatste winst mahoniestraat
    assert body.count("500,00") >= 2  # jouw deel mahoniestraat (verdeeld) + laatste winst baumannlaan
    assert "1.000,00" in body  # totaal: 500 (mahoniestraat verdeeld) + 500 (baumannlaan) = 1000


def test_winst_overzicht_pand_zonder_snapshot_toont_streepje(opzet):
    client, config = opzet
    state.voeg_winst_snapshot_toe("mahoniestraat", Decimal("1000.00"), config.state_dir)
    # baumannlaan heeft bewust geen snapshot

    resp = client.get("/winst-overzicht")
    body = resp.get_data(as_text=True)
    assert "nog geen winst-datapunt" in body.lower()


def test_pandkiezer_toont_totaal_overzicht_knop(opzet):
    client, _config = opzet
    resp = client.get("/")
    body = resp.get_data(as_text=True)
    # sinds 4d69a7f geen aparte landingsknop meer: het Huuroverzicht-menu wijst naar het totaaloverzicht
    assert "/winst-overzicht" in body


def test_totaal_overzicht_toont_totale_winst_alle_panden(opzet):
    client, config = opzet
    # baumannlaan heeft in deze fixture maar 1 beheerder ("beheerder" zelf,
    # via alle_panden) - bram heeft alleen toegang tot mahoniestraat.
    state.voeg_winst_snapshot_toe("baumannlaan", Decimal("500.00"), config.state_dir)

    resp = client.get("/winst-overzicht")
    body = resp.get_data(as_text=True)
    assert "totale winst alle panden" in body.lower()
    assert "500,00" in body


def test_totaal_overzicht_verdeelt_winst_bij_meerdere_beheerders(opzet):
    client, config = opzet
    state.voeg_winst_snapshot_toe("mahoniestraat", Decimal("1000.00"), config.state_dir)
    # bram heeft ook toegang tot mahoniestraat, dus de winst van dat pand
    # moet hier door 2 gedeeld worden (500,00) - baumannlaan blijft onverdeeld.
    state.voeg_winst_snapshot_toe("baumannlaan", Decimal("500.00"), config.state_dir)

    resp = client.get("/winst-overzicht")
    body = resp.get_data(as_text=True)
    assert "1.000,00" in body  # 500 (mahoniestraat, verdeeld) + 500 (baumannlaan, onverdeeld)


def test_testaccount_telt_niet_mee_als_beheerder_in_winstverdeling(opzet):
    from werkzeug.security import generate_password_hash

    client, config = opzet
    # Een testaccount met toegang tot alle panden toevoegen mag de winstverdeling
    # niet veranderen: mahoniestraat blijft door 2 (beheerder + bram), niet 3.
    users = json.loads(open(config.users_file).read())
    users["kijker"] = {
        "wachtwoord_hash": generate_password_hash("geheim123"),
        "alle_panden": True, "panden": [], "test_account": True,
    }
    open(config.users_file, "w").write(json.dumps(users))

    state.voeg_winst_snapshot_toe("mahoniestraat", Decimal("1000.00"), config.state_dir)
    state.voeg_winst_snapshot_toe("baumannlaan", Decimal("500.00"), config.state_dir)

    resp = client.get("/winst-overzicht")
    body = resp.get_data(as_text=True)
    assert "1.000,00" in body  # 500 (mahoniestraat / 2 beheerders) + 500 (baumannlaan)
    assert "333,33" not in body  # niet door 3 gedeeld


def test_totaal_overzicht_telt_betalingen_deze_maand_uit_cache(opzet):
    from kamerverhuur_scanner.models import Status, TenantResult

    client, config = opzet
    # Twee panden met elk een gecachete controle: mahoniestraat 1 betaald van 2,
    # baumannlaan 1 betaald van 1 -> samen 2/3 betaald, ontvangen 1200 van 1950.
    state.save("mahoniestraat", [
        TenantResult(tenant=Tenant(row_index=2, naam="A", kamer="1", verwacht_bedrag=Decimal("650.00")),
                     ontvangen_bedrag=Decimal("650.00"), status=Status.BETAALD),
        TenantResult(tenant=Tenant(row_index=3, naam="B", kamer="2", verwacht_bedrag=Decimal("650.00")),
                     ontvangen_bedrag=Decimal("0.00"), status=Status.NIET_ONTVANGEN),
    ], 0, config.state_dir)
    state.save("baumannlaan", [
        TenantResult(tenant=Tenant(row_index=2, naam="C", kamer="1", verwacht_bedrag=Decimal("650.00")),
                     ontvangen_bedrag=Decimal("550.00"), status=Status.BETAALD),
    ], 0, config.state_dir)

    resp = client.get("/winst-overzicht")
    body = resp.get_data(as_text=True)
    assert "2/3" in body  # betalingen binnen deze maand
    assert "1.200,00" in body  # totaal ontvangen (650 + 550)
    assert "1.950,00" in body  # totaal verwacht (3 x 650)


def test_totaal_overzicht_toont_komende_maand_uitsplitsing_per_pand(opzet, monkeypatch):
    from kamerverhuur_scanner.models import Status, TenantResult
    import webapp.app as appmodule

    client, _config = opzet

    def _fake_run_check(config, pand, dry_run, vandaag):
        if pand.slug == "mahoniestraat":
            results = [
                TenantResult(tenant=Tenant(row_index=2, naam="A", kamer="1", verwacht_bedrag=Decimal("650.00")),
                             ontvangen_bedrag=Decimal("650.00"), status=Status.BETAALD),
                TenantResult(tenant=Tenant(row_index=3, naam="B", kamer="2", verwacht_bedrag=Decimal("650.00")),
                             ontvangen_bedrag=Decimal("0.00"), status=Status.NIET_ONTVANGEN),
            ]
        else:  # baumannlaan: niemand vooruitbetaald -> mag niet in de uitsplitsing komen
            results = [
                TenantResult(tenant=Tenant(row_index=2, naam="C", kamer="1", verwacht_bedrag=Decimal("650.00")),
                             ontvangen_bedrag=Decimal("0.00"), status=Status.NIET_ONTVANGEN),
            ]
        return [], results, []

    monkeypatch.setattr(appmodule, "run_check", _fake_run_check)

    # Vóór verversen: de komende maand is nog niet opgehaald (snelle laadpagina)
    resp = client.get("/winst-overzicht")
    assert "Nog niet opgehaald" in resp.get_data(as_text=True)

    # Ververs-knop haalt live op en cachet het resultaat
    client.post("/winst-overzicht/ververs-komende-maand")

    resp = client.get("/winst-overzicht")
    body = resp.get_data(as_text=True)
    # 1 van 3 vooruitbetaald voor komende maand, uitgesplitst per pand
    assert "1/3" in body  # totaal vooruitbetaald komende maand
    # de uitsplitsing per pand toont alleen panden die bijdragen (mahoniestraat 1/2)
    uitsplitsing = body.split('<ul class="komend-per-pand">')[1].split("</ul>")[0]
    assert "Mahoniestraat 15" in uitsplitsing
    assert "1/2" in uitsplitsing
    assert "Burgemeester Baumannlaan 70b" not in uitsplitsing  # draagt niets bij


# --- Negeerlijst ---


def test_winstpagina_toont_kruisje_per_last(opzet):
    client, _config = opzet
    resp = client.get("/pand/mahoniestraat/winst")
    body = resp.get_data(as_text=True)
    assert 'action="/pand/mahoniestraat/winst/negeer"' in body
    assert 'value="nl91abna0417164300"' in body


def test_last_negeren_verdwijnt_van_winstpagina(opzet):
    client, _config = opzet
    resp = client.post(
        "/pand/mahoniestraat/winst/negeer",
        data={"sleutel": "nl91abna0417164300", "omschrijving": "Energieleverancier"},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "telt niet meer mee" in body.lower()
    # 'Energieleverancier' staat nog wel in de flash-melding, maar niet meer
    # in de lastentabel zelf (dat zou 2 losse plekken opleveren).
    assert body.count("Energieleverancier") == 1


def test_genegeerde_last_staat_op_negeerlijst(opzet):
    client, config = opzet
    state.negeer_last("mahoniestraat", "nl91abna0417164300", "Energieleverancier", config.state_dir)

    resp = client.get("/pand/mahoniestraat/winst/negeerlijst")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "Energieleverancier" in body


def test_negeerlijst_zonder_items_toont_nette_melding(opzet):
    client, _config = opzet
    resp = client.get("/pand/mahoniestraat/winst/negeerlijst")
    assert "nog niets genegeerd" in resp.get_data(as_text=True).lower()


def test_negeerlijst_herstellen_laat_last_weer_meetellen(opzet):
    client, config = opzet
    state.negeer_last("mahoniestraat", "nl91abna0417164300", "Energieleverancier", config.state_dir)

    resp = client.post(
        "/pand/mahoniestraat/winst/negeerlijst/herstel",
        data={"sleutel": "nl91abna0417164300"},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert "weer teruggezet" in resp.get_data(as_text=True).lower()
    assert state.laad_genegeerde_lasten("mahoniestraat", config.state_dir) == {}

    # en de last verschijnt weer op de winstpagina
    body = client.get("/pand/mahoniestraat/winst").get_data(as_text=True)
    assert "Energieleverancier" in body


# --- Huurinkomsten-specificatie ---


def test_winstberekening_toont_huurinkomsten_specificatie_per_kamer(opzet):
    client, _config = opzet
    resp = client.get("/pand/mahoniestraat/winst")
    body = resp.get_data(as_text=True)
    assert "Huurinkomsten" in body
    assert "<td>1</td>" in body
    assert "<td>Jan</td>" in body


def test_winstberekening_gebruikt_nominale_huur_niet_werkelijk_ontvangen_bedrag(opzet):
    client, _config = opzet
    # Henk betaalde deze maand een ingelopen achterstand mee - dat mag de
    # winstberekening niet vertekenen: alleen de nominale huur telt.
    FakeSheetClient.kamers = [Tenant(
        row_index=2, naam="Henk", kamer="1", verwacht_bedrag=Decimal("650.00"),
        contract_startdatum="05-07-2026", borg_bedrag=Decimal("500.00"),
    )]

    resp = client.get("/pand/mahoniestraat/winst")
    body = resp.get_data(as_text=True)
    assert "Henk" in body
    # 650 nominale huur, geen spoor van een hoger, werkelijk ontvangen bedrag
    assert "650,00" in body
    assert "1.150,00" not in body
    assert "1.000,00" not in body


def _schrijf_geschiedenis(config, punten):
    state.bewaar_winst_geschiedenis(
        "mahoniestraat", [{"datum": d, "winst": w} for d, w in punten], config.state_dir,
    )


def test_winstpagina_heeft_knop_meetpunten_aanpassen(opzet):
    client, _config = opzet
    body = client.get("/pand/mahoniestraat/winst").get_data(as_text=True)
    assert "/pand/mahoniestraat/winst/meetpunten" in body


def test_meetpunten_tabel_markeert_uitschieter(opzet):
    client, config = opzet
    _schrijf_geschiedenis(config, [
        ("2026-11-01", "2000.00"), ("2026-11-08", "2010.00"), ("2026-11-15", "4800.00"),
        ("2026-11-22", "1990.00"), ("2026-11-29", "2005.00"),
    ])
    body = client.get("/pand/mahoniestraat/winst/meetpunten").get_data(as_text=True)
    assert "4.800,00" in body and "15-11-2026" in body
    # alleen de uitschieter is gemarkeerd (de legenda bovenaan telt 1x mee)
    assert body.count("Afwijkend</span>") == 2


def test_meetpunten_aanpassen_en_verwijderen(opzet):
    client, config = opzet
    _schrijf_geschiedenis(config, [("2026-11-01", "2000.00"), ("2026-11-08", "4800.00"), ("2026-11-15", "2010.00")])
    # tabel is nieuwste-eerst: index 0 = 15-11, 1 = 08-11, 2 = 01-11
    resp = client.post("/pand/mahoniestraat/winst/meetpunten", data={
        "aantal": "3",
        "datum_0": "2026-11-15", "winst_0": "2.010,00",
        "datum_1": "2026-11-08", "winst_1": "4.800,00", "verwijder_1": "on",
        "datum_2": "2026-11-01", "winst_2": "1.999,50",
    })
    assert resp.status_code == 302
    assert state.laad_winst_geschiedenis("mahoniestraat", config.state_dir) == [
        {"datum": "2026-11-01", "winst": "1999.50"}, {"datum": "2026-11-15", "winst": "2010.00"},
    ]


def test_meetpunten_ongeldig_of_leeg_bedrag_slaat_niets_op(opzet):
    client, config = opzet
    _schrijf_geschiedenis(config, [("2026-11-01", "2000.00"), ("2026-11-08", "2100.00")])
    client.post("/pand/mahoniestraat/winst/meetpunten", data={
        "aantal": "2", "datum_0": "2026-11-08", "winst_0": "",
        "datum_1": "2026-11-01", "winst_1": "abc",
    })
    assert len(state.laad_winst_geschiedenis("mahoniestraat", config.state_dir)) == 2


def test_winst_overzicht_nu_bijwerken_legt_voor_alle_panden_een_punt_vast(opzet):
    client, config = opzet
    assert "/winst-overzicht/winst-bijwerken" in client.get("/winst-overzicht").get_data(as_text=True)
    resp = client.post("/winst-overzicht/winst-bijwerken")
    assert resp.status_code == 302
    for slug in ("mahoniestraat", "baumannlaan"):
        assert len(state.laad_winst_geschiedenis(slug, config.state_dir)) == 1


def test_signalen_staan_als_oranje_stip_op_de_tegels(opzet):
    client, config = opzet
    # betaalachterstand in de opgeslagen betaalcontrole van Mahoniestraat
    state._bestandsnaam("mahoniestraat", config.state_dir).write_text(json.dumps({
        "resultaten": [{"kamer": "Ground floor street side", "naam": "Jan Jansen", "status": "Nog niet ontvangen",
                        "verwacht_bedrag": "650.00", "ontvangen_bedrag": "0"},
                       {"kamer": "Attic", "naam": "Anna", "status": "Betaald",
                        "verwacht_bedrag": "600.00", "ontvangen_bedrag": "600.00"}],
    }))
    body = client.get("/").get_data(as_text=True)
    assert "Wat vraagt aandacht" not in body
    assert "tegel-warn" in body and "1 achterstand" in body
    assert client.get("/aandacht").status_code == 404
    dash = client.get("/pand/mahoniestraat/").get_data(as_text=True)
    assert "1/2 ontvangen" in dash and "tegel-warn" in dash


def test_todo_toevoegen_en_afvinken_op_startpagina_niet_meer_zichtbaar(opzet):
    from kamerverhuur_scanner import aandacht
    client, config = opzet
    client.post("/todo/nieuw", data={"tekst": "Rookmelders vervangen", "pand_slug": "mahoniestraat"})
    assert "Rookmelders vervangen" in client.get("/todo").get_data(as_text=True)
    assert "Rookmelders vervangen" not in client.get("/").get_data(as_text=True)
    taak_id = aandacht.laad(config.state_dir)["taken"][0]["id"]
    client.post(f"/todo/{taak_id}/klaar", headers={"X-Requested-With": "fetch"})
    assert "Afgerond (1)" in client.get("/todo").get_data(as_text=True)


def test_todo_weergaven_slepen_en_bewerken(opzet):
    from kamerverhuur_scanner import aandacht
    client, config = opzet
    client.post("/todo/nieuw", data={"tekst": "Ramen wassen", "pand_slug": "mahoniestraat"})
    client.post("/todo/nieuw", data={"tekst": "Belasting aangifte", "pand_slug": ""})
    eerste, tweede = [t["id"] for t in aandacht.laad(config.state_dir)["taken"]]
    body = client.get("/todo").get_data(as_text=True)
    assert body.index("Belasting aangifte") < body.index("Ramen wassen")
    assert client.post(f"/todo/{tweede}/verplaats", json={"voor": eerste}).status_code == 200
    assert [t["id"] for t in aandacht.laad(config.state_dir)["taken"]] == [tweede, eerste]
    resp = client.get("/todo?weergave=pand")
    assert "todo_weergave=pand" in resp.headers.get("Set-Cookie", "")
    pand_body = resp.get_data(as_text=True)
    assert 'data-pand="baumannlaan"' in pand_body and "Algemeen" in pand_body
    client.post(f"/todo/{eerste}/verplaats", json={"pand_slug": "baumannlaan"})
    assert aandacht.haal_taak(config.state_dir, eerste)["pand_slug"] == "baumannlaan"
    client.post(f"/todo/{eerste}/wijzig", data={"tekst": "Ramen zemen", "pand_slug": "mahoniestraat"})
    t = aandacht.haal_taak(config.state_dir, eerste)
    assert t["tekst"] == "Ramen zemen" and t["pand_slug"] == "mahoniestraat"
    client.post(f"/todo/{eerste}/verwijder")
    assert aandacht.haal_taak(config.state_dir, eerste) is None


def test_todo_blokken_slepen_en_afgerond_leegmaken(opzet):
    from kamerverhuur_scanner import aandacht
    client, config = opzet
    client.post("/todo/nieuw", data={"tekst": "Ooit eens", "pand_slug": "", "wanneer": "ooit"})
    tid = aandacht.laad(config.state_dir)["taken"][0]["id"]
    body = client.get("/todo?weergave=prioriteit").get_data(as_text=True)
    assert 'data-wanneer="binnenkort"' in body and body.index("Ooit eens") > body.index('data-wanneer="ooit"')
    client.post(f"/todo/{tid}/verplaats", json={"wanneer": "vandaag"})
    assert aandacht.haal_taak(config.state_dir, tid)["wanneer"] == "vandaag"
    client.post(f"/todo/{tid}/klaar", headers={"X-Requested-With": "fetch"})
    assert "Leegmaken" in client.get("/todo").get_data(as_text=True)
    client.post("/todo/afgerond/leegmaken")
    assert aandacht.haal_taak(config.state_dir, tid) is None


def test_kamernet_pagina_filter_keuze_en_koppeling(opzet):
    from kamerverhuur_scanner import kamernet_db
    client, config = opzet
    conn = kamernet_db.verbind(config.state_dir)
    kamernet_db.bewaar_advertentie(conn, {"RoomAdvertID": 7, "Street": "Menkemaborgstraat", "HouseNumber": "6",
                                          "PriceRental": 898, "Surface": 14, "RoomAdvertStatusTypeID": 4})
    kamernet_db.bewaar_reactie(conn, 7, {"conversationID": 11, "participantFirstName": "Sander",
                                         "message": "Hoi<br/><b>Leeftijd:</b> 20 y.o <br/><b>Beroeps:</b> Student"})
    conn.commit()
    conn.close()
    body = client.get("/kamernet").get_data(as_text=True)
    assert "Sander" in body and "Menkemaborgstraat 6" in body and "/kamernet" in body
    assert "Sander" not in client.get("/kamernet?min_leeftijd=30").get_data(as_text=True).split("Reacties", 1)[1]
    resp = client.post("/kamernet/keuze", data={"reactie": ["11"], "keuze": "uitnodigen", "terug": "/kamernet?keuze=nieuw"})
    assert resp.status_code == 302 and resp.headers["Location"].endswith("/kamernet?keuze=nieuw")
    client.post("/kamernet/koppel/7", data={"koppeling": "mahoniestraat|1"})
    client.post("/kamernet/ververs")
    conn = kamernet_db.verbind(config.state_dir)
    assert conn.execute("SELECT keuze FROM reactie").fetchone()[0] == "uitnodigen"
    assert tuple(conn.execute("SELECT pand_slug, kamer FROM advertentie").fetchone()) == ("mahoniestraat", "1")
    from pathlib import Path
    assert (Path(config.state_dir) / "kamernet" / "ververs").exists()


def test_kamernet_alleen_voor_volledige_toegang(opzet):
    client, _config = opzet
    client.get("/logout")
    client.post("/login", data={"username": "bram", "password": "geheim123"})
    assert client.get("/kamernet").status_code == 403


def test_aanbod_pagina_automatische_kamernet_reactie_aan_en_uit(opzet):
    from kamerverhuur_scanner import kamernet_db
    client, config = opzet
    url = "/pand/mahoniestraat/kamers/1/aanbod"
    assert "Kamernet: automatische eerste reactie" in client.get(url).get_data(as_text=True)
    post = "/pand/mahoniestraat/kamers/1/kamernet-reactie"
    # aan zonder tekst kan niet
    client.post(post, data={"actie": "aan", "tekst": ""})
    conn = kamernet_db.verbind(config.state_dir)
    assert not (kamernet_db.laad_auto_reactie(conn, "mahoniestraat", "1") or {}).get("actief")
    conn.close()
    resp = client.post(post, data={"actie": "aan", "tekst": "Hi {voornaam}", "geslacht": "Vrouw",
                                   "max_leeftijd": "25", "student": "ja", "uiterlijke_ingang": "2027-02-01"})
    assert resp.status_code == 302
    conn = kamernet_db.verbind(config.state_dir)
    cfg = kamernet_db.laad_auto_reactie(conn, "mahoniestraat", "1")
    conn.close()
    assert (cfg["actief"], cfg["tekst"], cfg["geslacht"], cfg["max_leeftijd"], cfg["student"], cfg["uiterlijke_ingang"]) == \
        (1, "Hi {voornaam}", "Vrouw", 25, "ja", "2027-02-01")
    assert "AAN sinds" in client.get(url).get_data(as_text=True)
    client.post(post, data={"actie": "uit", "tekst": "Hi {voornaam}"})
    conn = kamernet_db.verbind(config.state_dir)
    assert kamernet_db.laad_auto_reactie(conn, "mahoniestraat", "1")["actief"] == 0
    conn.close()
