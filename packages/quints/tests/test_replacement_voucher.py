"""Replacement vouchers: the loader plugin's two errors, the two limits of
`quints check`, and `quints replacement-voucher` end to end — the PDF in
German, French and Italian, the ledger tagged and linked, input VAT refused."""

import json
import subprocess
import sys
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest
import typst
from beancount import loader
from beancount.core import data, prices
from typer.testing import CliRunner

from quints import config
from quints import replacement_voucher as rv
from quints.cli import app

runner = CliRunner()

ACCOUNTS = """\
2026-01-01 open Assets:CH:GmbH:Current:UBS:CHF CHF
  kmu: "1020"
2026-01-01 open Assets:CH:GmbH:Current:Wise:EUR EUR
  kmu: "1020"
2026-01-01 open Assets:CH:GmbH:Tax:InputVAT CHF
  kmu: "1170"
2026-01-01 open Equity:CH:GmbH:Capital CHF
  kmu: "2800"
2026-01-01 open Expenses:CH:GmbH:Travel
  kmu: "6640"
2026-01-01 price EUR 0.95 CHF

2026-01-02 * "Owner" "capital"
  Assets:CH:GmbH:Current:UBS:CHF   20000.00 CHF
  Equity:CH:GmbH:Capital          -20000.00 CHF
"""
PLUGIN = 'plugin "quints.plugins.replacement_voucher"\n'


def _voucher(day: str = "2026-08-12", amount: str = "12.50", meta: str | None = None) -> str:
    """A tagged expense; `meta` replaces the two links the command writes."""
    if meta is None:
        meta = '  document: "v.pdf"\n  payment_proof: "card statement, line 14"\n'
    return (
        f'\n{day} * "Kiosk" "Coffee" #replacement-voucher\n{meta}'
        f"  Expenses:CH:GmbH:Travel            {amount} CHF\n"
        f"  Assets:CH:GmbH:Current:UBS:CHF    -{amount} CHF\n"
    )


def _load(body: str) -> tuple[data.Directives, list[data.BeancountError]]:
    entries, errors, _ = loader.load_string(PLUGIN + ACCOUNTS + body)
    return entries, errors


# ── the plugin: errors ───────────────────────────────────────────────────────


def test_valid_voucher_passes():
    assert _load(_voucher())[1] == []


def test_input_vat_posting_is_an_error():
    body = _voucher().replace(
        "12.50 CHF\n  Assets:CH:GmbH:Current",
        "11.56 CHF\n  Assets:CH:GmbH:Tax:InputVAT         0.94 CHF\n  Assets:CH:GmbH:Current",
        1,
    )
    [error] = _load(body)[1]
    assert type(error).__name__ == "VoucherInputVatError"
    assert "input VAT cannot be reclaimed" in error.message
    assert "Art. 26 MWSTG / LTVA / LIVA" in error.message


def test_input_vat_on_a_sub_account_is_the_same_error():
    # The chart's 1170 beside 1171: a sub-account of InputVAT is input VAT.
    body = '2026-01-01 open Assets:CH:GmbH:Tax:InputVAT:Material CHF\n  kmu: "1170"\n'
    body += _voucher().replace(
        "12.50 CHF\n  Assets:CH:GmbH:Current",
        "11.56 CHF\n  Assets:CH:GmbH:Tax:InputVAT:Material  0.94 CHF\n  Assets:CH:GmbH:Current",
        1,
    )
    [error] = _load(body)[1]
    assert type(error).__name__ == "VoucherInputVatError"


@pytest.mark.parametrize(
    ("meta", "missing"),
    [
        ('  payment_proof: "card statement"\n', "no a `document:` link to the voucher"),
        ('  document: "v.pdf"\n', "no a `payment_proof:` reference"),
        ("", "`document:` link to the voucher and no a `payment_proof:` reference"),
    ],
)
def test_missing_document_or_payment_proof_is_an_error(meta: str, missing: str):
    [error] = _load(_voucher(meta=meta))[1]
    assert type(error).__name__ == "VoucherUnlinkedError"
    assert missing in error.message


