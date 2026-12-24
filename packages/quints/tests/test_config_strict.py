"""quints.toml is checked, not skimmed: a typo is an error, never a default.

`vat_registered = "no"` used to count as registered (a non-empty string),
`vat_methd = "saldo"` and `input_vatt` were ignored, and a ledger outside the
current directory silently ran on the built-in Example GmbH config.
"""

from pathlib import Path

import pytest
from typer.testing import CliRunner

from quints import config
from quints.cli import app

runner = CliRunner()
EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def _load(tmp_path: Path, text: str) -> config.Config:
    path = tmp_path / "quints.toml"
    path.write_text(text)
    return config.load(path)


@pytest.mark.parametrize(
    ("toml", "message"),
    [
        ('[entity]\nvat_methd = "saldo"\n', "vat_methd.*did you mean vat_method"),
        ('[accounts]\ninput_vatt = "Assets:X"\n', "input_vatt.*did you mean input_vat"),
        ('[entitiy]\nname = "X AG"\n', r"\[entitiy\].*did you mean \[entity\]"),
        ('[entity]\nvat_registered = "no"\n', "vat_registered.*true or false"),
        ("[payables]\ndefault_terms_days = true\n", "default_terms_days.*whole number"),
        ("[entity]\nvat_registered_since = 2026\n", "vat_registered_since.*date"),
        ("[import.bank.ubs]\nrulez = []\n", r"\[import\.bank\.ubs\] rulez.*rules"),
        ('[import.bank.ubs]\nrules = [["acme", "A:X"]]\n', "rules.*payee regex, account, flag"),
        ('[import.bank]\nubs = "CH93"\n', r"\[import\] bank.*named tables"),
        ('[import.ubs]\niban = "CH93"\n', r"\[import\] ubs is not a quints.toml key"),
        ('[import.bank.ubs]\niban = "CH93"\n', r"\[import\.bank\.ubs\] needs account"),
        ('[import.bank."../x"]\niban = "CH93"\n', "letters, digits, - and _ only"),
        ("[[vat.saldo]]\nrate = 6.2\nlabl = 'x'\n", r"\[\[vat\.saldo\]\] labl.*label"),
        ('[prices]\ncurrencies = "EUR"\n', "currencies.*list"),
        ('export_marker = ":X"\n', r"export_marker belongs under \[accounts\]"),
        ('[vat]\naccounting_basis = "received"\n', "accounting_basis.*agreed Entgelte"),
        ('[brand]\naccents = "#fff"\n', "accents.*did you mean accent"),
        ('[brand]\nink = "#6b1f4"\n', "ink.*must be a hex colour"),
        ('[brand]\naccent = "6b1f4a"\n', "accent.*must be a hex colour"),
        ('[brand]\naccent = "rgb(107,31,74)"\n', "accent.*must be a hex colour"),
        ('[brand]\nfont_display_weight = "heavy"\n', "font_display_weight 'heavy' is unknown"),
        ('[brand]\nlogo_height = "tall"\n', "logo_height.*positive number of mm"),
        ("[brand]\nlogo_height = nan\n", "logo_height.*positive number of mm"),
        ('[invoice]\naddress_window = "centre"\n', "address_window 'centre' is unknown"),
        ("[invoice]\naddress_top = 20\n", "address_top = 20 is off.*45 to 75 mm"),
        ("[invoice]\naddress_top = 120\n", "address_top = 120 is off.*45 to 75 mm"),
    ],
)
def test_typos_and_wrong_types_are_errors(tmp_path: Path, toml: str, message: str) -> None:
    with pytest.raises(config.ConfigError, match=message):
        _load(tmp_path, toml)


def test_brand_keys_reach_the_config(tmp_path: Path) -> None:
    text = """
[brand]
accent = "#fff8"
font = "Geist"
font_display_stretch = 125
logo = "brand/logo.svg"
font_dir = "/abs/fonts"
logo_height = 9
[invoice]
credit = false
address_window = "left"
address_top = 60
"""
    cfg = _load(tmp_path, text)
    assert cfg.brand == config.Brand(
        accent="#fff8",
        font="Geist",
        font_display="Geist",  # `font` is set and `font_display` is not: the title follows
        font_display_stretch=125,
        logo=tmp_path / "brand" / "logo.svg",  # beside quints.toml, wherever we run
        font_dir=Path("/abs/fonts"),
        logo_height=9.0,
    )
    assert cfg.brand.font_mono == "Geist Mono"  # keeps its own default
    assert (cfg.invoice_credit, cfg.invoice_address_window, cfg.invoice_address_top) == (
        False,
        "left",
        60.0,
    )
    both = _load(tmp_path, '[brand]\nfont = "Geist"\nfont_display = "Newsreader"\n')
    assert both.brand == config.Brand(font="Geist", font_display="Newsreader")
    assert _load(tmp_path, "").brand == config.Brand()
    for good in ("#fff", "#6b1f4a", "#6b1f4aff"):  # every hex form Typst takes
        assert _load(tmp_path, f'[brand]\naccent = "{good}"\n').brand.accent == good


def test_every_problem_is_listed_at_once(tmp_path: Path) -> None:
    with pytest.raises(config.ConfigError) as err:
        _load(tmp_path, '[entity]\nvat_methd = "saldo"\nvat_registered = "no"\n')
    assert "vat_methd" in str(err.value) and "vat_registered" in str(err.value)


def test_the_shipped_configs_still_load(tmp_path: Path) -> None:
    assert config.load(EXAMPLES / "quints.toml").entity_name


def test_cli_refuses_a_mistyped_config(tmp_path: Path) -> None:
    toml = tmp_path / "quints.toml"
    toml.write_text('[entity]\nvat_registered = "no"\n')
    led = tmp_path / "main.bean"
    led.write_text("")
    res = runner.invoke(app, ["--config", str(toml), "vat", "report", "-p", "2026", "-f", str(led)])
    assert res.exit_code == 1 and "vat_registered" in res.output


def test_config_is_found_next_to_the_ledger(tmp_path: Path) -> None:
    """`quints -f ~/books/main.bean …` from elsewhere uses ~/books/quints.toml
    (or the nearest one above it), not the built-in Example GmbH."""
    books = tmp_path / "books"
    (books / "sub").mkdir(parents=True)
    (books / "quints.toml").write_text('[entity]\nname = "Lookup AG"\n')
    for led in (books / "main.bean", books / "sub" / "main.bean"):
        led.write_text("")
        res = runner.invoke(app, ["vat", "report", "-p", "2026-Q1", "-f", str(led)])
        assert res.exit_code == 0, res.output
        assert "Lookup AG" in res.output
    # --config still wins.
    other = tmp_path / "other.toml"
    other.write_text('[entity]\nname = "Explicit GmbH"\n')
    argv = [
        "--config",
        str(other),
        "vat",
        "report",
        "-p",
        "2026-Q1",
        "-f",
        str(books / "main.bean"),
    ]
    assert "Explicit GmbH" in runner.invoke(app, argv).output
