"""Tests for the ISO 20022 account report (camt.05x) beangulp importers."""

import xml.etree.ElementTree as ET
from datetime import date as Date
from decimal import Decimal
from pathlib import Path

import beangulp
import pytest
from beancount import loader
from beancount.core import data

from beangulp_camt import Importer, UbsImporter, WiseImporter
from beangulp_camt.iso20022 import servicer, text

UBS = Path(__file__).parent / "ubs.xml"
WISE = Path(__file__).parent / "wise-eur.xml"

CASH = "Assets:Bank:Checking"
WISE_EUR = "Assets:Wise:EUR"
FEES = "Expenses:Fees:Wise"
RULES = ((r"client ag", "Assets:Receivable", "*"),)


def _importer(iban: str | None = None, currency: str | None = None) -> Importer:
    return Importer(CASH, payee_rules=RULES, iban=iban, currency=currency)


def _wise(holder: str | None = None) -> WiseImporter:
    rules = ((r"cloudflare", "Expenses:Hosting", "!"),)
    return WiseImporter({"EUR": WISE_EUR}, fees_account=FEES, holder=holder, payee_rules=rules)


def _split(entries: data.Entries) -> tuple[list[data.Transaction], list[data.Balance]]:
    txns = [e for e in entries if isinstance(e, data.Transaction)]
    return txns, [e for e in entries if isinstance(e, data.Balance)]


def _cash(txn: data.Transaction) -> Decimal:
    units = txn.postings[0].units
    assert units is not None and units.number is not None
    return units.number


def _variant(tmp_path: Path, source: Path, *swaps: tuple[str, str]) -> str:
    text = source.read_text(encoding="utf-8")
    for old, new in swaps:
        assert old in text
        text = text.replace(old, new)
    path = tmp_path / source.name
    path.write_text(text, encoding="utf-8")
    return str(path)


# ── the standard ─────────────────────────────────────────────────────────────


def test_identify_accepts_a_statement_and_filters_by_account(tmp_path: Path) -> None:
    assert _importer().identify(str(UBS))
    assert _importer(iban="CH93 0076 2011 6238 5295 7", currency="CHF").identify(str(UBS))
    assert _importer(iban="CH93 0076 2011 6238 5295").identify(str(UBS))  # its start is enough
    assert not _importer(iban="CH5604835012345678009").identify(str(UBS))
    assert not _importer(currency="EUR").identify(str(UBS))
    other = tmp_path / "invoice.xml"
    other.write_text("<Invoice><Total>1.00</Total></Invoice>")
    assert not _importer().identify(str(other))


def test_extract_drafts_every_booked_movement() -> None:
    txns, balances = _split(_importer().extract(str(UBS), existing=[]))
    assert [(t.payee, _cash(t)) for t in txns] == [
        ("", Decimal("-25.50")),  # a card payment: the statement names no party
        ("Client AG", Decimal("200.00")),
        ("Client AG", Decimal("100.00")),  # the collective credit, split
        ("Beta SA", Decimal("200.00")),
        ("", Decimal("-80")),  # a collective order the bank does not break down
        ("Supplier GmbH", Decimal("-150.00")),
    ]  # the zero-amount closing is skipped
    assert {t.date for t in txns} == {Date(2026, 1, 5)}  # booking date, not value date

    card, qr, scor, text, order, supplier = txns
    assert card.meta["camt_ref"] == "9930005BN0000001"
    assert (card.narration or "").startswith("Debit card payment // ")
    assert card.flag == "!" and len(card.postings) == 1

    assert qr.narration == "000000102593170000002026011 January retainer"
    assert qr.flag == "*"  # the rule matched
    assert [p.account for p in qr.postings] == [CASH, "Assets:Receivable"]

    # Each payment of the collective credit under the bank's own reference for it.
    assert (scor.meta["camt_ref"], text.meta["camt_ref"]) == (
        "9930005DO0000031",
        "9930005DO0000032",
    )
    assert scor.narration == "RF57ACME202602"
    assert text.narration == "Invoice BETA202603 thank you"
    assert order.narration == "Order"
    assert supplier.narration == "Invoice 4711"

    assert len(balances) == 1
    assert balances[0].date == Date(2026, 1, 6)  # the day after: beginning-of-day
    assert balances[0].amount.number == Decimal("1244.50")
    assert sum(map(_cash, txns)) == Decimal("1244.50") - Decimal("1000.00")
    assert _importer().date(str(UBS)) == Date(2026, 1, 5)


