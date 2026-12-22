from kamerverhuur_scanner import google_contacten as gc


def test_contactnaam_en_nummer():
    assert gc.contactnaam("menk", "Eduardo Silva", "First floor garden side") == "RDAM MENK Eduardo First floor garden side"
    assert gc.internationaal("06 12345678") == "+31612345678"
    assert gc.internationaal("") == ""


def test_zet_contacten_maakt_aan_en_hernoemt(monkeypatch):
    bestaand = [
        {"resourceName": "people/c1", "etag": "e1", "names": [{"displayName": "Jan"}],
         "phoneNumbers": [{"value": "+31 6 12345678"}]},
        {"resourceName": "people/c2", "etag": "e2", "names": [{"displayName": "RDAM MAH Piet 2"}],
         "phoneNumbers": [{"value": "0687654321"}]},
    ]
    aanroepen = []

    def api(methode, pad, token, body=None):
        aanroepen.append((methode, pad, body))
        if methode == "GET":
            return {"connections": bestaand}
        return {"resourceName": "people/nieuw"}

    monkeypatch.setattr(gc, "_access_token", lambda _sd: "tok")
    monkeypatch.setattr(gc, "_api", api)
    telling = gc.zet_contacten("x", [
        ("RDAM MAH Jan 1", "0612345678", ""),
        ("RDAM MAH Piet 2", "+31687654321", ""),
        ("RDAM MAH Anna 3", "+44 7700 900123", "jij@example.com"),
        ("RDAM MAH Kees 4", "", ""),
    ])
    assert telling == {"aangemaakt": 1, "bijgewerkt": 1, "ongewijzigd": 1, "geen_nummer": 1}
    patch = next(a for a in aanroepen if a[0] == "PATCH")
    assert patch[1].startswith("/people/c1:updateContact") and patch[2]["names"] == [{"givenName": "RDAM MAH Jan 1"}]
    post = next(a for a in aanroepen if a[0] == "POST")
    assert post[2]["phoneNumbers"][0]["value"] == "+447700900123"
    assert post[2]["emailAddresses"] == [{"value": "jij@example.com"}]


def test_niet_gekoppeld(tmp_path):
    assert not gc.is_gekoppeld(str(tmp_path))
