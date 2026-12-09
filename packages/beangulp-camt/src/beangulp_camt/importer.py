"""The standard importer: what an ISO 20022 account report says, drafted for beancount.

:class:`Importer` reads only what the standard defines, so it serves any bank
that follows it. What a bank or a provider does its own way belongs in a
subclass that overrides the methods under "what a specialisation may change";
:mod:`beangulp_camt.ubs` and :mod:`beangulp_camt.wise` are two, written
against nothing but those methods and :mod:`beangulp_camt.iso20022`.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from datetime import date as Date
from datetime import datetime, timedelta
from decimal import Decimal

import beangulp
from beancount.core import data, flags
from beancount.core.amount import Amount

from .iso20022 import (
    account_id,
    counterparty,
    counterparty_account,
    day,
    remittance,
    signed,
    statements,
    text,
)

_STAMP = re.compile(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.\d+)?(Z|[+-]\d\d:\d\d)?")
_ZERO = Decimal(0)
# What a bank writes where the standard wants a reference and it has none.
_NO_REFERENCE = {"NOTPROVIDED", "NONREF"}


@dataclass
class Movement:
    """What one entry, or one payment of a collective entry, moved on the account."""

    date: Date  # the booking date
    amount: Decimal  # signed; a debit is negative
    currency: str
    reference: str = ""  # the bank's id for it: what a re-import is recognised by
    payee: str = ""
    narration: str = ""
    rule_text: str = ""  # everything a payee rule may match
    fee: Decimal = _ZERO  # the part of ``amount`` that is the bank's own charge
    time: str = ""  # the booking timestamp as written: orders the movements of a day
    meta: dict[str, str] = field(default_factory=dict[str, str])  # more metadata for the draft


class Importer(beangulp.Importer):
    """Importer for one bank account's ISO 20022 statements (camt.053, .052, .054)."""

    def __init__(
        self,
        account: str,
        *,
        iban: str | None = None,
        currency: str | None = None,
        messages: Collection[str] = ("camt.053",),
        meta_key: str = "camt_ref",
        payee_rules: Sequence[tuple[str, str, str]] = (),
        review_flag: str = flags.FLAG_WARNING,
    ):
        self._account = account
        # The IBAN, or the bank's own account id where it gives no IBAN. Its start
        # is enough: some banks and exports append a suffix to it.
        self._iban = re.sub(r"\s", "", iban).upper() if iban else None
        self._currency = currency
        self._messages = messages
        self._meta_key = meta_key
        self._rules = [
            (re.compile(pattern, re.IGNORECASE), acct, flag) for pattern, acct, flag in payee_rules
        ]
        self._review_flag = review_flag
        # Where ``charge()`` is posted. The standard importer finds no charge.
        self.fees_account: str | None = None

    # ── what a specialisation may change ─────────────────────────────────────

    def read(self, filepath: str) -> list[ET.Element]:
        """The statements in a file, as :func:`beangulp_camt.iso20022.statements` finds them.

        Override for a file that is not an ISO 20022 document but holds the
        same statements (Italy's CBI wraps them in elements of its own).
        """
        return statements(filepath, self._messages)

    def ledger_account(self, statement: ET.Element) -> str | None:
        """The ledger account a statement is drafted on; None if it is not this importer's."""
        if self._iban and not account_id(statement).startswith(self._iban):
            return None
        if self._currency and text(statement, "Acct/Ccy") not in ("", self._currency):
            return None
        return self._account

    def reference(self, entry: ET.Element) -> str:
        """The bank's unique id for an entry; "" if it gives none.

        The entry's ``AcctSvcrRef``, else that of its one transaction: a
        guideline may require the one and leave the other optional. An entry
        without a reference is drafted on every import.
        """
        details = entry.findall("NtryDtls/TxDtls")
        own = _given(text(entry, "AcctSvcrRef"))
        if own or len(details) != 1:
            return own
        return _given(text(details[0], "Refs/AcctSvcrRef"))

    def booking_text(self, entry: ET.Element) -> str:
        """The bank's own description of an entry."""
        return text(entry, "AddtlNtryInf")

    def payee(self, transaction: ET.Element | None, amount: Decimal, booking_text: str) -> str:
        """Who was paid or who paid. ``transaction`` is None for an entry without details."""
        return counterparty(transaction, amount)

    def charge(self, entry: ET.Element, currency: str) -> Decimal:
        """The bank's own charge within an entry's amount, posted to ``fees_account``.

        None here: the standard does not say that ``Chrgs`` is part of the amount.
        """
        return _ZERO

    def movements(self, statement: ET.Element) -> list[Movement]:
        """What the booked entries of a statement moved, a collective entry split.

        Override to work on a statement as a whole: join entries that belong
        together, drop some, add metadata.
        """
        moved: list[Movement] = []
        for entry in statement.findall("Ntry"):
            if (text(entry, "Sts/Cd", "Sts", "Sts/Prtry") or "BOOK") != "BOOK":
                continue  # pending or informational: not on the account yet
            total = signed(entry)
            amount = entry.find("Amt")
            currency = (amount.get("Ccy") if amount is not None else None) or text(
                statement, "Acct/Ccy"
            )
            booked = day(entry.find("BookgDt")) or day(entry.find("ValDt"))
            if not currency or booked is None:
                raise ValueError("an entry has no currency or no date")
            booking_text = self.booking_text(entry)
            parts = _parts(entry, total, currency)
            references = _references(self.reference(entry), [detail for detail, _ in parts])
            for (detail, number), reference in zip(parts, references, strict=True):
                if not number:
                    continue  # zero-amount service closings are noise
                payee = self.payee(detail, number, booking_text)
                # A name is spelled as the payer typed it; the account does not vary.
                party = "\n".join(filter(None, (payee, counterparty_account(detail, number))))
                narration = remittance(detail) or text(detail, "AddtlTxInf") or booking_text
                moved.append(
                    Movement(
                        date=booked,
                        amount=number,
                        currency=currency,
                        reference=reference,
                        payee=payee,
                        narration=narration,
                        rule_text=f"{party}\n{narration}\n{booking_text}",
                        fee=self.charge(entry, currency) if len(parts) == 1 else _ZERO,
                        time=text(entry, "BookgDt/DtTm"),
                    )
                )
        return moved

    def counter(self, movement: Movement) -> tuple[str, str] | None:
        """The counter account and the flag of the first payee rule that matches."""
        for pattern, account, flag in self._rules:
            if pattern.search(movement.rule_text):
                return account, flag
        return None

    # ── beangulp interface ───────────────────────────────────────────────────

    def _claimed(self, filepath: str) -> list[tuple[ET.Element, str]]:
        """The file's statements that are this importer's, each with its ledger account."""
        return [
            (statement, account)
            for statement in self.read(filepath)
            if (account := self.ledger_account(statement)) is not None
        ]

    def identify(self, filepath: str) -> bool:
        return bool(self._claimed(filepath))

    def account(self, filepath: str) -> str:
        claimed = self._claimed(filepath)
        return claimed[0][1] if claimed else ""

    def date(self, filepath: str) -> Date | None:
        days = [
            closing
            for statement, _ in self._claimed(filepath)
            for bal in statement.findall("Bal")
            if text(bal, "Tp/CdOrPrtry/Cd") == "CLBD" and (closing := day(bal.find("Dt")))
        ]
        return max(days, default=None)

    def filename(self, filepath: str) -> str:
        return "statement.xml"

    def deduplicate(self, entries: data.Entries, existing: data.Entries) -> None:
        """Nothing to mark: ``extract()`` already skipped what the ledger holds.

        beangulp's default compares date and amount, not references, and
        comments out a second payment of the same amount a day after the first.
        """

    def extract(self, filepath: str, existing: data.Entries) -> data.Entries:
        claimed = self._claimed(filepath)
        accounts = {account_id(statement) for statement, _ in claimed}
        if not self._iban and len(accounts) > 1:
            raise ValueError(
                f"{filepath}: statements for {len(accounts)} accounts "
                f"({', '.join(sorted(accounts))}); pass iban= to pick one"
            )
        booked = _existing_references(existing, self._meta_key)

        entries: data.Entries = []
        balances: list[data.Balance] = []
        for statement, account in claimed:
            try:
                moved = self.movements(statement)
                balances += _closing(statement, account, filepath)
            except ValueError as error:
                raise ValueError(f"{filepath}: {error}") from None
            # Oldest first, so that of two entries sharing a reference (a card
            # hold and its release) the one booked earlier is the one skipped.
            for movement in sorted(moved, key=lambda m: (m.date, m.time)):
                if movement.reference and booked[movement.reference] > 0:
                    booked[movement.reference] -= 1
                    continue
                entries.append(self._transaction(movement, account, filepath, len(entries)))
        entries.sort(key=lambda e: e.date)
        return entries + balances

    def _transaction(
        self, movement: Movement, account: str, filepath: str, index: int
    ) -> data.Transaction:
        meta = data.new_metadata(filepath, index)
        if movement.reference:
            meta[self._meta_key] = movement.reference
        meta.update(movement.meta)
        cash = movement.amount
        currency = movement.currency
        postings = [data.Posting(account, Amount(cash, currency), None, None, None, None)]
        # Only a posted fee comes off the counter leg, or it won't balance.
        posted_fee = _ZERO
        if movement.fee and self.fees_account:
            fee = Amount(movement.fee, currency)
            postings.append(data.Posting(self.fees_account, fee, None, None, None, None))
            posted_fee = movement.fee
        flag = self._review_flag
        if rule := self.counter(movement):
            counter, flag = rule
            units = Amount(-cash - posted_fee, currency)
            postings.append(data.Posting(counter, units, None, None, None, None))
        return data.Transaction(
            meta,
            movement.date,
            flag,
            movement.payee,
            movement.narration,
            data.EMPTY_SET,
            data.EMPTY_SET,
            postings,
        )


