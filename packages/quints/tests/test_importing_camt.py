"""`quints import` on camt.053 statements.

The statements are the example project's samples, so the commands the docs
show run here on the same files.
"""

import json
import re
import shutil
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from typer.testing import CliRunner

from quints import config, importing
from quints.cli import app

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
UBS_DAY = EXAMPLES / "statements" / "ubs-2026-07-03.xml"  # the last two bookings of UBS_YEAR
UBS_YEAR = EXAMPLES / "statements" / "ubs-2026.mt940"
WISE_EUR = EXAMPLES / "statements" / "wise-eur-2026-08.xml"

_UBS = "Assets:CH:GmbH:Current:UBS:CHF"
_BANK = config.BankImport(
    name="ubs",
    account=_UBS,
    iban="CH93 0076 2011 6238 5295 7",
    rules=((r"google workspace", "Liabilities:CH:GmbH:Payable:Trade", "*"),),
)
_CFG = config.Config(
    import_banks=(_BANK,),
    import_wise=config.WiseImport(
        rules=(("cloudflare", "Expenses:CH:GmbH:IT:Hosting", "!"),),
    ),
)


def _ledger(tmp_path: Path, text: str = "") -> Path:
    path = tmp_path / "main.bean"
    path.write_text(f"2024-01-01 open {_UBS} CHF\n{text}")
    return path


def _import(
    statements: list[Path], ledger_file: Path, out_dir: Path, cfg: config.Config = _CFG
) -> importing.ImportResult:
    (result,) = importing.run(statements, ledger_file, out_dir=out_dir, cfg=cfg)
    return result


def test_import_reads_a_camt_day(tmp_path: Path) -> None:
    result = _import([UBS_DAY], _ledger(tmp_path), tmp_path / "staging")

    # Dated by booking date; the merchant comes out of the booking text.
    assert [(d.date, d.payee, d.meta["bank_ref"], d.flag) for d in result.drafts] == [
        (date(2026, 7, 3), "GOOGLE *SVCSmuster.", "9930684BN1183885", "!"),
        (date(2026, 7, 3), "Google Workspace muster", "9930684BN1091558", "*"),
    ]
    assert [(b.date, b.amount.number) for b in result.balances] == [
        (date(2026, 7, 4), Decimal("30407.14"))
    ]
    assert result.out_path is not None
    assert f"2026-07-04 balance {_UBS}" in result.out_path.read_text()


def test_import_reads_another_banks_camt_by_the_standard(tmp_path: Path) -> None:
    """No bank is named in quints.toml: the statement says who issued it."""
    other = tmp_path / "other-bank.xml"
    other.write_text(UBS_DAY.read_text().replace("UBSWCHZH80A", "ZKBKCHZZ80A"))
    result = _import([other], _ledger(tmp_path), tmp_path / "staging")
    # The same bookings, without what only UBS's importer knows: the payee in its text.
    assert [(d.payee, d.meta["bank_ref"]) for d in result.drafts] == [
        ("", "9930684BN1183885"),
        ("", "9930684BN1091558"),
    ]
    assert len(result.balances) == 1


def test_import_drafts_a_booking_once_across_camt_and_mt940(tmp_path: Path) -> None:
    """UBS gives a booking the same reference in both formats."""
    out = tmp_path
    year = _import([UBS_YEAR], _ledger(tmp_path), out / "a")
    both = _import([UBS_DAY, UBS_YEAR], _ledger(tmp_path), out / "b")
    assert len(both.drafts) == len(year.drafts)
    assert [b.date for b in both.balances] == [date(2027, 1, 1)]  # only the latest closing

    # Booked from the MT940, a booking is not drafted again from the camt day.
    booked = _ledger(
        tmp_path,
        '2026-07-01 * "Google Workspace"\n'
        '    bank_ref: "9930684BN1091558"\n'
        f"    {_UBS}  -54.48 CHF\n"
        "    Equity:Opening\n",
    )
    again = _import([UBS_DAY], booked, out / "c")
    assert again.skipped_ref == 1
    assert [d.meta["bank_ref"] for d in again.drafts] == ["9930684BN1183885"]


def test_import_counts_a_reference_two_entries_of_one_file_share(tmp_path: Path) -> None:
    """A reference is drafted as often as one file carries it, however many files do."""
    shared = tmp_path / "shared.xml"
    shared.write_text(UBS_DAY.read_text().replace("9930684BN1091558", "9930684BN1183885"))
    again = tmp_path / "downloaded-twice.xml"
    again.write_text(shared.read_text())

    result = _import([shared, again], _ledger(tmp_path), tmp_path / "staging")
    assert [d.meta["bank_ref"] for d in result.drafts] == ["9930684BN1183885"] * 2


def test_import_places_each_statement_under_its_account(tmp_path: Path) -> None:
    out = tmp_path / "staging"
    bank, wise = importing.run([WISE_EUR, UBS_DAY], _ledger(tmp_path), out_dir=out, cfg=_CFG)
    assert (bank.source, wise.source) == (str(UBS_DAY), str(WISE_EUR))
    assert bank.out_path is not None and bank.out_path.name.endswith("-ubs.bean")
    assert wise.out_path is not None and wise.out_path.name.endswith("-wise.bean")


