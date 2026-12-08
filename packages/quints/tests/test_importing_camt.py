"""`quints import ubs` and `quints import wise` on camt.053 statements.

The statements are the example project's samples, so the commands the docs
show run here on the same files.
"""

import json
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
_CFG = config.Config(
    import_ubs=config.UbsImport(
        iban="CH93 0076 2011 6238 5295 7",
        rules=((r"google workspace", "Liabilities:CH:GmbH:Payable:Trade", "*"),),
    ),
    import_wise=config.WiseImport(
        rules=(("cloudflare", "Expenses:CH:GmbH:IT:Hosting", "!"),),
    ),
)


def _ledger(tmp_path: Path, text: str = "") -> Path:
    path = tmp_path / "main.bean"
    path.write_text(f"2024-01-01 open {_UBS} CHF\n{text}")
    return path


def test_run_ubs_reads_a_camt_day(tmp_path: Path) -> None:
    result = importing.run_ubs(UBS_DAY, _ledger(tmp_path), out_dir=tmp_path / "staging", cfg=_CFG)

    # Dated by booking date; the merchant comes out of the booking text.
    assert [(d.date, d.payee, d.meta["ubs_ref"], d.flag) for d in result.drafts] == [
        (date(2026, 7, 3), "GOOGLE *SVCSmuster.", "9930684BN1183885", "!"),
        (date(2026, 7, 3), "Google Workspace muster", "9930684BN1091558", "*"),
    ]
    assert [(b.date, b.amount.number) for b in result.balances] == [
        (date(2026, 7, 4), Decimal("30407.14"))
    ]
    assert result.out_path is not None
    assert f"2026-07-04 balance {_UBS}" in result.out_path.read_text()


def test_run_ubs_drafts_a_booking_once_across_camt_and_mt940(tmp_path: Path) -> None:
    """UBS gives a booking the same reference in both formats."""
    out = tmp_path
    year = importing.run_ubs(UBS_YEAR, _ledger(tmp_path), out_dir=out / "a", cfg=_CFG)
    both = importing.run_ubs([UBS_DAY, UBS_YEAR], _ledger(tmp_path), out_dir=out / "b", cfg=_CFG)
    assert len(both.drafts) == len(year.drafts)
    assert [b.date for b in both.balances] == [date(2027, 1, 1)]  # only the latest closing

    # Booked from the MT940, a booking is not drafted again from the camt day.
    booked = _ledger(
        tmp_path,
        '2026-07-01 * "Google Workspace"\n'
        '    ubs_ref: "9930684BN1091558"\n'
        f"    {_UBS}  -54.48 CHF\n"
        "    Equity:Opening\n",
    )
    again = importing.run_ubs(UBS_DAY, booked, out_dir=out / "c", cfg=_CFG)
    assert again.skipped_ref == 1
    assert [d.meta["ubs_ref"] for d in again.drafts] == ["9930684BN1183885"]


def test_run_ubs_refuses_another_accounts_statement(tmp_path: Path) -> None:
    other = config.Config(import_ubs=config.UbsImport(iban="CH5604835012345678009"))
    with pytest.raises(ValueError, match=r"not a camt\.053 or MT940 statement for"):
        importing.run_ubs(UBS_DAY, _ledger(tmp_path), out_dir=tmp_path / "staging", cfg=other)
    with pytest.raises(ValueError, match=r"wise-eur-2026-08\.xml is not a camt\.053"):
        importing.run_ubs(
            [UBS_DAY, WISE_EUR], _ledger(tmp_path), out_dir=tmp_path / "staging", cfg=_CFG
        )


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
        ["import", "ubs", "statements/ubs-2026-07-03.xml", "statements/ubs-2026.mt940", "--json"],
    )
    assert ubs.exit_code == 0, ubs.output
    payload = json.loads(ubs.output)
    july = [d["payee"] for d in payload["drafts"] if d["date"] == "2026-07-03"]
    assert july == ["GOOGLE *SVCSmuster.", "Google Workspace muster"]
    assert len(payload["balances"]) == 1

    wise = runner.invoke(app, ["import", "wise", "statements/wise-eur-2026-08.xml"])
    assert wise.exit_code == 0, wise.output
    assert "^INV2026015" in wise.output  # the payment cleared the open export invoice
    assert "Foreign SaaS DUBLIN  → booked 2026-08-12" in wise.output
    assert "Closing balance assertion: 2026-09-01 398.22 EUR" in wise.output

    missing = runner.invoke(app, ["import", "ubs", "statements/ubs-2026-07-03.xml", "nope.xml"])
    assert missing.exit_code == 1 and "statement not found: nope.xml" in missing.output
