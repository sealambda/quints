"""Wise: a provider that fills the statement its own way."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from decimal import Decimal, InvalidOperation

from beancount.core import flags

from .importer import Importer, Movement
from .iso20022 import counterparty, text

_FEE = "FEE-"
_PAYEE = re.compile(
    r"Card transaction of .*? issued by (.+?)(?: \(fee: [^)]*\))?"
    r"|Received money from (.+?) with reference\b.*"
    r"|(?:Sent money to|Paid to) (.+?)(?: with reference .*)?"
)


class WiseImporter(Importer):
    """Importer for Wise's camt.053 export (one file per currency balance).

    - The entry's id is its bank transaction code (``CARD-…``, ``TRANSFER-…``),
      the id the Wise API calls ``referenceNumber``. It becomes ``wise_id:``
      metadata, so a ledger imported from the API's JSON and one imported
      from these files deduplicate against each other.
    - A fee is posted to ``fees_account`` within the transaction it belongs
      to, as the JSON importer drafts it, in both of Wise's layouts: the
      default one carries it inside the entry (``Chrgs``), "fees shown
      separately" as an entry of its own (``FEE-<id>``). A separate fee whose
      entry is not in the file is drafted on its own.
    - The payee is read from Wise's booking text where no party is given, and
      the payment reference of an outgoing payment is added to the narration.
    - A conversion is one entry per balance. Both are marked ``conversion``,
      for ``beangulp_wise.merge_conversions`` to join.
    - ``account_map`` maps each balance's currency to its ledger account.
    """

    def __init__(
        self,
        account_map: dict[str, str],
        *,
        fees_account: str | None = None,
        holder: str | None = None,
        meta_key: str = "wise_id",
        payee_rules: Sequence[tuple[str, str, str]] = (),
        review_flag: str = flags.FLAG_WARNING,
    ):
        super().__init__("", meta_key=meta_key, payee_rules=payee_rules, review_flag=review_flag)
        self._accounts = dict(account_map)
        self._holder = holder
        self.fees_account = fees_account

    def ledger_account(self, statement: ET.Element) -> str | None:
        # Wise gives no BIC: it is known by its name.
        if not text(statement, "Acct/Svcr/FinInstnId/Nm").startswith("Wise"):
            return None
        if self._holder and text(statement, "Acct/Ownr/Nm") != self._holder:
            return None
        return self._accounts.get(text(statement, "Acct/Ccy"))

    def reference(self, entry: ET.Element) -> str:
        return text(entry, "BkTxCd/Prtry/Cd")

    def booking_text(self, entry: ET.Element) -> str:
        """The description, with the payment reference where Wise leaves it out.

        An incoming transfer's text ends in its reference, in full. For any
        other entry the reference exists only as ``NtryRef``, cut to 35
        characters.
        """
        described = text(entry, "AddtlNtryInf")
        reference = text(entry, "NtryRef")
        if not reference or reference in described or described.startswith("Received money from"):
            return described
        return f"{described} with reference {reference}"

    def charge(self, entry: ET.Element, currency: str) -> Decimal:
        charge = entry.find("Chrgs/TtlChrgsAndTaxAmt")
        if charge is None or charge.get("Ccy") != currency:
            return Decimal(0)
        try:
            return Decimal(charge.text or "0")
        except InvalidOperation:
            raise ValueError("an entry has an unreadable charge") from None

    def payee(self, transaction: ET.Element | None, amount: Decimal, booking_text: str) -> str:
        named = counterparty(transaction, amount)
        if named:
            return named
        if booking_text.startswith(("Wise Charges for:", "Converted ")):
            return "Wise"
        match = _PAYEE.fullmatch(booking_text)
        return next((group for group in match.groups() if group), "") if match else ""

    def movements(self, statement: ET.Element) -> list[Movement]:
        moved = super().movements(statement)
        debits: dict[str, list[Movement]] = {}
        for movement in moved:
            if movement.narration.startswith("Converted "):
                movement.meta["conversion"] = "true"  # read by beangulp_wise.merge_conversions
            if movement.amount < 0:
                debits.setdefault(movement.reference, []).append(movement)
        kept: list[Movement] = []
        for movement in moved:
            charged = debits.get(movement.reference.removeprefix(_FEE), [])
            if movement.reference.startswith(_FEE) and movement.amount < 0 and len(charged) == 1:
                charged[0].amount += movement.amount
                charged[0].fee -= movement.amount
            else:
                kept.append(movement)
        return kept

    def counter(self, movement: Movement) -> tuple[str, str] | None:
        # Both legs of a conversion are joined into one transaction, not booked by a rule.
        return None if "conversion" in movement.meta else super().counter(movement)