def test_extract_skips_references_already_in_ledger() -> None:
    first, _ = _split(_importer().extract(str(UBS), existing=[]))
    # Booked: the card payment and one half of the collective credit.
    again, _ = _split(_importer().extract(str(UBS), existing=[first[0], first[2]]))
    assert len(again) == len(first) - 2
    assert "9930005DO0000032" in {t.meta["camt_ref"] for t in again}


def test_a_placeholder_is_not_a_reference(tmp_path: Path) -> None:
    """``NOTPROVIDED`` on every entry would make each one a duplicate of the others."""
    ref = "<AcctSvcrRef>9930005TO0000004</AcctSvcrRef>"
    path = _variant(tmp_path, UBS, (ref, "<AcctSvcrRef>NOTPROVIDED</AcctSvcrRef>"))
    first, _ = _split(_importer().extract(path, existing=[]))
    assert [t.narration for t in first if "camt_ref" not in t.meta] == ["Order"]
    again, _ = _split(_importer().extract(path, existing=[*first]))
    assert [t.narration for t in again] == ["Order"]  # never skipped: nothing identifies it


def test_an_entry_without_a_reference_takes_that_of_its_one_transaction(tmp_path: Path) -> None:
    """The Swiss guideline requires the transaction's reference and only recommends the entry's."""
    ref = "<AcctSvcrRef>9930005TO0000005</AcctSvcrRef>"
    path = _variant(
        tmp_path, UBS, (f"<Refs>{ref}", "<Refs><AcctSvcrRef>D-5</AcctSvcrRef>"), (ref, "")
    )
    txns, _ = _split(_importer().extract(path, existing=[]))
    assert txns[-1].meta["camt_ref"] == "D-5"


def test_a_rule_matches_the_counterpartys_account(tmp_path: Path) -> None:
    rules = ((r"CH5604835012345678009|12-345678-9", "Liabilities:Payable", "*"),)
    # An account without an IBAN is matched by the id the bank gives.
    iban, other = "<IBAN>CH5604835012345678009</IBAN>", "<Othr><Id>12-345678-9</Id></Othr>"
    for statement in (str(UBS), _variant(tmp_path, UBS, (iban, other))):
        txns, _ = _split(Importer(CASH, payee_rules=rules).extract(statement, existing=[]))
        assert [t.payee for t in txns if len(t.postings) == 2] == ["Supplier GmbH"]


def test_the_ultimate_creditor_is_the_payee_where_no_creditor_is_named(tmp_path: Path) -> None:
    named = "<Cdtr><Pty><Nm>Supplier GmbH</Nm></Pty></Cdtr>"
    behind = "<UltmtCdtr><Pty><Nm>Merchant behind a payment service</Nm></Pty></UltmtCdtr>"
    txns, _ = _split(_importer().extract(_variant(tmp_path, UBS, (named, behind)), existing=[]))
    assert txns[-1].payee == "Merchant behind a payment service"


def test_a_collective_booking_that_does_not_add_up_is_booked_whole(tmp_path: Path) -> None:
    path = _variant(tmp_path, UBS, ('<Amt Ccy="CHF">100.00</Amt>', '<Amt Ccy="CHF">99.00</Amt>'))
    txns, _ = _split(_importer().extract(path, existing=[]))
    whole = next(t for t in txns if t.meta["camt_ref"] == "9930005PH0000003")
    assert (_cash(whole), whole.payee, whole.narration) == (
        Decimal("300.00"),
        "",
        "Collective credit",
    )