def test_untagged_transactions_are_not_the_plugins_business():
    body = _voucher(meta="").replace(" #replacement-voucher", "")
    assert _load(body)[1] == []


def test_plugin_takes_the_input_vat_account_of_the_books():
    ledger = (
        'plugin "quints.plugins.replacement_voucher" "Assets:CH:GmbH:Current:UBS:CHF"\n'
        + ACCOUNTS
        + _voucher()
    )
    _, errors, _ = loader.load_string(ledger)
    assert [type(e).__name__ for e in errors] == ["VoucherInputVatError"]


def test_plugin_loads_without_the_pdf_stack():
    # It runs on every load of the books, in a fresh process: bean-check, Fava, an editor.
    code = (
        "import sys, quints.plugins.replacement_voucher;"
        "print(*{'typst', 'pydantic'} & {*sys.modules})"
    )
    run = subprocess.run([sys.executable, "-c", code], check=True, capture_output=True, text=True)  # noqa: S603 — fixed argv
    assert run.stdout.strip() == ""


# ── quints check: warnings ───────────────────────────────────────────────────


def _review(body: str, cfg: config.Config | None = None) -> list[tuple[str, str, str]]:
    entries, errors = _load(body)
    assert errors == []
    found = rv.review(entries, cfg or config.Config(), prices.build_price_map(entries))
    return [(v.code, v.severity, v.date) for v in found]


def test_amount_above_the_limit_warns():
    body = _voucher(amount="20.00") + _voucher("2026-08-13", "20.05")
    assert _review(body) == [("voucher-amount", "warning", "2026-08-13")]
    assert _review(body, replace(config.Config(), voucher_max_amount=Decimal("50"))) == []


def test_limit_is_measured_in_chf():
    foreign = _voucher("2026-08-14", "22.00").replace("CHF", "EUR").replace("UBS:EUR", "Wise:EUR")
    assert _review(foreign) == [("voucher-amount", "warning", "2026-08-14")]  # CHF 20.90
    assert _review(foreign.replace("22.00", "21.00")) == []  # CHF 19.95


def test_more_vouchers_than_the_yearly_limit_warns_once():
    ten = "".join(_voucher(f"2026-03-{d:02d}") for d in range(1, 11))
    assert _review(ten + _voucher("2027-01-05")) == []  # the count is per calendar year
    twelve = ten + _voucher("2026-04-01") + _voucher("2026-04-02")
    assert _review(twelve) == [("voucher-count", "warning", "2026-04-01")]
    assert _review(twelve, replace(config.Config(), voucher_max_per_year=12)) == []


# ── the command ──────────────────────────────────────────────────────────────

EXPENSE = """
2026-08-12 * "Kiosk Müller" "Coffee with a client" ; paid by card
    Expenses:CH:GmbH:Travel            12.50 CHF
    Assets:CH:GmbH:Current:UBS:CHF    -12.50 CHF
"""
WITH_VAT = """
2026-08-13 * "Bahnhof Buffet" "Lunch"
    Expenses:CH:GmbH:Travel            23.13 CHF
    Assets:CH:GmbH:Tax:InputVAT         1.87 CHF
    Assets:CH:GmbH:Current:UBS:CHF    -25.00 CHF
"""
LARGE = """
2026-08-14 * "Taxi" "Ride to the client"
    Expenses:CH:GmbH:Travel            25.00 CHF
    Assets:CH:GmbH:Current:UBS:CHF    -25.00 CHF
"""
ANSWERS = [
    "--claimant",
    "Ada Muster",
    "--purpose",
    "Coffee with the CFO of Acme AG, Q3 review",
    "--reason",
    "Vending kiosk, no receipt printed",
    "--payment-proof",
    'Card statement 2026-08, line 14 "KIOSK"',
    "--date",
    "2026-09-01",
]
FILED = Path("documents/Expenses/CH/GmbH/Travel")


