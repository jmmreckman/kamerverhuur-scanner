"""Huurderwissel midden in de maand en de laatste maand van een contract:
de betaalcontrole verwacht dan pro-rata bedragen (oude huurder t/m zijn
einddatum, nieuwe huurder vanaf zijn ingangsdatum + borg) en telt de betalingen
van beiden mee voor de kamer. Nepnamen/-bedragen."""
from datetime import date
from decimal import Decimal

from kamerverhuur_scanner.config import Config
from kamerverhuur_scanner.matcher import _matches_los, _matches_sterk, betaling_matcht_naam
from kamerverhuur_scanner.models import HistorieRegel, Pand, Payment, Status, Tenant, VertrokkenHuurder
from kamerverhuur_scanner.runner import _pro_rata_tot_en_met, _verwacht_bedrag_voor_maand, run_check
import kamerverhuur_scanner.runner as runner

OUD_IBAN = "NL55BUNQ2000000001"


def _pand() -> Pand:
    return Pand(slug="testpand", naam="Teststraat 1", google_sheet_id="x",
                google_sheet_worksheet="Huurders", history_worksheet="Historie",
                bunq_rekening_iban="NL12BUNQ2012345678")


def _config(tmp_path) -> Config:
    return Config(
        google_service_account_file="fake.json", properties_file="properties.json",
        bunq_conf_file="fake.conf", bunq_environment="PRODUCTION", bunq_api_key=None,
        users_file="users.json", flask_secret_key="test-secret",
        bedrag_tolerantie=Decimal("0.01"), vooruitbetaling_dagen=14, state_dir=str(tmp_path),
    )


def _betaling(bedrag, naam, datum, iban=None, omschrijving="huur"):
    return Payment(bedrag=Decimal(bedrag), valuta="EUR", tegenpartij_naam=naam,
                   tegenpartij_iban=iban, omschrijving=omschrijving, datum=datum)


def test_pro_rata_tot_en_met_einddatum():
    # december 31 dagen, t/m de 13e = 13 dagen
    assert _pro_rata_tot_en_met(Decimal("620.00"), date(2026, 12, 13)) == Decimal("260.00")
    assert _pro_rata_tot_en_met(Decimal("620.00"), date(2026, 12, 31)) == Decimal("620.00")


def test_laatste_maand_na_opzegging_verwacht_pro_rata():
    t = Tenant(row_index=1, naam="Jan Jansen", kamer="Attic", verwacht_bedrag=Decimal("620.00"),
               contract_einddatum="13-12-2026")
    assert _verwacht_bedrag_voor_maand(t, (2026, 12)) == Decimal("260.00")
    assert _verwacht_bedrag_voor_maand(t, (2026, 11)) == Decimal("620.00")
    onbepaald = Tenant(row_index=1, naam="Jan Jansen", kamer="Attic", verwacht_bedrag=Decimal("620.00"),
                       contract_einddatum="onbepaalde tijd")
    assert _verwacht_bedrag_voor_maand(onbepaald, (2026, 12)) == Decimal("620.00")


def test_naam_matching_negeert_diakrieten():
    t = Tenant(row_index=1, naam="Piotr Wiśniewski-Łukasz", kamer="1", verwacht_bedrag=Decimal("1"))
    p = _betaling("1", "WISNIEWSKI LUKASZ", date(2026, 12, 1))
    assert _matches_los(t, p)
    assert _matches_sterk(Tenant(row_index=1, naam="Zoë Müller", kamer="1", verwacht_bedrag=Decimal("1")),
                          _betaling("1", "Zoe Muller", date(2026, 12, 1)))
    assert betaling_matcht_naam("Andrzej Wisniewski", "", "Piotr Wiśniewski")


class FakeSheetWissel:
    def __init__(self, _config, _pand):
        pass

    def get_tenants(self):
        return [Tenant(row_index=7, naam="Piotr Wiśniewski", kamer="Ground floor", verwacht_bedrag=Decimal("620.00"),
                       contract_startdatum="13-12-2026", contract_einddatum="31-07-2027",
                       borg_bedrag=Decimal("1000.00"))]

    def get_geschiedenis(self, kamer):
        return []

    def get_alle_vertrokken_huurders(self):
        return [VertrokkenHuurder(kamer="Ground floor", naam="Jan Jansen", email=None, telefoonnummer=None,
                                  contract_einddatum="13-12-2026", vertrokken_op=date(2026, 12, 5),
                                  iban=OUD_IBAN, verwacht_bedrag=Decimal("620.00"))]

    def write_results(self, results):
        pass

    def upsert_history(self, results, maand):
        pass


