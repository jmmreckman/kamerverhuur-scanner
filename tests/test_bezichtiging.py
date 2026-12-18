"""Integratietests voor het inplannen van een bezichtiging vanuit het
aanmeldingenoverzicht: aanmelders selecteren, een tijdvak invullen, het
voorstel controleren en bevestigen (bevestigingsmail per aanmelder + één
overzichtsmail naar alle beheerders)."""
import io

import pytest

from tests.test_aanbod_routes import VOLLEDIG_FORMULIER, _bouw_app_client, _fake_sheet_singleton
from webapp.bezichtiging import (
    bel_nummer, bereken_planning, bouw_bevestigingsmail, bouw_bewoners_inlichten_mail,
    bouw_herinneringsmail, parse_aanmelder, serialiseer_aanmelder, vind_dubbele_emails,
)
from kamerverhuur_scanner.models import Pand
from datetime import date, time


@pytest.fixture
def app_client(tmp_path, monkeypatch):
    return _bouw_app_client(tmp_path, monkeypatch)


@pytest.fixture
def verstuurde_mails(monkeypatch):
    verstuurd = []

    def _fake_verstuur_email(config, aan, onderwerp, tekst, bcc=None, **kwargs):
        verstuurd.append({
            "aan": aan, "onderwerp": onderwerp, "tekst": tekst, "bcc": bcc, "html": kwargs.get("html"),
        })

    import webapp.app as appmodule
    monkeypatch.setattr(appmodule, "verstuur_email", _fake_verstuur_email)
    return verstuurd


def _dien_aanmelding_in(client, naam="Jane Doe", email="jane@example.com", viewing="in_person"):
    data = dict(VOLLEDIG_FORMULIER)
    data["full_name"] = naam
    data["email"] = email
    data["viewing_preference"] = viewing
    if viewing == "video_call":
        data["video_call_number"] = "+31699999999"
    data["study_proof"] = (io.BytesIO(b"fake-pdf-bytes"), "enrollment.pdf")
    client.post("/aanbod/mahoniestraat/1/apply", data=data, content_type="multipart/form-data")


def _login(client):
    client.post("/login", data={"username": "beheerder", "password": "geheim123"})


# --- Losse functies ---


def test_serialiseer_en_parse_aanmelder_round_trip():
    ruw = serialiseer_aanmelder("1", "Jane Doe", "jane@example.com", "+31612345678", "In person", "")
    aanmelder = parse_aanmelder(ruw)
    assert aanmelder == {
        "kamer": "1", "naam": "Jane Doe", "email": "jane@example.com", "telefoon": "+31612345678",
        "bezichtiging": "In person", "videobel_nummer": "",
    }


def test_bel_nummer_video_call_gebruikt_videobelnummer():
    aanmelder = {"telefoon": "+31611111111", "bezichtiging": "Video call", "videobel_nummer": "+31622222222"}
    assert bel_nummer(aanmelder) == "+31622222222"


def test_bel_nummer_in_person_gebruikt_gewone_telefoon():
    aanmelder = {"telefoon": "+31611111111", "bezichtiging": "In person", "videobel_nummer": ""}
    assert bel_nummer(aanmelder) == "+31611111111"


def test_bereken_planning_plant_achter_elkaar():
    aanmelders = [{"naam": "A"}, {"naam": "B"}, {"naam": "C"}]
    afspraken = bereken_planning(aanmelders, time(14, 0), 15)
    assert [(a["tijd_start"], a["tijd_eind"]) for a in afspraken] == [
        ("14:00", "14:15"), ("14:15", "14:30"), ("14:30", "14:45"),
    ]


def test_vind_dubbele_emails_binnen_hetzelfde_voorstel():
    afspraken = [{"email": "jane@example.com"}, {"email": "Jane@Example.com"}, {"email": "john@example.com"}]
    assert vind_dubbele_emails(afspraken, set()) == {"jane@example.com"}


def test_vind_dubbele_emails_al_eerder_uitgenodigd():
    afspraken = [{"email": "jane@example.com"}]
    assert vind_dubbele_emails(afspraken, {"Jane@Example.com"}) == {"jane@example.com"}


def test_vind_dubbele_emails_zonder_overlap_geeft_lege_set():
    afspraken = [{"email": "jane@example.com"}, {"email": "john@example.com"}]
    assert vind_dubbele_emails(afspraken, {"someone-else@example.com"}) == set()


def test_vind_dubbele_emails_negeert_lege_adressen():
    afspraken = [{"email": ""}, {"email": ""}]
    assert vind_dubbele_emails(afspraken, set()) == set()


def _mini_pand():
    return Pand(
        slug="x", naam="Teststraat 1", google_sheet_id="x",
        google_sheet_worksheet="Huurders", history_worksheet="Historie",
        bunq_rekening_iban="NL00TEST0000000000",
    )


def _mini_afspraak():
    return {
        "kamer": "1", "naam": "Jane", "email": "j@x.nl", "telefoon": "0612345678",
        "bezichtiging": "In person", "videobel_nummer": "", "tijd_start": "14:00", "tijd_eind": "14:15",
    }


def test_bevestigingsmail_zonder_urls_blijft_platte_tekst():
    mail = bouw_bevestigingsmail(_mini_pand(), _mini_afspraak(), date(2026, 8, 1))
    assert mail["html"] is None
    assert "Teststraat 1" in mail["tekst"]
    assert "14:00 - 14:15" in mail["tekst"]


