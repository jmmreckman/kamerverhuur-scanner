from kamerverhuur_scanner import aandacht
from kamerverhuur_scanner.utils import straatnaam


def test_taak_toevoegen_en_afvinken(tmp_path):
    sd = str(tmp_path)
    tid = aandacht.voeg_taak_toe(sd, "  Rookmelders vervangen ", "dordtselaan")
    assert aandacht.laad(sd)["taken"][0]["tekst"] == "Rookmelders vervangen"
    assert aandacht.voeg_taak_toe(sd, "   ") is None
    assert aandacht.verwijder_taak(sd, tid) is True
    assert aandacht.laad(sd)["taken"] == []
    assert aandacht.verwijder_taak(sd, "bestaat-niet") is False


def test_straatnaam_zonder_huisnummer():
    assert straatnaam("Burgemeester Baumannlaan 70b") == "Burgemeester Baumannlaan"
    assert straatnaam("Menkemaborgstraat 6") == "Menkemaborgstraat"
    assert straatnaam("Dordtselaan 123 A") == "Dordtselaan"
    assert straatnaam("Zonder nummer") == "Zonder nummer"


def test_todo_nieuw_bovenaan_verplaatsen_en_van_pand_wisselen(tmp_path):
    sd = str(tmp_path)
    a = aandacht.voeg_taak_toe(sd, "A", "bau")
    b = aandacht.voeg_taak_toe(sd, "B", "dor")
    c = aandacht.voeg_taak_toe(sd, "C", "")
    ids = lambda: [t["id"] for t in aandacht.laad(sd)["taken"]]
    assert ids() == [c, b, a]  # nieuw = bovenaan
    assert aandacht.verplaats(sd, a, voor=c)
    assert ids() == [a, c, b]
    assert aandacht.verplaats(sd, a, na=b, pand_slug="dor")
    assert ids() == [c, b, a] and aandacht.haal_taak(sd, a)["pand_slug"] == "dor"
    assert aandacht.verplaats(sd, c)  # zonder buren: achteraan
    assert ids() == [b, a, c]
    assert not aandacht.verplaats(sd, "bestaat-niet")


def test_todo_afvinken_terugzetten_en_wijzigen(tmp_path):
    sd = str(tmp_path)
    a = aandacht.voeg_taak_toe(sd, "A", "bau")
    assert aandacht.zet_klaar(sd, a)
    assert not aandacht.is_open(aandacht.haal_taak(sd, a))
    assert aandacht.zet_klaar(sd, a, klaar=False)
    assert aandacht.is_open(aandacht.haal_taak(sd, a))
    assert aandacht.wijzig_taak(sd, a, " Nieuw ", "")
    t = aandacht.haal_taak(sd, a)
    assert t["tekst"] == "Nieuw" and t["pand_slug"] == ""


def test_todo_afgerond_wordt_begrensd(tmp_path, monkeypatch):
    sd = str(tmp_path)
    monkeypatch.setattr(aandacht, "MAX_AFGEROND", 2)
    ids = [aandacht.voeg_taak_toe(sd, f"T{i}") for i in range(3)]
    tijden = iter(["2026-12-01T10:00", "2026-12-02T10:00", "2026-12-03T10:00"])
    monkeypatch.setattr(aandacht, "_nu", lambda: next(tijden))
    for i in ids:
        aandacht.zet_klaar(sd, i)
    assert {t["id"] for t in aandacht.laad(sd)["taken"]} == set(ids[1:])


def test_todo_wanneer_blokken_en_afgerond_wissen(tmp_path):
    sd = str(tmp_path)
    a = aandacht.voeg_taak_toe(sd, "A")
    b = aandacht.voeg_taak_toe(sd, "B", wanneer="ooit")
    assert aandacht.wanneer_van(aandacht.haal_taak(sd, a)) == "vandaag"
    assert aandacht.wanneer_van({"tekst": "oud"}) == "vandaag"
    aandacht.verplaats(sd, a, wanneer="binnenkort")
    assert aandacht.haal_taak(sd, a)["wanneer"] == "binnenkort"
    aandacht.verplaats(sd, a, wanneer="onzin")
    assert aandacht.haal_taak(sd, a)["wanneer"] == "binnenkort"
    aandacht.zet_klaar(sd, b)
    assert aandacht.wis_afgerond(sd, {a, b}) == 1  # open taak a blijft
    assert aandacht.haal_taak(sd, b) is None and aandacht.haal_taak(sd, a) is not None


def test_todo_lijsten_en_labels(tmp_path):
    sd = str(tmp_path)
    oud = aandacht.voeg_taak_toe(sd, "Huur innen", "pand-a")
    verb = aandacht.voeg_taak_toe(sd, "Kraan vervangen", lijst="verbouwing", tag="klus")
    zonder = aandacht.voeg_taak_toe(sd, "Plinten", lijst="verbouwing", tag="bestaat-niet")
    prive = aandacht.voeg_taak_toe(sd, "Boodschappen", "pand-a", lijst="prive", tag="water")
    taken = {t["id"]: t for t in aandacht.laad(sd)["taken"]}
    assert aandacht.lijst_van(taken[oud]) == "vastgoed" and aandacht.tag_van(taken[oud]) == "pand-a"
    assert aandacht.tag_van(taken[verb]) == "klus"
    assert aandacht.tag_van(taken[zonder]) == "groot"  # zonder (geldig) label: grote taken
    assert aandacht.tag_van({"lijst": "verbouwing", "tag": "water"}) == "groot"  # oude soorten
    assert aandacht.lijst_van(taken[prive]) == "prive" and aandacht.tag_van(taken[prive]) == ""
    assert taken[prive]["pand_slug"] == ""
    # Een taak van voor de lijsten (geen veld "lijst") hoort bij vastgoed.
    assert aandacht.lijst_van({"tekst": "x"}) == "vastgoed"

    aandacht.verplaats(sd, verb, tag="groot")
    aandacht.wijzig_taak(sd, zonder, "Plinten zagen", tag="klus")
    taken = {t["id"]: t for t in aandacht.laad(sd)["taken"]}
    assert aandacht.tag_van(taken[verb]) == "groot"
    assert taken[zonder]["tekst"] == "Plinten zagen" and aandacht.tag_van(taken[zonder]) == "klus"