class FakeBunqWissel:
    def __init__(self, _config):
        pass

    def get_incoming_payments(self, pand, since):
        return [
            # oude huurder: laatste huur t/m 13 dec (13/31 x 620 = 260)
            _betaling("260.00", "J JANSEN", date(2026, 12, 1), iban=OUD_IBAN),
            # nieuwe huurder (via ouder, zonder Poolse tekens): 19/31 x 620 = 380 + 1000 borg
            _betaling("1380.00", "Andrzej Wisniewski", date(2026, 12, 9),
                      omschrijving="Security deposit and rent December"),
        ]


def test_huurderwissel_telt_beide_betalingen_en_verwacht_beide_delen(monkeypatch, tmp_path):
    monkeypatch.setattr(runner, "SheetClient", FakeSheetWissel)
    monkeypatch.setattr(runner, "BunqClient", FakeBunqWissel)
    _t, results, unmatched = run_check(_config(tmp_path), _pand(), dry_run=True, vandaag=date(2026, 12, 15))

    assert len(results) == 1  # één regel per kamer, de vertrokken huurder is samengevoegd
    r = results[0]
    assert r.tenant.naam == "Piotr Wiśniewski"
    assert r.tenant.verwacht_bedrag == Decimal("1640.00")  # 260 + 380 + 1000
    assert r.ontvangen_bedrag == Decimal("1640.00")
    assert r.status == Status.BETAALD
    assert unmatched == []


class FakeSheetZonderVertrokken(FakeSheetWissel):
    def get_alle_vertrokken_huurders(self):
        return []


def test_zonder_vertrokken_huurder_geen_extra_verwachting(monkeypatch, tmp_path):
    monkeypatch.setattr(runner, "SheetClient", FakeSheetZonderVertrokken)
    monkeypatch.setattr(runner, "BunqClient", FakeBunqWissel)
    _t, results, unmatched = run_check(_config(tmp_path), _pand(), dry_run=True, vandaag=date(2026, 12, 15))
    assert results[0].tenant.verwacht_bedrag == Decimal("1380.00")
    assert results[0].ontvangen_bedrag == Decimal("1380.00")
    assert len(unmatched) == 1  # de betaling van de oude huurder blijft dan los staan


class FakeSheetWisselMetOudeInstap(FakeSheetWissel):
    def get_geschiedenis(self, kamer):
        # instapbetaling (huur + borg) van de VORIGE huurder, maanden eerder - mag
        # niet tellen als "instap van de nieuwe huurder al voldaan"
        return [HistorieRegel(maand="2026-03", kamer=kamer, huurder="Jan Jansen",
                              verwacht_bedrag=Decimal("1620.00"), ontvangen_bedrag=Decimal("1620.00"),
                              status=Status.BETAALD, betaaldatum=date(2026, 3, 1))]


def test_instapbetaling_vorige_huurder_telt_niet_voor_nieuwe(monkeypatch, tmp_path):
    monkeypatch.setattr(runner, "SheetClient", FakeSheetWisselMetOudeInstap)
    monkeypatch.setattr(runner, "BunqClient", FakeBunqWissel)
    _t, results, _u = run_check(_config(tmp_path), _pand(), dry_run=True, vandaag=date(2026, 12, 15))
    assert results[0].tenant.verwacht_bedrag == Decimal("1640.00")
    assert results[0].status == Status.BETAALD


class FakeSheetAchterhaaldeEinddatum(FakeSheetWissel):
    def get_tenants(self):
        # huidige huurder woont er al sinds september; de vorige had op papier nog
        # een contract t/m 1 december - geen wissel in december
        return [Tenant(row_index=7, naam="Piotr Wiśniewski", kamer="Ground floor", verwacht_bedrag=Decimal("620.00"),
                       contract_startdatum="01-09-2026")]

    def get_alle_vertrokken_huurders(self):
        return [VertrokkenHuurder(kamer="Ground floor", naam="Jan Jansen", email=None, telefoonnummer=None,
                                  contract_einddatum="01-12-2026", vertrokken_op=date(2026, 8, 20))]


def test_achterhaalde_einddatum_vorige_huurder_geeft_geen_extra_verwachting(monkeypatch, tmp_path):
    monkeypatch.setattr(runner, "SheetClient", FakeSheetAchterhaaldeEinddatum)
    monkeypatch.setattr(runner, "BunqClient", FakeBunqWissel)
    _t, results, _u = run_check(_config(tmp_path), _pand(), dry_run=True, vandaag=date(2026, 12, 15))
    assert results[0].tenant.verwacht_bedrag == Decimal("620.00")
