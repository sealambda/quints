"""Tests for the statutory-statements PDF context (structure + i18n)."""

import json
from pathlib import Path

import pytest
import typst
from typer.testing import CliRunner

from quints import config, kmu, report_pdf
from quints.cli import app
from quints.invoice.model import load_issuer

CFG = config.Config(entity_name="Acme GmbH")
LEDGER = """
2024-01-01 open Assets:CH:GmbH:Current:UBS:CHF CHF
    kmu: "1020"
2024-01-01 open Assets:CH:GmbH:Current:Wise:EUR EUR
    kmu: "1020"
2024-01-01 open Assets:CH:GmbH:Receivable:Trade
    kmu: "1100"
2024-01-01 open Liabilities:CH:GmbH:Loan:Ivan CHF
    kmu: "2500"
2024-01-01 open Equity:CH:GmbH:Contributions:Ivan CHF
    kmu: "2800"
2024-01-01 open Income:CH:GmbH:Consulting:External:Export
    kmu: "3400"
2024-01-01 open Expenses:CH:GmbH:IT:Hosting
    kmu: "6570"
2024-01-01 open Expenses:CH:GmbH:BankFees:UBS CHF
    kmu: "6940"

2025-06-01 * "Old supplier" "expense before the report year"
    Expenses:CH:GmbH:IT:Hosting                50.00 CHF
    Liabilities:CH:GmbH:Loan:Ivan

2026-01-10 * "Owner" "capital"
    Assets:CH:GmbH:Current:UBS:CHF           1000.00 CHF
    Equity:CH:GmbH:Contributions:Ivan

2026-02-01 price EUR 0.95 CHF

2026-02-05 * "Client" "export invoiced"
    Assets:CH:GmbH:Receivable:Trade           200.00 EUR
    Income:CH:GmbH:Consulting:External:Export

2026-02-10 * "Client" "export received"
    Assets:CH:GmbH:Current:Wise:EUR           200.00 EUR
    Assets:CH:GmbH:Receivable:Trade          -200.00 EUR

2026-03-01 * "Bank" "fee"
    Expenses:CH:GmbH:BankFees:UBS              10.00 CHF
    Assets:CH:GmbH:Current:UBS:CHF

2026-06-01 price EUR 0.90 CHF
"""


def _reports(tmp_path: Path) -> tuple[kmu.BilanzReport, kmu.ErfolgReport]:
    f = tmp_path / "main.bean"
    f.write_text(LEDGER)
    return kmu.compute_bilanz(f, "2026-06-30"), kmu.compute_erfolg(f, "2026-01-01", "2026-12-31")


def test_bilanz_lines_structure_and_swiss_numbers(tmp_path: Path):
    bilanz, _ = _reports(tmp_path)
    lines = report_pdf.bilanz_lines(bilanz, "de")
    assert lines[0]["label"] == "AKTIVEN" and lines[0]["bold"]
    totals = [ln for ln in lines if ln["rule"]]
    assert [ln["label"] for ln in totals] == ["Total Aktiven", "Total Passiven"]
    assert totals[0]["amount"] == "1'170.00"  # Swiss apostrophe format for de
    detail = next(ln for ln in lines if ln["code"] == "1020")
    assert detail["indent"] == 1 and detail["label"] == "Bankguthaben"

    english = report_pdf.bilanz_lines(bilanz, "en")
    assert next(ln["label"] for ln in english if ln["rule"]) == "Total assets"
    assert next(ln["amount"] for ln in english if ln["rule"]) == "1,170.00"
    for lang, total in (("fr", "Total des actifs"), ("it", "Totale attivi")):
        line = next(ln for ln in report_pdf.bilanz_lines(bilanz, lang) if ln["rule"])
        assert (line["label"], line["amount"]) == (total, "1'170.00")


def test_erfolg_lines_flip_expense_signs(tmp_path: Path):
    _, erfolg = _reports(tmp_path)
    lines = report_pdf.erfolg_lines(erfolg, "en")
    fee = next(ln for ln in lines if ln["code"] == "6940")
    assert fee["amount"] == "-10.00"  # expenses shown negative
    assert lines[-1]["label"] == "Annual profit or annual loss"
    assert lines[-1]["amount"] == "180.00"


def test_render_pdf_produces_file(tmp_path: Path):
    bilanz, erfolg = _reports(tmp_path)
    out = report_pdf.render_pdf(
        bilanz,
        erfolg,
        "de",
        tmp_path / "statements.pdf",
        ledger_path=tmp_path / "main.bean",
        cfg=CFG,
    )
    assert out.exists() and out.stat().st_size > 10_000
    assert out.read_bytes()[:5] == b"%PDF-"


@pytest.mark.parametrize(
    ("lang", "title", "as_at", "place", "fx"),
    [
        ("fr", "Bilan et compte de résultat 2026", "au 30 juin 2026", "Lieu, date", "au cours du"),
        ("it", "Bilancio e conto economico 2026", "al 30 giu 2026", "Luogo, data", "al cambio del"),
    ],
)
def test_the_pdf_reads_in_french_and_italian(
    tmp_path: Path, lang: str, title: str, as_at: str, place: str, fx: str
):
    bilanz, erfolg = _reports(tmp_path)
    ctx = report_pdf.build_context(bilanz, erfolg, lang, cfg=CFG)
    assert ctx["document"] == {"title": f"{title} · Acme GmbH"}  # no issuer file: the entity
    assert ctx["bilanz"]["subtitle"] == f"{as_at} · Art. 959a CO · CHF"  # pyright: ignore[reportIndexIssue]
    assert ctx["signatures"]["place_date"] == place  # pyright: ignore[reportIndexIssue]
    assert fx in ctx["bilanz"]["note"]  # pyright: ignore[reportIndexIssue]
    out = report_pdf.render_pdf(
        bilanz, erfolg, lang, tmp_path / "s.pdf", ledger_path=tmp_path / "main.bean", cfg=CFG
    )
    assert out.read_bytes()[:5] == b"%PDF-"


