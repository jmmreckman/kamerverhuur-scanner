"""Tests voor kamerverhuur_scanner/kamer_hernoemen.py - een kamer overal tegelijk
hernoemen (databases, JSON-state, media, aliassen). Drive wordt niet geraakt
(geen rclone_remote)."""
import dataclasses
import json
import sqlite3
from decimal import Decimal

from kamerverhuur_scanner import kamer_hernoemen
from kamerverhuur_scanner.config import Config


def _config(tmp_path) -> Config:
    return Config(
        google_service_account_file="fake.json", properties_file="properties.json", bunq_conf_file="fake.conf",
        bunq_environment="PRODUCTION", bunq_api_key=None, users_file="users.json", flask_secret_key="test-secret",
        bedrag_tolerantie=Decimal("0.01"), vooruitbetaling_dagen=14, rclone_remote=None,
        state_dir=str(tmp_path),
    )


def _maak_db(pad, tabellen, extra=None):
    conn = sqlite3.connect(pad)
    for t in tabellen:
        conn.execute(f"CREATE TABLE {t} (id INTEGER PRIMARY KEY, pand_slug TEXT, kamer TEXT)")
        conn.execute(f"INSERT INTO {t} (pand_slug, kamer) VALUES ('mahoniestraat', 'BG straatkant')")
        conn.execute(f"INSERT INTO {t} (pand_slug, kamer) VALUES ('mahoniestraat', 'BG tuinkant')")
        # zelfde naam in een ander pand blijft ongemoeid
        conn.execute(f"INSERT INTO {t} (pand_slug, kamer) VALUES ('ander', 'BG straatkant')")
    if extra:
        extra(conn)
    conn.commit()
    conn.close()


def _kamers(pad, tabel):
    conn = sqlite3.connect(pad)
    try:
        return sorted(conn.execute(f"SELECT pand_slug, kamer FROM {tabel}").fetchall())
    finally:
        conn.close()


def _opzet(tmp_path):
    def _panden(conn):
        conn.execute("CREATE TABLE panden (slug TEXT, sleutels TEXT)")
        conn.execute(
            "INSERT INTO panden VALUES ('mahoniestraat', ?)",
            (json.dumps(["Nemef 1240 BG straatkant", "Nemef 1250 BG tuinkant"]),),
        )

    _maak_db(tmp_path / "steenhub.db", ["huurders", "historie", "aanmeldingen", "bezichtigingen", "vertrokken"], _panden)
    _maak_db(tmp_path / "communicatie.db", ["contacten", "klussen"])
    _maak_db(tmp_path / "verwarming.db", ["zone_config"])
    (tmp_path / "verzonden_mails_mahoniestraat.json").write_text(json.dumps({
        "BG straatkant|herinnering|2026-07": "x", "BG tuinkant|herinnering|2026-07": "y",
    }))
    (tmp_path / "afgehandelde_aanzeggingen_mahoniestraat.json").write_text(json.dumps({"BG straatkant|2026-07-31": "x"}))
    (tmp_path / "handmatig_betaald_mahoniestraat.json").write_text(json.dumps({"2026-11": {"BG straatkant": "TE_LAAT"}}))
    (tmp_path / "laatste_resultaat_mahoniestraat.json").write_text(json.dumps({
        "resultaten": [{"kamer": "BG straatkant"}, {"kamer": "BG tuinkant"}],
    }))
    dv = tmp_path / "documentverzoeken" / "mahoniestraat"
    dv.mkdir(parents=True)
    (dv / "bg-straatkant-a.json").write_text(json.dumps({"kamer": "BG straatkant", "sleutel": "bg-straatkant-a"}))
    foto = tmp_path / "media" / "mahoniestraat" / "aanbod" / "bg-straatkant"
    foto.mkdir(parents=True)
    (foto / "a.jpg").write_bytes(b"jpg")


