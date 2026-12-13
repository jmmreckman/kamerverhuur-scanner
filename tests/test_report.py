from datetime import date

from rotterdam_scanner.pipeline import RunResult
from rotterdam_scanner.report import build_html_report, build_text_report, woning_url
from rotterdam_scanner.state import ListingState


def _listing(object_id, weergavenaam, eerst_gezien, wijknaam="Centrum", prijs=250_000, bag_oppervlakte=60,
             oppervlakte_advertentie=None, aantal_kamers_mogelijk=None, winst_pm_pp=None, eigen_inleg_pp=None,
             **extra):
    return ListingState(
        object_id=object_id, url=f"https://example.com/{object_id}", weergavenaam=weergavenaam,
        eerst_gezien=eerst_gezien, laatst_gezien="2026-07-09", status="actief", wijknaam=wijknaam,
        prijs=prijs, bag_oppervlakte=bag_oppervlakte, oppervlakte_advertentie=oppervlakte_advertentie,
        aantal_kamers_mogelijk=aantal_kamers_mogelijk, winst_pm_pp=winst_pm_pp, eigen_inleg_pp=eigen_inleg_pp,
        **extra,
    )


DAG = date(2026, 7, 9)


def test_alleen_nieuwe_kansen_in_de_mail():
    nieuw = _listing("NEW-1", "Nieuwstraat 1, Rotterdam", "2026-07-09")
    oud = _listing("OLD-1", "Oudstraat 2, Rotterdam", "2026-06-20")
    result = RunResult(alle_actief=[nieuw, oud], nieuw_actief=[nieuw])
    html = build_html_report(result, DAG, "scanner@example.com")
    tekst = build_text_report(result, DAG, "scanner@example.com")
    assert "Nieuwstraat 1" in html and "Oudstraat 2" not in html
    assert "Nieuwstraat 1" in tekst and "Oudstraat 2" not in tekst
    assert "2</div>" in html  # tegel 'open in totaal'


def test_kaart_linkt_naar_woning_op_kansen_site():
    item = _listing("NEW-1", "Nieuwstraat 1, Rotterdam", "2026-07-09")
    html = build_html_report(RunResult(alle_actief=[item], nieuw_actief=[item]), DAG)
    assert woning_url(item) == "https://kansen.steenhub.nl/woning/NEW-1/berekening"
    assert f'href="{woning_url(item)}"' in html
    assert 'href="https://example.com/NEW-1"' in html  # advertentie-knop
    assert "mailto:" not in html  # geen verwijder-mailto's meer


def test_site_url_via_env(monkeypatch):
    monkeypatch.setenv("KANSEN_SITE_URL", "https://test.example.com/")
    item = _listing("NEW-1", "Nieuwstraat 1, Rotterdam", "2026-07-09")
    assert woning_url(item) == "https://test.example.com/woning/NEW-1/berekening"


def test_geen_nieuwe_kansen_toont_melding_en_sitelink():
    oud = _listing("OLD-1", "Oudstraat 2, Rotterdam", "2026-06-20")
    result = RunResult(alle_actief=[oud], nieuw_actief=[])
    html = build_html_report(result, DAG)
    assert "geen nieuwe kansen" in html
    assert "Oudstraat 2" not in html
    assert 'href="https://kansen.steenhub.nl"' in html
    assert "Geen nieuwe kansen vandaag." in build_text_report(result, DAG)


def test_cijfers_en_sortering_op_eigen_inleg():
    duur = _listing("A", "Duurstraat 1, Rotterdam", "2026-07-09", winst_pm_pp=500.0, eigen_inleg_pp=40_000.0)
    goed = _listing("B", "Goedstraat 1, Rotterdam", "2026-07-09", winst_pm_pp=972.63, eigen_inleg_pp=-12_345.0,
                    oppervlakte_advertentie=120, aantal_kamers_mogelijk=6)
    html = build_html_report(RunResult(alle_actief=[duur, goed], nieuw_actief=[duur, goed]), DAG)
    assert html.index("Goedstraat") < html.index("Duurstraat")
    assert "€973/mnd" in html and "-€12.345" in html and "120 m²" in html
    assert "None" not in html


def test_zonder_cijfers_geen_none():
    item = _listing("NEW-1", "Nieuwstraat 1, Rotterdam", "2026-07-09", prijs=None, bag_oppervlakte=None)
    html = build_html_report(RunResult(alle_actief=[item], nieuw_actief=[item]), DAG)
    assert "None" not in html


def test_wijk_heeft_label_tegen_gmail_adresdetectie():
    item = _listing("NEW-1", "Nieuwstraat 1, Rotterdam", "2026-07-09", wijknaam="Heijplaat")
    html = build_html_report(RunResult(alle_actief=[item], nieuw_actief=[item]), DAG)
    assert "wijk Heijplaat" in html


def test_den_haag_kaart_met_aandachtspunten():
    dh = _listing("DH-1", "Wassenaarseweg 257, Den Haag", "2026-07-09", stad="den_haag", aantal_kamers_mogelijk=8,
                  check_signalen=["geluid", "quotum"])
    html = build_html_report(RunResult(alle_actief=[dh], nieuw_actief=[dh]), DAG)
    assert "Den Haag" in html and "Max bewoners" in html and "2 aandachtspunten" in html


def test_fouten_en_onbekend_adres_worden_getoond():
    onbekend = ListingState(object_id="X", url="https://example.com/x", weergavenaam="", eerst_gezien="2026-07-09",
                            laatst_gezien="2026-07-09", status="onbekend_adres")
    result = RunResult(fouten=["Move.nl niet bereikbaar"], nieuw_onbekend_adres=[onbekend])
    html = build_html_report(result, DAG)
    assert "Move.nl niet bereikbaar" in html and "https://example.com/x" in html
    assert "Move.nl niet bereikbaar" in build_text_report(result, DAG)


def test_geen_dubbel_wijk():
    dh = _listing("DH-1", "Ary Straat 1, Den Haag", "2026-07-09", wijknaam="Wijk 04 Benoordenhout", stad="den_haag")
    html = build_html_report(RunResult(alle_actief=[dh], nieuw_actief=[dh]), DAG)
    assert "wijk 04 Benoordenhout" in html and "wijk Wijk" not in html