def test_bevestigingsmail_met_urls_heeft_groene_en_rode_knop():
    mail = bouw_bevestigingsmail(
        _mini_pand(), _mini_afspraak(), date(2026, 8, 1),
        "https://steenhub.nl/ja", "https://steenhub.nl/nee",
    )
    # HTML-variant met beide knoppen/links
    assert mail["html"]
    assert "https://steenhub.nl/ja" in mail["html"] and "https://steenhub.nl/nee" in mail["html"]
    assert "confirm" in mail["html"].lower() and "no longer interested" in mail["html"].lower()
    # groen (#1a9850) en rood (#d73027) in de knoppen
    assert "#1a9850" in mail["html"] and "#d73027" in mail["html"]
    # platte-tekst terugval heeft dezelfde twee links
    assert "https://steenhub.nl/ja" in mail["tekst"] and "https://steenhub.nl/nee" in mail["tekst"]


def _mini_rijke_afspraak():
    # Zoals SheetClient.get_bezichtigingen_rijk() ze teruggeeft (let op: "manier"
    # i.p.v. "bezichtiging", en bel_nummer is al voorberekend).
    return {
        "kamer": "1", "naam": "Jane", "email": "j@x.nl", "manier": "In person",
        "bel_nummer": "0612345678", "tijd_start": "14:00", "tijd_eind": "14:15",
    }


def test_herinneringsmail_met_afzeg_url_heeft_alleen_rode_knop():
    mail = bouw_herinneringsmail(
        _mini_pand(), _mini_rijke_afspraak(), date(2026, 8, 1), "https://steenhub.nl/nee"
    )
    assert mail["html"]
    assert "https://steenhub.nl/nee" in mail["html"] and "https://steenhub.nl/nee" in mail["tekst"]
    assert "#d73027" in mail["html"]       # rode afzeg-knop aanwezig
    assert "#1a9850" not in mail["html"]   # bewust GEEN groene bevestig-knop (niet dubbel vragen)
    assert "reminder" in mail["onderwerp"].lower()
    assert "14:00 - 14:15" in mail["tekst"]
    assert "cancel" in mail["html"].lower()


def test_herinneringsmail_zonder_token_blijft_platte_tekst():
    mail = bouw_herinneringsmail(_mini_pand(), _mini_rijke_afspraak(), date(2026, 8, 1))
    assert mail["html"] is None
    assert "reply to this email" in mail["tekst"].lower()


def test_bewoners_inlichten_mail_een_vertrekker_met_datum_toekomst():
    mail = bouw_bewoners_inlichten_mail(
        date(2099, 1, 9), "13:30", "14:30", 3, [{"naam": "Rafael", "vertrekdatum": "31-12-2026"}]
    )
    assert mail["onderwerp"] == "Heads-up: viewings in the house on 09-01-2099"
    assert "Rafael will be moving out (as of 31-12-2026)" in mail["tekst"]
    assert "on 09-01-2099 we have 3 viewings for their room, between 13:30 and 14:30" in mail["tekst"]
    assert "Rafael's room" in mail["tekst"]
    assert "today" not in mail["tekst"]  # toekomst -> datum, geen "today"
    # geen kamernummer/beschikbaarheid in de tekst
    assert "available" not in mail["tekst"].lower() and "room 1" not in mail["tekst"].lower()


def test_bewoners_inlichten_mail_vandaag_en_een_viewing():
    mail = bouw_bewoners_inlichten_mail(
        date.today(), "09:00", "09:15", 1, [{"naam": "Jan Jansen", "vertrekdatum": None}]
    )
    assert mail["onderwerp"].endswith("today")
    assert "Jan Jansen will be moving out, so today we have 1 viewing for their room" in mail["tekst"]


def test_bewoners_inlichten_mail_meerdere_kamers():
    mail = bouw_bewoners_inlichten_mail(
        date.today(), "10:00", "11:00", 2,
        [{"naam": "Rafael", "vertrekdatum": None}, {"naam": "Lisa", "vertrekdatum": "01-02-2027"}],
    )
    assert "Rafael and Lisa (as of 01-02-2027) will be moving out" in mail["tekst"]
    assert "for their rooms" in mail["tekst"]
    assert "Rafael's and Lisa's rooms" in mail["tekst"]


def test_bewoners_inlichten_mail_zonder_naam_valt_terug():
    mail = bouw_bewoners_inlichten_mail(date.today(), "09:00", "09:30", 1, [])
    assert "one of the rooms" in mail["tekst"]
    assert "the room in question" in mail["tekst"]


# --- Routes ---


def test_bezichtiging_formulier_zonder_selectie_geeft_melding(app_client):
    _login(app_client)
    resp = app_client.post(
        "/pand/mahoniestraat/aanmeldingen/bezichtiging", data={}, follow_redirects=True,
    )
    assert resp.status_code == 200
    assert "selecteer minstens 1" in resp.get_data(as_text=True).lower()


def test_aanmeldingen_overzicht_heeft_checkboxen_voor_bezichtiging(app_client):
    _login(app_client)
    _dien_aanmelding_in(app_client)
    resp = app_client.get("/pand/mahoniestraat/aanmeldingen")
    body = resp.get_data(as_text=True)
    assert 'name="aanmelders"' in body
    assert "1|Jane Doe|jane@example.com|+31612345678|In person|" in body
    assert "Plan bezichtiging in" in body


