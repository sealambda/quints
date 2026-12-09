"""UBS: what its statements do beyond the standard."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from decimal import Decimal

from .importer import Importer
from .iso20022 import servicer


class UbsImporter(Importer):
    """Importer for a UBS account: :class:`Importer`, plus the payee of a card payment.

    UBS names the merchant of a card payment only in the booking text
    (``Debit card payment // card // merchant``), so its last part is the
    payee where the statement names no party.

    Only statements UBS issued are accepted: those whose servicer's BIC
    starts with ``UBSW``.
    """

    def ledger_account(self, statement: ET.Element) -> str | None:
        if not servicer(statement).startswith("UBSW"):
            return None
        return super().ledger_account(statement)

    def payee(self, transaction: ET.Element | None, amount: Decimal, booking_text: str) -> str:
        named = super().payee(transaction, amount, booking_text)
        if named or " // " not in booking_text:
            return named
        return booking_text.rsplit(" // ", 1)[1]
