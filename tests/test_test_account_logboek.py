"""Tests voor het activiteits-logboek van testaccounts: elke pagina die een
testaccount opent wordt geteld, en alleen de hoofdgebruiker (jmmreckman) ziet de
knop (op Gebruikers) + pagina met dat logboek."""
import json
from decimal import Decimal

import pytest
from werkzeug.security import generate_password_hash

from kamerverhuur_scanner import state
from kamerverhuur_scanner.config import Config
from webapp.app import create_app


class _FakeSheetClient:
    def __init__(self, _config, _pand):
        pass

    def get_kamers(self):
        return []


@pytest.fixture
def opzet(tmp_path, monkeypatch):
    import webapp.app as appmodule
    monkeypatch.setattr(appmodule, "SheetClient", _FakeSheetClient)

    properties_file = tmp_path / "properties.json"
    properties_file.write_text(json.dumps([
        {"slug": "mahoniestraat", "naam": "Mahoniestraat 15", "google_sheet_id": "fake",
         "bunq_rekening_iban": "NL55BUNQ2000000001"},
    ]))
    users_file = tmp_path / "users.json"
    users_file.write_text(json.dumps({
        "jmmreckman": {"wachtwoord_hash": generate_password_hash("geheim123"), "alle_panden": True, "panden": []},
        "bram": {"wachtwoord_hash": generate_password_hash("geheim123"), "alle_panden": True, "panden": []},
        "kijker": {"wachtwoord_hash": generate_password_hash("geheim123"), "alle_panden": True, "panden": ["mahoniestraat"],
                   "test_account": True},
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
    return client.post("/login", data={"username": username, "password": "geheim123"}, follow_redirects=False)


def test_paginaweergave_van_testaccount_wordt_gelogd(opzet):
    client, config = opzet
    _login(client, "kijker")
    client.get("/winst-overzicht")
    client.get("/pand/mahoniestraat/")
    regels = state.laad_testaccount_logboek(config.state_dir)
    assert len(regels) >= 2
    assert all(r["gebruiker"] == "kijker" for r in regels)
    paden = {r["pad"] for r in regels}
    assert "/winst-overzicht" in paden
    assert "/pand/mahoniestraat/" in paden


def test_activiteit_van_gewone_gebruiker_wordt_niet_gelogd(opzet):
    client, config = opzet
    _login(client, "bram")
    client.get("/winst-overzicht")
    client.get("/pand/mahoniestraat/")
    assert state.laad_testaccount_logboek(config.state_dir) == []


def test_alleen_hoofdgebruiker_ziet_de_knop(opzet):
    client, _config = opzet
    _login(client, "jmmreckman")
    assert "/winst-overzicht/test-logboek" in client.get("/beheer/gebruikers").get_data(as_text=True)


def test_gewone_gebruiker_ziet_de_knop_niet(opzet):
    client, _config = opzet
    _login(client, "bram")
    assert "/winst-overzicht/test-logboek" not in client.get("/beheer/gebruikers").get_data(as_text=True)


def test_logboekpagina_is_verboden_voor_niet_hoofdgebruiker(opzet):
    client, _config = opzet
    _login(client, "bram")
    assert client.get("/winst-overzicht/test-logboek").status_code == 403


def test_hoofdgebruiker_ziet_activiteit_van_testaccount(opzet):
    client, _config = opzet
    _login(client, "kijker")
    andere_plek = {"REMOTE_ADDR": "10.0.0.9"}  # niet het IP van de hoofdgebruiker
    client.get("/winst-overzicht", environ_base=andere_plek)
    client.get("/pand/mahoniestraat/", environ_base=andere_plek)
    client.get("/logout")
    _login(client, "jmmreckman")

    body = client.get("/winst-overzicht/test-logboek").get_data(as_text=True)
    assert "kijker" in body
    assert "/pand/mahoniestraat/" in body  # laat zien wélke pagina's zijn bekeken
    assert "Actieve tijd" in body


def test_bezoek_vanaf_eigen_ip_telt_niet_mee(opzet):
    client, config = opzet
    _login(client, "jmmreckman")
    client.get("/winst-overzicht", environ_base={"REMOTE_ADDR": "10.0.0.1"})
    assert "10.0.0.1" in state.laad_eigen_ips(config.state_dir)
    client.get("/logout")
    # Testen als kijker vanaf hetzelfde IP (ook van vóór deze regel) telt niet mee.
    _login(client, "kijker")
    client.get("/pand/mahoniestraat/", environ_base={"REMOTE_ADDR": "10.0.0.1"})
    client.get("/winst-overzicht", environ_base={"REMOTE_ADDR": "10.0.0.2"})
    client.get("/logout")
    _login(client, "jmmreckman")
    body = client.get("/winst-overzicht/test-logboek", environ_base={"REMOTE_ADDR": "10.0.0.1"}).get_data(as_text=True)
    assert "10.0.0.2" in body and "10.0.0.1" not in body
