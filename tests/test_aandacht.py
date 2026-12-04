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
