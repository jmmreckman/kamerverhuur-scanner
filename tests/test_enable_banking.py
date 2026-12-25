"""Tests voor de Enable Banking-koppeling (Rabobank e.d.): omzetten van transacties,
cache/verversen (PSD2: max 4 opvragingen per dag) en de keuze bunq vs. Enable Banking.
Geen netwerk: _haal_transacties wordt vervangen."""
import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

from kamerverhuur_scanner import bankkoppeling
from kamerverhuur_scanner import enable_banking as eb

IBAN = "NL00RABO0000000001"


def _tx(bedrag, richting, datum, naam="Jan Jansen", iban="NL55BUNQ2000000001", ref=None, oms="Huur"):
    partij = "debtor" if richting == "CRDT" else "creditor"
    t = {"transaction_amount": {"amount": str(bedrag), "currency": "EUR"},
         "credit_debit_indicator": richting, "booking_date": datum, "status": "BOOK",
         partij: {"name": naam}, partij + "_account": {"iban": iban},
         "remittance_information": [oms]}
    if ref:
        t["entry_reference"] = ref
    return t


def _koppel(tmp_path, geldig_tot="2099-01-01T00:00:00+00:00"):
    eb._schrijf_json(eb.map_(str(tmp_path)) / "sessies.json",
                     {IBAN: {"session_id": "s1", "uid": "u1", "geldig_tot": geldig_tot}})


def test_naar_payment_inkomend_en_uitgaand():
    inkomend, p = eb.naar_payment(_tx("650.00", "CRDT", "2026-12-01"))
    assert inkomend and p.bedrag == Decimal("650.00") and p.tegenpartij_naam == "Jan Jansen"
    assert p.tegenpartij_iban == "NL55BUNQ2000000001" and p.datum == date(2026, 12, 1)
    uit, q = eb.naar_payment(_tx("-120.50", "DBIT", "2026-12-02", naam="Energie BV"))
    assert not uit and q.bedrag == Decimal("120.50") and q.tegenpartij_naam == "Energie BV"
    assert eb.naar_payment({**_tx("1", "CRDT", "2026-12-01"), "status": "PDNG"}) is None


def test_koppeling_geldigheid(tmp_path):
    assert not eb.is_gekoppeld(str(tmp_path), IBAN)
    _koppel(tmp_path)
    assert eb.is_gekoppeld(str(tmp_path), "nl00 rabo 0000 0000 01")
    _koppel(tmp_path, "2020-01-01T00:00:00+00:00")
    assert not eb.is_gekoppeld(str(tmp_path), IBAN)
    assert eb.sessie_voor(str(tmp_path), IBAN) is not None


def test_cache_ververst_hooguit_eens_per_paar_uur(tmp_path, monkeypatch):
    aanroepen = []

    def fake(state_dir, uid, vanaf):
        aanroepen.append(vanaf)
        return [_tx("650", "CRDT", "2026-12-01", ref="a")] if len(aanroepen) == 1 else [
            _tx("650", "CRDT", "2026-12-01", ref="a"), _tx("700", "CRDT", "2026-12-03", ref="b")]

    monkeypatch.setattr(eb, "_haal_transacties", fake)
    nu = datetime(2026, 12, 5, 8, 0, tzinfo=timezone.utc)
    assert len(eb.transacties(str(tmp_path), "u1", nu=nu)) == 1
    assert aanroepen[0] == nu.date() - timedelta(days=eb.TERUGBLIK_DAGEN)
    # binnen het ververs-venster: geen nieuwe opvraging
    assert len(eb.transacties(str(tmp_path), "u1", nu=nu + timedelta(hours=1))) == 1
    assert len(aanroepen) == 1
    # daarna: alleen het recente stuk opnieuw, samengevoegd zonder dubbelen
    later = nu + timedelta(hours=eb.VERVERS_UUR + 1)
    assert len(eb.transacties(str(tmp_path), "u1", nu=later)) == 2
    assert aanroepen[1] == date(2026, 12, 1) - timedelta(days=eb.OVERLAP_DAGEN)


def test_cache_valt_terug_bij_fout(tmp_path, monkeypatch):
    monkeypatch.setattr(eb, "_haal_transacties", lambda *a: [_tx("650", "CRDT", "2026-12-01", ref="a")])
    nu = datetime(2026, 12, 5, tzinfo=timezone.utc)
    eb.transacties(str(tmp_path), "u1", nu=nu)

    def stuk(*a):
        raise eb.EnableBankingError("bank plat")

    monkeypatch.setattr(eb, "_haal_transacties", stuk)
    assert len(eb.transacties(str(tmp_path), "u1", nu=nu + timedelta(days=1))) == 1


def test_client_filtert_richting_en_datum(tmp_path, monkeypatch):
    _koppel(tmp_path)
    monkeypatch.setattr(eb, "_haal_transacties", lambda *a: [
        _tx("650", "CRDT", "2026-12-01", ref="a"), _tx("-80", "DBIT", "2026-12-02", ref="b"),
        _tx("650", "CRDT", "2026-10-01", ref="c")])
    pand = SimpleNamespace(naam="Rabo-pand", bunq_rekening_iban=IBAN)
    c = eb.EnableBankingClient(str(tmp_path))
    assert [p.bedrag for p in c.get_incoming_payments(pand, since=date(2026, 11, 18))] == [Decimal("650")]
    assert [p.bedrag for p in c.get_outgoing_payments(pand, since=date(2026, 11, 18))] == [Decimal("80")]


def test_bankkoppeling_kiest_bunq_of_enable_banking(tmp_path):
    config = SimpleNamespace(state_dir=str(tmp_path))
    bunq_pand = SimpleNamespace(heeft_bunq_rekening=True, bunq_rekening_iban="NL55BUNQ2000000001")
    rabo = SimpleNamespace(heeft_bunq_rekening=False, bunq_rekening_iban=IBAN)
    assert bankkoppeling.leesbaar(config, bunq_pand)
    assert not bankkoppeling.leesbaar(config, rabo)
    _koppel(tmp_path)
    assert bankkoppeling.leesbaar(config, rabo)
    assert isinstance(bankkoppeling.client(config, rabo), eb.EnableBankingClient)


def test_rond_koppeling_af_bewaart_per_iban(tmp_path, monkeypatch):
    monkeypatch.setattr(eb, "_verzoek", lambda *a, **k: {
        "session_id": "s9", "access": {"valid_until": "2027-06-01T00:00:00+00:00"},
        "accounts": [{"uid": "u9", "account_id": {"iban": IBAN}}]})
    assert eb.rond_koppeling_af(str(tmp_path), "code") == [IBAN]
    opgeslagen = json.loads((eb.map_(str(tmp_path)) / "sessies.json").read_text())
    assert opgeslagen[IBAN]["uid"] == "u9"
    assert eb.geldig_tot(opgeslagen[IBAN]) == date(2027, 6, 1)