def _parts(
    entry: ET.Element, total: Decimal, currency: str
) -> list[tuple[ET.Element | None, Decimal]]:
    """One ``(transaction, amount)`` per payment the entry stands for.

    A collective booking is split only when every transaction carries an
    amount in the account currency and they add up to the entry. Otherwise
    the entry is booked whole, so the statement's balance always holds.
    """
    details = entry.findall("NtryDtls/TxDtls")
    if len(details) < 2:
        return [(details[0] if details else None, total)]
    indicator = text(entry, "CdtDbtInd")
    amounts: list[Decimal] = []
    for detail in details:
        # Version .02 gives a transaction's amount only among its amount details.
        holder = detail if detail.find("Amt") is not None else detail.find("AmtDtls/TxAmt")
        amount = holder.find("Amt") if holder is not None else None
        if holder is None or amount is None or amount.get("Ccy") != currency:
            return [(None, total)]
        amounts.append(signed(holder, indicator))
    if sum(amounts, _ZERO) != total:
        return [(None, total)]
    return list(zip(details, amounts, strict=True))


def _references(reference: str, details: Sequence[ET.Element | None]) -> list[str]:
    """The reference of each part of an entry.

    The payments of a collective entry are told apart by the bank's reference
    for each transaction where every one has its own (the Swiss guideline
    requires it), else by their position: ``<reference>/1``, ``/2``, …
    """
    if len(details) < 2:
        return [reference]
    own = [_given(text(detail, "Refs/AcctSvcrRef")) for detail in details]
    if len(set(own) - {""}) == len(details):
        return own
    return [f"{reference}/{n}" if reference else "" for n in range(1, len(details) + 1)]


