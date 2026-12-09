"""beangulp importers for ISO 20022 camt.053 bank statements.

:class:`Importer` reads the statement a bank delivers for one account, in any
message version (``camt.053.001.02`` … ``.10`` differ only in where a few
fields sit, and each is read wherever it is):

- Every booked entry (``Ntry``) becomes a transaction draft dated by its
  **booking date**, the date the closing balance counts it on. Pending and
  zero-amount entries are skipped.
- The bank's entry reference (``AcctSvcrRef``) becomes metadata (``camt_ref:``
  by default). ``extract()`` skips references already in the existing ledger,
  so re-running an import is safe.
- A collective booking is split into its transactions (references
  ``<ref>/1``, ``<ref>/2``, …) when they add up to the entry, so each payment
  can clear its own invoice; otherwise the entry is drafted whole.
- The payee is the counterparty the bank names; the narration is what the
  payer wrote (free text, QR or creditor reference), or the booking text.
- The closing balance (``CLBD``) becomes a ``balance`` assertion.
- ``payee_rules`` — an iterable of ``(regex, account, flag)`` — draft the
  counter leg; anything unmatched keeps the review flag and the cash leg only.
  A rule is matched against the payee, the counterparty's account (its IBAN,
  where it has one), the narration and the booking text.

:class:`WiseImporter` reads Wise's export, which fills the same format its own
way: no entry reference (the id sits in the bank transaction code), fees as
separate entries, and the counterparty mostly in the booking text.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date as Date
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation

import beangulp
from beancount.core import data, flags
from beancount.core.amount import Amount

__all__ = ["Importer", "WiseImporter"]

_NAMESPACE = re.compile(r"urn:iso:std:iso:20022:tech:xsd:camt\.053\.001\.\d+")
_STAMP = re.compile(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.\d+)?(Z|[+-]\d\d:\d\d)?")
_ZERO = Decimal(0)


class _NoDoctype(ET.TreeBuilder):
    """A statement has no DTD; refusing one rules out entity attacks on any Expat."""

    def doctype(self, *_: object) -> None:
        raise ValueError("a document type declaration is not accepted in a statement")


def _load(filepath: str) -> ET.Element | None:
    """The file's ``Document`` with namespaces stripped; None if it is not camt.053."""
    try:
        with open(filepath, "rb") as f:
            # beangulp offers every file in a directory: sniff before parsing.
            # shortcut: UTF-8 only (what banks send); read the encoding if one is not.
            if not _NAMESPACE.search(f.read(4096).decode("utf-8", "replace")):
                return None
            f.seek(0)
            parser = ET.XMLParser(target=_NoDoctype())  # noqa: S314 — a DOCTYPE is refused
            root = ET.parse(f, parser).getroot()  # noqa: S314 — a DOCTYPE is refused
    except (OSError, ET.ParseError, ValueError):
        return None
    namespace, _, name = root.tag.removeprefix("{").partition("}")
    if name != "Document" or not _NAMESPACE.fullmatch(namespace):
        return None
    for element in root.iter():
        element.tag = element.tag.rpartition("}")[2]
    return root


def _text(element: ET.Element | None, *paths: str) -> str:
    """Whitespace-normalised text of the first path that has any; "" if none has."""
    if element is None:
        return ""
    for path in paths:
        found = element.find(path)
        if found is not None and found.text and found.text.strip():
            return " ".join(found.text.split())
    return ""


def _texts(element: ET.Element, path: str) -> list[str]:
    return [" ".join(e.text.split()) for e in element.findall(path) if e.text and e.text.strip()]


def _signed(element: ET.Element, where: str, indicator: str = "") -> Decimal:
    """``Amt`` signed by ``CdtDbtInd`` (its own, else ``indicator``): a debit is negative.

    ``RvslInd`` changes nothing: a reversal is delivered with the indicator of
    the reversing entry itself.
    """
    try:
        number = Decimal(_text(element, "Amt"))
    except InvalidOperation:
        raise ValueError(f"{where}: an entry has no readable amount") from None
    return -number if (_text(element, "CdtDbtInd") or indicator) == "DBIT" else number


def _day(element: ET.Element | None) -> Date | None:
    """The day of a ``Dt``/``DtTm`` choice as the bank wrote it, without a zone shift."""
    text = _text(element, "Dt", "DtTm")
    return Date.fromisoformat(text[:10]) if text else None


def _instant(text: str) -> datetime | None:
    match = _STAMP.fullmatch(text)
    if not match:
        return None
    try:
        return datetime.fromisoformat(match[1] + (match[2] or "").replace("Z", "+00:00"))
    except ValueError:  # an hour 24, as older statements wrote the end of a day
        return None


