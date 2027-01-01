"""Beperkte toegang (vinkje "Volledige toegang" uit, of een testaccount): alleen
de basis - pandkiezer met de eigen panden, per pand Kamers/Huurders/Winst (+ Mail huishouden/Sleutels)
(per gebruiker) en een tegel naar Kansen."""
import json
from decimal import Decimal

import pytest
from werkzeug.security import generate_password_hash

from kamerverhuur_scanner import aandacht
from kamerverhuur_scanner.config import Config
from webapp.app import create_app
from webapp.auth import User


class _FakeSheetClient:
    def __init__(self, _config, _pand):
        pass

    def get_kamers(self):
        return []

    def get_recent_vertrokken_huurders(self, *a, **k):
        return []

    def get_tenants(self):
        return []


@pytest.fixture
def opzet(tmp_path, monkeypatch):
    import webapp.app as appmodule
    monkeypatch.setattr(appmodule, "SheetClient", _FakeSheetClient)
    properties_file = tmp_path / "properties.json"
    properties_file.write_text(json.dumps([
        {"slug": "mahoniestraat", "naam": "Mahoniestraat 15", "google_sheet_id": "fake",
         "bunq_rekening_iban": "NL55BUNQ2000000001"},
        {"slug": "baumannlaan", "naam": "Burgemeester Baumannlaan 70b", "google_sheet_id": "fake2",
         "bunq_rekening_iban": "NL55BUNQ2000000002"},
    ]))
    users_file = tmp_path / "users.json"
    h = generate_password_hash("geheim123")
    users_file.write_text(json.dumps({
        "beheerder": {"wachtwoord_hash": h, "alle_panden": True, "panden": []},
        "bram": {"wachtwoord_hash": h, "alle_panden": False, "panden": ["mahoniestraat"],
                 "volledige_toegang": False},
        "kijker": {"wachtwoord_hash": h, "alle_panden": True, "panden": [], "test_account": True},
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
    return app.test_client(), config


def _login(client, username):
    client.post("/login", data={"username": username, "password": "geheim123"})


def test_user_beperkt_negeert_alle_panden():
    assert User("x", alle_panden=True, test_account=True).heeft_toegang("mahoniestraat") is False
    assert User("x", alle_panden=True, panden=["a"], volledige_toegang=False).heeft_toegang("a") is True
    assert User("x", alle_panden=True).heeft_toegang("mahoniestraat") is True
    assert not User("x", alle_panden=True, volledige_toegang=False).mag_gebruikers_beheren()


def test_beperkte_gebruiker_ziet_alleen_de_basis(opzet):
    client, _config = opzet
    _login(client, "bram")
    start = client.get("/").get_data(as_text=True)
    assert "Mahoniestraat 15" in start and "Baumannlaan" not in start
    assert "kansen.steenhub.nl" in start and "Huuroverzicht" not in start
    dash = client.get("/pand/mahoniestraat/").get_data(as_text=True)
    assert "<h2>Winst</h2>" in dash and "Betalingen" not in dash
    huurders = client.get("/pand/mahoniestraat/huurders").get_data(as_text=True)
    assert "Mail huishouden" in huurders and "Sleutels" in huurders and "Opzegging" not in huurders
    assert client.get("/pand/mahoniestraat/kamers").status_code == 200
    assert client.get("/pand/mahoniestraat/huurders").status_code == 200
    assert client.get("/pand/mahoniestraat/huurders/mailen").status_code == 200
    assert client.get("/pand/mahoniestraat/sleutels").status_code == 200
    for verboden in ("/pand/mahoniestraat/betalingen", "/pand/mahoniestraat/contracten", "/winst-overzicht",
                     "/beheer/gebruikers", "/kamernet"):
        resp = client.get(verboden)
        assert resp.status_code == 302 and resp.headers["Location"].endswith("/"), verboden
    assert client.get("/pand/baumannlaan/").status_code == 403
    assert client.get("/aanbod").status_code == 200  # openbare pagina blijft bereikbaar


def test_testaccount_is_beperkt_en_heeft_geen_todo(opzet):
    client, config = opzet
    _login(client, "kijker")
    start = client.get("/").get_data(as_text=True)
    assert "kansen.steenhub.nl" in start and "Mahoniestraat 15" not in start
    assert client.get("/pand/mahoniestraat/").status_code == 403
    assert 'class="nav-todo' not in start
    assert client.get("/todo").status_code == 302
    client.post("/todo/nieuw", data={"tekst": "Woning bekijken", "pand_slug": ""})
    assert aandacht.laad(config.state_dir)["taken"] == []


def test_todo_is_per_gebruiker(opzet):
    client, config = opzet
    _login(client, "beheerder")
    client.post("/todo/nieuw", data={"tekst": "Geheime taak", "pand_slug": "mahoniestraat"})
    tid = aandacht.laad(config.state_dir)["taken"][0]["id"]
    # oude taak zonder eigenaar: alleen voor de beheerder met volledige toegang
    aandacht.voeg_taak_toe(config.state_dir, "Oude taak", "")
    assert "Oude taak" in client.get("/todo").get_data(as_text=True)
    client.get("/logout")
    _login(client, "bram")
    assert client.get("/todo").status_code == 302
    assert client.post(f"/todo/{tid}/klaar").status_code == 302
    assert aandacht.is_open(aandacht.haal_taak(config.state_dir, tid))


def test_beperkte_gebruiker_wordt_gelogd_maar_kan_logboek_niet_lezen(opzet):
    from kamerverhuur_scanner import state
    client, config = opzet
    _login(client, "bram")
    client.get("/pand/mahoniestraat/kamers")
    assert any(r["gebruiker"] == "bram" for r in state.laad_testaccount_logboek(config.state_dir))
    resp = client.get("/winst-overzicht/test-logboek")
    assert resp.status_code == 302 and resp.headers["Location"].endswith("/")
    client.get("/logout")
    _login(client, "beheerder")
    client.get("/pand/mahoniestraat/kamers")
    assert all(r["gebruiker"] != "beheerder" for r in state.laad_testaccount_logboek(config.state_dir))


def test_dashboardtegels_in_eigen_volgorde(opzet):
    client, _config = opzet
    _login(client, "beheerder")
    body = client.get("/pand/mahoniestraat/").get_data(as_text=True)
    assert body.index('data-sleutel="betalingen"') < body.index('data-sleutel="verwarming"')
    assert client.post("/tegel-volgorde", json={"volgorde": ["verwarming", "onzin", "kamers"]}).status_code == 200
    body = client.get("/pand/mahoniestraat/").get_data(as_text=True)
    assert body.index('data-sleutel="verwarming"') < body.index('data-sleutel="kamers"') \
        < body.index('data-sleutel="betalingen"') < body.index('data-sleutel="aanmeldingen"')
    assert "onzin" not in body
    client.get("/logout")
    _login(client, "bram")
    assert client.post("/tegel-volgorde", json={"volgorde": ["winst", "kamers"]}).status_code == 200
    body = client.get("/pand/mahoniestraat/").get_data(as_text=True)
    assert body.index('data-sleutel="winst"') < body.index('data-sleutel="kamers"') < body.index('data-sleutel="huurders"')