def test_volledige_bezichtigingsflow_stuurt_bevestiging_en_overzicht(app_client, verstuurde_mails):
    _login(app_client)
    _dien_aanmelding_in(app_client, naam="Jane Doe", email="jane@example.com", viewing="in_person")
    _dien_aanmelding_in(app_client, naam="John Smith", email="john@example.com", viewing="video_call")
    verstuurde_mails.clear()  # de meldingsmails van de twee aanmeldingen zelf zijn hier niet relevant

    aanmelder_1 = serialiseer_aanmelder("1", "Jane Doe", "jane@example.com", "+31612345678", "In person", "")
    aanmelder_2 = serialiseer_aanmelder(
        "1", "John Smith", "john@example.com", "+31612345678", "Video call", "+31699999999"
    )

    voorstel = app_client.post(
        "/pand/mahoniestraat/aanmeldingen/bezichtiging/voorstel",
        data={
            "aanmelders": [aanmelder_1, aanmelder_2],
            "datum": "2026-08-01", "tijd_vanaf": "14:00", "tijd_tot": "15:00", "duur_minuten": "15",
        },
    )
    assert voorstel.status_code == 200
    body = voorstel.get_data(as_text=True)
    assert "14:00 - 14:15" in body
    assert "14:15 - 14:30" in body
    assert "Jane Doe" in body and "John Smith" in body
    assert "+31699999999" in body  # video-bel-nummer van John, niet zijn gewone telefoon

    bevestig = app_client.post(
        "/pand/mahoniestraat/aanmeldingen/bezichtiging/bevestigen",
        data={
            "datum": "2026-08-01",
            "afspraken": [
                "1|Jane Doe|jane@example.com|+31612345678|In person||14:00|14:15",
                "1|John Smith|john@example.com|+31612345678|Video call|+31699999999|14:15|14:30",
            ],
        },
        follow_redirects=True,
    )
    assert bevestig.status_code == 200
    assert "2 van 2" in bevestig.get_data(as_text=True)

    # 2 individuele bevestigingsmails + 1 overzichtsmail naar de beheerders
    assert len(verstuurde_mails) == 3
    aan_adressen = [m["aan"] for m in verstuurde_mails]
    assert "jane@example.com" in aan_adressen
    assert "john@example.com" in aan_adressen

    jane_mail = next(m for m in verstuurde_mails if m["aan"] == "jane@example.com")
    assert jane_mail["bcc"] == ["beheerder@example.com"]  # niet naar alle beheerders
    assert "14:00 - 14:15" in jane_mail["tekst"]
    assert "Mahoniestraat 15" in jane_mail["tekst"]

    john_mail = next(m for m in verstuurde_mails if m["aan"] == "john@example.com")
    assert "video call" in john_mail["tekst"].lower()
    assert "+31699999999" in john_mail["tekst"]

    overzicht_mail = next(m for m in verstuurde_mails if m["aan"] not in ("jane@example.com", "john@example.com"))
    assert "joost@example.com" in overzicht_mail["aan"]
    assert "bram@example.com" in overzicht_mail["aan"]
    assert "Jane Doe" in overzicht_mail["tekst"]
    assert "John Smith" in overzicht_mail["tekst"]
    assert overzicht_mail["bcc"] == []


def test_bezichtiging_voorstel_waarschuwt_bij_zelfde_email_in_1_voorstel(app_client):
    _login(app_client)
    # dezelfde persoon vulde het aanmeldformulier twee keer in - twee losse
    # aanmelder-regels, maar hetzelfde e-mailadres
    aanmelder_1 = serialiseer_aanmelder("1", "Jane Doe", "jane@example.com", "+31612345678", "In person", "")
    aanmelder_2 = serialiseer_aanmelder("1", "Jane Doe", "jane@example.com", "+31612345678", "In person", "")

    resp = app_client.post(
        "/pand/mahoniestraat/aanmeldingen/bezichtiging/voorstel",
        data={
            "aanmelders": [aanmelder_1, aanmelder_2],
            "datum": "2026-08-01", "tijd_vanaf": "14:00", "tijd_tot": "15:00", "duur_minuten": "15",
        },
    )
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "dubbel uitgenodigd" in body.lower()
    assert "jane@example.com" in body


def test_bezichtiging_voorstel_waarschuwt_bij_al_eerder_uitgenodigd(app_client, verstuurde_mails):
    _login(app_client)
    aanmelder_1 = serialiseer_aanmelder("1", "Jane Doe", "jane@example.com", "+31612345678", "In person", "")
    app_client.post(
        "/pand/mahoniestraat/aanmeldingen/bezichtiging/voorstel",
        data={
            "aanmelders": [aanmelder_1],
            "datum": "2026-08-01", "tijd_vanaf": "14:00", "tijd_tot": "15:00", "duur_minuten": "15",
        },
    )
    app_client.post(
        "/pand/mahoniestraat/aanmeldingen/bezichtiging/bevestigen",
        data={"datum": "2026-08-01", "afspraken": ["1|Jane Doe|jane@example.com|+31612345678|In person||14:00|14:15"]},
    )

    # Jane vulde het formulier nogmaals in (2e aanmelding), en wordt nu voor
    # een ANDER tijdslot voorgesteld - de beheerder moet hiervoor gewaarschuwd worden
    aanmelder_2 = serialiseer_aanmelder("1", "Jane Doe", "jane@example.com", "+31612345678", "In person", "")
    resp = app_client.post(
        "/pand/mahoniestraat/aanmeldingen/bezichtiging/voorstel",
        data={
            "aanmelders": [aanmelder_2],
            "datum": "2026-08-02", "tijd_vanaf": "10:00", "tijd_tot": "11:00", "duur_minuten": "15",
        },
    )
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "dubbel uitgenodigd" in body.lower()
    assert "jane@example.com" in body


