"""Shared ledger helpers — loading, price lookup, rounding, account constants."""

from __future__ import annotations

import os
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date as Date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Literal, NamedTuple

from beancount import loader
from beancount.core import convert, data, prices
from beancount.core.amount import Amount

from . import diagnostics


class InvariantError(AssertionError):
    """A state the code assumes can never happen: a quints bug, not bad books."""


def invariant(condition: bool, message: str) -> None:
    """Always-on assertion. Plain ``assert`` is stripped under ``python -O``.

    For programmer errors only. Problems in the user's books or files are
    reported (a violation, a ``ValueError``), never asserted.
    """
    if not condition:
        raise InvariantError(message)


DEFAULT_LEDGER = Path("main.bean")
DEFAULT_PRICES = Path("prices.bean")

# Entity-specific account names live in quints.toml (see quints.config).
# Swiss VAT rates by validity start (Art. 25 MWSTG), newest first. Rates are
# law, not configuration: changes are announced years ahead and must not
# silently corrupt historical reports — always look up by date.
#
#   VAT_RATES          Normalsatz            (Art. 25 Abs. 1)
#   VAT_RATES_REDUCED  reduzierter Satz      (Art. 25 Abs. 2)
#   VAT_RATES_LODGING  Sondersatz Beherbergung (Art. 25 Abs. 4)
#
# The 2024 step is the AHV-financing increase (8.1 / 2.6 / 3.8 %); 2018 lowered
# the standard and lodging rates when the IV supplement lapsed, leaving the
# reduced rate untouched.
VAT_RATES = (
    (Date(2024, 1, 1), Decimal("0.081")),
    (Date(2018, 1, 1), Decimal("0.077")),
    (Date(2011, 1, 1), Decimal("0.080")),
)
VAT_RATES_REDUCED = (
    (Date(2024, 1, 1), Decimal("0.026")),
    (Date(2011, 1, 1), Decimal("0.025")),
)
VAT_RATES_LODGING = (
    (Date(2024, 1, 1), Decimal("0.038")),
    (Date(2018, 1, 1), Decimal("0.037")),
    (Date(2011, 1, 1), Decimal("0.038")),
)

# Rate class → its date-ranged table. The keys are the vocabulary the MWST
# report and the ``mwst:`` metadata share.
VAT_RATE_CLASSES: dict[str, tuple[tuple[Date, Decimal], ...]] = {
    "standard": VAT_RATES,
    "reduced": VAT_RATES_REDUCED,
    "lodging": VAT_RATES_LODGING,
}


class Source(NamedTuple):
    """Where a figure that is law comes from, and when someone last read it there."""

    url: str
    article: str
    checked_on: Date | None  # None: carried over, not yet re-read at `url`


_ESTV_RATES = "https://www.estv.admin.ch/estv/de/home/mehrwertsteuer/mwst-steuersaetze.html"
_ESTV_HISTORY = "https://www.estv.admin.ch/de/entwicklung-mehrwertsteuersaetze-schweiz"
_ESTV_SALDO = "https://www.estv.admin.ch/de/mwst-saldosteuersaetze-pauschalsteuersaetze"
_IN_FORCE = Source(_ESTV_RATES, "Art. 25 MWSTG", Date(2026, 11, 11))
_HISTORIC = Source(_ESTV_HISTORY, "Art. 25 MWSTG", Date(2026, 11, 11))

# One per rate period, keyed (rate class, validity start). A test fails when a
# period has none; the weekly CI run link-checks them and fails on one not
# re-read for a year.
RATE_SOURCES: dict[tuple[str, Date], Source] = {
    ("standard", Date(2024, 1, 1)): _IN_FORCE,
    ("standard", Date(2018, 1, 1)): _HISTORIC,
    ("standard", Date(2011, 1, 1)): _HISTORIC,
    ("reduced", Date(2024, 1, 1)): _IN_FORCE,
    ("reduced", Date(2011, 1, 1)): _HISTORIC,
    ("lodging", Date(2024, 1, 1)): _IN_FORCE,
    ("lodging", Date(2018, 1, 1)): _HISTORIC,
    ("lodging", Date(2011, 1, 1)): _HISTORIC,
    ("saldo", Date(2024, 1, 1)): Source(
        _ESTV_SALDO, "Art. 37 MWSTG, SR 641.202.62", Date(2026, 11, 11)
    ),
    # The list in force until 2023 is no longer on the ESTV page: not re-read.
    ("saldo", Date(2011, 1, 1)): Source(_ESTV_SALDO, "Art. 37 MWSTG, SR 641.202.62", None),
}


