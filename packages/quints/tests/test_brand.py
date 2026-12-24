"""One `[brand]` block styles every PDF quints prints, wherever it is run from."""

import dataclasses
import json
import re
import shutil
from pathlib import Path

import pytest
import typst
from typer.testing import CliRunner

from quints import config, init, pdf
from quints.cli import app
from quints.invoice.labels import LABELS

runner = CliRunner()


def _commands(books: Path, out: Path) -> dict[str, list[str]]:
    invoicing = books / "invoicing"
    ledger = (books / "books/2026.bean").read_text().splitlines()
    line = next(n for n, text in enumerate(ledger, 1) if "Treuhand Muster" in text)
    answers = {"claimant": "Ada", "purpose": "Books", "reason": "Lost", "payment-proof": "Line 1"}
    return {
        "invoice": [
            *("invoice", str(invoicing / "invoices/globex-2026-08.yaml")),
            *("--issuer", str(invoicing / "issuer.yaml"), "-o", str(out / "invoice.pdf")),
            *("--customers", str(invoicing / "customers.yaml")),
        ],
        "reminder": ["receivables", "--remind", "--at", "2026-12-01", "--invoices", str(invoicing)],
        "statements": ["report", "statements", "--year", "2026", "-o", str(out / "s.pdf")],
        "bundle": ["report", "bundle", "--year", "2026", "-o", str(out / "bundle")],
        "voucher": [
            *("replacement-voucher", f"{books}/books/2026.bean:{line}", "--confirm-over-limit"),
            *(arg for key, value in answers.items() for arg in (f"--{key}", value)),
        ],
    }


@pytest.mark.parametrize("document", ["invoice", "reminder", "statements", "bundle", "voucher"])
def test_one_brand_block_styles_every_document_from_anywhere(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, document: str
) -> None:
    books, elsewhere = tmp_path / "books", tmp_path / "elsewhere"
    init.write(books, init.plan(init.Answers(entity_name="Acme GmbH", include_samples=True)))
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    toml = books / "quints.toml"
    toml.write_text(toml.read_text().replace("[brand]\n", '[brand]\naccent = "#224466"\n'))
    command = [*_commands(books, tmp_path / "out")[document], "-f", str(books / "main.bean")]
    logo, ledger = books / "brand/wordmark.svg", books / "books/2026.bean"

    # A logo that is named but missing stops the document, before the ledger changes.
    wordmark, booked = logo.read_bytes(), ledger.read_text()
    logo.unlink()
    res = runner.invoke(app, command)
    assert res.exit_code == 1 and f"ERROR: [brand] logo: there is no file {logo}" in res.stderr
    assert ledger.read_text() == booked

    logo.write_bytes(wordmark)
    seen: list[tuple[str, bytes]] = []
    compile_for_real = typst.compile

    def spy(main: str, **kwargs: object) -> None:
        work = Path(main).parent
        brand = json.loads((work / "data.json").read_text())["brand"]
        seen.append((brand["accent"], (work / brand["logo"]).read_bytes()))
        compile_for_real(main, **kwargs)  # type: ignore[call-overload] -- passes on what it got

    monkeypatch.setattr(typst, "compile", spy)
    res = runner.invoke(app, command)
    assert res.exit_code == 0, res.output
    assert seen == [("#224466", wordmark)]


TEMPLATES = sorted(pdf.BRAND_TEMPLATE.parent.rglob("*.typ"))


@pytest.mark.parametrize("template", TEMPLATES, ids=lambda path: path.stem)
def test_the_accent_is_one_line_a_page_and_never_text(template: Path) -> None:
    code = re.sub(r"//.*", "", template.read_text())
    uses = [line.strip() for line in code.splitlines() if re.search(r"\baccent\b", line)]
    if template == pdf.BRAND_TEMPLATE:
        assert uses == ["#let accent = rgb(d.brand.accent)"]
    else:
        assert len(uses) == 1 and re.search(r"stroke: (\(left: )?\dpt \+ accent\)", uses[0])


def test_a_word_too_long_for_its_column_is_set_smaller(tmp_path: Path) -> None:
    """Else a one-word title or company name runs into the address beside it."""
    shutil.copy(pdf.BRAND_TEMPLATE, tmp_path)
    titles = {lang[key] for lang in LABELS.values() for key in ("invoice", "reminder", "proforma")}
    words = sorted(title for title in titles if " " not in title)
    issuer = {"name": "Liegenschaftsverwaltungsgenossenschaft", "address": ["Zürich"], "vat_id": ""}
    data = {"brand": dataclasses.asdict(config.Brand()), "issuer": issuer, "words": words}
    (tmp_path / "data.json").write_text(json.dumps(data))
    main = tmp_path / "main.typ"
    main.write_text("""#import "brand.typ": *
#let wide(..it) = measure(fit(..it, width: 70mm)).width.mm()
#context [#metadata((d.words.map(wide), wide(d.issuer.name, size: 17pt), wide("Acme"))) <w>]
""")
    fonts = typst.Fonts(include_system_fonts=False, font_paths=[str(pdf.BUNDLED_FONTS)])
    found = typst.query(str(main), "<w>", field="value", one=True, font_paths=fonts)
    title_widths, name, short = json.loads(found)
    assert "Zahlungserinnerung" in words
    assert max(title_widths) == pytest.approx(70, abs=0.1)  # shrunk to fit, and no further
    assert name == pytest.approx(70, abs=0.1) and short < 40