def test_bezichtiging_voorstel_zonder_duplicaten_toont_geen_waarschuwing(app_client):
    _login(app_client)
    aanmelder_1 = serialiseer_aanmelder("1", "Jane Doe", "jane@example.com", "+31612345678", "In person", "")
    aanmelder_2 = serialiseer_aanmelder("1", "John Smith", "john@example.com", "+31612345678", "In person", "")
    resp = app_client.post(
        "/pand/mahoniestraat/aanmeldingen/bezichtiging/voorstel",
        data={
            "aanmelders": [aanmelder_1, aanmelder_2],
            "datum": "2026-08-01", "tijd_vanaf": "14:00", "tijd_tot": "15:00", "duur_minuten": "15",
        },
    )
    assert resp.status_code == 200
    assert "dubbel uitgenodigd" not in resp.get_data(as_text=True).lower()


def test_bezichtiging_voorstel_met_ongeldige_tijden_toont_foutmelding(app_client):
    _login(app_client)
    _dien_aanmelding_in(app_client)
    aanmelder_1 = serialiseer_aanmelder("1", "Jane Doe", "jane@example.com", "+31612345678", "In person", "")
    resp = app_client.post(
        "/pand/mahoniestraat/aanmeldingen/bezichtiging/voorstel",
        data={
            "aanmelders": [aanmelder_1],
            "datum": "2026-08-01", "tijd_vanaf": "15:00", "tijd_tot": "14:00", "duur_minuten": "15",
        },
    )
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "eindtijd moet na de begintijd" in body.lower()
    assert 'value="' + aanmelder_1 + '"' in body  # selectie blijft behouden


def test_bezichtiging_voorstel_zonder_eindtijd_werkt(app_client):
    # Eindtijd is optioneel: begintijd + duur per ronde volstaat.
    _login(app_client)
    _dien_aanmelding_in(app_client)
    a1 = serialiseer_aanmelder("1", "Jane Doe", "jane@example.com", "+31612345678", "In person", "")
    a2 = serialiseer_aanmelder("1", "John Smith", "john@example.com", "+31611111111", "In person", "")
    resp = app_client.post(
        "/pand/mahoniestraat/aanmeldingen/bezichtiging/voorstel",
        data={"aanmelders": [a1, a2], "datum": "2026-08-01", "tijd_vanaf": "14:00", "duur_minuten": "15"},
    )
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "14:00 - 14:15" in body and "14:15 - 14:30" in body
    assert "eindtijd" not in body.lower()


def test_afgezegde_valt_uit_beheerders_overzichtsmail(app_client, verstuurde_mails):
    _login(app_client)
    _dien_aanmelding_in(app_client, naam="Jane Doe", email="jane@example.com")
    _dien_aanmelding_in(app_client, naam="John Smith", email="john@example.com")
    # Twee ingepland op dezelfde dag.
    _bevestig(app_client, "2026-08-01", [
        "1|Jane Doe|jane@example.com|+31612345678|In person||14:00|14:15",
        "1|John Smith|john@example.com|+31611111111|In person||14:15|14:30",
    ])
    tok = _tokens_van()
    # John zegt af (rode knop).
    app_client.get(f"/pand/mahoniestraat/bezichtiging/{tok['John Smith']}/afzeggen")

    # Nu iemand toevoegen aan dezelfde dag -> de beheerders-overzichtsmail wordt opnieuw opgebouwd.
    verstuurde_mails.clear()
    _bevestig(app_client, "2026-08-01", ["1|New Guy|newguy@example.com|+31622222222|In person||14:30|14:45"])

    overzicht = next(m for m in verstuurde_mails
                     if m["aan"] not in ("newguy@example.com",) and "joost@example.com" in m["aan"])
    assert "Jane Doe" in overzicht["tekst"]     # komt nog
    assert "New Guy" in overzicht["tekst"]      # net toegevoegd
    assert "John Smith" not in overzicht["tekst"]  # afgezegd -> niet meer als 'komt kijken'