def _account_id(stmt: ET.Element) -> str:
    """The IBAN, or the bank's own id for an account that has none."""
    return re.sub(r"\s", "", _text(stmt, "Acct/Id/IBAN", "Acct/Id/Othr/Id")).upper()


def _counterparty(detail: ET.Element | None, number: Decimal) -> str:
    """Who was paid (a debit) or who paid (a credit), where the bank names them.

    Versions up to .06 put the name directly under the party, later ones under
    ``Pty``; a party given by address only is named by its first line.
    """
    role = "RltdPties/Cdtr" if number < 0 else "RltdPties/Dbtr"
    return _text(
        detail,
        f"{role}/Pty/Nm",
        f"{role}/Nm",
        f"{role}/Pty/PstlAdr/AdrLine",
        f"{role}/PstlAdr/AdrLine",
    )


def _counterparty_account(detail: ET.Element | None, number: Decimal) -> str:
    """The account paid into (a debit) or from (a credit): its IBAN, else the id given."""
    role = "RltdPties/CdtrAcct" if number < 0 else "RltdPties/DbtrAcct"
    return _text(detail, f"{role}/Id/IBAN", f"{role}/Id/Othr/Id")


def _remittance(detail: ET.Element | None) -> str:
    """What the payer wrote: free text, the structured reference, its added text."""
    if detail is None:
        return ""
    return " ".join(
        [
            *_texts(detail, "RmtInf/Ustrd"),
            *_texts(detail, "RmtInf/Strd/CdtrRefInf/Ref"),
            *_texts(detail, "RmtInf/Strd/AddtlRmtInf"),
        ]
    )


def _parts(
    ntry: ET.Element, total: Decimal, currency: str, where: str
) -> list[tuple[ET.Element | None, Decimal]]:
    """One ``(details, amount)`` per transaction the entry stands for.

    A collective booking is split only when every transaction carries an
    amount in the account currency and they add up to the entry. Otherwise
    the entry is booked whole, so the statement's balance always holds.
    """
    details = ntry.findall("NtryDtls/TxDtls")
    if len(details) < 2:
        return [(details[0] if details else None, total)]
    indicator = _text(ntry, "CdtDbtInd")
    amounts: list[Decimal] = []
    for detail in details:
        amount = detail.find("Amt")
        if amount is None or amount.get("Ccy") != currency:
            return [(None, total)]
        amounts.append(_signed(detail, where, indicator))
    if sum(amounts, _ZERO) != total:
        return [(None, total)]
    return list(zip(details, amounts, strict=True))


@dataclass
class _Row:
    """One transaction to draft, in the account's currency."""

    order: tuple[Date, str]  # booking day, then the timestamp as written
    number: Decimal  # what moved on the account, signed; a debit is negative
    currency: str
    ref: str
    payee: str
    narration: str
    text: str  # everything a payee rule may match
    fee: Decimal = _ZERO  # the part of ``number`` that is the bank's own charge
    conversion: bool = False


