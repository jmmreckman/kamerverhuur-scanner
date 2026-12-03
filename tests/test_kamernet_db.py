"""Tests voor kamerverhuur_scanner/kamernet_db.py - Kamernet-reacties parsen,
opslaan (keuze van de gebruiker blijft staan) en filteren."""
from kamerverhuur_scanner import kamernet_db as k

BERICHT = (
    "<h6>Over de huurder</h6>Hi!\nMy name is Zsombor &amp; I study.\n\nKind regards,\nZsombor"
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
    assert p["tekst"].startswith("Hi!\nMy name is Zsombor & I study.")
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
    assert k.bewaar_reactie(conn, 7, _gesprek(1, "Zsombor")) is True
    oud = BERICHT.replace("20 y.o", "31 y.o").replace("Werkende student", "Werkend").replace("01/02/2027", "01/05/2027")
    assert k.bewaar_reactie(conn, 7, _gesprek(2, "Karina", oud)) is True
    assert k.zet_keuze(conn, [1], "uitnodigen") == 1
    # opnieuw synchroniseren: geen nieuwe reactie, keuze blijft
    assert k.bewaar_reactie(conn, 7, _gesprek(1, "Zsombor", gelezen=True)) is False
    rij = k.lijst_reacties(conn, k.Filter(keuze="uitnodigen"))
    assert [r["voornaam"] for r in rij] == ["Zsombor"] and rij[0]["gelezen"] == 1

    namen = lambda f: [r["voornaam"] for r in k.lijst_reacties(conn, f)]  # noqa: E731
    assert namen(k.Filter(alleen_studenten=True)) == ["Zsombor"]
    assert namen(k.Filter(min_leeftijd=25)) == ["Karina"]
    assert namen(k.Filter(verhuis_tot="2027-03-01")) == ["Zsombor"]
    assert namen(k.Filter(zoek="karina")) == ["Karina"]
    assert sorted(namen(k.Filter(listing_id=7, min_maanden=6))) == ["Karina", "Zsombor"]

    k.koppel(conn, 7, "menkemaborg", "First floor garden side")
    ad = k.lijst_advertenties(conn)[0]
    assert (ad["titel"], ad["pand_slug"], ad["n_reacties"], ad["n_nieuw"]) == ("Kamer", "menkemaborg", 2, 1)


def test_onbekende_keuze_wordt_geweigerd(tmp_path):
    import pytest
    with pytest.raises(ValueError):
        k.zet_keuze(k.verbind(str(tmp_path)), [1], "weg")