@pytest.fixture
def books(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Books with the plugins `quints init` enables, as the working directory."""
    main = tmp_path / "main.bean"
    main.write_text(
        'option "documents" "documents"\n'
        + PLUGIN
        + 'plugin "fava.plugins.link_documents"\n'
        + ACCOUNTS
        + EXPENSE
        + WITH_VAT
        + LARGE
    )
    monkeypatch.chdir(tmp_path)
    return main


@pytest.fixture
def no_typst(monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    """Skip the compile, keep what it was handed: the tests of the PDF itself
    compile for real, the others only need the file to exist."""
    seen: dict[str, object] = {}

    def spy(main: str, *, output: str, **kwargs: object) -> None:
        seen.update(kwargs, data=json.loads(Path(main).with_name("data.json").read_text()))
        Path(output).write_bytes(b"%PDF-")

    monkeypatch.setattr(typst, "compile", spy)
    return seen


def _at(main: Path, needle: str) -> str:
    """`main.bean:<line>` of the transaction whose first line holds `needle`."""
    lines = main.read_text().splitlines()
    return f"main.bean:{next(i for i, line in enumerate(lines, 1) if needle in line)}"


def _txn(main: Path, payee: str) -> data.Transaction:
    entries, errors, _ = loader.load_file(str(main))
    assert errors == []
    return next(e for e in entries if isinstance(e, data.Transaction) and e.payee == payee)


def _check() -> dict[str, list[dict[str, str]]]:
    return json.loads(runner.invoke(app, ["check", "--json"]).stdout)


@pytest.mark.parametrize("lang", ["de", "fr", "it"])
def test_voucher_pdf_compiles_and_the_ledger_links_it(books: Path, lang: str):
    result = runner.invoke(
        app, ["replacement-voucher", _at(books, "Kiosk"), *ANSWERS, "--lang", lang]
    )
    assert result.exit_code == 0, result.output

    pdf = (FILED / "2026-08-12.kiosk-m-ller.RV-2026-1.pdf").read_bytes()
    assert pdf[:5] == b"%PDF-" and len(pdf) > 10_000
    assert b"<pdfaid:part>2</pdfaid:part>" in pdf and b"pdfuaid:part" in pdf  # PDF/A-2, PDF/UA
    # The title, as the PDF's metadata spells it: localized, numbered.
    assert f"{rv.LABELS[lang]['title']} RV-2026-1".encode() in pdf

    txn = _txn(books, "Kiosk Müller")
    assert txn.tags == {"replacement-voucher"}
    assert "RV-2026-1" in txn.links
    assert txn.meta["document"] == "2026-08-12.kiosk-m-ller.RV-2026-1.pdf"
    assert txn.meta["payment_proof"] == 'Card statement 2026-08, line 14 "KIOSK"'
    # Three lines went in below the first, indented like the postings.
    assert '"Coffee with a client" ; paid by card\n    #replacement-voucher ^RV-2026-1\n' in (
        books.read_text()
    )
    # The gate accepts the entry: the plugin is content, and so is link_documents.
    report = _check()
    assert report["errors"] == [] and report["warnings"] == []


def test_voucher_states_what_the_claimant_attests(books: Path, no_typst: dict[str, object]):
    (books.parent / "quints.toml").write_text('[entity]\nname = "Acme GmbH"\n')
    result = runner.invoke(app, ["replacement-voucher", _at(books, "Kiosk"), *ANSWERS])
    assert result.exit_code == 0, result.output
    assert no_typst["pdf_standards"] == ["a-2a", "ua-1"]
    ctx = no_typst["data"]
    assert isinstance(ctx, dict)
    assert ctx["lang"] == "de"  # [report] language is en: the voucher falls back to German
    assert ctx["issuer"]["name"] == "Acme GmbH"
    assert ctx["voucher"] == {
        "reference": "RV-2026-1",
        "created": "01.09.2026",
        "date": "12.08.2026",
        "merchant": "Kiosk Müller",
        "amount": "12.50",
        "currency": "CHF",
        "claimant": "Ada Muster",
        "purpose": "Coffee with the CFO of Acme AG, Q3 review",
        "reason": "Vending kiosk, no receipt printed",
        "payment_proof": 'Card statement 2026-08, line 14 "KIOSK"',
    }


def test_language_defaults_to_the_report_language(books: Path, no_typst: dict[str, object]):
    (books.parent / "quints.toml").write_text('[report]\nlanguage = "it"\n')
    assert runner.invoke(app, ["replacement-voucher", _at(books, "Kiosk"), *ANSWERS]).exit_code == 0
    ctx = no_typst["data"]
    assert isinstance(ctx, dict) and ctx["labels"]["title"] == "GIUSTIFICATIVO PROPRIO"
    refused = runner.invoke(
        app, ["replacement-voucher", _at(books, "Taxi"), *ANSWERS, "--lang", "en"]
    )
    assert refused.exit_code == 1 and "printed in de, fr, it" in refused.output


def test_labels_are_the_swiss_terms_in_every_language():
    assert {lang: (lbl["title"], lbl["notice"]) for lang, lbl in rv.LABELS.items()} == {
        "de": ("EIGENBELEG", "Kein Vorsteuerabzug (Art. 26 MWSTG)"),
        "fr": (
            "PIÈCE JUSTIFICATIVE INTERNE",
            "Aucune déduction de l'impôt préalable (art. 26 LTVA)",
        ),
        "it": (
            "GIUSTIFICATIVO PROPRIO",
            "Nessuna deduzione dell'imposta precedente (art. 26 LIVA)",
        ),
    }
    fields = {
        lang: (lbl["purpose"], lbl["reason"], lbl["payment_proof"])
        for lang, lbl in rv.LABELS.items()
    }
    assert fields == {
        "de": ("Verwendungszweck", "Grund für fehlenden Beleg", "Zahlungsnachweis"),
        "fr": ("Motif professionnel", "Raison de l'absence de justificatif", "Preuve de paiement"),
        "it": (
            "Scopo commerciale",
            "Motivo della mancanza del giustificativo",
            "Prova di pagamento",
        ),
    }
    for lang, lbl in rv.LABELS.items():
        assert set(lbl) == set(rv.LABELS["de"]), f"{lang}: label keys differ from de"


def test_transaction_with_input_vat_is_refused(books: Path, no_typst: dict[str, object]):
    before = books.read_text()
    result = runner.invoke(app, ["replacement-voucher", _at(books, "Bahnhof"), *ANSWERS])
    assert result.exit_code == 1
    flat = " ".join(result.output.split())
    assert "does not allow reclaiming input VAT on a replacement voucher" in flat
    assert "Art. 26 MWSTG / LTVA / LIVA" in flat
    assert books.read_text() == before and not Path("documents").exists() and not no_typst


def test_amount_above_the_limit_needs_a_confirmation(books: Path, no_typst: dict[str, object]):
    before = books.read_text()
    args = ["replacement-voucher", _at(books, "Taxi"), *ANSWERS]
    unanswered = runner.invoke(app, args)
    assert unanswered.exit_code == 1
    flat = " ".join(unanswered.output.split())
    assert "CHF 25.00 is above the replacement-voucher limit of CHF 20.00" in flat
    assert "nothing was written" in flat and "--confirm-over-limit" in flat
    declined = runner.invoke(app, args, input="n\n")
    assert declined.exit_code == 1 and "not confirmed: nothing was written" in declined.output
    assert runner.invoke(app, [*args[:-2], "--claimant", " "]).exit_code == 1  # no empty answer
    assert books.read_text() == before and not no_typst

    assert runner.invoke(app, [*args, "--confirm-over-limit"]).exit_code == 0
    assert _txn(books, "Taxi").tags == {"replacement-voucher"}
    report = _check()  # confirmed, so it stays a warning: the gate still passes
    assert report["errors"] == []
    assert [w["code"] for w in report["warnings"]] == ["voucher-amount"]


def test_limit_comes_from_quints_toml(books: Path, no_typst: dict[str, object]):
    (books.parent / "quints.toml").write_text("[replacement_voucher]\nmax_amount = 50\n")
    result = runner.invoke(app, ["replacement-voucher", _at(books, "Taxi"), *ANSWERS])
    assert result.exit_code == 0, result.output
    assert _check()["warnings"] == []


def test_missing_answers_are_asked_for(books: Path, no_typst: dict[str, object]):
    args = ["replacement-voucher", _at(books, "Kiosk"), "--claimant", "Ada Muster"]
    silent = runner.invoke(app, args)
    assert silent.exit_code == 1 and "nothing was written" in " ".join(silent.output.split())
    assert not no_typst

    answered = runner.invoke(app, args, input="Coffee, Q3 review\nNo printer\nCard, line 3\n")
    assert answered.exit_code == 0, answered.output
    assert _txn(books, "Kiosk Müller").meta["payment_proof"] == "Card, line 3"
    ctx = no_typst["data"]
    assert isinstance(ctx, dict) and ctx["voucher"]["reason"] == "No printer"


def test_one_voucher_per_transaction_each_with_its_number(books: Path, no_typst: dict[str, object]):
    first = _at(books, "Kiosk")
    assert runner.invoke(app, ["replacement-voucher", first, *ANSWERS]).exit_code == 0
    again = runner.invoke(app, ["replacement-voucher", first, *ANSWERS])
    assert again.exit_code == 1 and "already has a replacement voucher" in again.output

    second = ["replacement-voucher", _at(books, "Taxi"), *ANSWERS, "--confirm-over-limit"]
    assert runner.invoke(app, second).exit_code == 0
    assert "RV-2026-2" in _txn(books, "Taxi").links
    assert (FILED / "2026-08-14.taxi.RV-2026-2.pdf").exists()


def test_entry_is_also_found_from_the_working_directory(
    books: Path, no_typst: dict[str, object], monkeypatch: pytest.MonkeyPatch
):
    """`quints check` prints paths from the repository root, which is not always
    the folder the command is run in: a CI runner's checkout, books in a subfolder."""
    monkeypatch.setenv("GITHUB_WORKSPACE", str(books.parent / "checkout"))
    result = runner.invoke(app, ["replacement-voucher", _at(books, "Kiosk"), *ANSWERS])
    assert result.exit_code == 0, result.output
    assert "replacement-voucher" in _txn(books, "Kiosk Müller").tags


def test_entry_that_cannot_carry_a_voucher_is_refused(books: Path):
    for where, problem in (
        ("main.bean", "is not FILE:LINE"),
        ("main.bean:1", "no transaction starts at main.bean:1"),
        (_at(books, "Owner"), "is not one expense in one currency"),  # the capital entry
    ):
        result = runner.invoke(app, ["replacement-voucher", where, *ANSWERS])
        assert result.exit_code == 1 and problem in " ".join(result.output.split())


def test_check_reports_a_voucher_that_drifted(books: Path, no_typst: dict[str, object]):
    """Someone books input VAT onto a vouchered entry, and deletes its links."""
    assert runner.invoke(app, ["replacement-voucher", _at(books, "Kiosk"), *ANSWERS]).exit_code == 0
    text = books.read_text()
    start = text.index('    document: "2026-08-12')
    end = text.index("    Expenses:CH:GmbH:Travel            12.50 CHF")
    books.write_text(
        text[:start]
        + "    Expenses:CH:GmbH:Travel            11.56 CHF\n"
        + "    Assets:CH:GmbH:Tax:InputVAT         0.94 CHF\n"
        + text[end:].split("\n", 1)[1]
    )
    result = runner.invoke(app, ["check", "--json"])
    assert result.exit_code == 1
    errors = json.loads(result.stdout)["errors"]
    assert {e["code"] for e in errors} == {"voucher-input-vat", "voucher-unlinked"}
    assert all(e["file"] == "main.bean" and e["line"] for e in errors)
