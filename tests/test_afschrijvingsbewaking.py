"""Tests voor kamerverhuur_scanner/afschrijvingsbewaking.py - een vaste
afschrijving (hypotheek, energie, ...) die een paar werkdagen na de normale
datum ontbreekt, bv. omdat hij van de rekening van een ander pand ging."""
import json
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from kamerverhuur_scanner import afschrijvingsbewaking as ab
from kamerverhuur_scanner.models import Payment

DOMIVEST = "NL00DOMI0000000001"


def _b(datum: str, bedrag: str, iban: str = DOMIVEST, naam: str = "ONTVANGSTEN DOMIVEST") -> Payment:
    return Payment(
        bedrag=Decimal(bedrag), valuta="EUR", tegenpartij_naam=naam, tegenpartij_iban=iban,
        omschrijving="", datum=date.fromisoformat(datum),
    )


def _scenario():
    """Het echte geval van nov 2026: de Dordtselaan-hypotheek (943) ging op 28-11
    van de Mahoniestraat-rekening; Domivest int voor alle panden vanaf dezelfde IBAN."""
    mahonie = [_b(d, "1751") for d in ("2026-07-30", "2026-08-28", "2026-09-29", "2026-10-29", "2026-11-27")]
    mahonie.append(_b("2026-11-28", "943"))
    dordt = [_b(d, "943") for d in ("2026-07-30", "2026-08-28", "2026-09-29", "2026-10-29")]
    dordt += [_b(d, "37.65", "NL00YOUF", "Youfone") for d in ("2026-08-21", "2026-09-22", "2026-10-21", "2026-11-23")]
    baumann = [_b(d, "1355") for d in ("2026-07-30", "2026-08-28", "2026-09-29", "2026-10-29", "2026-11-28")]
    return {"mahoniestraat": mahonie, "dordtselaan": dordt, "baumannlaan": baumann}


def test_ontbrekende_hypotheek_wordt_gevonden_met_verkeerde_rekening():
    gevonden = ab.zoek_ontbrekende_afschrijvingen(_scenario(), date(2026, 12, 3))
    assert len(gevonden) == 1
    o = gevonden[0]
    assert o.pand_slug == "dordtselaan"
    assert o.normaal_bedrag == Decimal("943.00")
    assert o.maand == "2026-12"
    assert [(e.pand_slug, e.datum, e.bedrag) for e in o.elders] == [
        ("mahoniestraat", date(2026, 11, 28), Decimal("943")),
    ]


def test_binnen_de_marge_nog_geen_melding():
    # normaal rond 29-11; op 1-12 (eerste werkdag erna + spreiding) nog geen alarm
    assert ab.zoek_ontbrekende_afschrijvingen(_scenario(), date(2026, 12, 1)) == []


def test_halverwege_de_maand_ook_niets_als_alles_er_is():
    assert ab.zoek_ontbrekende_afschrijvingen(_scenario(), date(2026, 11, 20)) == []


def test_ander_bedrag_telt_gewoon_als_afgeschreven():
    """Energie kan omhoog/omlaag: alleen óf er iets is afgeschreven telt."""
    data = _scenario()
    data["dordtselaan"].append(_b("2026-11-28", "1100"))
    data["mahoniestraat"] = [b for b in data["mahoniestraat"] if b.bedrag != Decimal("943")]
    assert ab.zoek_ontbrekende_afschrijvingen(data, date(2026, 12, 3)) == []


def test_genegeerde_last_wordt_niet_bewaakt():
    data = _scenario()
    gevonden = ab.zoek_ontbrekende_afschrijvingen(
        data, date(2026, 12, 3), {"dordtselaan": {DOMIVEST.lower()}},
    )
    assert gevonden == []


def test_gestopte_last_geeft_geen_melding_meer():
    """Een abonnement dat al twee maanden weg is, wordt niet meer bewaakt."""
    data = {"p": [_b(d, "20", "NL00ODIDO", "Odido") for d in ("2026-06-21", "2026-07-21", "2026-08-21", "2026-09-21")]}
    assert ab.zoek_ontbrekende_afschrijvingen(data, date(2026, 12, 3)) == []


def test_afschrijving_begin_van_de_maand():
    data = {"p": [_b(d, "146", "NL00ZEK", "Zekerheid") for d in ("2026-09-02", "2026-10-02", "2026-11-02")]}
    assert ab.zoek_ontbrekende_afschrijvingen(data, date(2026, 12, 3)) == []  # 2-12 + 2 werkdagen = 4-12
    gevonden = ab.zoek_ontbrekende_afschrijvingen(data, date(2026, 12, 4))
    assert [o.verwacht_op for o in gevonden] == [date(2026, 12, 2)]