def test_versions_before_07_and_pending_entries(tmp_path: Path) -> None:
    """Up to .06: the status is plain text and a party's name sits directly under it."""
    path = _variant(
        tmp_path,
        UBS,
        ("camt.053.001.08", "camt.053.001.04"),
        ("<Dbtr><Pty><Nm>Beta SA</Nm></Pty></Dbtr>", "<Dbtr><Nm>Beta SA</Nm></Dbtr>"),
        (
            "<Cdtr><Pty><Nm>Supplier GmbH</Nm></Pty></Cdtr>",
            "<Cdtr><PstlAdr><AdrLine>Supplier GmbH</AdrLine><AdrLine>8000 Zürich</AdrLine>"
            "</PstlAdr></Cdtr>",
        ),
        ("<Sts><Cd>BOOK</Cd></Sts>", "<Sts>BOOK</Sts>"),
        (
            '<Amt Ccy="CHF">80</Amt><CdtDbtInd>DBIT</CdtDbtInd><Sts>BOOK</Sts>',
            '<Amt Ccy="CHF">80</Amt><CdtDbtInd>DBIT</CdtDbtInd><Sts>PDNG</Sts>',
        ),
    )
    txns, _ = _split(_importer().extract(path, existing=[]))
    assert [t.payee for t in txns] == ["", "Client AG", "Client AG", "Beta SA", "Supplier GmbH"]


def test_version_02_gives_a_transactions_amount_among_its_details(tmp_path: Path) -> None:
    """No ``Amt`` of its own, no reference of its own: split all the same, by position."""

    def without_amount(ref: str, amount: str) -> tuple[str, str]:
        own = f'<Amt Ccy="CHF">{amount}</Amt>'
        return (
            f"<Refs><AcctSvcrRef>{ref}</AcctSvcrRef></Refs>\n            "
            f"{own}<CdtDbtInd>CRDT</CdtDbtInd>",
            f"<AmtDtls><TxAmt>{own}</TxAmt></AmtDtls>",
        )

    path = _variant(
        tmp_path,
        UBS,
        ("camt.053.001.08", "camt.053.001.02"),
        ("<BICFI>", "<BIC>"),
        ("</BICFI>", "</BIC>"),
        without_amount("9930005DO0000031", "100.00"),
        without_amount("9930005DO0000032", "200.00"),
    )
    txns, _ = _split(UbsImporter(CASH).extract(path, existing=[]))  # known by its BIC
    assert [(t.meta["camt_ref"], _cash(t)) for t in txns[2:4]] == [
        ("9930005PH0000003/1", Decimal("100.00")),
        ("9930005PH0000003/2", Decimal("200.00")),
    ]


def test_the_other_messages_are_read_when_asked_for(tmp_path: Path) -> None:
    """camt.052 and camt.054 carry the same entries; a report's balance is not a closing one."""
    report = _variant(
        tmp_path,
        UBS,
        ("camt.053.001.08", "camt.052.001.08"),
        ("BkToCstmrStmt>", "BkToCstmrAcctRpt>"),
        ("Stmt>", "Rpt>"),
        ("<Cd>CLBD</Cd>", "<Cd>ITBD</Cd>"),
    )
    assert not _importer().identify(report)  # a statement is all that is read unasked
    both = Importer(CASH, messages=("camt.052", "camt.053"))
    assert both.identify(report) and both.identify(str(UBS))
    txns, balances = _split(both.extract(report, existing=[]))
    assert len(txns) == 6 and balances == []
    assert both.date(report) is None

    (tmp_path / "notification").mkdir()
    notification = _variant(
        tmp_path / "notification",
        UBS,
        ("camt.053.001.08", "camt.054.001.08"),
        ("BkToCstmrStmt>", "BkToCstmrDbtCdtNtfctn>"),
        ("Stmt>", "Ntfctn>"),
    )
    assert not both.identify(notification)
    assert len(Importer(CASH, messages=("camt.054",)).extract(notification, existing=[])) == 7


