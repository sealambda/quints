"""Reading ISO 20022 bank-to-customer account reports as the standard defines them.

Nothing here knows about a bank, a country's guideline or beancount.

The three messages carry the same account, balance and entry types within one
version, so one reader serves them:

- ``camt.052`` BankToCustomerAccountReport, ``Document/BkToCstmrAcctRpt/Rpt``:
  the account during the day. Entries may be pending; balances are optional.
- ``camt.053`` BankToCustomerStatement, ``Document/BkToCstmrStmt/Stmt``:
  booked entries and the balances they add up to.
- ``camt.054`` BankToCustomerDebitCreditNotification,
  ``Document/BkToCstmrDbtCdtNtfctn/Ntfctn``: single bookings or the details
  of a collective one. No balances.

Versions ``.02`` to ``.14`` are read. The fields read here moved twice, and
each is read wherever it is:

- ``.03``: the servicer's ``BIC`` became ``BICFI``, and a transaction got an
  ``Amt`` of its own (before, only ``AmtDtls/TxAmt``).
- ``.07``: an entry's ``Sts`` became ``Sts/Cd``, and a party's ``Nm`` moved
  under ``Pty``.

An element is handed on as an :class:`xml.etree.ElementTree.Element` without
its namespace, so a path reads as the standard names it:
``NtryDtls/TxDtls/Refs/EndToEndId``. "Statement" below means a ``Stmt``,
``Rpt`` or ``Ntfctn``, "entry" an ``Ntry``, "transaction" a ``TxDtls``.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections.abc import Collection
from datetime import date as Date
from decimal import Decimal, InvalidOperation

MESSAGES = {
    "camt.052": "BkToCstmrAcctRpt/Rpt",
    "camt.053": "BkToCstmrStmt/Stmt",
    "camt.054": "BkToCstmrDbtCdtNtfctn/Ntfctn",
}

# Anywhere in the namespace: Austria's is ISO:camt.053.001.02:APC:STUZZA:payments:003.
_MESSAGE = re.compile(r"camt\.05[234](?=\.001\.\d+)")
# An application header with a signature comes before the document.
_SNIFF = 65536


class _NoDoctype(ET.TreeBuilder):
    """A statement has no DTD; refusing one rules out entity attacks on any Expat."""

    def doctype(self, *_: object) -> None:
        raise ValueError("a document type declaration is not accepted in a statement")


def statements(filepath: str, messages: Collection[str] = ("camt.053",)) -> list[ET.Element]:
    """The statements of a file's camt documents; none if it is not such a file.

    A ``Document`` is found at any depth, so a file that wraps it (an
    application header, an envelope, several documents in one file) reads
    like a bare one. Only the ``messages`` asked for are returned.
    """
    try:
        with open(filepath, "rb") as f:
            # beangulp offers every file in a directory: sniff before parsing.
            # The standard allows UTF-8 only.
            if not _MESSAGE.search(f.read(_SNIFF).decode("utf-8", "replace")):
                return []
            f.seek(0)
            parser = ET.XMLParser(target=_NoDoctype())  # noqa: S314 — a DOCTYPE is refused
            root = ET.parse(f, parser).getroot()  # noqa: S314 — a DOCTYPE is refused
    except (OSError, ET.ParseError, ValueError):
        return []
    found: list[ET.Element] = []
    for document in root.iter():
        namespace, _, name = document.tag.removeprefix("{").partition("}")
        message = _MESSAGE.search(namespace)
        if name != "Document" or not message or message[0] not in messages:
            continue
        for element in document.iter():
            element.tag = element.tag.rpartition("}")[2]
        found += document.findall(MESSAGES[message[0]])
    return found


def text(element: ET.Element | None, *paths: str) -> str:
    """Whitespace-normalised text of the first path that has any; "" if none has."""
    if element is None:
        return ""
    for path in paths:
        found = element.find(path)
        if found is not None and found.text and found.text.strip():
            return " ".join(found.text.split())
    return ""


def texts(element: ET.Element, path: str) -> list[str]:
    """Whitespace-normalised text of every element at ``path`` that has any."""
    return [" ".join(e.text.split()) for e in element.findall(path) if e.text and e.text.strip()]


def signed(element: ET.Element, indicator: str = "") -> Decimal:
    """``Amt`` signed by ``CdtDbtInd`` (its own, else ``indicator``): a debit is negative.

    ``RvslInd`` changes nothing: a reversal is delivered with the indicator of
    the reversing entry itself.
    """
    try:
        number = Decimal(text(element, "Amt"))
    except InvalidOperation:
        raise ValueError("an entry has no readable amount") from None
    return -number if (text(element, "CdtDbtInd") or indicator) == "DBIT" else number


def day(element: ET.Element | None) -> Date | None:
    """The day of a ``Dt``/``DtTm`` choice as the bank wrote it, without a zone shift."""
    written = text(element, "Dt", "DtTm")
    return Date.fromisoformat(written[:10]) if written else None


def account_id(statement: ET.Element) -> str:
    """The account's IBAN, or the bank's own id for an account that has none."""
    return re.sub(r"\s", "", text(statement, "Acct/Id/IBAN", "Acct/Id/Othr/Id")).upper()


def servicer(statement: ET.Element) -> str:
    """The BIC of the bank that keeps the account; "" where the statement gives none."""
    return text(statement, "Acct/Svcr/FinInstnId/BICFI", "Acct/Svcr/FinInstnId/BIC")


def counterparty(transaction: ET.Element | None, amount: Decimal) -> str:
    """Who was paid (a debit) or who paid (a credit), where the bank names them.

    The creditor or debtor, else the ultimate one (a merchant paid through a
    payment service); a party given by address only is named by its first line.
    """
    role = "Cdtr" if amount < 0 else "Dbtr"
    parties = [
        f"RltdPties/{party}{under}"
        for party in (role, f"Ultmt{role}")
        for under in ("/Pty", "")  # from .07 on, under Pty
    ]
    return text(
        transaction,
        *(f"{party}/Nm" for party in parties),
        *(f"{party}/PstlAdr/AdrLine" for party in parties),
    )


def counterparty_account(transaction: ET.Element | None, amount: Decimal) -> str:
    """The account paid into (a debit) or from (a credit): its IBAN, else the id given."""
    role = "RltdPties/CdtrAcct" if amount < 0 else "RltdPties/DbtrAcct"
    return text(transaction, f"{role}/Id/IBAN", f"{role}/Id/Othr/Id")


def remittance(transaction: ET.Element | None) -> str:
    """What the payer wrote: free text, the structured reference, its added text."""
    if transaction is None:
        return ""
    return " ".join(
        [
            *texts(transaction, "RmtInf/Ustrd"),
            *texts(transaction, "RmtInf/Strd/CdtrRefInf/Ref"),
            *texts(transaction, "RmtInf/Strd/AddtlRmtInf"),
        ]
    )