def test_prior_year_column_keeps_lines_only_one_year_has(tmp_path: Path):
    f = tmp_path / "main.bean"
    f.write_text(LEDGER)
    erfolg = kmu.compute_erfolg(f, "2026-01-01", "2026-12-31")
    prior = kmu.compute_erfolg(f, "2025-01-01", "2025-12-31")
    lines = report_pdf.with_prior(
        report_pdf.erfolg_lines(erfolg, "en"), report_pdf.erfolg_lines(prior, "en")
    )
    by_code = {ln["code"]: ln for ln in lines if ln["code"]}
    assert (by_code["6570"]["amount"], by_code["6570"]["prior"]) == ("", "-50.00")
    assert (by_code["6940"]["amount"], by_code["6940"]["prior"]) == ("-10.00", "")
    assert (lines[-1]["amount"], lines[-1]["prior"]) == ("180.00", "-50.00")
    # the 2025-only row keeps its statutory place: after revenue, before EBIT
    order = [ln["code"] or ln["label"] for ln in lines]
    assert order.index("3400") < order.index("6570") < order.index(kmu.label("ebit", "en"))
    # every line of either year, each once
    assert len(lines) == len({(ln["code"], ln["label"]) for ln in lines})


def test_render_pdf_with_prior_year(tmp_path: Path):
    bilanz, erfolg = _reports(tmp_path)
    f = tmp_path / "main.bean"
    prior = (
        kmu.compute_bilanz(f, "2025-12-31", date_from="2025-01-01"),
        kmu.compute_erfolg(f, "2025-01-01", "2025-12-31"),
    )
    ctx = report_pdf.build_context(bilanz, erfolg, "de", prior=prior, cfg=CFG)
    assert ctx["columns"] == ["2026", "2025"]
    out = report_pdf.render_pdf(
        bilanz, erfolg, "de", tmp_path / "s.pdf", ledger_path=f, cfg=CFG, prior=prior
    )
    assert out.read_bytes()[:5] == b"%PDF-"


def test_statements_wear_the_issuer_brand(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Same bundled families and archival standards as the invoice: no
    machine-installed font can stand in, and the issuer's accent leads."""
    bilanz, erfolg = _reports(tmp_path)
    issuer = tmp_path / "invoicing" / "issuer.yaml"
    issuer.parent.mkdir()
    issuer.write_text(
        'name: Acme GmbH\naddress: ["Weg 1", "8000 Zürich"]\nbrand:\n  accent: "#224466"\n'
    )
    seen: dict[str, object] = {}

    def spy(main: str, **kwargs: object) -> None:
        data = json.loads(Path(main).with_name("data.json").read_text())
        seen.update(kwargs, accent=data["brand"]["accent"])

    monkeypatch.setattr(typst, "compile", spy)
    report_pdf.render_pdf(
        bilanz, erfolg, "de", tmp_path / "s.pdf", ledger_path=tmp_path / "main.bean", cfg=CFG
    )
    assert seen["ignore_system_fonts"] is True
    assert seen["pdf_standards"] == ["a-2a", "ua-1"]
    assert seen["accent"] == "#224466"

    ctx = report_pdf.build_context(bilanz, erfolg, "de", load_issuer(issuer), cfg=CFG)
    assert "per 30.06.2026 · Art. 959a OR" in ctx["bilanz"]["subtitle"]  # pyright: ignore[reportIndexIssue]
    english = report_pdf.build_context(bilanz, erfolg, "en", cfg=CFG)
    assert "Art. 959a CO" in english["bilanz"]["subtitle"]  # pyright: ignore[reportIndexIssue]


@pytest.mark.parametrize("command", ["statements", "bundle"])
def test_identity_comes_from_the_books_not_the_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
):
    """Run from elsewhere with `-f`: the issuer beside the ledger is on the page,
    and without an issuer file the entity's name is."""
    books, elsewhere = tmp_path / "books", tmp_path / "elsewhere"
    (books / "invoicing").mkdir(parents=True)
    (elsewhere / "invoicing").mkdir(parents=True)
    (books / "main.bean").write_text(LEDGER)
    (books / "quints.toml").write_text('[entity]\nname = "Entity GmbH"\n')
    issuer = books / "invoicing" / "issuer.yaml"
    issuer.write_text('name: Beside GmbH\naddress: ["Weg 1"]\nvat_id: CHE-1\n')
    (elsewhere / "invoicing" / "issuer.yaml").write_text('name: Wrong AG\naddress: ["Weg 2"]\n')
    monkeypatch.chdir(elsewhere)
    seen: list[dict[str, object]] = []

    def spy(main: str, *, output: str, **_: object) -> None:
        seen.append(json.loads(Path(main).with_name("data.json").read_text())["issuer"])
        Path(output).write_bytes(b"%PDF-")

    monkeypatch.setattr(typst, "compile", spy)
    args = ["report", command, "--year", "2026", "--lang", "de", "-o", str(tmp_path / "out")]
    for expected in (
        {"name": "Beside GmbH", "address": ["Weg 1"], "vat_id": "CHE-1"},
        {"name": "Entity GmbH", "address": [], "vat_id": None},
    ):
        res = CliRunner().invoke(app, [*args, "-f", str(books / "main.bean")])
        assert res.exit_code == 0, res.output
        assert seen.pop() == expected
        issuer.unlink(missing_ok=True)