def test_a_wrapped_document_and_a_national_namespace_are_read(tmp_path: Path) -> None:
    header = (
        '<BizMsgEnvlp xmlns="urn:iso:std:iso:20022:tech:xsd:nvlp.001.001.01"><Hdr>'
        '<AppHdr xmlns="urn:iso:std:iso:20022:tech:xsd:head.001.001.02">'
        "<MsgDefIdr>camt.053.001.08</MsgDefIdr></AppHdr></Hdr><Doc>"
    )
    wrapped = _variant(
        tmp_path,
        UBS,
        ("<Document ", f"{header}<Document "),
        ("</Document>", "</Document></Doc></BizMsgEnvlp>"),
    )
    assert ET.parse(wrapped).getroot().tag.endswith("BizMsgEnvlp")  # noqa: S314 — our own file
    assert len(_importer().extract(wrapped, existing=[])) == 7

    (tmp_path / "austria").mkdir()
    iso = "urn:iso:std:iso:20022:tech:xsd:camt.053.001.08"
    austrian = _variant(
        tmp_path / "austria", UBS, (iso, "ISO:camt.053.001.02:APC:STUZZA:payments:003")
    )
    assert _importer().identify(austrian)


def test_a_file_for_several_accounts_needs_the_iban(tmp_path: Path) -> None:
    text = UBS.read_text(encoding="utf-8")
    start, end = text.index("<Stmt>"), text.index("</Stmt>") + len("</Stmt>")
    second = text[start:end].replace("CH9300762011623852957", "CH5604835012345678009")
    path = tmp_path / "two.xml"
    path.write_text(text[:end] + second + text[end:], encoding="utf-8")

    with pytest.raises(ValueError, match="2 accounts"):
        _importer().extract(str(path), existing=[])
    txns, balances = _split(_importer(iban="CH5604835012345678009").extract(str(path), existing=[]))
    assert (len(txns), len(balances)) == (6, 1)


def test_a_document_type_declaration_is_refused(tmp_path: Path) -> None:
    path = _variant(
        tmp_path,
        UBS,
        ("<Document ", '<!DOCTYPE Document [<!ENTITY a "aaaa">]>\n<Document '),
    )
    assert not _importer().identify(path)
    assert _importer().extract(path, existing=[]) == []


def test_an_unreadable_amount_stops_the_import(tmp_path: Path) -> None:
    path = _variant(
        tmp_path,
        UBS,
        (
            '<Amt Ccy="CHF">25.50</Amt><CdtDbtInd>DBIT</CdtDbtInd><Sts>',
            '<Amt Ccy="CHF">n/a</Amt><CdtDbtInd>DBIT</CdtDbtInd><Sts>',
        ),
    )
    with pytest.raises(ValueError, match=r"ubs\.xml: an entry has no readable amount"):
        _importer().extract(path, existing=[])


# ── a specialisation ─────────────────────────────────────────────────────────


class ExampleBankImporter(Importer):
    """The README's example: a bank that identifies an entry by ``NtryRef``."""

    def ledger_account(self, statement: ET.Element) -> str | None:
        if not servicer(statement).startswith("EXMP"):
            return None
        return super().ledger_account(statement)

    def reference(self, entry: ET.Element) -> str:
        return text(entry, "NtryRef")


def test_a_specialisation_overrides_what_its_bank_does_differently(tmp_path: Path) -> None:
    path = _variant(
        tmp_path,
        UBS,
        ("UBSWCHZH80A", "EXMPCHZZXXX"),
        ("<AcctSvcrRef>9930005TO0000004</AcctSvcrRef>", "<NtryRef>E-4</NtryRef>"),
    )
    assert not ExampleBankImporter(CASH).identify(str(UBS))  # another bank's statement
    txns, _ = _split(ExampleBankImporter(CASH).extract(path, existing=[]))
    # The payments of the collective credit keep the reference each one carries.
    assert [t.meta.get("camt_ref") for t in txns] == [
        None,
        None,
        "9930005DO0000031",
        "9930005DO0000032",
        "E-4",
        None,
    ]


# ── UBS ──────────────────────────────────────────────────────────────────────


def test_ubs_names_the_merchant_of_a_card_payment(tmp_path: Path) -> None:
    ubs = UbsImporter(CASH, payee_rules=RULES)
    txns, _ = _split(ubs.extract(str(UBS), existing=[]))
    assert [t.payee for t in txns] == [
        "ACME Hosting Inc",  # only in the booking text
        "Client AG",
        "Client AG",
        "Beta SA",
        "",
        "Supplier GmbH",
    ]
    assert not ubs.identify(_variant(tmp_path, UBS, ("UBSWCHZH80A", "ZKBKCHZZ80A")))