def test_import_refuses_a_statement_no_account_claims(tmp_path: Path) -> None:
    out = tmp_path / "staging"
    other = config.Config(
        import_banks=(config.BankImport("other", _UBS, iban="CH5604835012345678009"),)
    )
    with pytest.raises(
        ValueError, match=r"not a statement for any account.*\[import\.bank\.other\]"
    ):
        importing.run([UBS_DAY], _ledger(tmp_path), out_dir=out, cfg=other)
    # Placed before any is drafted: the one the bank does claim is not staged either.
    bank_only = config.Config(import_banks=(_BANK,))
    with pytest.raises(ValueError, match=r"wise-eur-2026-08\.xml is not a statement for any"):
        importing.run([UBS_DAY, WISE_EUR], _ledger(tmp_path), out_dir=out, cfg=bank_only)
    assert not out.exists()
    with pytest.raises(ValueError, match="configured: none"):
        importing.run([UBS_DAY], _ledger(tmp_path), out_dir=out, cfg=config.Config())


def test_import_refuses_a_statement_two_accounts_claim(tmp_path: Path) -> None:
    twice = config.Config(import_banks=(_BANK, config.BankImport("copy", _UBS, iban=_BANK.iban)))
    with pytest.raises(ValueError, match=r"fits \[import\.bank\.ubs\] and \[import\.bank\.copy\]"):
        importing.run([UBS_DAY], _ledger(tmp_path), out_dir=tmp_path / "staging", cfg=twice)


def test_run_wise_reads_the_camt_download(tmp_path: Path) -> None:
    ledger_file = tmp_path / "main.bean"
    ledger_file.write_text(
        "2024-01-01 open Assets:CH:GmbH:Current:Wise:EUR EUR\n"
        "2024-01-01 open Expenses:CH:GmbH:IT:Hosting\n"
        '2026-08-12 * "Foreign SaaS" "Cloud hosting"\n'
        "    Expenses:CH:GmbH:IT:Hosting       100.00 EUR\n"
        "    Assets:CH:GmbH:Current:Wise:EUR  -100.00 EUR\n"
    )
    out = tmp_path / "staging"
    result = importing.run_wise([WISE_EUR], ledger_file, out_dir=out, cfg=_CFG)

    assert [t.payee for t, _ in result.legacy_matches] == ["Foreign SaaS DUBLIN"]
    transfer, card = result.drafts
    assert (transfer.payee, transfer.meta["wise_id"]) == ("Globex Ltd", "TRANSFER-2000001")
    # The fee entry is folded into its card payment and posted apart.
    assert [(p.account, p.units.number) for p in card.postings if p.units] == [
        ("Assets:CH:GmbH:Current:Wise:EUR", Decimal("-1.78")),
        ("Expenses:CH:GmbH:BankFees:Wise", Decimal("0.02")),
        ("Expenses:CH:GmbH:IT:Hosting", Decimal("1.76")),
    ]
    assert [(b.date, b.amount.number) for b in result.balances] == [
        (date(2026, 9, 1), Decimal("398.22"))
    ]

    stranger = config.Config(import_wise=config.WiseImport(holder="Someone Else"))
    with pytest.raises(ValueError, match="not a Wise balance statement"):
        importing.run_wise([WISE_EUR], ledger_file, out_dir=out, cfg=stranger)


def test_cli_imports_camt_statements(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The steps a user takes, in the example project."""
    project = tmp_path / "example"
    shutil.copytree(EXAMPLES, project)
    monkeypatch.chdir(project)
    runner = CliRunner()

    ubs = runner.invoke(
        app,
        ["import", "statements/ubs-2026-07-03.xml", "statements/ubs-2026.mt940", "--json"],
    )
    assert ubs.exit_code == 0, ubs.output
    (payload,) = json.loads(ubs.output)["imports"]
    july = [d["payee"] for d in payload["drafts"] if d["date"] == "2026-07-03"]
    assert july == ["GOOGLE *SVCSmuster.", "Google Workspace muster"]
    assert len(payload["balances"]) == 1

    wise = runner.invoke(app, ["import", "statements/wise-eur-2026-08.xml"])
    assert wise.exit_code == 0, wise.output
    assert "^INV2026015" in wise.output  # the payment cleared the open export invoice
    assert "Foreign SaaS DUBLIN  → booked 2026-08-12" in wise.output
    assert "Closing balance assertion: 2026-09-01 398.22 EUR" in wise.output

    missing = runner.invoke(app, ["import", "statements/ubs-2026-07-03.xml", "nope.xml"])
    assert missing.exit_code == 1 and "statement not found: nope.xml" in missing.output

    # Two accounts in one command, options first, and the explicit spelling.
    both = runner.invoke(
        app,
        ["import", "--json", "statements/wise-eur-2026-08.xml", "statements/ubs-2026-07-03.xml"],
    )
    assert both.exit_code == 0, both.output
    assert [Path(i["staging_file"]).name[11:] for i in json.loads(both.output)["imports"]] == [
        "ubs-2.bean",
        "wise-2.bean",
    ]
    assert runner.invoke(app, ["import", "files", "statements/ubs-2026.mt940"]).exit_code == 0
    assert runner.invoke(app, ["import", "wise", "statements/wise-eur-2026-08.xml"]).exit_code == 0
    # GitHub Actions makes rich colour the help: compare the text, not the styling.
    styled = runner.invoke(app, ["import", "--help"], terminal_width=200).output
    assert "quints import <statement>" in re.sub(r"\x1b\[[0-9;]*m", "", styled)

    stranger = runner.invoke(app, ["import", "quints.toml", "--json"])
    assert stranger.exit_code == 1
    assert "not a statement for any account" in json.loads(stranger.output)["errors"][0]["message"]