def test_mail_noemt_pand_bedrag_en_verkeerde_rekening():
    o = ab.zoek_ontbrekende_afschrijvingen(_scenario(), date(2026, 12, 3))[0]
    panden = {
        "dordtselaan": SimpleNamespace(slug="dordtselaan", naam="Dordtselaan 181C-02", bunq_rekening_iban="NL05BUNQ1"),
        "mahoniestraat": SimpleNamespace(slug="mahoniestraat", naam="Mahoniestraat 15", bunq_rekening_iban="NL05BUNQ2"),
    }
    onderwerp, tekst = ab.bouw_mail(panden["dordtselaan"], [o], panden)
    assert "Dordtselaan 181C-02" in onderwerp
    assert "€943,00" in tekst
    assert "van de rekening van Mahoniestraat 15" in tekst
    assert "bunq" in tekst


def test_controleer_en_meld_mailt_een_keer_per_maand(tmp_path, monkeypatch):
    import kamerverhuur_scanner.bunq_client as bunq_module
    import kamerverhuur_scanner.mailer as mailer_module

    data = _scenario()

    class FakeBunq:
        def __init__(self, _config):
            pass

        def get_outgoing_payments(self, pand, since):
            return data[pand.slug]

        def get_incoming_payments(self, pand, since):
            return []

    verstuurd = []
    monkeypatch.setattr(bunq_module, "BunqClient", FakeBunq)
    monkeypatch.setattr(mailer_module, "verstuur_email", lambda config, aan, onderwerp, tekst, bcc=None: verstuurd.append((aan, onderwerp, bcc)))
    users = tmp_path / "users.json"
    users.write_text(json.dumps({"justin": {"email": "justin@example.com", "alle_panden": False, "panden": ["dordtselaan"]}}))
    config = SimpleNamespace(
        state_dir=str(tmp_path), users_file=str(users),
        email_bcc_beheerder=[], email_bcc=["beheerder@example.com"],
    )
    panden = [
        SimpleNamespace(slug=s, naam=s.title(), bunq_rekening_iban="NL..BUNQ", heeft_bunq_rekening=True)
        for s in data
    ] + [SimpleNamespace(slug="rabo", naam="Rabo", bunq_rekening_iban="", heeft_bunq_rekening=False)]

    nieuw = ab.controleer_en_meld(config, panden, vandaag=date(2026, 12, 3))
    assert len(nieuw) == 1
    # alleen naar de beheerder, niet naar een mede-beheerder met pandtoegang
    assert verstuurd == [("beheerder@example.com", verstuurd[0][1], [])]
    assert "Dordtselaan" in verstuurd[0][1]

    # dag later: zelfde melding niet nog eens
    assert ab.controleer_en_meld(config, panden, vandaag=date(2026, 12, 4)) == []
    assert len(verstuurd) == 1


def test_in_bunq_verplaatste_betaling_telt_bij_het_juiste_pand():
    """Na 'Payment moved from Mahoniestraat 15 to Dordtselaan': de hypotheek telt
    weer bij Dordtselaan (geen melding meer) en niet meer dubbel bij Mahoniestraat."""
    from kamerverhuur_scanner import winst

    data = _scenario()
    verplaatst = "Payment moved from Mahoniestraat 15 to Dordtselaan"
    terugboeking = Payment(bedrag=Decimal("943"), valuta="EUR", tegenpartij_naam="J. Eigenaar",
                           tegenpartij_iban="NL05BUNQ2", omschrijving=verplaatst, datum=date(2026, 12, 3))
    data["mahoniestraat"] = winst.corrigeer_verplaatste_betalingen(data["mahoniestraat"], [terugboeking])
    data["dordtselaan"] = winst.corrigeer_verplaatste_betalingen(
        data["dordtselaan"] + [Payment(bedrag=Decimal("943"), valuta="EUR", tegenpartij_naam="J. Eigenaar",
                                       tegenpartij_iban="NL05BUNQ1", omschrijving=verplaatst, datum=date(2026, 12, 3))],
        [],
    )
    # Mahoniestraat: de verkeerde 943 is weg, de eigen 1751 staat er nog
    assert [b.bedrag for b in data["mahoniestraat"] if b.datum >= date(2026, 11, 1)] == [Decimal("1751")]
    # Dordtselaan: de verplaatste boeking telt als Domivest-afschrijving
    dec = [b for b in data["dordtselaan"] if b.datum == date(2026, 12, 3)]
    assert dec[0].tegenpartij_iban == DOMIVEST and dec[0].bedrag == Decimal("943")
    assert ab.zoek_ontbrekende_afschrijvingen(data, date(2026, 12, 4)) == []
    # en de winstberekening ziet weer één nette hypotheek per pand
    lasten = {l.omschrijving: l.bedrag for l in winst.herken_terugkerende_lasten(data["mahoniestraat"])}
    assert lasten["ONTVANGSTEN DOMIVEST"] == Decimal("1751.00")
