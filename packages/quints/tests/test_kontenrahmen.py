"""The KMU chart of accounts: what the data file must hold, how it fits the
statutory statements, and what a user reads in each language."""

import tomllib
import unicodedata
from importlib import resources
from pathlib import Path

import pytest
from typer.testing import CliRunner

from quints import config, kmu
from quints.cli import app

runner = CliRunner()

LANGS = ("de", "fr", "it", "en")

_FILE = tomllib.loads(
    resources.files("quints").joinpath("kontenrahmen.toml").read_text(encoding="utf-8")
)
OFFICIAL: dict[str, dict[str, str]] = _FILE["chart"]  # the Schulversion, as printed
FORMS: dict[str, dict[str, dict[str, str]]] = _FILE["form"]  # Klasse 28 per legal form
EXTRA: dict[str, dict[str, str]] = _FILE["extra"]  # quints' own, outside the Schulversion
# The statement lines no code names, and the Einzelfirma's word for its equity row.
LABELS: dict[str, dict[str, str]] = _FILE["label"] | {
    f"{form} {key}": names for form, by in _FILE["form_label"].items() for key, names in by.items()
}

# Every four-digit account a set of books can carry. Class 9 closes the books
# (9200 Jahresgewinn oder Jahresverlust): no statement shows it.
ON_STATEMENTS = sorted(
    code
    for code in {*OFFICIAL, *FORMS["einzelfirma"]}
    if len(code) == 4 and not code.startswith("9")
)


def _every_entry() -> list[tuple[str, dict[str, str]]]:
    forms = [(f"{form} {code}", names) for form, by in FORMS.items() for code, names in by.items()]
    return [*OFFICIAL.items(), *EXTRA.items(), *forms, *LABELS.items()]


# ── the data file ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("lang", LANGS)
def test_every_account_and_statement_line_is_named_in_every_language(lang: str) -> None:
    # No fallback to English is ever shown: a French Bilanz with one English
    # line is what a missing name looks like.
    assert [where for where, names in _every_entry() if not names.get(lang)] == []


def test_a_code_outside_the_chart_is_shown_as_itself() -> None:
    assert kmu.kmu_name("9999", "fr") == "9999"  # never an error


def test_names_carry_nothing_of_the_print_layout() -> None:
    # Soft hyphens, line breaks and decomposed umlauts are what a copy out of
    # the PDFs or the spreadsheet leaves behind.
    for where, names in _every_entry():
        for lang, name in names.items():
            assert lang in LANGS, f"{where}: unknown language {lang}"
            assert name.isprintable() and name == " ".join(name.split()), f"{where} {lang}"
            assert name == unicodedata.normalize("NFC", name), f"{where} {lang}"


def test_the_chart_reads_class_then_groups_then_accounts() -> None:
    assert all(code.isdecimal() and 1 <= len(code) <= 4 for code in OFFICIAL)
    assert list(OFFICIAL) == sorted(OFFICIAL)  # each class is followed by what it holds
    assert {code[0] for code in OFFICIAL} == {code for code in OFFICIAL if len(code) == 1}
    for account, group in _groups().items():
        assert group[:2] == account[:2], f"{account} is printed under group {group}"


def test_only_klasse_28_differs_by_legal_form() -> None:
    assert set(FORMS) == set(config.LEGAL_FORMS)
    assert [c for by in FORMS.values() for c in by if not c.startswith("28")] == []


def test_quints_own_accounts_never_rename_an_official_one() -> None:
    assert set(EXTRA) & set(OFFICIAL) == set()


# ── the chart and the statutory statements ───────────────────────────────────


def _groups() -> dict[str, str]:
    """Balance-sheet account → its three-digit group: the last one printed before it."""
    out: dict[str, str] = {}
    group = ""
    for code in OFFICIAL:
        if len(code) == 3:
            group = code
        elif len(code) == 4 and code[0] in "12":
            out[code] = group
    return out


def _root(code: str) -> str:
    if code[0] == "1":
        return "Assets"
    if code[0] == "2":
        return "Equity" if code >= "2800" else "Liabilities"
    return "Income" if code[0] == "3" else "Expenses"