def test_bezichtiging_bevestigen_zonder_afspraken_redirect(app_client):
    _login(app_client)
    resp = app_client.post(
        "/pand/mahoniestraat/aanmeldingen/bezichtiging/bevestigen",
        data={"datum": "2026-08-01"},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert "geen bezichtigingen" in resp.get_data(as_text=True).lower()


def test_bezichtiging_mislukte_mail_telt_mee_in_de_melding(app_client, monkeypatch):
    import webapp.app as appmodule
    from kamerverhuur_scanner.mailer import MailError

    def _falende_mailer(config, aan, onderwerp, tekst, bcc=None, **kwargs):
        if aan == "jane@example.com":
            raise MailError("SMTP tijdelijk niet bereikbaar")

    monkeypatch.setattr(appmodule, "verstuur_email", _falende_mailer)
    _login(app_client)
    resp = app_client.post(
        "/pand/mahoniestraat/aanmeldingen/bezichtiging/bevestigen",
        data={
            "datum": "2026-08-01",
            "afspraken": ["1|Jane Doe|jane@example.com|+31612345678|In person||14:00|14:15"],
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "0 van 1" in body
    assert "mislukt voor" in body.lower()
    assert "jane doe" in body.lower()


# --- Bezichtigers toevoegen aan een bestaande lijst ---


def _bevestig(client, datum, afspraken):
    return client.post(
        "/pand/mahoniestraat/aanmeldingen/bezichtiging/bevestigen",
        data={"datum": datum, "afspraken": afspraken},
    )


def test_toevoegen_zonder_bestaande_lijst_geeft_melding(app_client):
    _login(app_client)
    _dien_aanmelding_in(app_client)
    aanmelder_1 = serialiseer_aanmelder("1", "Jane Doe", "jane@example.com", "+31612345678", "In person", "")
    resp = app_client.post(
        "/pand/mahoniestraat/aanmeldingen/bezichtiging/toevoegen",
        data={"aanmelders": [aanmelder_1]}, follow_redirects=True,
    )
    assert resp.status_code == 200
    assert "nog geen eerdere bezichtigingslijst" in resp.get_data(as_text=True).lower()


def test_toevoegen_met_1_bestaande_lijst_gaat_direct_door_en_sluit_aan(app_client):
    _login(app_client)
    _dien_aanmelding_in(app_client, naam="Jane Doe", email="jane@example.com")
    _bevestig(app_client, "2026-08-01", ["1|Jane Doe|jane@example.com|+31612345678|In person||14:00|14:15"])

    aanmelder_2 = serialiseer_aanmelder("1", "New Guy", "newguy@example.com", "+31611111111", "In person", "")
    resp = app_client.post(
        "/pand/mahoniestraat/aanmeldingen/bezichtiging/toevoegen",
        data={"aanmelders": [aanmelder_2]},
    )
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "wordt toegevoegd aan de bestaande lijst van 2026-08-01" in body.lower()
    assert 'name="tijd_vanaf" value="14:15"' in body  # sluit aan op het bestaande laatste tijdslot
    assert 'name="duur_minuten" value="15"' in body  # duur afgeleid van de laatste bestaande afspraak
    assert 'value="2026-08-01"' in body


def test_toevoegen_met_meerdere_lijsten_toont_kiezer(app_client):
    _login(app_client)
    _dien_aanmelding_in(app_client, naam="Jane Doe", email="jane@example.com")
    _bevestig(app_client, "2026-08-01", ["1|Jane Doe|jane@example.com|+31612345678|In person||14:00|14:15"])
    _bevestig(app_client, "2026-08-05", ["1|Jane Doe|jane@example.com|+31612345678|In person||10:00|10:15"])

    aanmelder_2 = serialiseer_aanmelder("1", "New Guy", "newguy@example.com", "+31611111111", "In person", "")
    resp = app_client.post(
        "/pand/mahoniestraat/aanmeldingen/bezichtiging/toevoegen",
        data={"aanmelders": [aanmelder_2]},
    )
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "2026-08-01" in body and "2026-08-05" in body
    assert "kies een bestaande lijst" in body.lower()

    kies = app_client.post(
        "/pand/mahoniestraat/aanmeldingen/bezichtiging/toevoegen/kies",
        data={"aanmelders": [aanmelder_2], "datum": "2026-08-05"},
    )
    assert kies.status_code == 200
    kies_body = kies.get_data(as_text=True)
    assert 'name="tijd_vanaf" value="10:15"' in kies_body
    assert 'value="2026-08-05"' in kies_body


def test_toevoegen_flow_persisteert_en_overzichtsmail_bevat_oude_en_nieuwe(app_client, verstuurde_mails):
    _login(app_client)
    _dien_aanmelding_in(app_client, naam="Jane Doe", email="jane@example.com")
    verstuurde_mails.clear()
    _bevestig(app_client, "2026-08-01", ["1|Jane Doe|jane@example.com|+31612345678|In person||14:00|14:15"])
    verstuurde_mails.clear()

    _bevestig(
        app_client, "2026-08-01",
        ["1|New Guy|newguy@example.com|+31611111111|In person||14:15|14:30"],
    )

    sheet = _fake_sheet_singleton["mahoniestraat"]
    assert len(sheet.bezichtigingen) == 2
    assert {a["naam"] for _d, a in sheet.bezichtigingen} == {"Jane Doe", "New Guy"}

    overzicht_mail = next(m for m in verstuurde_mails if m["aan"] not in ("newguy@example.com",))
    assert "Jane Doe" in overzicht_mail["tekst"]  # de eerder al bevestigde afspraak staat er nog steeds in
    assert "New Guy" in overzicht_mail["tekst"]


# --- "Ingepland"-indicator op de aanmeldingenpagina ---


def test_aanmeldingen_overzicht_toont_ingepland_indicator(app_client):
    _login(app_client)
    _dien_aanmelding_in(app_client, naam="Jane Doe", email="jane@example.com")
    _dien_aanmelding_in(app_client, naam="John Smith", email="john@example.com")
    _bevestig(app_client, "2026-08-01", ["1|Jane Doe|jane@example.com|+31612345678|In person||14:00|14:15"])

    resp = app_client.get("/pand/mahoniestraat/aanmeldingen")
    body = resp.get_data(as_text=True)
    assert body.count("✓ Ingepland") == 1  # alleen bij Jane Doe, niet bij John Smith


# --- Bezichtigingen-overzicht + verwijderen ---


def test_bezichtigingen_overzicht_toont_ingeplande_afspraken(app_client):
    _login(app_client)
    _dien_aanmelding_in(app_client, naam="Jane Doe", email="jane@example.com")
    _bevestig(app_client, "2026-08-01", ["1|Jane Doe|jane@example.com|+31612345678|In person||14:00|14:15"])

    resp = app_client.get("/pand/mahoniestraat/aanmeldingen/bezichtigingen")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "Jane Doe" in body
    assert "14:00" in body and "14:15" in body


def test_bezichtigingen_overzicht_leeg(app_client):
    _login(app_client)
    resp = app_client.get("/pand/mahoniestraat/aanmeldingen/bezichtigingen")
    assert resp.status_code == 200
    assert "nog geen bezichtigingen" in resp.get_data(as_text=True).lower()


def test_bezichtigingen_overzicht_toont_herinnering_knop_per_datum(app_client):
    _login(app_client)
    _dien_aanmelding_in(app_client, naam="Jane Doe", email="jane@example.com")
    _bevestig(app_client, "2026-08-01", ["1|Jane Doe|jane@example.com|+31612345678|In person||14:00|14:15"])
    body = app_client.get("/pand/mahoniestraat/aanmeldingen/bezichtigingen").get_data(as_text=True)
    assert "Herinnering sturen - 01-08-2026 (1)" in body


def test_herinnering_sturen_alleen_naar_actieve_bezichtigers(app_client, verstuurde_mails):
    _login(app_client)
    _dien_aanmelding_in(app_client, naam="Jane Doe", email="jane@example.com")
    _dien_aanmelding_in(app_client, naam="John Smith", email="john@example.com")
    _bevestig(app_client, "2026-08-01", [
        "1|Jane Doe|jane@example.com|+31612345678|In person||14:00|14:15",
        "1|John Smith|john@example.com|+31611111111|In person||14:15|14:30",
    ])
    # John zegt af -> krijgt GEEN herinnering meer.
    tok = _tokens_van()
    app_client.get(f"/pand/mahoniestraat/bezichtiging/{tok['John Smith']}/afzeggen")

    verstuurde_mails.clear()
    resp = app_client.post(
        "/pand/mahoniestraat/aanmeldingen/bezichtigingen/herinnering",
        data={"datum": "2026-08-01"}, follow_redirects=True,
    )
    assert resp.status_code == 200
    assert "verstuurd naar 1" in resp.get_data(as_text=True).lower()

    assert [m["aan"] for m in verstuurde_mails] == ["jane@example.com"]
    jane = verstuurde_mails[0]
    assert "reminder" in jane["onderwerp"].lower()
    assert jane["bcc"] == ["beheerder@example.com"]  # beheerder krijgt een kopie
    # rode afzeg-knop/link in HTML + platte tekst, geen groene bevestig-knop
    assert "/afzeggen" in jane["html"] and "/afzeggen" in jane["tekst"]
    assert "#d73027" in jane["html"] and "#1a9850" not in jane["html"]


def test_herinnering_zonder_actieve_bezichtiging_geeft_melding(app_client, verstuurde_mails):
    _login(app_client)
    resp = app_client.post(
        "/pand/mahoniestraat/aanmeldingen/bezichtigingen/herinnering",
        data={"datum": "2026-08-01"}, follow_redirects=True,
    )
    assert resp.status_code == 200
    assert "geen actieve bezichtigingen" in resp.get_data(as_text=True).lower()
    assert verstuurde_mails == []


def test_bezichtigingen_overzicht_toont_huisgenoten_inlichten_knop(app_client):
    _login(app_client)
    _bevestig(app_client, "2026-08-01", ["2|Aspirant|a@example.com|+31611111111|In person||14:00|14:15"])
    body = app_client.get("/pand/mahoniestraat/aanmeldingen/bezichtigingen").get_data(as_text=True)
    assert "Huisgenoten inlichten - 01-08-2026" in body


def test_bewoners_inlichten_voorvult_mail_met_naam_vertrekkende_huurder(app_client):
    _login(app_client)
    # Kamer "2" wordt bewoond door Jan Jansen (huidige huurder, de vertrekker);
    # we plannen een bezichtiging voor die kamer.
    _bevestig(app_client, "2026-08-01", [
        "2|Aspirant Een|een@example.com|+31611111111|In person||14:00|14:15",
        "2|Aspirant Twee|twee@example.com|+31622222222|In person||14:15|14:30",
    ])
    resp = app_client.post(
        "/pand/mahoniestraat/aanmeldingen/bezichtigingen/bewoners-inlichten",
        data={"datum": "2026-08-01"}, follow_redirects=True,
    )
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    # Landt op het bewerkbare huishouden-mailscherm met voorgevulde tekst.
    assert "Jan Jansen will be moving out" in body
    assert "2 viewings for their room" in body
    assert "14:00 and 14:30" in body
    # geen kamernummer in de tekst
    assert "room 2" not in body.lower()


def test_bezichtigingen_verwijderen_maakt_tijdslot_weer_vrij(app_client):
    _login(app_client)
    _dien_aanmelding_in(app_client, naam="Jane Doe", email="jane@example.com")
    _bevestig(app_client, "2026-08-01", ["1|Jane Doe|jane@example.com|+31612345678|In person||14:00|14:15"])
    _bevestig(app_client, "2026-08-01", ["1|John Smith|john@example.com|+31611111111|In person||14:15|14:30"])

    sheet = _fake_sheet_singleton["mahoniestraat"]
    rijnummer_jane = sheet.get_bezichtigingen_met_rijnummer()[0][0]

    resp = app_client.post(
        "/pand/mahoniestraat/aanmeldingen/bezichtigingen/verwijderen",
        data={"rijnummers": [str(rijnummer_jane)]}, follow_redirects=True,
    )
    assert resp.status_code == 200
    assert "1 bezichtiging(en) verwijderd" in resp.get_data(as_text=True)

    overgebleven = sheet.get_bezichtigingen()
    assert len(overgebleven) == 1
    assert overgebleven[0][4] == "John Smith"


def test_bezichtigingen_verwijderen_zonder_selectie_geeft_melding(app_client):
    _login(app_client)
    resp = app_client.post(
        "/pand/mahoniestraat/aanmeldingen/bezichtigingen/verwijderen", data={}, follow_redirects=True,
    )
    assert resp.status_code == 200
    assert "selecteer minstens 1" in resp.get_data(as_text=True).lower()


# --- Bevestig/afzeg-knoppen in de mail + publieke reactie-pagina ---


def test_bevestigingsmail_bevat_bevestig_en_afzeg_knoppen(app_client, verstuurde_mails):
    _login(app_client)
    _dien_aanmelding_in(app_client, naam="Jane Doe", email="jane@example.com")
    verstuurde_mails.clear()
    _bevestig(app_client, "2026-08-01", ["1|Jane Doe|jane@example.com|+31612345678|In person||14:00|14:15"])

    jane = next(m for m in verstuurde_mails if m["aan"] == "jane@example.com")
    assert jane["html"]  # HTML-variant met knoppen
    assert "/bezichtiging/" in jane["html"]
    assert "/bevestigen" in jane["html"] and "/afzeggen" in jane["html"]
    # platte-tekst terugval heeft dezelfde twee links
    assert "/bevestigen" in jane["tekst"] and "/afzeggen" in jane["tekst"]


def _tokens_van(pand_slug="mahoniestraat"):
    sheet = _fake_sheet_singleton[pand_slug]
    return {a["naam"]: a["token"] for _d, a in sheet.bezichtigingen}


def test_afzeggen_haalt_persoon_uit_actieve_lijst_maar_houdt_in_lijst(app_client):
    _login(app_client)
    _dien_aanmelding_in(app_client, naam="Jane Doe", email="jane@example.com")
    _dien_aanmelding_in(app_client, naam="John Smith", email="john@example.com")
    _bevestig(app_client, "2026-08-01", [
        "1|Jane Doe|jane@example.com|+31612345678|In person||14:00|14:15",
        "1|John Smith|john@example.com|+31611111111|In person||14:15|14:30",
    ])
    tok = _tokens_van()

    # publieke pagina: uitloggen zodat het echt zonder login werkt
    app_client.get("/logout")
    r_af = app_client.get(f"/pand/mahoniestraat/bezichtiging/{tok['John Smith']}/afzeggen")
    assert r_af.status_code == 200
    assert "no longer interested" in r_af.get_data(as_text=True).lower()
    r_ja = app_client.get(f"/pand/mahoniestraat/bezichtiging/{tok['Jane Doe']}/bevestigen")
    assert r_ja.status_code == 200
    assert "see you there" in r_ja.get_data(as_text=True).lower()

    _login(app_client)
    body = app_client.get("/pand/mahoniestraat/aanmeldingen/bezichtigingen").get_data(as_text=True)
    # Beide blijven in de lijst, maar John staat in de Afgezegd-sectie en Jane is bevestigd+actief
    assert "Jane Doe" in body and "John Smith" in body
    assert "Bevestigd" in body
    anchor = "via de rode knop"  # uniek voor de kop van de Afgezegd-sectie
    assert anchor in body
    assert body.index("John Smith") > body.index(anchor)  # John alleen in de afgezegd-sectie
    assert body.index("Jane Doe") < body.index(anchor)    # Jane in het actieve deel erboven


def test_reactie_laatste_klik_wint(app_client):
    _login(app_client)
    _dien_aanmelding_in(app_client, naam="Jane Doe", email="jane@example.com")
    _bevestig(app_client, "2026-08-01", ["1|Jane Doe|jane@example.com|+31612345678|In person||14:00|14:15"])
    tok = _tokens_van()["Jane Doe"]

    app_client.get("/logout")
    app_client.get(f"/pand/mahoniestraat/bezichtiging/{tok}/afzeggen")
    # van gedachten veranderd: toch komen
    r = app_client.get(f"/pand/mahoniestraat/bezichtiging/{tok}/bevestigen")
    assert "see you there" in r.get_data(as_text=True).lower()

    sheet = _fake_sheet_singleton["mahoniestraat"]
    assert sheet.get_bezichtigingen_rijk()[0]["reactie"] == "bevestigd"


def test_reactie_met_onbekende_token_geeft_nette_melding(app_client):
    resp = app_client.get("/pand/mahoniestraat/bezichtiging/bestaat-niet/bevestigen")
    assert resp.status_code == 404
    assert "no longer valid" in resp.get_data(as_text=True).lower()


def test_reactie_met_ongeldige_actie_geeft_404(app_client):
    _login(app_client)
    _dien_aanmelding_in(app_client, naam="Jane Doe", email="jane@example.com")
    _bevestig(app_client, "2026-08-01", ["1|Jane Doe|jane@example.com|+31612345678|In person||14:00|14:15"])
    tok = _tokens_van()["Jane Doe"]
    resp = app_client.get(f"/pand/mahoniestraat/bezichtiging/{tok}/iets-anders")
    assert resp.status_code == 404


# --- Afwijzing sturen ---


def test_afwijzing_formulier_toont_standaardtekst_en_ontvangers(app_client):
    _login(app_client)
    _dien_aanmelding_in(app_client, naam="Jane Doe", email="jane@example.com")
    aanmelder = serialiseer_aanmelder("1", "Jane Doe", "jane@example.com", "+31612345678", "In person", "")
    resp = app_client.post(
        "/pand/mahoniestraat/aanmeldingen/afwijzen", data={"aanmelders": [aanmelder]},
    )
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "Jane Doe" in body
    assert "reserve list" in body.lower()
    assert "Mahoniestraat 15" in body


def test_afwijzing_versturen_mailt_iedereen_apart_met_beheerder_only_bcc(app_client, verstuurde_mails):
    _login(app_client)
    aanmelder_1 = serialiseer_aanmelder("1", "Jane Doe", "jane@example.com", "+31612345678", "In person", "")
    aanmelder_2 = serialiseer_aanmelder("1", "John Smith", "john@example.com", "+31611111111", "In person", "")

    resp = app_client.post(
        "/pand/mahoniestraat/aanmeldingen/afwijzen/versturen",
        data={
            "aanmelders": [aanmelder_1, aanmelder_2],
            "onderwerp": "Update on your application - Mahoniestraat 15",
            "tekst": "Dear applicant, thanks but no thanks - reserve list.",
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert "2 van 2" in resp.get_data(as_text=True)

    assert len(verstuurde_mails) == 2
    aan_adressen = {m["aan"] for m in verstuurde_mails}
    assert aan_adressen == {"jane@example.com", "john@example.com"}
    for mail in verstuurde_mails:
        assert mail["bcc"] == ["beheerder@example.com"]  # niet naar alle beheerders


def test_afwijzing_versturen_zonder_selectie_redirect(app_client):
    _login(app_client)
    resp = app_client.post(
        "/pand/mahoniestraat/aanmeldingen/afwijzen/versturen",
        data={"onderwerp": "Update", "tekst": "Tekst"}, follow_redirects=True,
    )
    assert resp.status_code == 200
    assert "selecteer minstens 1" in resp.get_data(as_text=True).lower()


def test_afwijzing_versturen_mislukte_mail_telt_mee(app_client, monkeypatch):
    import webapp.app as appmodule
    from kamerverhuur_scanner.mailer import MailError

    def _falende_mailer(config, aan, onderwerp, tekst, bcc=None, **kwargs):
        raise MailError("SMTP tijdelijk niet bereikbaar")

    monkeypatch.setattr(appmodule, "verstuur_email", _falende_mailer)
    _login(app_client)
    aanmelder = serialiseer_aanmelder("1", "Jane Doe", "jane@example.com", "+31612345678", "In person", "")
    resp = app_client.post(
        "/pand/mahoniestraat/aanmeldingen/afwijzen/versturen",
        data={"aanmelders": [aanmelder], "onderwerp": "Update", "tekst": "Tekst"},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "0 van 1" in body
    assert "mislukt voor" in body.lower()


# --- Licht huurders in ---


def test_licht_huurders_in_zonder_bezichtiging_geeft_melding(app_client):
    _login(app_client)
    resp = app_client.get("/pand/mahoniestraat/aanmeldingen/huurders-inlichten", follow_redirects=True)
    assert resp.status_code == 200
    assert "nog geen bezichtiging ingepland" in resp.get_data(as_text=True).lower()


def test_licht_huurders_in_met_1_datum_redirect_naar_voorgevulde_mail(app_client):
    _login(app_client)
    _dien_aanmelding_in(app_client, naam="Jane Doe", email="jane@example.com")
    _bevestig(app_client, "2026-08-01", ["1|Jane Doe|jane@example.com|+31612345678|In person||14:00|14:15"])
    _bevestig(app_client, "2026-08-01", ["1|John Smith|john@example.com|+31611111111|In person||14:15|14:30"])

    resp = app_client.get("/pand/mahoniestraat/aanmeldingen/huurders-inlichten", follow_redirects=True)
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "01-08-2026" in body
    assert "14:00" in body and "14:30" in body
    assert "won&#39;t come into your room" in body or "won't come into your room" in body
    assert "common areas" in body


def test_licht_huurders_in_met_meerdere_datums_toont_kiezer(app_client):
    _login(app_client)
    _dien_aanmelding_in(app_client, naam="Jane Doe", email="jane@example.com")
    _bevestig(app_client, "2026-08-01", ["1|Jane Doe|jane@example.com|+31612345678|In person||14:00|14:15"])
    _bevestig(app_client, "2026-08-05", ["1|Jane Doe|jane@example.com|+31612345678|In person||10:00|10:15"])

    resp = app_client.get("/pand/mahoniestraat/aanmeldingen/huurders-inlichten")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "2026-08-01" in body and "2026-08-05" in body

    kies = app_client.post(
        "/pand/mahoniestraat/aanmeldingen/huurders-inlichten/kies", data={"datum": "2026-08-05"},
        follow_redirects=True,
    )
    assert kies.status_code == 200
    kies_body = kies.get_data(as_text=True)
    assert "05-08-2026" in kies_body
    assert "10:00" in kies_body and "10:15" in kies_body


def test_bevestigingsmail_bevat_volledig_adres_met_postcode():
    from dataclasses import replace
    pand = replace(_mini_pand(), postcode="3011 AB", plaats="Rotterdam")
    mail = bouw_bevestigingsmail(pand, _mini_afspraak(), date(2026, 8, 1))
    assert "an in-person viewing at Teststraat 1, 3011 AB Rotterdam" in mail["tekst"]


def test_alleen_inplannen_zonder_mail(app_client, verstuurde_mails):
    _login(app_client)
    verstuurde_mails.clear()
    resp = app_client.post(
        "/pand/mahoniestraat/aanmeldingen/bezichtiging/bevestigen",
        data={"datum": "2026-08-01", "zonder_mail": "1",
              "afspraken": ["1|Jane Doe|jane@example.com|+31612345678|In person||14:00|14:15"]},
        follow_redirects=True,
    )
    assert "geen mail verstuurd" in resp.get_data(as_text=True)
    assert verstuurde_mails == []
    lijst = app_client.get("/pand/mahoniestraat/aanmeldingen/bezichtigingen").get_data(as_text=True)
    assert "Jane Doe" in lijst and "Bevestigd" in lijst