class Importer(beangulp.Importer):
    """camt.053 statement importer for one bank account."""

    def __init__(
        self,
        account: str,
        *,
        iban: str | None = None,
        currency: str | None = None,
        meta_key: str = "camt_ref",
        payee_rules: Sequence[tuple[str, str, str]] = (),
        review_flag: str = flags.FLAG_WARNING,
    ):
        self._account = account
        # The IBAN, or the bank's own account id where it gives no IBAN. Its start
        # is enough: some banks and exports append a suffix to it.
        self._iban = re.sub(r"\s", "", iban).upper() if iban else None
        self._currency = currency
        self._meta_key = meta_key
        self._rules = [
            (re.compile(pattern, re.IGNORECASE), acct, flag) for pattern, acct, flag in payee_rules
        ]
        self._review_flag = review_flag
        self._fees_account: str | None = None

    # ── what a bank's dialect may change ─────────────────────────────────────

    def _claims(self, stmt: ET.Element) -> bool:
        """Whether the statement is for this importer's account."""
        if self._iban and not _account_id(stmt).startswith(self._iban):
            return False
        return not self._currency or _text(stmt, "Acct/Ccy") in ("", self._currency)

    def _cash_account(self, stmt: ET.Element) -> str:
        return self._account

    def _reference(self, ntry: ET.Element) -> str:
        return _text(ntry, "AcctSvcrRef")

    def _booking_text(self, ntry: ET.Element) -> str:
        return _text(ntry, "AddtlNtryInf")

    def _charge(self, ntry: ET.Element, currency: str, where: str) -> Decimal:
        """The bank's own charge within the entry's amount, to post apart; none here."""
        return _ZERO

    def _payee(self, detail: ET.Element | None, number: Decimal, booking_text: str) -> str:
        """The named counterparty; else the last part of a ``a // b // payee`` booking text.

        UBS names the merchant of a card payment only there.
        """
        named = _counterparty(detail, number)
        if named or " // " not in booking_text:
            return named
        return booking_text.rsplit(" // ", 1)[1]

    def _rows(self, stmt: ET.Element, where: str) -> list[_Row]:
        rows: list[_Row] = []
        for ntry in stmt.findall("Ntry"):
            if (_text(ntry, "Sts/Cd", "Sts") or "BOOK") != "BOOK":
                continue  # pending or informational: not on the account yet
            total = _signed(ntry, where)
            amount = ntry.find("Amt")
            currency = (amount.get("Ccy") if amount is not None else None) or _text(
                stmt, "Acct/Ccy"
            )
            day = _day(ntry.find("BookgDt")) or _day(ntry.find("ValDt"))
            if not currency or day is None:
                raise ValueError(f"{where}: an entry has no currency or no date")
            ref = self._reference(ntry)
            booking_text = self._booking_text(ntry)
            parts = _parts(ntry, total, currency, where)
            for n, (detail, number) in enumerate(parts, 1):
                if not number:
                    continue  # zero-amount service closings are noise
                payee = self._payee(detail, number, booking_text)
                # A name is spelled as the payer typed it; the account does not vary.
                party = "\n".join(filter(None, (payee, _counterparty_account(detail, number))))
                narration = _remittance(detail) or _text(detail, "AddtlTxInf") or booking_text
                rows.append(
                    _Row(
                        order=(day, _text(ntry, "BookgDt/DtTm")),
                        number=number,
                        currency=currency,
                        ref=f"{ref}/{n}" if ref and len(parts) > 1 else ref,
                        payee=payee,
                        narration=narration,
                        text=f"{party}\n{narration}\n{booking_text}",
                        fee=self._charge(ntry, currency, where) if len(parts) == 1 else _ZERO,
                    )
                )
        return rows

    # ── beangulp interface ───────────────────────────────────────────────────

    def _statements(self, filepath: str) -> list[ET.Element]:
        root = _load(filepath)
        if root is None:
            return []
        return [stmt for stmt in root.findall("BkToCstmrStmt/Stmt") if self._claims(stmt)]

    def identify(self, filepath: str) -> bool:
        return bool(self._statements(filepath))

    def account(self, filepath: str) -> str:
        statements = self._statements(filepath)
        return self._cash_account(statements[0]) if statements else ""

    def date(self, filepath: str) -> Date | None:
        days = [
            day
            for stmt in self._statements(filepath)
            for bal in stmt.findall("Bal")
            if _text(bal, "Tp/CdOrPrtry/Cd") == "CLBD" and (day := _day(bal.find("Dt")))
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
        statements = self._statements(filepath)
        accounts = {_account_id(stmt) for stmt in statements}
        if not self._iban and len(accounts) > 1:
            raise ValueError(
                f"{filepath}: statements for {len(accounts)} accounts "
                f"({', '.join(sorted(accounts))}); pass iban= to pick one"
            )
        booked = _existing_references(existing, self._meta_key)

        entries: data.Entries = []
        balances: list[data.Balance] = []
        for stmt in statements:
            account = self._cash_account(stmt)
            # Oldest first, so that of two entries sharing a reference (a card
            # hold and its release) the one booked earlier is the one skipped.
            for row in sorted(self._rows(stmt, filepath), key=lambda r: r.order):
                if row.ref and booked[row.ref] > 0:
                    booked[row.ref] -= 1
                    continue
                entries.append(self._transaction(row, account, filepath, len(entries)))
            balances += _closing(stmt, account, filepath)
        entries.sort(key=lambda e: e.date)
        return entries + balances

    def _transaction(self, row: _Row, account: str, filepath: str, index: int) -> data.Transaction:
        meta = data.new_metadata(filepath, index)
        if row.ref:
            meta[self._meta_key] = row.ref
        if row.conversion:
            meta["conversion"] = "true"  # read by beangulp_wise.merge_conversions
        cash = row.number
        postings = [data.Posting(account, Amount(cash, row.currency), None, None, None, None)]
        # Only a posted fee comes off the counter leg, or it won't balance.
        posted_fee = _ZERO
        if row.fee and self._fees_account:
            postings.append(
                data.Posting(
                    self._fees_account, Amount(row.fee, row.currency), None, None, None, None
                )
            )
            posted_fee = row.fee
        flag = self._review_flag
        for pattern, counter, rule_flag in self._rules if not row.conversion else ():
            if pattern.search(row.text):
                units = Amount(-cash - posted_fee, row.currency)
                postings.append(data.Posting(counter, units, None, None, None, None))
                flag = rule_flag
                break
        return data.Transaction(
            meta,
            row.order[0],
            flag,
            row.payee,
            row.narration,
            data.EMPTY_SET,
            data.EMPTY_SET,
            postings,
        )


def _closing(stmt: ET.Element, account: str, filepath: str) -> list[data.Balance]:
    """The closing booked balance as an assertion, when it can be made.

    beancount asserts a balance at the start of a day. A balance given by date
    is the one at the end of that day, so it is asserted the day after; one
    given at midnight is already the start of its day. A balance dated after
    the file was created (Wise, when the export runs to today) is not final
    and is left out. So is the interim balance of a page of a long statement.
    """
    created = _instant(_text(stmt, "CreDtTm"))
    balances: list[data.Balance] = []
    for bal in stmt.findall("Bal"):
        if _text(bal, "Tp/CdOrPrtry/Cd") != "CLBD" or _text(bal, "Tp/SubTp/Cd") == "INTM":
            continue
        day = _day(bal.find("Dt"))
        amount = bal.find("Amt")
        currency = amount.get("Ccy") if amount is not None else None
        if day is None or not currency:
            continue
        stamp = _text(bal, "Dt/DtTm")
        at = _instant(stamp)
        if at and created and (at.tzinfo is None) == (created.tzinfo is None) and at > created:
            continue
        if not (stamp and stamp[11:19] == "00:00:00"):
            day += timedelta(days=1)
        number = _signed(bal, filepath)
        balances.append(
            data.Balance(
                data.new_metadata(filepath, 0), day, account, Amount(number, currency), None, None
            )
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


# ── Wise ─────────────────────────────────────────────────────────────────────

_WISE_FEE = "FEE-"
_WISE_PAYEE = re.compile(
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
        self._fees_account = fees_account
        self._holder = holder

    def _claims(self, stmt: ET.Element) -> bool:
        if not _text(stmt, "Acct/Svcr/FinInstnId/Nm").startswith("Wise"):
            return False
        if _text(stmt, "Acct/Ccy") not in self._accounts:
            return False
        return not self._holder or _text(stmt, "Acct/Ownr/Nm") == self._holder

    def _cash_account(self, stmt: ET.Element) -> str:
        return self._accounts[_text(stmt, "Acct/Ccy")]

    def _reference(self, ntry: ET.Element) -> str:
        return _text(ntry, "BkTxCd/Prtry/Cd")

    def _booking_text(self, ntry: ET.Element) -> str:
        """The description, with the payment reference where Wise leaves it out.

        An incoming transfer's text ends in its reference, in full. For any
        other entry the reference exists only as ``NtryRef``, cut to 35
        characters.
        """
        text = _text(ntry, "AddtlNtryInf")
        reference = _text(ntry, "NtryRef")
        if not reference or reference in text or text.startswith("Received money from"):
            return text
        return f"{text} with reference {reference}"

    def _charge(self, ntry: ET.Element, currency: str, where: str) -> Decimal:
        charge = ntry.find("Chrgs/TtlChrgsAndTaxAmt")
        if charge is None or charge.get("Ccy") != currency:
            return _ZERO
        try:
            return Decimal(charge.text or "0")
        except InvalidOperation:
            raise ValueError(f"{where}: an entry has an unreadable charge") from None

    def _payee(self, detail: ET.Element | None, number: Decimal, booking_text: str) -> str:
        named = _counterparty(detail, number)
        if named:
            return named
        if booking_text.startswith(("Wise Charges for:", "Converted ")):
            return "Wise"
        match = _WISE_PAYEE.fullmatch(booking_text)
        return next((group for group in match.groups() if group), "") if match else ""

    def _rows(self, stmt: ET.Element, where: str) -> list[_Row]:
        rows = super()._rows(stmt, where)
        debits: dict[str, list[_Row]] = {}
        for row in rows:
            row.conversion = row.narration.startswith("Converted ")
            if row.number < 0:
                debits.setdefault(row.ref, []).append(row)
        kept: list[_Row] = []
        for row in rows:
            charged = debits.get(row.ref.removeprefix(_WISE_FEE), [])
            if row.ref.startswith(_WISE_FEE) and row.number < 0 and len(charged) == 1:
                charged[0].number += row.number
                charged[0].fee -= row.number
            else:
                kept.append(row)
        return kept