# ── Wise ─────────────────────────────────────────────────────────────────────


def test_wise_identify_needs_wise_a_mapped_currency_and_the_holder() -> None:
    assert _wise().identify(str(WISE))
    assert _wise(holder="Test GmbH").identify(str(WISE))
    assert not _wise(holder="Someone Else").identify(str(WISE))
    assert not WiseImporter({"USD": "Assets:Wise:USD"}).identify(str(WISE))
    assert not _wise().identify(str(UBS))  # another bank's statement
    assert _wise().account(str(WISE)) == WISE_EUR


def test_wise_extract() -> None:
    txns, balances = _split(_wise().extract(str(WISE), existing=[]))
    assert [(t.date, t.meta["wise_id"], t.payee, _cash(t)) for t in txns] == [
        (Date(2026, 7, 3), "CARD-1000001", "Cloudflare SAN FRANCISCO", Decimal("-1.78")),
        (Date(2026, 7, 6), "TRANSFER-2000002", "Acme OU", Decimal("878.48")),
        (Date(2026, 7, 8), "TRANSFER-2000003", "Jane Roe", Decimal("-500.00")),
        (Date(2026, 7, 12), "CARD-1000004", "Fuel Station VALENCIA", Decimal("-120.00")),
        (Date(2026, 7, 12), "CARD-1000004", "Fuel Station VALENCIA", Decimal("68.56")),
        (Date(2026, 7, 20), "DIRECT_DEBIT-3000005", "Example Utilities S.A.", Decimal("-30.00")),
    ]

    # The fee entry is folded into its card payment and posted apart.
    card = txns[0]
    assert [(p.account, p.units.number) for p in card.postings if p.units] == [
        (WISE_EUR, Decimal("-1.78")),
        (FEES, Decimal("0.02")),
        ("Expenses:Hosting", Decimal("1.76")),
    ]
    # The reference is in the text of an incoming transfer; elsewhere it is added.
    assert txns[1].narration == "Received money from Acme OU with reference ACM202606"
    assert txns[2].narration == "Sent money to Jane Roe with reference F260701"
    assert txns[5].narration == "Paid to Example Utilities S.A. with reference MANDATE-0001"

    # The closing balance is given at midnight: already the start of its day.
    assert [(b.date, b.amount.number) for b in balances] == [(Date(2026, 8, 1), Decimal("1295.26"))]
    assert sum(map(_cash, txns)) == Decimal("1295.26") - Decimal("1000.00")


def test_wise_fees_inside_the_entry(tmp_path: Path) -> None:
    """The default layout: no fee entries, the fee within the amount as ``Chrgs``."""
    text = WISE.read_text(encoding="utf-8")
    fee_start = text.index("<Ntry>", text.index("A card payment in another currency"))
    fee_end = text.index("</Ntry>", fee_start) + len("</Ntry>")
    text = text[:fee_start] + text[fee_end:]
    text = text.replace(
        '<Amt Ccy="EUR">1.76</Amt>\n                <CdtDbtInd>DBIT</CdtDbtInd>',
        '<Amt Ccy="EUR">1.78</Amt>\n                <CdtDbtInd>DBIT</CdtDbtInd>',
    ).replace(
        "</AmtDtls>",
        '</AmtDtls><Chrgs><TtlChrgsAndTaxAmt Ccy="EUR">0.02</TtlChrgsAndTaxAmt></Chrgs>',
    )
    path = tmp_path / "compact.xml"
    path.write_text(text, encoding="utf-8")

    separate, _ = _split(_wise().extract(str(WISE), existing=[]))
    inside, _ = _split(_wise().extract(str(path), existing=[]))
    assert [t.postings for t in inside] == [t.postings for t in separate]


