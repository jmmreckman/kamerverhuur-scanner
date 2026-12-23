import json
from pathlib import Path

import pytest

from kamerverhuur_scanner import state, weer
from tests.test_dashboard import app_client  # noqa: F401 - fixture


@pytest.fixture
def twee_panden(app_client):  # noqa: F811
    client, config = app_client
    Path(config.properties_file).write_text(json.dumps([
        {"slug": "mahoniestraat", "naam": "Mahoniestraat 15", "google_sheet_id": "fake",
         "bunq_rekening_iban": "NL55BUNQ2000000001"},
        {"slug": "dordtselaan", "naam": "Dordtselaan 12", "google_sheet_id": "fake",
         "bunq_rekening_iban": "NL55BUNQ2000000001"},
    ]))
    return client, config


@pytest.fixture(autouse=True)
def leeg_weer(monkeypatch):
    monkeypatch.setattr(weer, "_cache", {"weer": None, "tot": 0.0})
    monkeypatch.setattr(weer, "_haal_op", lambda: (_ for _ in ()).throw(OSError("geen netwerk")))


def test_opmaak_kiezen_staat_in_menu_niet_op_pagina(twee_panden):
    client, _ = twee_panden
    html = client.get("/").get_data(as_text=True)
    assert 'class="nav-opmaak"' in html
    assert "opmaak-kiezer" not in html
    assert "opmaak-natuur" not in html
    assert 'value="basis" class="actief"' in html


def test_opmaak_natuur_geldt_voor_hele_site(twee_panden):
    client, config = twee_panden
    resp = client.post("/opmaak", data={"opmaak": "natuur", "terug": "/todo"})
    assert resp.status_code == 302 and resp.headers["Location"].endswith("/todo")
    assert state.laad_opmaak("beheerder", config.state_dir) == "natuur"
    start = client.get("/").get_data(as_text=True)
    assert "opmaak-natuur" in start and "natuur-achtergrond" in start and "Rotterdam" in start
    todo = client.get("/todo").get_data(as_text=True)
    assert "opmaak-natuur" in todo and "natuur-achtergrond" in todo
    assert 'value="natuur" class="actief"' in todo
    client.post("/opmaak", data={"opmaak": "basis"})
    assert "opmaak-natuur" not in client.get("/todo").get_data(as_text=True)


def test_terug_alleen_naar_eigen_site(twee_panden):
    client, _ = twee_panden
    resp = client.post("/opmaak", data={"opmaak": "natuur", "terug": "//kwaad.example.com/"})
    assert resp.headers["Location"].endswith("/")
    assert "kwaad" not in resp.headers["Location"]


def test_onbekende_opmaak_genegeerd(twee_panden):
    client, config = twee_panden
    client.post("/opmaak", data={"opmaak": "<script>"})
    assert state.laad_opmaak("beheerder", config.state_dir) == "basis"


def test_natuur_toont_bewaard_weer_en_nacht(twee_panden, monkeypatch):
    client, _ = twee_panden
    client.post("/opmaak", data={"opmaak": "natuur"})
    monkeypatch.setattr(weer, "_cache", {"weer": {"temp": 3, "dag": False, "omschrijving": "heldere nacht"}, "tot": 9e12})
    html = client.get("/").get_data(as_text=True)
    assert "natuur-nacht" in html and "nacht-staand-1.webp" in html
    assert "3°" in html and "heldere nacht" in html
    assert '<meta name="theme-color" content="#0b1220">' in html


def test_basis_houdt_paarse_balk(twee_panden):
    client, _ = twee_panden
    assert '<meta name="theme-color" content="#4f46e5">' in client.get("/").get_data(as_text=True)


def test_fotos_lang_in_cache(twee_panden):
    client, _ = twee_panden
    resp = client.get("/static/opmaak/meer-staand-1.webp")
    assert resp.status_code == 200
    assert "immutable" in resp.headers["Cache-Control"]
    assert resp.mimetype == "image/webp"


def test_weer_endpoint(twee_panden, monkeypatch):
    client, _ = twee_panden
    assert client.get("/opmaak/weer").get_json() == {}
    monkeypatch.setattr(weer, "_cache", {"weer": None, "tot": 0.0})
    monkeypatch.setattr(weer, "_haal_op", lambda: {"temp": 8, "dag": True, "omschrijving": "bewolkt"})
    assert client.get("/opmaak/weer").get_json() == {"temp": 8, "dag": True, "omschrijving": "bewolkt"}


def test_weer_cache_en_fout(monkeypatch):
    aanroepen = []

    def haal():
        aanroepen.append(1)
        if len(aanroepen) > 1:
            raise OSError("weg")
        return {"temp": 5, "dag": True, "omschrijving": "zonnig"}

    monkeypatch.setattr(weer, "_haal_op", haal)
    assert weer.huidig(nu=1000)["temp"] == 5
    assert weer.huidig(nu=1000 + 60)["temp"] == 5 and len(aanroepen) == 1
    # Na 15 minuten opnieuw; bij een fout blijft het oude weer staan.
    assert weer.huidig(nu=1000 + weer.GELDIG + 1)["temp"] == 5 and len(aanroepen) == 2


def test_omschrijving():
    assert weer.omschrijving(0, True) == "zonnig"
    assert weer.omschrijving(0, False) == "heldere nacht"
    assert weer.omschrijving(61, True) == "regen"
    assert weer.omschrijving(999, True) == ""