# Saldosteuersätze (Art. 37 MWSTG): the ESTV grants a business one or more of
# this discrete list, per branch/activity. The list itself is law — Verordnung
# der ESTV über die Höhe der Saldosteuersätze nach Branchen und Tätigkeiten,
# SR 641.202.62 (vom 5.9.2024, Stand 1.1.2025, AS 2024 500); the 2024 step came
# with the rate increase (AS 2023 18). Newest first, like VAT_RATES.
# Spelled as the ordinance prints them, in per cent.
_SSS_FROM_2024 = "0.1 0.6 1.3 2.1 3.0 3.7 4.5 5.3 6.2 6.8"
_SSS_UNTIL_2023 = "0.1 0.6 1.2 2.0 2.8 3.5 4.3 5.1 5.9 6.5"


def _percents(spec: str) -> tuple[Decimal, ...]:
    return tuple(Decimal(p) / 100 for p in spec.split())


SALDO_RATES: tuple[tuple[Date, tuple[Decimal, ...]], ...] = (
    (Date(2024, 1, 1), _percents(_SSS_FROM_2024)),
    (Date(2011, 1, 1), _percents(_SSS_UNTIL_2023)),
)


def saldo_rates(on: Date) -> tuple[Decimal, ...]:
    """The Saldosteuersätze the ESTV could grant on ``on`` (SR 641.202.62)."""
    for start, rates in SALDO_RATES:
        if on >= start:
            return rates
    raise ValueError(f"no Swiss Saldosteuersatz list known for {on}")


def is_saldo_rate(rate: Decimal) -> bool:
    """True if ``rate`` is (or was) a permitted Saldosteuersatz.

    Any vintage counts: a business still declaring a pre-2024 supply under
    Ziffer 322 does so at the rate granted back then.
    """
    return any(rate in rates for _start, rates in SALDO_RATES)


def vat_rate(on: Date, rate_class: str = "standard") -> Decimal:
    """Swiss VAT rate of ``rate_class`` in force on ``on`` (Art. 25 MWSTG)."""
    table = VAT_RATE_CLASSES.get(rate_class)
    if table is None:
        raise ValueError(f"unknown VAT rate class {rate_class!r}")
    for start, r in table:
        if on >= start:
            return r
    raise ValueError(f"no Swiss {rate_class} VAT rate known for {on}")


def rappen(value: Decimal) -> Decimal:
    """Round to 0.01 CHF, half-up (Swiss Rappen rounding)."""
    return value.quantize(Decimal("0.01"), ROUND_HALF_UP)