def _given(reference: str) -> str:
    return "" if reference in _NO_REFERENCE else reference


def _instant(written: str) -> datetime | None:
    match = _STAMP.fullmatch(written)
    if not match:
        return None
    try:
        return datetime.fromisoformat(match[1] + (match[2] or "").replace("Z", "+00:00"))
    except ValueError:  # an hour 24, as older statements wrote the end of a day
        return None


def _closing(statement: ET.Element, account: str, filepath: str) -> list[data.Balance]:
    """The closing booked balance as an assertion, when it can be made.

    beancount asserts a balance at the start of a day. A balance given by date
    is the one at the end of that day, so it is asserted the day after; one
    given at midnight is already the start of its day. A balance dated after
    the file was created (an export that runs to today) is not final and is
    left out. So is the interim balance of a page of a long statement. A
    report during the day or a notification has no closing balance.
    """
    created = _instant(text(statement, "CreDtTm"))
    balances: list[data.Balance] = []
    for bal in statement.findall("Bal"):
        if text(bal, "Tp/CdOrPrtry/Cd") != "CLBD" or text(bal, "Tp/SubTp/Cd") == "INTM":
            continue
        closing = day(bal.find("Dt"))
        amount = bal.find("Amt")
        currency = amount.get("Ccy") if amount is not None else None
        if closing is None or not currency:
            continue
        stamp = text(bal, "Dt/DtTm")
        at = _instant(stamp)
        if at and created and (at.tzinfo is None) == (created.tzinfo is None) and at > created:
            continue
        if not (stamp and stamp[11:19] == "00:00:00"):
            closing += timedelta(days=1)
        units = Amount(signed(bal), currency)
        balances.append(
            data.Balance(data.new_metadata(filepath, 0), closing, account, units, None, None)
        )
    return balances


def _existing_references(existing: data.Entries, meta_key: str) -> Counter[str]:
    """How often each reference is booked — on a transaction or on a posting."""
    refs: Counter[str] = Counter()
    for entry in existing or []:
        metas = [getattr(entry, "meta", None)]
        metas += [posting.meta for posting in getattr(entry, "postings", ()) or ()]
        for meta in metas:
            value = (meta or {}).get(meta_key)
            if isinstance(value, str):
                refs[value] += 1
    return refs