def test_wise_a_shared_id_is_skipped_only_as_often_as_it_is_booked() -> None:
    """A card hold and its release share an id: booking the hold must not hide the release."""
    first, _ = _split(_wise().extract(str(WISE), existing=[]))
    hold = next(t for t in first if _cash(t) == Decimal("-120.00"))
    again, _ = _split(_wise().extract(str(WISE), existing=[hold]))
    assert [_cash(t) for t in again if t.meta["wise_id"] == "CARD-1000004"] == [Decimal("68.56")]
    assert _split(_wise().extract(str(WISE), existing=[*first]))[0] == []


def test_wise_a_balance_dated_after_the_export_is_not_asserted(tmp_path: Path) -> None:
    """An export that runs to today closes at the coming midnight: more may still book."""
    path = _variant(
        tmp_path, WISE, ("2026-08-03T09:15:02.123456789Z", "2026-07-31T09:15:02.123456789Z")
    )
    txns, balances = _split(_wise().extract(path, existing=[]))
    assert len(txns) == 6 and balances == []


def test_wise_conversion_legs_are_marked_and_left_to_merge(tmp_path: Path) -> None:
    path = _variant(
        tmp_path,
        WISE,
        ("DIRECT_DEBIT-3000005", "BALANCE-4000006"),
        ("Paid to Example Utilities S.A.", "Converted 30.00 EUR to 32.16 USD"),
        ("<NtryRef>MANDATE-0001</NtryRef>", ""),
    )
    txns, _ = _split(_wise().extract(path, existing=[]))
    leg = txns[-1]
    assert (leg.payee, leg.meta["conversion"], leg.meta["wise_id"]) == (
        "Wise",
        "true",
        "BALANCE-4000006",
    )
    assert len(leg.postings) == 1  # no rule applies to a conversion


# ── under beangulp's own command line ────────────────────────────────────────


def test_beangulp_routes_extracts_and_archives_a_folder(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """What an ``import_config.py`` gets: one importer per account, a folder of files."""
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    (downloads / "wise-eur.xml").write_bytes(WISE.read_bytes())
    (downloads / "ubs-2026-01-05.xml").write_bytes(UBS.read_bytes())
    # The next day on the account: the same payments again, under their own references.
    next_day = _variant(tmp_path, UBS, ("9930005", "9930006"), ("2026-01-05", "2026-01-06"))
    Path(next_day).rename(downloads / "ubs-2026-01-06.xml")
    ubs = UbsImporter(CASH, payee_rules=RULES, iban="CH9300762011623852957")
    ingest = beangulp.Ingest([ubs, _wise()])

    def run(*args: str) -> str:
        ingest.cli.main(args=[*args], standalone_mode=False)
        return capsys.readouterr().out

    identified = run("identify", str(downloads))
    assert identified.count("beangulp_camt.ubs.UbsImporter") == 2
    assert identified.count("beangulp_camt.wise.WiseImporter") == 1

    drafts = tmp_path / "drafts.beancount"
    run("extract", str(downloads), "-o", str(drafts))
    entries, _, _ = loader.load_file(str(drafts))
    txns, balances = _split(entries)
    by_account = {a: [t for t in txns if t.postings[0].account == a] for a in (CASH, WISE_EUR)}
    # Both days in full: the second day's payments are not taken for the first's.
    assert len(by_account[CASH]) == 12 and len(by_account[WISE_EUR]) == 6
    commented = [line for line in drafts.read_text().splitlines()[1:] if line.startswith(";")]
    assert commented == []  # beangulp marks a duplicate by commenting it out
    assert {b.account for b in balances} == {CASH, WISE_EUR}

    again = tmp_path / "again.beancount"
    run("extract", str(downloads), "-e", str(drafts), "-o", str(again))
    assert _split(loader.load_file(str(again))[0])[0] == []  # every reference is booked

    (tmp_path / "documents").mkdir()
    run("archive", str(downloads), "-o", str(tmp_path / "documents"))
    assert sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*statement.xml")) == [
        "documents/Assets/Bank/Checking/2026-01-05.statement.xml",
        "documents/Assets/Bank/Checking/2026-01-06.statement.xml",
        "documents/Assets/Wise/EUR/2026-08-01.statement.xml",
    ]
