"""Telefoonmeldingen (Web Push) en de app-onderdelen van de site: manifest,
service worker, assetlinks, app-weergave en de pagina Telefoonmeldingen."""
import json
from decimal import Decimal
from types import SimpleNamespace

import pytest
from werkzeug.security import generate_password_hash

from kamerverhuur_scanner import push
from kamerverhuur_scanner.config import Config
from webapp.app import create_app

ABONNEMENT = {"endpoint": "https://push.example.com/abc", "keys": {"p256dh": "sleutel", "auth": "geheim"}}


def _users(tmp_path):
    h = generate_password_hash("geheim123")
    users = {
        "beheerder": {"wachtwoord_hash": h, "alle_panden": True, "panden": []},
        "mede": {"wachtwoord_hash": h, "alle_panden": False, "panden": ["mahoniestraat"],
                 "push_voorkeuren": {"aanmeldingen": False}},
        "bram": {"wachtwoord_hash": h, "alle_panden": False, "panden": ["mahoniestraat"], "volledige_toegang": False},
        "kijker": {"wachtwoord_hash": h, "alle_panden": True, "panden": [], "test_account": True},
    }
    pad = tmp_path / "users.json"
    pad.write_text(json.dumps(users))
    return pad


def test_abonneren_en_opzeggen(tmp_path):
    assert push.abonneer(str(tmp_path), "beheerder", ABONNEMENT, "Pixel") is True
    assert push.abonneer(str(tmp_path), "beheerder", {"endpoint": "http://onveilig"}) is False
    # hetzelfde toestel, andere gebruiker: neemt het over
    push.abonneer(str(tmp_path), "mede", ABONNEMENT, "Pixel")
    assert push.abonnementen_van(str(tmp_path), "beheerder") == []
    assert push.abonnementen_van(str(tmp_path), "mede")[0]["toestel"] == "Pixel"
    push.zeg_op(str(tmp_path), ABONNEMENT["endpoint"])
    assert push.abonnementen_van(str(tmp_path), "mede") == []


def test_publieke_sleutel_blijft_gelijk(tmp_path):
    a = push.publieke_sleutel(str(tmp_path))
    assert a == push.publieke_sleutel(str(tmp_path)) and len(a) == 87  # 65 bytes base64url


def test_meld_kiest_de_juiste_ontvangers_en_ruimt_verlopen_op(tmp_path, monkeypatch):
    users_file = _users(tmp_path)
    for naam in ("beheerder", "mede", "bram", "kijker"):
        push.abonneer(str(tmp_path), naam, {**ABONNEMENT, "endpoint": f"https://push.example.com/{naam}"})
    verstuurd = []

    def nep_verstuur(_state_dir, abonnement, bericht):
        verstuurd.append((abonnement["endpoint"].rsplit("/", 1)[1], bericht))
        return False if abonnement["endpoint"].endswith("mede") else True

    monkeypatch.setattr(push, "_verstuur", nep_verstuur)
    config = SimpleNamespace(users_file=str(users_file), state_dir=str(tmp_path))
    assert push.meld(config, "contracten", "Getekend", "Jan Jansen", "/x", pand_slug="mahoniestraat") == 1
    assert sorted(n for n, _ in verstuurd) == ["beheerder", "mede"]  # beperkt/testaccount niet
    assert verstuurd[0][1] == {"titel": "Getekend", "tekst": "Jan Jansen", "url": "/x"}
    assert push.abonnementen_van(str(tmp_path), "mede") == []  # 410 -> opgeruimd
    verstuurd.clear()
    push.abonneer(str(tmp_path), "mede", {**ABONNEMENT, "endpoint": "https://push.example.com/mede2"})
    push.meld(config, "aanmeldingen", "Nieuw", "", pand_slug="mahoniestraat")
    assert [n for n, _ in verstuurd] == ["beheerder"]  # mede heeft aanmeldingen uitgezet
    verstuurd.clear()
    push.meld(config, "afschrijvingen", "Let op", "", pand_slug="mahoniestraat", alleen_alle_panden=True)
    assert [n for n, _ in verstuurd] == ["beheerder"]