def _books(codes: list[str]) -> str:
    """One account per code, each posted once against the share capital."""
    opens = [f'2026-01-01 open {_root(c)}:CH:GmbH:K{c} CHF\n  kmu: "{c}"' for c in codes]
    posts = [
        f'2026-06-30 * "posting on {c}"\n  {_root(c)}:CH:GmbH:K{c}  1.00 CHF\n'
        "  Equity:CH:GmbH:K2800"
        for c in codes
        if c != "2800"
    ]
    return "\n".join(opens + posts) + "\n"


def _statements(tmp_path: Path) -> tuple[kmu.BilanzReport, kmu.ErfolgReport]:
    f = tmp_path / "main.bean"
    f.write_text(_books(ON_STATEMENTS))
    return (
        kmu.compute_bilanz(f, "2026-12-31"),
        kmu.compute_erfolg(f, "2026-01-01", "2026-12-31"),
    )


def _bilanz_rows(bilanz: kmu.BilanzReport) -> list[kmu.RowLine]:
    rows = (
        bilanz.current_assets
        + bilanz.noncurrent_assets
        + bilanz.short_term_liabilities
        + bilanz.long_term_liabilities
        + bilanz.equity
    )
    return [part for row in rows for part in (row.parts or [row])]


def test_books_on_every_official_account_reach_the_statements(tmp_path: Path) -> None:
    # No account of the chart falls between two rows, and the two statements
    # still tie out: the Bilanz cross-check would report an account that only
    # one of them sees.
    bilanz, erfolg = _statements(tmp_path)
    assert bilanz.violations == []
    assert erfolg.violations == []
    flows = (
        erfolg.revenue
        + erfolg.expenses
        + erfolg.financial_expenses
        + erfolg.financial_income
        + erfolg.other_results
        + erfolg.direct_taxes
    )
    shown = [line.code for row in _bilanz_rows(bilanz) + flows for line in row.codes]
    assert sorted(shown) == ON_STATEMENTS  # each account once, none missing
    assert bilanz.total_assets == bilanz.total_liabilities_equity


def test_no_bilanz_row_cuts_through_a_group_of_the_chart(tmp_path: Path) -> None:
    bilanz, _ = _statements(tmp_path)
    groups = _groups()
    rows_of: dict[str, set[str]] = {}
    for row in _bilanz_rows(bilanz):
        for line in row.codes:
            if line.code in groups:
                rows_of.setdefault(groups[line.code], set()).add(row.key)
    split = {group for group, rows in rows_of.items() if len(rows) > 1}
    # Art. 959a Abs. 2 Ziff. 3 OR lists the reserves of group 290 one by one.
    assert split == {"290"}


# ── the lines of the statements ──────────────────────────────────────────────


def test_every_row_and_section_of_the_statements_has_its_wording() -> None:
    assert set(config.REPORT_LANGUAGES) == set(LANGS)
    lines = {key for key, _, _ in kmu.BILANZ_ROWS + kmu.ERFOLG_ROWS} | set(kmu.BILANZ_SECTIONS)
    assert lines - set(kmu.ROW_CODES) - set(LABELS) == set()
    assert set(kmu.ROW_CODES) & set(LABELS) == set()  # one wording per line
    assert [code for code in kmu.ROW_CODES.values() if code not in OFFICIAL] == []


def test_a_row_is_named_by_the_code_of_the_chart_it_starts_at() -> None:
    # Group 110 names the row from 1100, class 5 the row from 5000, group 14
    # the section whose first row starts at 1400: a name taken from the next
    # group would sit over the wrong accounts.
    starts = {key: lo for key, lo, _ in kmu.BILANZ_ROWS + kmu.ERFOLG_ROWS}
    starts |= {section: starts[rows[0]] for section, rows in kmu.BILANZ_SECTIONS.items()}
    assert {
        key: code
        for key, code in kmu.ROW_CODES.items()
        if key in starts and code.ljust(4, "0") != starts[key]
    } == {}
    # The year's result is a line of both statements and a row of neither:
    # 9200 closes the books.
    assert set(kmu.ROW_CODES) - set(starts) == {"result"}


# ── what the user reads ──────────────────────────────────────────────────────


def _flat(output: str) -> str:
    return " ".join(output.split())


