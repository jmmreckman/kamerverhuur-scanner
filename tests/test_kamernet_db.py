"""Tests voor kamerverhuur_scanner/kamernet_db.py - Kamernet-reacties parsen,
opslaan (keuze van de gebruiker blijft staan) en filteren."""
from kamerverhuur_scanner import kamernet_db as k

BERICHT = (
    "<h6>Over de huurder</h6>Hi!\nMy name is Sander &amp; I study.\n\nKind regards,\nZsombor"
    "<br/><b>Verblijfsduur:</b> 6 maanden <br/><b>Geslacht:</b> Man <br/><b>Leeftijd:</b> 20 y.o "
    "<br/><b>Beroeps:</b> Werkende student <br/><b>Gesproken taal:</b> Engels, Spaans, Duits "
    "<br/><b>Huisdieren:</b> No <br/><b>Verwachte verhuisdatum:</b> 01/02/2027 <br/><b>Mensen verhuizen:</b> 1"
)


def _gesprek(cid, voornaam, bericht=BERICHT, gelezen=False):
    return {"conversationID": cid, "participantFirstName": voornaam, "participantLastName": "X",
            "message": bericht, "messageSendDate": f"2026-12-03T13:{cid % 60:02d}:00",
            "matchScoreLevel": 3, "isRead": gelezen}


def test_parse_bericht_vaste_velden_en_vrije_tekst():
    p = k.parse_bericht(BERICHT)
    assert p["tekst"].startswith("Hi!\nMy name is Sander & I study.")
    assert "Verblijfsduur" not in p["tekst"] and "Over de huurder" not in p["tekst"]
    assert p["verblijfsduur"] == "6 maanden" and p["verblijf_maanden"] == 6
    assert p["leeftijd"] == 20 and p["beroep"] == "Werkende student"
    assert p["talen"] == "Engels, Spaans, Duits" and p["huisdieren"] == "No"
    assert p["verhuisdatum"] == "2027-02-01" and p["personen"] == 1
    assert k.parse_bericht("<b>Verblijfsduur:</b> 1 jaar")["verblijf_maanden"] == 12
    assert k.parse_bericht("<b>Verblijfsduur:</b> 2+ jaar")["verblijf_maanden"] == 24
    assert k.parse_bericht("alleen tekst")["leeftijd"] is None


def test_opslaan_houdt_keuze_vast_en_filteren(tmp_path):
    conn = k.verbind(str(tmp_path))
    k.bewaar_advertentie(conn, {"RoomAdvertID": 7, "EnglishTitle": "​Kamer", "Street": "Menkemaborgstraat",
                                "HouseNumber": "6", "PriceRental": 898, "Surface": 14,
                                "RoomAdvertStatusTypeID": 4, "NbReactions": 2, "NbViews": 10})
    assert k.bewaar_reactie(conn, 7, _gesprek(1, "Sander")) is True
    oud = BERICHT.replace("20 y.o", "31 y.o").replace("Werkende student", "Werkend").replace("01/02/2027", "01/05/2027")
    assert k.bewaar_reactie(conn, 7, _gesprek(2, "Karina", oud)) is True
    assert k.zet_keuze(conn, [1], "uitnodigen") == 1
    # opnieuw synchroniseren: geen nieuwe reactie, keuze blijft
    assert k.bewaar_reactie(conn, 7, _gesprek(1, "Sander", gelezen=True)) is False
    rij = k.lijst_reacties(conn, k.Filter(keuze="uitnodigen"))
    assert [r["voornaam"] for r in rij] == ["Sander"] and rij[0]["gelezen"] == 1

    namen = lambda f: [r["voornaam"] for r in k.lijst_reacties(conn, f)]  # noqa: E731
    assert namen(k.Filter(alleen_studenten=True)) == ["Sander"]
    assert namen(k.Filter(min_leeftijd=25)) == ["Karina"]
    assert namen(k.Filter(verhuis_tot="2027-03-01")) == ["Sander"]
    assert namen(k.Filter(zoek="karina")) == ["Karina"]
    assert sorted(namen(k.Filter(listing_id=7, min_maanden=6))) == ["Karina", "Sander"]

    k.koppel(conn, 7, "menkemaborg", "First floor garden side")
    ad = k.lijst_advertenties(conn)[0]
    assert (ad["titel"], ad["pand_slug"], ad["n_reacties"], ad["n_nieuw"]) == ("Kamer", "menkemaborg", 2, 1)


def test_onbekende_keuze_wordt_geweigerd(tmp_path):
    import pytest
    with pytest.raises(ValueError):
        k.zet_keuze(k.verbind(str(tmp_path)), [1], "weg")


def _reactie(**kw):
    basis = {"voornaam": "Anna", "geslacht": "Vrouw", "leeftijd": 22, "beroep": "Student", "verhuisdatum": "2027-01-01"}
    basis.update(kw)
    return basis