def atomic_write(path: Path, content: str | bytes, *, overwrite: bool = True) -> None:
    """Write ``path`` whole or not at all: a crash leaves the old file or the new one.

    The bytes go to a temporary file in the same directory (same filesystem,
    so the final step is a rename), are fsynced, then moved into place.
    ``overwrite=False`` never replaces an existing file: it raises
    :class:`FileExistsError` instead, atomically (a hard link fails if the name
    is taken), and leaves nothing behind.
    """
    payload = content.encode() if isinstance(content, str) else content
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        if overwrite:
            os.replace(tmp, path)
        else:
            os.link(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def load_entries(ledger: Path):
    """Load a ledger; returns (entries, errors).

    Raw beancount errors, for ``quints check``. A report loads with
    :func:`load` instead, so the errors become its violations.
    """
    entries, errors, _ = loader.load_file(str(ledger))
    return entries, errors


Severity = Literal["error", "warning"]


@dataclass
class Violation:
    """A problem in the books a report cannot represent — listed, never silently dropped.

    ``code`` names the rule (docs/reference/diagnostics.md); an ``error``
    fails ``quints check``, a ``warning`` only with ``--strict``. ``file`` is
    relative to the repository root (:func:`quints.diagnostics.relative`).
    ``fix`` is the line to insert below ``line`` that resolves the problem,
    set only when no judgement is involved.
    """

    date: str
    payee: str
    narration: str
    message: str
    expected: Decimal = Decimal("0")
    posted: Decimal = Decimal("0")
    code: str = ""
    severity: Severity = "error"
    file: str | None = None
    line: int | None = None
    fix: str = ""

    @property
    def located(self) -> str:
        """``path:line: message``, or the message alone when it has no place."""
        place = diagnostics.where(self)
        return f"{place}: {self.message}" if place else self.message


def location(source: object) -> tuple[str | None, int | None]:
    """(file, line) from a directive's meta or an error's source; "<load>" is no file."""
    if not isinstance(source, dict):
        return None, None
    filename, lineno = source.get("filename"), source.get("lineno")
    if not filename or str(filename).startswith("<"):
        return None, None
    return diagnostics.relative(str(filename)), lineno if isinstance(lineno, int) else None


def violation_at(
    entry: data.Directive,
    message: str,
    *,
    code: str,
    severity: Severity = "error",
    expected: Decimal = Decimal("0"),
    posted: Decimal = Decimal("0"),
    fix: str = "",
) -> Violation:
    """A violation located at ``entry``: its date, and a transaction's payee and narration."""
    txn = entry if isinstance(entry, data.Transaction) else None
    file, line = location(entry.meta)
    return Violation(
        str(entry.date),
        (txn.payee or "") if txn else "",
        (txn.narration or "") if txn else "",
        message,
        expected,
        posted,
        code,
        severity,
        file,
        line,
        fix,
    )


# A loader error's class names what went wrong; any other class is `ledger`.
LOADER_CODES = {
    "LexerError": "ledger-syntax",
    "ParserError": "ledger-syntax",
    "ParserSyntaxError": "ledger-syntax",
    "LoadError": "ledger-load",
    "BalanceError": "ledger-balance",
    "CompareError": "ledger-duplicate",
    "KmuError": "kmu-missing",
    "VoucherInputVatError": "voucher-input-vat",
    "VoucherUnlinkedError": "voucher-unlinked",
}


def violations(errors: Sequence[object]) -> list[Violation]:
    """Beancount loader errors as report violations, located at their ``file:line``.

    The loader drops what it cannot read (a missing include, a syntax error)
    and keeps the rest, so a report computed from it is short: it must say so.
    """
    out: list[Violation] = []
    for err in errors:
        entry = getattr(err, "entry", None)
        on = getattr(entry, "date", None)
        txn = entry if isinstance(entry, data.Transaction) else None
        file, line = location(getattr(err, "source", None))
        code = LOADER_CODES.get(type(err).__name__, "ledger")
        # noduplicates prints both entries whole, absolute paths included.
        message = (
            "the same entry is booked twice"
            if code == "ledger-duplicate"
            else getattr(err, "message", err)
        )
        out.append(
            Violation(
                str(on) if on is not None else "",
                (txn.payee or "") if txn else "",
                (txn.narration or "") if txn else "",
                f"ledger error: {message}",
                code=code,
                file=file,
                line=line,
            )
        )
    return out


# A ledger loaded once and shared by several reports: (entries, loader violations).
Loaded = tuple[data.Directives, list[Violation]]


def load(ledger: Path) -> Loaded:
    """Load a ledger for a report: (entries, its loader errors as violations)."""
    entries, errors = load_entries(ledger)
    return entries, violations(errors)


def has_document(e: data.Transaction) -> bool:
    """A ``document…:`` key on the transaction or any of its postings."""
    return any(key.startswith("document") for key in (e.meta or {})) or any(
        any(key.startswith("document") for key in (p.meta or {})) for p in e.postings
    )


class RateUnavailable(Exception):
    """No <ccy>→CHF rate on or before the requested date."""

    def __init__(self, ccy: str, on: Date):
        self.ccy = ccy
        self.on = on
        super().__init__(f"no {ccy}→CHF rate on or before {on}")


def to_chf(units: Amount, on: Date, price_map: prices.PriceMap) -> Decimal:
    """``units`` in CHF at ``on`` (the price map's latest rate on/before it).

    Raises :class:`RateUnavailable` rather than valuing the amount at 0.
    """
    number = units.number
    if number is None:  # the loader interpolates every amount
        raise InvariantError(f"incomplete amount {units} in a loaded ledger")
    if units.currency == "CHF":
        return number
    conv = convert.convert_amount(units, "CHF", price_map, date=on)
    if conv.currency != "CHF" or conv.number is None:
        raise RateUnavailable(units.currency, on)
    return conv.number


def rate(
    price_map: prices.PriceMap, ccy: str, on: Date, quote: str = "CHF"
) -> tuple[Date | None, Decimal | None]:
    """(rate_date, Decimal) for 1 <ccy> = X <quote> on/before ``on``.

    Returns (on, 1) when ccy == quote and (None, None) when no rate is
    available.
    """
    if ccy.upper() == quote.upper():
        return on, Decimal("1")
    return prices.get_price(price_map, (ccy.upper(), quote.upper()), on)


@dataclass
class Stats:
    """What a loaded ledger contains — the summary `quints check` prints."""

    directives: int = 0
    by_type: dict[str, int] = field(default_factory=dict)
    first_transaction: Date | None = None
    last_transaction: Date | None = None
    open_accounts: int = 0
    currencies: tuple[str, ...] = ()

    @property
    def transactions(self) -> int:
        return self.by_type.get("Transaction", 0)


def stats(entries: data.Directives) -> Stats:
    """Count directives by type, the transaction span, open accounts, currencies."""
    by_type: dict[str, int] = {}
    first: Date | None = None
    last: Date | None = None
    opened: set[str] = set()
    closed: set[str] = set()
    currencies: set[str] = set()
    for e in entries:
        kind = type(e).__name__
        by_type[kind] = by_type.get(kind, 0) + 1
        if isinstance(e, data.Transaction):
            first = e.date if first is None else min(first, e.date)
            last = e.date if last is None else max(last, e.date)
            for p in e.postings:
                if p.units is not None:
                    currencies.add(p.units.currency)
        elif isinstance(e, data.Open):
            opened.add(e.account)
        elif isinstance(e, data.Close):
            closed.add(e.account)
    return Stats(
        directives=len(entries),
        by_type=by_type,
        first_transaction=first,
        last_transaction=last,
        open_accounts=len(opened - closed),
        currencies=tuple(sorted(currencies)),
    )