@pytest.mark.parametrize(
    ("lang", "bilanz", "erfolg"),
    [
        (
            "fr",
            [
                "Bilan au 2026-12-31",
                "Art. 959a CO",
                "ACTIFS",
                "Actif circulant",
                "Trésorerie",
                "1020 Avoirs en banque",
                "Total des actifs",
                "Capitaux propres",
                "Capital social",
                "Total des passifs",
            ],
            [
                "Compte de résultat",
                "Art. 959b CO",
                "Charges de personnel",
                "5000 Charges salariales",
                "Bénéfice ou perte de l'exercice",
                "Contrôle — problèmes dans la comptabilité",
                "Problème",
            ],
        ),
        (
            "it",
            [
                "Bilancio al 2026-12-31",
                "Art. 959a CO",
                "ATTIVI",
                "Attivo circolante",
                "Liquidità",
                "1020 Averi bancari",
                "Totale attivi",
                "Capitale proprio",
                "Capitale sociale",
                "Totale passivi",
            ],
            [
                "Conto economico",
                "Art. 959b CO",
                "Costi per il personale",
                "5000 Salari",
                "Utile annuale o perdita annuale",
                "Verifica — problemi nella contabilità",
                "Problema",
            ],
        ),
    ],
)
def test_the_statements_read_in_french_and_italian(
    tmp_path: Path, lang: str, bilanz: list[str], erfolg: list[str]
) -> None:
    f = tmp_path / "main.bean"
    f.write_text(_books(["1020", "2800", "5000", "8300"]))  # 8300 is in no row: a problem
    args = ["--lang", lang, "-f", str(f)]
    res = runner.invoke(app, ["report", "bilanz", "--at", "2026-12-31", *args])
    assert res.exit_code == 0, res.output
    assert [text for text in bilanz if text not in _flat(res.output)] == []
    res = runner.invoke(app, ["report", "erfolg", "--year", "2026", *args])
    assert res.exit_code == 0, res.output
    assert [text for text in erfolg if text not in _flat(res.output)] == []


def test_a_language_quints_has_no_wording_for_is_refused(tmp_path: Path) -> None:
    f = tmp_path / "main.bean"
    f.write_text(_books(["1020", "2800"]))
    args = ["report", "bilanz", "--at", "2026-12-31", "--lang", "es", "-f", str(f)]
    res = runner.invoke(app, args)
    assert res.exit_code == 1
    assert "report language 'es': quints prints reports in en, de, fr, it" in res.output
    # The figures carry no wording: --json never asks which language.
    assert runner.invoke(app, [*args, "--json"]).exit_code == 0
    res = runner.invoke(app, ["report", "bundle", "--year", "2026", "--lang", "en,es"])
    assert res.exit_code != 0


@pytest.mark.parametrize(
    ("lang", "bank", "capital"),
    [
        ("de", "Bankguthaben", "Stammkapital"),
        ("fr", "Avoirs en banque", "Capital social"),
        ("it", "Averi bancari", "Capitale sociale"),
        ("en", "Cash at bank (incl. Postfinance)", "Share capital"),
    ],
)
def test_report_names_the_accounts_in_its_language(
    tmp_path: Path, lang: str, bank: str, capital: str
) -> None:
    f = tmp_path / "main.bean"
    f.write_text(_books(["1020", "2800"]))
    res = runner.invoke(app, ["report", "konten", "--year", "2026", "--lang", lang, "-f", str(f)])
    assert res.exit_code == 0, res.output
    assert f"1020 — {bank}" in res.output
    assert f"2800 — {capital}" in res.output


@pytest.mark.parametrize(
    ("legal_form", "equity"),
    [
        ("gmbh", "2800 — Stammkapital"),
        ("ag", "2800 — Aktienkapital"),
        ("einzelfirma", "2820 — Kapitaleinlagen und Kapitalrückzüge"),
    ],
)
def test_scaffolded_books_name_their_equity_for_the_legal_form(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, legal_form: str, equity: str
) -> None:
    """The steps a user types: scaffold with the demo quarter, print the Kontoblätter."""
    answers = tmp_path / "answers.toml"
    answers.write_text(f'legal_form = "{legal_form}"\ninclude_samples = true\n')
    proj = tmp_path / "books"
    res = runner.invoke(app, ["init", str(proj), "--answers", str(answers), "--no-git"])
    assert res.exit_code == 0, res.output

    monkeypatch.chdir(proj)
    res = runner.invoke(app, ["report", "konten", "--year", "2026", "--lang", "de"])
    assert res.exit_code == 0, res.output
    assert equity in res.output