@pytest.fixture
def client(tmp_path):
    properties_file = tmp_path / "properties.json"
    properties_file.write_text(json.dumps([
        {"slug": "mahoniestraat", "naam": "Mahoniestraat 15", "google_sheet_id": "fake",
         "bunq_rekening_iban": "NL55BUNQ2000000001"},
    ]))
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    config = Config(
        google_service_account_file="fake.json", properties_file=str(properties_file),
        bunq_conf_file="fake.conf", bunq_environment="PRODUCTION", bunq_api_key=None,
        users_file=str(_users(tmp_path)), flask_secret_key="test-secret",
        bedrag_tolerantie=Decimal("0.01"), vooruitbetaling_dagen=14, state_dir=str(state_dir),
    )
    app = create_app(config)
    app.testing = True
    return app.test_client(), config


def _login(c, naam):
    c.post("/login", data={"username": naam, "password": "geheim123"})


def test_manifest_serviceworker_en_assetlinks(client):
    c, config = client
    m = c.get("/manifest.webmanifest")
    assert m.status_code == 200 and m.mimetype == "application/manifest+json"
    assert m.get_json()["start_url"] == "/?bron=app"
    sw = c.get("/sw.js")
    assert sw.status_code == 200 and sw.headers["Service-Worker-Allowed"] == "/" and b"showNotification" in sw.data
    assert c.get("/offline").status_code == 200
    assert c.get("/.well-known/assetlinks.json").get_json() == []
    app_map = __import__("pathlib").Path(config.state_dir) / "app"
    app_map.mkdir()
    (app_map / "fingerprint.txt").write_text("AA:BB\n")
    doel = c.get("/.well-known/assetlinks.json").get_json()[0]["target"]
    assert doel["package_name"] == "nl.steenhub.app" and doel["sha256_cert_fingerprints"] == ["AA:BB"]


def test_app_weergave_onthouden_en_onderbalk(client):
    c, _ = client
    _login(c, "beheerder")
    # De onderbalk staat er altijd (CSS toont hem alleen op de telefoon); de
    # app-modus zelf (body-class) wordt onthouden na ?bron=app.
    gewoon = c.get("/todo").get_data(as_text=True)
    assert 'class="app-balk"' in gewoon and 'rel="manifest"' in gewoon and ' in-app"' not in gewoon
    c.get("/todo?bron=app")
    daarna = c.get("/todo").get_data(as_text=True)
    assert ' in-app"' in daarna


def test_meldingenpagina_en_abonneren(client):
    c, config = client
    _login(c, "beheerder")
    assert c.get("/meldingen").status_code == 200
    c.post("/meldingen", data={"met_push": "1", "push_contracten": "on"})
    users = json.loads(open(config.users_file).read())
    assert users["beheerder"]["push_voorkeuren"]["contracten"] is True
    assert users["beheerder"]["push_voorkeuren"]["aanmeldingen"] is False
    assert c.post("/push/abonneer", json={"abonnement": ABONNEMENT, "toestel": "Pixel"}).get_json()["ok"]
    assert push.abonnementen_van(config.state_dir, "beheerder")[0]["toestel"] == "Pixel"
    c.post("/push/opzeggen", json={"endpoint": ABONNEMENT["endpoint"]})
    assert push.abonnementen_van(config.state_dir, "beheerder") == []


def test_beperkte_gebruiker_geen_meldingen_wel_app(client):
    c, _ = client
    _login(c, "bram")
    pagina = c.get("/meldingen")
    assert pagina.status_code == 200 and b"push_contracten" not in pagina.data  # alleen mail
    assert c.get("/app").status_code == 200
    assert c.get("/app/steenhub.apk").status_code == 404  # nog niet gebouwd
