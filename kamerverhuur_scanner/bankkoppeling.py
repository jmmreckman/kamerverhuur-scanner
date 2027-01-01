"""Kiest per pand hoe de betalingen worden uitgelezen: bunq (bunq-IBAN) of Enable Banking
(een andere bank, bv. Rabobank, die gekoppeld is). Eén plek, zodat de betaalcontrole,
winstberekening en afschrijvingsbewaking niet zelf hoeven te weten welke bank het is."""
from __future__ import annotations

from . import enable_banking
from .config import Config
from .models import Pand


def via_enable_banking(config: Config, pand: Pand) -> bool:
    """Niet-bunq rekening waarvoor een (eventueel verlopen) Enable Banking-koppeling bestaat."""
    return (not pand.heeft_bunq_rekening
            and enable_banking.sessie_voor(config.state_dir, pand.bunq_rekening_iban) is not None)


def leesbaar(config: Config, pand: Pand) -> bool:
    """True als de betalingen van dit pand automatisch uit te lezen zijn."""
    return pand.heeft_bunq_rekening or via_enable_banking(config, pand)


def client(config: Config, pand: Pand):
    """Een client met get_incoming_payments/get_outgoing_payments voor dit pand."""
    if pand.heeft_bunq_rekening:
        from .bunq_client import BunqClient
        return BunqClient(config)
    return enable_banking.EnableBankingClient(config.state_dir)