def test_voldoet_aan_filters():
    assert k.voldoet(_reactie(), {})
    cfg = {"geslacht": "Vrouw", "max_leeftijd": 25, "student": "ja", "uiterlijke_ingang": "2027-02-01"}
    assert k.voldoet(_reactie(), cfg)
    assert not k.voldoet(_reactie(geslacht="Man"), cfg)
    assert k.voldoet(_reactie(geslacht="Female"), cfg)            # Engelse labels
    assert not k.voldoet(_reactie(leeftijd=26), cfg)
    assert k.voldoet(_reactie(leeftijd=None), cfg)                # onbekend = kan passen, dus sturen
    assert not k.voldoet(_reactie(beroep="Werkend"), cfg)
    assert k.voldoet(_reactie(beroep="Werkende student"), cfg)
    assert not k.voldoet(_reactie(verhuisdatum="2027-03-01"), cfg)
    assert k.voldoet(_reactie(verhuisdatum=None), cfg)
    assert k.voldoet(_reactie(geslacht=None, leeftijd=None, beroep=None, verhuisdatum=None), cfg)
    assert k.voldoet(_reactie(beroep="Werkend"), {"student": "nee"})
    assert k.voldoet(_reactie(beroep=None), {"student": "nee"})
    assert k.persoonlijk("Hi {voornaam}!", _reactie()) == "Hi Anna!"


def test_te_versturen_ook_bestaande_reacties_gekoppeld_en_eenmalig(tmp_path, monkeypatch):
    conn = k.verbind(str(tmp_path))
    k.bewaar_advertentie(conn, {"RoomAdvertID": 7, "Street": "M", "HouseNumber": "6"})
    def gesprek(cid, datum, leeftijd):
        return {"conversationID": cid, "participantFirstName": f"P{cid}", "messageSendDate": datum,
                "message": f"Hoi<br/><b>Leeftijd:</b> {leeftijd} y.o <br/><b>Beroeps:</b> Student"}
    k.bewaar_reactie(conn, 7, gesprek(1, "2026-12-03T10:00:00", 20))      # vóór het aanzetten: telt ook mee
    monkeypatch.setattr(k, "_nu", lambda: "2026-12-03T12:00:00")
    k.bewaar_auto_reactie(conn, "menk", "Kamer A", tekst="Hi {voornaam}, see steenhub.nl/aanbod", max_leeftijd=25)
    k.zet_auto_actief(conn, "menk", "Kamer A", True)
    k.bewaar_reactie(conn, 7, gesprek(2, "2026-12-03T13:00:00", 21))
    k.bewaar_reactie(conn, 7, gesprek(3, "2026-12-03T13:05:00", 40))      # te oud
    assert k.te_versturen(conn) == []                                      # nog niet gekoppeld
    k.koppel(conn, 7, "menk", "Kamer A")
    assert [(r["conversation_id"], t) for r, t in k.te_versturen(conn)] == [
        (1, "Hi P1, see steenhub.nl/aanbod"), (2, "Hi P2, see steenhub.nl/aanbod")]
    k.markeer_verzonden(conn, 1)

    # mislukt -> na 3 pogingen niet meer; gelukt -> eenmalig + op 'uitnodigen'
    for _ in range(3):
        k.markeer_fout(conn, 2, "weg")
    assert k.te_versturen(conn) == []
    conn.execute("UPDATE reactie SET verzend_pogingen = 0 WHERE conversation_id = 2")
    k.markeer_verzonden(conn, 2)
    assert k.te_versturen(conn) == []
    assert conn.execute("SELECT keuze FROM reactie WHERE conversation_id = 2").fetchone()[0] == "uitnodigen"

    # afgewezen of uitgezet -> niets
    k.bewaar_reactie(conn, 7, gesprek(4, "2026-12-03T14:00:00", 22))
    k.zet_keuze(conn, [4], "afgewezen")
    assert k.te_versturen(conn) == []
    k.zet_keuze(conn, [4], "nieuw")
    k.zet_auto_actief(conn, "menk", "Kamer A", False)
    assert k.te_versturen(conn) == []
    assert k.laad_auto_reactie(conn, "menk", "Kamer A")["max_leeftijd"] == 25   # filters blijven bewaard


def test_eigen_berichten_herkent_afzender_met_ander_id_aan_tekst():
    # Kamernet: afzender-ID van berichten != UserID van de advertentie
    details = {"otherParticipantUserID": 111, "conversationMessages": [
        {"senderUserID": 111, "text": "Hoi, ik wil graag reageren"},
        {"senderUserID": 999, "text": "Dear Jan,\n\nThank you  for your reaction!"},
        {"senderUserID": 555, "text": "Jan is geblokkeerd door Kamernet."},
    ]}
    berichten, afzender = k.eigen_berichten(details, {222}, "Dear Jan,\nThank you for your reaction!")
    assert len(berichten) == 1 and afzender == 999
    # met het onthouden ID wordt ook een ander (handmatig) bericht herkend
    berichten, afzender = k.eigen_berichten(details, {222, 999}, "iets anders")
    assert len(berichten) == 1 and afzender is None
    # niets van ons
    assert k.eigen_berichten(details, {222}, "Andere tekst") == ([], None)


def test_antwoord_in_gesprek_wist_profielvelden_niet(tmp_path):
    conn = k.verbind(str(tmp_path))
    k.bewaar_reactie(conn, 7, _gesprek(1, "Sander"))
    # Na ons bericht is het laatste bericht van het gesprek gewone tekst zonder profielvelden.
    k.bewaar_reactie(conn, 7, _gesprek(1, "Sander", "Hi Sander, have a look at steenhub.nl/aanbod"))
    rij = conn.execute("SELECT * FROM reactie WHERE conversation_id = 1").fetchone()
    assert rij["leeftijd"] == 20 and rij["beroep"] == "Werkende student" and rij["verhuisdatum"] == "2027-02-01"