def test_hernoem_kamer_overal(tmp_path):
    _opzet(tmp_path)
    config = _config(tmp_path)
    log = kamer_hernoemen.hernoem_kamer(config, "mahoniestraat", "Mahoniestraat 15", "BG straatkant", "Ground floor street side")
    assert log

    for t in ["huurders", "historie", "aanmeldingen", "bezichtigingen", "vertrokken"]:
        assert _kamers(tmp_path / "steenhub.db", t) == [
            ("ander", "BG straatkant"), ("mahoniestraat", "BG tuinkant"), ("mahoniestraat", "Ground floor street side"),
        ]
    assert ("mahoniestraat", "Ground floor street side") in _kamers(tmp_path / "communicatie.db", "klussen")
    assert ("mahoniestraat", "Ground floor street side") in _kamers(tmp_path / "verwarming.db", "zone_config")

    conn = sqlite3.connect(tmp_path / "steenhub.db")
    sleutels = json.loads(conn.execute("SELECT sleutels FROM panden").fetchone()[0])
    conn.close()
    assert sleutels == ["Nemef 1240 Ground floor street side", "Nemef 1250 BG tuinkant"]

    verzonden = json.loads((tmp_path / "verzonden_mails_mahoniestraat.json").read_text())
    assert set(verzonden) == {"Ground floor street side|herinnering|2026-07", "BG tuinkant|herinnering|2026-07"}
    assert json.loads((tmp_path / "afgehandelde_aanzeggingen_mahoniestraat.json").read_text()) == {
        "Ground floor street side|2026-07-31": "x"}
    assert json.loads((tmp_path / "handmatig_betaald_mahoniestraat.json").read_text()) == {
        "2026-11": {"Ground floor street side": "TE_LAAT"}}
    res = json.loads((tmp_path / "laatste_resultaat_mahoniestraat.json").read_text())["resultaten"]
    assert [r["kamer"] for r in res] == ["Ground floor street side", "BG tuinkant"]

    verzoek = json.loads((tmp_path / "documentverzoeken" / "mahoniestraat" / "bg-straatkant-a.json").read_text())
    assert verzoek == {"kamer": "Ground floor street side", "sleutel": "bg-straatkant-a"}

    media = tmp_path / "media" / "mahoniestraat" / "aanbod"
    assert not (media / "bg-straatkant").exists()
    assert (media / "ground-floor-street-side" / "a.jpg").read_bytes() == b"jpg"

    assert kamer_hernoemen.nieuwe_naam(str(tmp_path), "mahoniestraat", "bg  STRAATKANT") == "Ground floor street side"
    assert kamer_hernoemen.oude_namen(str(tmp_path), "mahoniestraat", "Ground floor street side") == ["BG straatkant"]
    assert kamer_hernoemen.nieuwe_naam(str(tmp_path), "ander", "BG straatkant") is None

    # Idempotent: nog een keer draaien wijzigt niets meer.
    assert kamer_hernoemen.hernoem_kamer(
        config, "mahoniestraat", "Mahoniestraat 15", "BG straatkant", "Ground floor street side") == []


def test_droog_wijzigt_niets(tmp_path):
    _opzet(tmp_path)
    log = kamer_hernoemen.hernoem_kamer(
        _config(tmp_path), "mahoniestraat", "Mahoniestraat 15", "BG straatkant", "Ground floor street side", droog=True,
    )
    assert any("huurders" in r for r in log)
    assert ("mahoniestraat", "BG straatkant") in _kamers(tmp_path / "steenhub.db", "huurders")
    assert (tmp_path / "media" / "mahoniestraat" / "aanbod" / "bg-straatkant").is_dir()
    assert kamer_hernoemen.laad_aliassen(str(tmp_path), "mahoniestraat") == {}


def test_alias_ketting_en_terug_hernoemen(tmp_path):
    sd = str(tmp_path)
    kamer_hernoemen._bewaar_alias(sd, "p", "a", "b")
    kamer_hernoemen._bewaar_alias(sd, "p", "b", "c")
    assert kamer_hernoemen.nieuwe_naam(sd, "p", "a") == "c"
    assert sorted(kamer_hernoemen.oude_namen(sd, "p", "c")) == ["a", "b"]
    # terug naar een vroegere naam: die is dan geen alias meer
    kamer_hernoemen._bewaar_alias(sd, "p", "c", "a")
    assert kamer_hernoemen.nieuwe_naam(sd, "p", "a") is None
    assert kamer_hernoemen.nieuwe_naam(sd, "p", "c") == "a"


def test_lege_of_gelijke_naam_doet_niets(tmp_path):
    config = dataclasses.replace(_config(tmp_path))
    assert kamer_hernoemen.hernoem_kamer(config, "p", "P", "x", "x") == []
    assert kamer_hernoemen.hernoem_kamer(config, "p", "P", "", "y") == []
