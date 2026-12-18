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


def test_verbergen_herstellen_en_opruimen(tmp_path):
    sd = str(tmp_path)
    aandacht.verberg(sd, "Lege kamer|bau|Attic", "Lege kamer: Attic")
    aandacht.verberg(sd, "Lege kamer|dor|Attic", "Lege kamer: Attic")
    assert set(aandacht.laad(sd)["verborgen"]) == {"Lege kamer|bau|Attic", "Lege kamer|dor|Attic"}
    # bau: melding niet meer actief -> opgeruimd; dor niet bekeken (leesfout) -> blijft
    aandacht.ruim_verborgen_op(sd, set(), {"", "bau"})
    assert set(aandacht.laad(sd)["verborgen"]) == {"Lege kamer|dor|Attic"}
    # nog actief -> blijft verborgen
    aandacht.ruim_verborgen_op(sd, {"Lege kamer|dor|Attic"}, {"", "dor"})
    assert "Lege kamer|dor|Attic" in aandacht.laad(sd)["verborgen"]
    aandacht.herstel(sd, "Lege kamer|dor|Attic")
    assert aandacht.laad(sd)["verborgen"] == {}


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
