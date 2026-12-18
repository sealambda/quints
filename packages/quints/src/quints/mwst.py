"""Swiss MWST (VAT) report — Form 310, effective method (effektive Methode).

Ziffern, labels and arithmetic follow the official ESTV form **MWST-4470,
"Abrechnung nach der effektiven Methode", gültig ab 01.01.2024**
(<https://www.estv2.admin.ch/mwst/formulare/mwst-form-abr-muster-2024-4470-eff-de.pdf>;
the annual reconciliation ``DM_0550_03 / 01.24`` prints the same Ziffern):

    I. UMSATZ
    200  Total der vereinbarten bzw. vereinnahmten Entgelte (weltweiter Umsatz)
    205  davon optierte Leistungen (Art. 21, Option nach Art. 22) — a memo line
    220  Von der Steuer befreite Leistungen (u.a. Exporte, Art. 23)
    221  Leistungen im Ausland (Ort der Leistung im Ausland)
    225  Übertragung im Meldeverfahren (Art. 38)
    230  Von der Steuer ausgenommene Inlandleistungen (Art. 21, ohne Option)
    235  Entgeltsminderungen (Skonti, Rabatte, Debitorenverluste)
    280  Diverses
    289  Total Abzüge            = 220 + 221 + 225 + 230 + 235 + 280
    299  Steuerbarer Gesamtumsatz = 200 − 289

    II. STEUERBERECHNUNG        ab 01.01.2024      bis 31.12.2023
    Normalsatz                  303   8.1 %        302   7.7 %
    Reduzierter Satz            313   2.6 %        312   2.5 %
    Beherbergung                343   3.8 %        342   3.7 %
    Bezugsteuer (Art. 45 ff.)   383                382
    399  Total geschuldete Steuer = Steuer 302…383
    400  Vorsteuer auf Material- und Dienstleistungsaufwand
    405  Vorsteuer auf Investitionen und übrigem Betriebsaufwand
    410  Einlageentsteuerung (Art. 32)                                    +
    415  Vorsteuerkorrekturen: gemischte Verwendung, Eigenverbrauch (30/31) −
    420  Vorsteuerkürzungen: Nicht-Entgelte (Art. 33 Abs. 2)              −
    479  Total Vorsteuer          = 400 + 405 + 410 − 415 − 420
    500  Zu bezahlender Betrag    = 399 − 479, when positive
    510  Guthaben der steuerpflichtigen Person = 479 − 399, when positive

    III. ANDERE MITTELFLÜSSE (Art. 18 Abs. 2)
    900  Subventionen, Tourismusabgaben, Entsorgungs-/Wasserwerkbeiträge
    910  Spenden, Dividenden, Schadenersatz usw.

Rates are law and live date-ranged in :data:`quints.ledger.VAT_RATE_CLASSES`
(Art. 25 MWSTG). The form carries two vintages side by side, so a supply made
before 2024 and declared later still files under 302/312/342/382: quints takes
the vintage from the transaction date, or from an explicit ``mwst: "old_rate"``.

**Where a booking lands** — deterministic, in this order:

1. ``mwst:`` metadata on the posting, else on the transaction: a
   space-separated list of tokens from :data:`VOCABULARY`. An unknown token is
   reported as a violation, never ignored.
2. the account's ``kmu:`` code (:func:`quints.kmu.kmu_map`): Erlösminderungen
   3800–3899 are Ziffer 235; an income account outside 3000–3899 (FX gains,
   rounding, Bestandesänderungen) is not Entgelt and stays out entirely; an
   input-VAT counter-leg in Kontenklasse 4 is Ziffer 400, anything else
   (investments 1400–1799, übriger Betriebsaufwand 5/6/7) Ziffer 405.
3. the income-account markers from ``quints.toml`` (``export_goods_marker``
   → 220, ``export_marker`` → 221, ``exempt_marker`` → 230,
   ``optioned_marker`` → 205, ``reduced_marker``/``lodging_marker`` → rate
   class).
4. otherwise: domestic turnover at the standard rate.

A customer advance (``advances_domestic`` / ``advances_export``) is turnover
too: credited when the payment arrives, debited back by the invoice that
credits it, so each period declares what it received or invoiced on top.

VAT is computed on an **accrual** basis directly from ledger entries: output
VAT from OutputVAT movements (credits accrue, a credit note's debit reverses),
input VAT from InputVAT movements, Bezugsteuer from Bezugsteuer movements
(Art. 45 ff.; the matching InputVAT debit is deducted on its own, so the pair
is cash-neutral; a reversal's debit reduces it). A settlement transaction — one
touching ``payable_vat`` — is skipped wholesale, so the quarterly flush never
re-enters the return. An InputVAT *credit* outside a settlement reduces the
input VAT when it comes with a credited expense or investment leg (a supplier
credit note, Art. 41 Abs. 2); tagged 415/420 it is a correction. Input VAT
moved into cost on the day liability starts is the reversal of input VAT booked
before registering, and stays out like a settlement; on any other day it is a
violation, since quints can't tell it from an untagged Vorsteuerkorrektur.

A VAT leg booked in a foreign currency is counted at its CHF value and
flagged (the return is in CHF). An amount quints cannot value — no rate on or
before its date — is left out and listed, never counted as CHF 0.

The return declares **turnover**, and the tax is turnover × rate, summed
unrounded and rounded once (eCH-0217 Kap. 6.2: "Die Steuer muss vom Umsatz
berechnet werden … ohne Runden in den Zwischenschritten") — the ESTV portal
recomputes it that way and rejects a return whose 500/510 disagrees. So the
OutputVAT the books posted is not what is declared: every transaction with
turnover is checked against net × rate within :func:`_tolerance` (a mismatch
is a :class:`Violation`, text and ``--json``), and the Rappen left between
the account and the declared tax are cleared by the settlement.

Computation (`compute`) is separated from presentation (`render`) so a future
web/TUI front-end can consume the :class:`MwstReport` dataclass directly.

JSON contract: every ``zNNN`` field is a Form-310 Ziffer. ``z500`` is the
*signed* net — the figure the settlement posts, negative when the ESTV owes
you; the form splits it into 500 (owed) and 510 (credit), and ``z510`` carries
the credit as a positive magnitude.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date as Date
from datetime import timedelta
from decimal import Decimal
from itertools import pairwise
from pathlib import Path

from beancount.core import convert as bc_convert
from beancount.core import data
from beancount.core import prices as bc_prices
from beancount.core.amount import Amount
from rich import box
from rich.console import Console
from rich.table import Table

from . import config, kmu, ledger, ui

_QUARTER_MONTHS = {
    1: ("01-01", "03-31"),
    2: ("04-01", "06-30"),
    3: ("07-01", "09-30"),
    4: ("10-01", "12-31"),
}

# The date the form's two rate vintages meet (AHV-Zusatzfinanzierung).
RATE_CHANGE = Date(2024, 1, 1)
_BEFORE_CHANGE = RATE_CHANGE - timedelta(days=1)

# Metadata key carrying the VAT vocabulary, on a posting or a transaction.
META_KEY = "mwst"

# rate class → (Ziffer ab 01.01.2024, Ziffer bis 31.12.2023, label, short label)
RATE_ZIFFERN: dict[str, tuple[str, str, str, str]] = {
    "standard": ("303", "302", "Leistungen zum Normalsatz", "Normalsatz"),
    "reduced": ("313", "312", "Leistungen zum reduzierten Satz", "Reduzierter Satz"),
    "lodging": ("343", "342", "Beherbergungsleistungen", "Beherbergung"),
}
BEZUGSTEUER_ZIFFERN = ("383", "382")  # (ab 01.01.2024, bis 31.12.2023)
# The Saldosteuersatz form has one turnover line per vintage; the granted rates
# are split across it on the "Beiblatt zu den Ziffern 322 und 323".
SALDO_ZIFFERN = ("323", "322")  # (ab 01.01.2024, bis 31.12.2023)
SSS_PREFIX = "sss="  # mwst: "sss=6.2" pins a posting to a granted rate

METHOD_NAMES = {
    "effective": "Effektive Abrechnungsmethode",
    "saldo": "Saldosteuersatzmethode (Art. 37 MWSTG)",
}

FORMS = {
    "effective": "Formular 310 (MWST-4470, ab 01.01.2024)",
    "saldo": "Abrechnung SSS (MWST-Info 12, ab 01.01.2025)",
}

# Turnover buckets → the Ziffer they are deducted under. "taxable" is the
# residual: it feeds the rate rows and, through them, Ziffer 299.
TURNOVER_ZIFFERN: dict[str, str] = {
    "export_goods": "220",
    "export": "221",
    "meldeverfahren": "225",
    "exempt": "230",
    "reduction": "235",
    "diverses": "280",
}
# Buckets outside Ziffer 200 entirely (Nicht-Entgelte, Art. 18 Abs. 2).
FLOW_ZIFFERN: dict[str, str] = {"subvention": "900", "donation": "910"}

# Input-VAT tokens → Ziffer, corrections first (they win over 400/405).
INPUT_ZIFFERN: dict[str, str] = {
    "einlageentsteuerung": "410",
    "vorsteuerkorrektur": "415",
    "vorsteuerkuerzung": "420",
    "material": "400",
    "investment": "405",
}
MINUS_ZIFFERN = ("415", "420")  # the form subtracts these from Ziffer 479

VOCABULARY = frozenset(
    {"taxable", "standard", "reduced", "lodging", "optioned", "old_rate", "not_entgelt"}
    | set(TURNOVER_ZIFFERN)
    | set(FLOW_ZIFFERN)
    | set(INPUT_ZIFFERN)
)

# KMU Kontenrahmen (veb.ch) code ranges the classification relies on.
REDUCTION_CODES = ("3800", "3899")  # Erlösminderungen, Verluste Forderungen
# Betrieblicher Ertrag aus Lieferungen und Leistungen, up to the
# Erlösminderungen block. 39xx Bestandesänderungen are a valuation adjustment,
# not Entgelt, and stay out of the return like any non-Klasse-3 income.
TURNOVER_CODES = ("3000", "3899")
# Betrieblicher Nebenerfolg (7) and betriebsfremder/ausserordentlicher Erfolg
# (8): income there may or may not be Entgelt — it needs a mwst: tag.
SIDE_CODES = ("7000", "8999")
INPUT_COUNTER_CODES = (("1400", "1799"), ("4000", "7999"))  # Anlagen, Aufwand


_HALF_MONTHS = {1: ("01-01", "06-30"), 2: ("07-01", "12-31")}
_PERIOD_SPEC = re.compile(r"^(\d{4})(?:-?([QH])([1-4]))?$")


def period_range(period: str) -> tuple[str, str]:
    """'2026-Q2' → ('2026-04-01', '2026-06-30'); also '2026-H1' and '2026'.

    Quarters are the effective method's Abrechnungsperioden, half-years the
    Saldosteuersatz method's (Art. 35 MWSTG); a bare year is the annual
    settlement (Art. 35 Abs. 1bis Bst. b MWSTG, on request since 2025).
    """
    m = _PERIOD_SPEC.match(period.upper().replace(" ", ""))
    if not m:
        raise ValueError(f"bad period {period!r}, expected e.g. 2026-Q2, 2026-H1 or 2026")
    year, kind, n = int(m.group(1)), m.group(2), m.group(3)
    if kind is None:
        return f"{year}-01-01", f"{year}-12-31"
    index = int(n)
    months = _QUARTER_MONTHS if kind == "Q" else _HALF_MONTHS
    if index not in months:
        raise ValueError(f"bad period {period!r}: there is no {kind}{index}")
    start, end = months[index]
    return f"{year}-{start}", f"{year}-{end}"


def period_label(period: str) -> str:
    """Normalise a period spec for the ``^VAT-<label>`` link: '2026q3' → '2026-Q3'."""
    m = _PERIOD_SPEC.match(period.upper().replace(" ", ""))
    if not m:
        raise ValueError(f"bad period {period!r}, expected e.g. 2026-Q2, 2026-H1 or 2026")
    year, kind, n = m.group(1), m.group(2), m.group(3)
    return year if kind is None else f"{year}-{kind}{n}"


_PERIODS_IN_YEAR = {"quarter": ("Q1", "Q2", "Q3", "Q4"), "half-year": ("H1", "H2"), "year": ("",)}


def vat_periods(year: int, cfg: config.Config) -> list[str]:
    """The ``VAT-<period>`` links a year's settlements must carry.

    One per Abrechnungsperiode the entity was liable in: the grid is the
    filing period in force that year (a change always starts on 1 January,
    so a year has one), clipped to the registration.
    """
    links: list[str] = []
    for phase in cfg.vat_phases:
        for suffix in _PERIODS_IN_YEAR[phase.period]:
            spec = f"{year}-{suffix}" if suffix else str(year)
            start, end = (Date.fromisoformat(d) for d in period_range(spec))
            if (
                phase.covers(start)
                or phase.covers(end)
                or (phase.start is not None and start <= phase.start <= end)
            ):
                links.append(f"VAT-{period_label(spec)}")
    return links


def settled_periods(entries: data.Directives, cfg: config.Config) -> set[str]:
    """The ``VAT-<period>`` links of the settlement transactions: filed periods.

    A settlement links its period and flushes the VAT accounts into the payable
    one. A payment or an annual-filing instalment under the same link only
    moves money into PayableVAT, so it settles nothing. A filed period is
    corrected only by a counter-entry in a later one.
    """
    flushed = {cfg.output_vat, cfg.input_vat, cfg.bezugsteuer}
    settled: set[str] = set()
    for e in entries:
        if not isinstance(e, data.Transaction):
            continue
        links = [lk for lk in (e.links or ()) if lk.startswith("VAT-")]
        accounts = {p.account for p in e.postings}
        if links and cfg.payable_vat in accounts and accounts & flushed:
            settled.update(links)
    return settled


def unsettled_periods(entries: data.Directives, cfg: config.Config, through: Date) -> list[str]:
    """The ``VAT-<period>`` links from registration to the period holding ``through``,
    minus the settled ones."""
    phases = cfg.vat_phases
    dates = [e.date for e in entries if isinstance(e, data.Transaction)]
    first = phases[0].start if phases else None
    first = first or min(dates, default=through)
    settled = settled_periods(entries, cfg)
    return [
        link
        for year in range(first.year, through.year + 1)
        for link in vat_periods(year, cfg)
        if link not in settled and Date.fromisoformat(period_range(link[4:])[0]) <= through
    ]


def quarter_range(quarter: str) -> tuple[str, str]:
    """Back-compatible alias for :func:`period_range`."""
    return period_range(quarter)


# ── data ─────────────────────────────────────────────────────────────────────


@dataclass
class VatLine:
    date: str
    payee: str
    narration: str
    original: Decimal
    currency: str
    rate: Decimal  # CHF per unit of `currency`
    chf: Decimal  # signed contribution to its Ziffer
    ziffer: str = "400"


@dataclass
class RevenueLine:
    date: str
    payee: str
    original: Decimal
    currency: str
    chf: Decimal
    ziffer: str = "299"
    rate_class: str = "standard"


@dataclass
class RateRow:
    """One "Leistungen / Steuer" line of section II."""

    ziffer: str
    rate_class: str  # "standard"/"reduced"/"lodging", or "saldo"
    rate: Decimal
    net: Decimal  # the form's "Leistungen" column — gross incl. MWST under SSS
    tax: Decimal  # net × rate, as the form multiplies it
    current: bool  # the ab-01.01.2024 vintage
    label: str = ""  # the granted Saldosteuersatz this row is for, e.g. "6.2"
    activity: str = ""  # its Tätigkeitscode (eCH-0217 activityID), SSS from 2025


# Shared with every report since loader errors became violations too.
Violation = ledger.Violation


@dataclass
class MwstReport:
    date_from: str
    date_to: str
    z200: Decimal
    z221: Decimal
    z289: Decimal
    z299: Decimal
    z303_net: Decimal
    z303_tax: Decimal
    z399: Decimal
    z400: Decimal
    z479: Decimal
    z500: Decimal
    z382_net: Decimal = Decimal("0")
    z382_tax: Decimal = Decimal("0")
    # Section I — the remaining deductions and the Art. 22 memo.
    z205: Decimal = Decimal("0")
    z220: Decimal = Decimal("0")
    z225: Decimal = Decimal("0")
    z230: Decimal = Decimal("0")
    z235: Decimal = Decimal("0")
    z280: Decimal = Decimal("0")
    # Section II — the remaining rate rows (see RATE_ZIFFERN).
    z302_net: Decimal = Decimal("0")
    z302_tax: Decimal = Decimal("0")
    z312_net: Decimal = Decimal("0")
    z312_tax: Decimal = Decimal("0")
    z313_net: Decimal = Decimal("0")
    z313_tax: Decimal = Decimal("0")
    z342_net: Decimal = Decimal("0")
    z342_tax: Decimal = Decimal("0")
    z343_net: Decimal = Decimal("0")
    z343_tax: Decimal = Decimal("0")
    z383_net: Decimal = Decimal("0")
    z383_tax: Decimal = Decimal("0")
    # Section II — input VAT.
    z405: Decimal = Decimal("0")
    z410: Decimal = Decimal("0")
    z415: Decimal = Decimal("0")  # positive magnitude; the form subtracts it
    z420: Decimal = Decimal("0")  # positive magnitude; the form subtracts it
    z510: Decimal = Decimal("0")  # credit, positive; 0 when z500 is owed
    # Saldosteuersatz method — the turnover lines of its own form.
    z322_net: Decimal = Decimal("0")
    z322_tax: Decimal = Decimal("0")
    z323_net: Decimal = Decimal("0")
    z323_tax: Decimal = Decimal("0")
    # Section III — Nicht-Entgelte.
    z900: Decimal = Decimal("0")
    z910: Decimal = Decimal("0")
    vat_method: str = "effective"
    form: str = ""
    # The stretch of the period the entity was liable for — the requested
    # range clamped to its registration — and what that stretch implies
    # (first return, last return, a method switch next door).
    liable_from: str = ""
    liable_to: str = ""
    notices: list[str] = field(default_factory=list)
    # The period's OutputVAT account movement — what the settlement flushes.
    # Under SSS this is the statutory VAT invoiced, not the SSS owed.
    output_vat: Decimal = Decimal("0")
    rate_rows: list[RateRow] = field(default_factory=list)
    # Bezugsteuer per statutory rate (383/382) — outside Ziffer 299.
    bezug_rows: list[RateRow] = field(default_factory=list)
    violations: list[Violation] = field(default_factory=list)
    vat_lines: list[VatLine] = field(default_factory=list)
    bezugsteuer_lines: list[VatLine] = field(default_factory=list)
    domestic: list[RevenueLine] = field(default_factory=list)
    export: list[RevenueLine] = field(default_factory=list)
    other_revenue: list[RevenueLine] = field(default_factory=list)

    @property
    def domestic_total(self) -> Decimal:
        return sum((r.chf for r in self.domestic), Decimal("0"))

    @property
    def export_total(self) -> Decimal:
        return sum((r.chf for r in self.export), Decimal("0"))

    @property
    def bezugsteuer_tax(self) -> Decimal:
        """Bezugsteuer across both vintages (Ziffern 382 + 383)."""
        return self.z382_tax + self.z383_tax


# ── compute ───────────────────────────────────────────────────────────────────


def _weight_chf(p: data.Posting, on: Date, price_map: bc_prices.PriceMap) -> Decimal:
    """CHF weight of a posting — its own @/@@ rate wins, then the price map.

    Raises :class:`ledger.RateUnavailable`.
    """
    return ledger.to_chf(bc_convert.get_weight(p), on, price_map)


def _missing_rate(e: data.Transaction, p: data.Posting, exc: ledger.RateUnavailable) -> Violation:
    return ledger.violation_at(
        e,
        f"{exc} — {p.account} {p.units} is left out of the return; run `quints prices sync`",
        code="rate-missing",
    )


def _is_vat_account(account: str, cfg: config.Config) -> bool:
    return account in (cfg.output_vat, cfg.bezugsteuer) or cfg.is_input_vat(account)


def _vat_leg_chf(
    e: data.Transaction, p: data.Posting, price_map: bc_prices.PriceMap, detail: _Detail
) -> Decimal | None:
    """A VAT leg booked in a foreign currency, in CHF — and flagged.

    The return and the settlement are in CHF, and a foreign balance left on a
    VAT account never flushes. None when there is no rate to value it at.
    """
    try:
        chf = ledger.rappen(_weight_chf(p, e.date, price_map))
    except ledger.RateUnavailable as exc:
        detail.violations.append(_missing_rate(e, p, exc))
        return None
    detail.violations.append(
        ledger.violation_at(
            e,
            f"{p.account} booked in {p.units.currency if p.units else '?'} — counted at "
            f"its CHF value; book VAT legs in CHF (`quints vat convert`)",
            code="vat-leg-currency",
            severity="warning",
            posted=chf,
        )
    )
    return chf


def _parse_tokens(raw: object) -> frozenset[str]:
    if not isinstance(raw, str):
        return frozenset()
    return frozenset(raw.replace(",", " ").split())


def _txn_tokens(e: data.Transaction) -> frozenset[str]:
    """The ``mwst:`` vocabulary on a transaction."""
    return _parse_tokens((e.meta or {}).get(META_KEY))


def posting_tokens(p: data.Posting, e: data.Transaction) -> frozenset[str]:
    """The ``mwst:`` vocabulary on a posting, falling back to its transaction."""
    raw = (p.meta or {}).get(META_KEY)
    return _parse_tokens(raw) if raw is not None else _txn_tokens(e)


def _unknown_tokens(tokens: frozenset[str], cfg: config.Config) -> set[str]:
    """Tokens the vocabulary does not contain — including an unknown ``sss=``."""
    bad: set[str] = set()
    for token in tokens:
        if token.startswith(SSS_PREFIX):
            if not any(g.name == token[len(SSS_PREFIX) :] for g in cfg.saldo):
                bad.add(token)
        elif token not in VOCABULARY:
            bad.add(token)
    return bad


def _saldo_for(account: str, tokens: frozenset[str], cfg: config.Config) -> config.SaldoRate | None:
    """Which granted Saldosteuersatz a supply falls under.

    ``mwst: "sss=6.2"`` pins it; otherwise the first granted rate whose marker
    the income account carries; otherwise the default rate. An ``sss=`` naming
    a rate that was never granted falls through to the default and is reported
    by :func:`_unknown_tokens`.
    """
    for token in tokens:
        if token.startswith(SSS_PREFIX):
            name = token[len(SSS_PREFIX) :]
            for granted in cfg.saldo:
                if granted.name == name:
                    return granted
    for granted in cfg.saldo:
        if granted.marker and granted.marker in account:
            return granted
    return cfg.saldo_default


def _in(code: str | None, lo: str, hi: str) -> bool:
    return code is not None and lo <= code <= hi


def _acc(into: dict[str, Decimal], key: str, value: Decimal) -> None:
    into[key] = into.get(key, Decimal("0")) + value


def _rate_class(account: str, tokens: frozenset[str], cfg: config.Config) -> str:
    """Art. 25 rate class: metadata, then account marker, then standard."""
    for name in ("reduced", "lodging", "standard"):
        if name in tokens:
            return name
    if cfg.reduced_marker and cfg.reduced_marker in account:
        return "reduced"
    if cfg.lodging_marker and cfg.lodging_marker in account:
        return "lodging"
    return "standard"


def turnover_bucket(
    account: str,
    code: str | None,
    tokens: frozenset[str],
    cfg: config.Config,
    vat_bearing: bool = False,
) -> str | None:
    """Which section-I line an income posting belongs to (None = not turnover).

    ``vat_bearing``: see :func:`vat_bearing` — income outside 3000-3899 that
    carries the transaction's OutputVAT is taxable turnover.
    """
    if "not_entgelt" in tokens:
        return None  # declared outside the form: no supply, no 900/910 flow
    if account == cfg.saldo_difference:
        # The SSS settlement books the gap between the statutory VAT invoiced
        # and the SSS owed here. The gross Entgelt was already declared when
        # the sale was booked, so this is never turnover — by identity, so it
        # cannot be forgotten on a hand-written settlement.
        return None
    for name in FLOW_ZIFFERN:
        if name in tokens:
            return name
    for name in TURNOVER_ZIFFERN:
        if name in tokens:
            return name
    if "taxable" in tokens or "optioned" in tokens:
        return "taxable"
    if _in(code, *REDUCTION_CODES):
        return "reduction"
    if code is not None and not _in(code, *TURNOVER_CODES):
        # Booked as income, but not Entgelt (FX gain, rounding) — unless VAT was
        # charged on it: then it is a supply against Entgelt (Art. 18 Abs. 1).
        return "taxable" if vat_bearing else None
    if cfg.export_goods_marker and cfg.export_goods_marker in account:
        return "export_goods"
    if cfg.export_marker and cfg.export_marker in account:
        return "export"
    if cfg.exempt_marker and cfg.exempt_marker in account:
        return "exempt"
    return "taxable"


def vat_bearing(e: data.Transaction, cfg: config.Config, codes: dict[str, str]) -> bool:
    """OutputVAT with no turnover leg beside it to carry it.

    A side-business sale (Nebenbetrieb, kmu 7000) is income outside
    3000-3899, which alone isn't Entgelt; but VAT was charged on it, so it
    was a taxable supply (Art. 18 Abs. 1 MWSTG) and its net belongs next to
    its tax. With a regular turnover leg in the transaction, the VAT is that
    leg's and nothing changes.
    """
    if not any(p.account == cfg.output_vat for p in e.postings):
        return False
    income = [p for p in e.postings if p.account.startswith(cfg.income_prefix)]
    return bool(income) and all(
        turnover_bucket(p.account, codes.get(p.account), posting_tokens(p, e), cfg) is None
        for p in income
    )


def _input_ziffer(
    e: data.Transaction,
    p: data.Posting,
    tokens: frozenset[str],
    codes: dict[str, str],
    price_map: bc_prices.PriceMap,
    cfg: config.Config,
) -> str:
    """400 (Material/DL) vs 405 (Investitionen, übriger Betriebsaufwand).

    The KMU code of the dominant counter-leg decides: Kontenklasse 4 is the
    form's "Material- und Dienstleistungsaufwand", everything else (1400–1799
    investments, 5/6/7 operating expenses) is 405. Dominant = the largest CHF
    weight, ties to the lowest code; an uncoded, untagged purchase is 405.
    """
    for name, ziffer in INPUT_ZIFFERN.items():
        if name in tokens:
            return ziffer
    best: tuple[Decimal, str] | None = None
    for q in e.postings:
        if q is p or q.account == cfg.bezugsteuer_expense:
            continue  # the SSS Bezugsteuer cost is a tax, not a supply
        code = codes.get(q.account)
        if code is None or not any(_in(code, lo, hi) for lo, hi in INPUT_COUNTER_CODES):
            continue
        weight = abs(_weight_chf(q, e.date, price_map))
        if best is None or weight > best[0] or (weight == best[0] and code < best[1]):
            best = (weight, code)
    return "400" if best is not None and best[1].startswith("4") else "405"


def _tolerance(net: Decimal) -> Decimal:
    """How far posted VAT may sit from net × rate: rounding, plus FX drift.

    Per-line Rappen rounding costs a few centimes; a foreign-currency supply
    valued at the day rate drifts a little more. 0.1 % of the net still
    separates 8.1 % from 7.7 % on any invoice worth checking.
    """
    return max(Decimal("0.05"), abs(net) * Decimal("0.001"))


def _rate_on(current: bool, rate_class: str) -> Decimal:
    return ledger.vat_rate(RATE_CHANGE if current else _BEFORE_CHANGE, rate_class)


def _vintage_ziffer(rate_class: str, current: bool) -> str:
    new, old = RATE_ZIFFERN[rate_class][:2]
    return new if current else old


def _rate_rows(nets: dict[tuple[str, bool], Decimal], d0: Date, d1: Date) -> list[RateRow]:
    """The section-II rate lines: those in force in the period, plus any used."""
    rows: list[RateRow] = []
    for current in (True, False):
        in_force = (d1 >= RATE_CHANGE) if current else (d0 < RATE_CHANGE)
        for rate_class in RATE_ZIFFERN:
            net = ledger.rappen(nets.get((rate_class, current), Decimal("0")))
            if not in_force and not net:
                continue
            rate = _rate_on(current, rate_class)
            rows.append(
                RateRow(
                    _vintage_ziffer(rate_class, current),
                    rate_class,
                    rate,
                    net,
                    ledger.rappen(net * rate),
                    current,
                )
            )
    return rows


def _is_settlement(e: data.Transaction, cfg: config.Config) -> bool:
    """A period flush, not an accrual: it moves VAT into or out of PayableVAT.

    Touching ``payable_vat`` is the whole test — every block
    :func:`quints.settlement.settlement_text` emits posts to it, and so does
    the payment that clears it. Matching on the ``^VAT-*`` link instead would
    drop any business transaction that happens to carry such a link, silently.
    """
    return any(p.account == cfg.payable_vat for p in e.postings)


def _is_pre_liability_reversal(
    e: data.Transaction, cfg: config.Config, registered_from: Date | None
) -> bool:
    """Input VAT booked before registering, moved into cost on the day
    liability starts: untagged InputVAT credits against expense debits, and
    nothing else. It was never deducted in any return, so it corrects none.
    On any other day the same shape could be a Vorsteuerkorrektur, and is
    flagged by :func:`_input_vat`.
    """
    if registered_from is None or e.date != registered_from:
        return False
    moved = False
    for p in e.postings:
        n = p.units.number if p.units is not None else None
        if n is None:
            return False
        if cfg.is_input_vat(p.account) and n < 0 and not set(INPUT_ZIFFERN) & posting_tokens(p, e):
            moved = True
        elif not (p.account.startswith("Expenses:") and n > 0):
            return False
    return moved


@dataclass
class _Totals:
    """Accumulators for one :func:`compute` pass."""

    turnover: dict[str, Decimal] = field(default_factory=dict)  # Ziffer → amount
    flows: dict[str, Decimal] = field(default_factory=dict)  # 900 / 910
    inputs: dict[str, Decimal] = field(default_factory=dict)  # 400…420
    nets: dict[tuple[str, bool], Decimal] = field(default_factory=dict)
    # Bezugsteuer posted, per (rate class, vintage) like `nets`.
    bezug_tax: dict[tuple[str, bool], Decimal] = field(default_factory=dict)
    # Saldosteuersatz: (granted rate's name, vintage) → Entgelt incl. MWST.
    sss_nets: dict[tuple[str, bool], Decimal] = field(default_factory=dict)
    gross: Decimal = Decimal("0")  # Ziffer 200
    output_vat: Decimal = Decimal("0")  # the OutputVAT account movement
    # The InputVAT account movement, and what of it was reported and left out:
    # the rest is exactly 479 (checked in _assemble).
    input_moved: Decimal = Decimal("0")
    input_left_out: Decimal = Decimal("0")


@dataclass
class _Detail:
    """The per-posting tables the text report shows beneath the Ziffern."""

    violations: list[Violation] = field(default_factory=list)
    vat_lines: list[VatLine] = field(default_factory=list)
    bezugsteuer_lines: list[VatLine] = field(default_factory=list)
    domestic: list[RevenueLine] = field(default_factory=list)
    export: list[RevenueLine] = field(default_factory=list)
    other_revenue: list[RevenueLine] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)
    # The day the books open their second input-VAT account: see _input_split.
    input_split: Date | None = None


@dataclass
class _TxnState:
    """What one transaction contributed, for the rate-consistency check."""

    current: bool
    vat_bearing: bool = False  # see vat_bearing()
    expected_tax: Decimal = Decimal("0")
    posted_tax: Decimal = Decimal("0")
    rate_class: str = "standard"
    weight: Decimal = Decimal("-1")  # of the dominant taxable leg
    has_turnover: bool = False
    # Saldosteuersatz: the dominant leg's bucket and granted rate, which the
    # transaction's output VAT follows into Ziffer 299 or Ziffer 235.
    bucket: str = "taxable"
    sss: str = ""


def compute(
    ledger_path: Path,
    date_from: str,
    date_to: str,
    cfg: config.Config | None = None,
    *,
    loaded: ledger.Loaded | None = None,
) -> MwstReport:
    base = cfg or config.get()
    # Activity outside the registration is not part of any VAT period, so the
    # range is clamped to it; and the method, period and rates are the ones in
    # force for it (a return never spans a change — `for_period` refuses).
    cfg, d0, d1 = base.for_period(Date.fromisoformat(date_from), Date.fromisoformat(date_to))
    entries, problems = loaded or ledger.load(ledger_path)
    price_map = bc_prices.build_price_map(entries)
    codes = kmu.kmu_map(entries, cfg.entity_marker)

    t, detail = _Totals(), _Detail(violations=list(problems))  # a shared load's list stays
    detail.input_split = _input_split(entries, cfg, codes)
    # The day liability starts — the registration, not a later method change.
    registered_from = base.vat_phases[0].start if base.vat_phases else None
    for e in entries:
        if not isinstance(e, data.Transaction) or not (d0 <= e.date <= d1):
            continue
        if _is_settlement(e, cfg) or _is_pre_liability_reversal(e, cfg, registered_from):
            continue
        _transaction(e, cfg, codes, price_map, t, detail)
    report = _assemble(date_from, date_to, d0, d1, t, detail, cfg)
    report.liable_from, report.liable_to = str(d0), str(d1)
    report.notices = lifecycle_notices(base, cfg, d0, d1) + detail.notices
    return report


# The chart's two input-tax accounts and the Ziffer each one stands for.
INPUT_ACCOUNT_ZIFFERN = {"1170": "400", "1171": "405"}


def _input_split(entries: data.Entries, cfg: config.Config, codes: dict[str, str]) -> Date | None:
    """The day the books hold both 1170 and 1171, or None while they keep one
    input-VAT account: before it, that one account rightly held everything."""
    opened: dict[str, Date] = {}
    for e in entries:
        if isinstance(e, data.Open) and cfg.is_input_vat(e.account):
            opened.setdefault(codes.get(e.account, ""), e.date)
    if not set(INPUT_ACCOUNT_ZIFFERN) <= set(opened):
        return None
    return max(opened[code] for code in INPUT_ACCOUNT_ZIFFERN)


def _input_account_check(
    e: data.Transaction, p: data.Posting, n: Decimal, ziffer: str, codes: dict[str, str]
) -> Violation | None:
    """Input VAT on the account of the other Ziffer. The return is right either
    way (the counter-leg decides the Ziffer): it is the account that misstates."""
    code = codes.get(p.account, "")
    wanted = {z: c for c, z in INPUT_ACCOUNT_ZIFFERN.items()}.get(ziffer)
    if wanted is None or code not in INPUT_ACCOUNT_ZIFFERN or code == wanted:
        return None
    return ledger.violation_at(
        e,
        f"input VAT of Ziffer {ziffer} is on {p.account} (KMU {code}) — "
        f"it belongs on the input-VAT account with KMU code {wanted}",
        code="vat-input-account",
        severity="warning",
        posted=n,
    )


def lifecycle_notices(base: config.Config, cfg: config.Config, d0: Date, d1: Date) -> list[str]:
    """What the entity's VAT timeline asks of this particular return.

    The corrections themselves need judgement — which goods and assets are
    still on hand, at what value (the Zeitwert: a fifth written off per year
    for movables, Art. 31 Abs. 3 / Art. 32 Abs. 2 MWSTG) — so quints names
    them, their law and their Ziffer, and leaves the booking to the books.
    """
    notices: list[str] = []
    since, until = base.vat_registered_since, base.vat_registered_until
    effective = cfg.vat_method == "effective"
    if since is not None and d0 == since:
        notices.append(
            f"First return: liability starts {since}. "
            + (
                "Input VAT on goods and assets still on hand that you bought for taxable use "
                "may be recovered as Einlageentsteuerung (Art. 32 MWSTG, Art. 72-74 MWSTV) — "
                'book it against InputVAT tagged mwst: "einlageentsteuerung" (Ziffer 410).'
                if effective
                else "Under the Saldosteuersatz there is no Einlageentsteuerung "
                "(Art. 78 Abs. 5 MWSTV)."
            )
        )
    if until is not None and d1 == until:
        notices.append(
            f"Final return: liability ends {until}; it is due within 60 days (Art. 71 Abs. 2 "
            "MWSTG). "
            + (
                "Goods and assets still on hand on which input VAT was deducted are "
                "Eigenverbrauch (Art. 31 Abs. 2 Bst. d MWSTG) — book the correction against "
                'InputVAT tagged mwst: "vorsteuerkorrektur" (Ziffer 415).'
                if effective
                else "Under the Saldosteuersatz the goods still on hand are not corrected; "
                "turnover up to the end is taxed at the granted rates (Art. 82 MWSTV)."
            )
        )
    for before, after in pairwise(base.vat_phases):
        if before.method == after.method or after.start is None:
            continue
        if before.end == d1:
            notices.append(
                f"Last return under the {before.method} method: from {after.start} you file "
                f"under {after.method}. "
                + (
                    "Input VAT deducted on goods and assets still on hand is repaid in this "
                    "return (Art. 79 Abs. 3 MWSTV) — book it against InputVAT tagged "
                    'mwst: "vorsteuerkorrektur" (Ziffer 415).'
                    if before.method == "effective"
                    else "Nothing to correct here: the Einlageentsteuerung for the switch goes "
                    "in the first effective return (Art. 81 Abs. 4 MWSTV)."
                )
            )
        if after.start == d0:
            notices.append(
                f"First return under the {after.method} method (since {after.start}; the "
                "switch had to be notified to the ESTV within 60 days of that date). "
                + (
                    "Input VAT on goods and assets still on hand may be deducted now "
                    "(Art. 81 Abs. 4 MWSTV) — book it against InputVAT tagged "
                    'mwst: "einlageentsteuerung" (Ziffer 410).'
                    if after.method == "effective"
                    else "The input-VAT correction for the switch belonged in the last "
                    "effective return (Art. 79 Abs. 3 MWSTV)."
                )
            )
    return notices


def _transaction(
    e: data.Transaction,
    cfg: config.Config,
    codes: dict[str, str],
    price_map: bc_prices.PriceMap,
    t: _Totals,
    detail: _Detail,
) -> None:
    """Route one transaction's postings into the Ziffern, then check its VAT."""
    txn_tokens = _txn_tokens(e)
    # The rate vintage is a property of the whole transaction: one "old_rate"
    # anywhere in it (transaction or posting) files it under 302/312/342/382.
    old_rate = "old_rate" in txn_tokens or any(
        "old_rate" in posting_tokens(p, e) for p in e.postings
    )
    state = _TxnState(
        current=e.date >= RATE_CHANGE and not old_rate, vat_bearing=vat_bearing(e, cfg, codes)
    )
    unknown: set[str] = _unknown_tokens(txn_tokens, cfg)

    for p in e.postings:
        if p.units is None or p.units.number is None:
            continue  # incomplete posting — cannot occur in a loaded ledger
        n: Decimal | None = p.units.number
        acct = p.account
        tokens = posting_tokens(p, e)
        unknown |= _unknown_tokens(tokens, cfg)
        vat_leg = _is_vat_account(acct, cfg)
        if vat_leg and p.units.currency != "CHF":
            n = _vat_leg_chf(e, p, price_map, detail)
            if n is None:
                continue

        try:
            if acct == cfg.output_vat:
                state.posted_tax += -n  # credits accrue, a credit note's debit reverses
            elif acct == cfg.bezugsteuer:
                # Credits accrue; a debit outside a settlement reverses one.
                _bezugsteuer(e, p, -n, tokens, cfg, state.current, t, detail)
            elif cfg.is_input_vat(acct):
                t.input_moved += n
                _input_vat(e, p, n, tokens, codes, price_map, cfg, t, detail)
            elif acct.startswith(cfg.income_prefix) or acct in cfg.advances:
                _turnover(e, p, n, tokens, codes, price_map, cfg, state, t, detail)
        except ledger.RateUnavailable as exc:  # raised before anything accrues
            detail.violations.append(_missing_rate(e, p, exc))
            if cfg.is_input_vat(acct):
                t.input_left_out += n

    saldo = cfg.vat_method == "saldo"
    if saldo:
        _saldo_gross(e, state, t, detail)
    _check(e, state, t, detail, implied=not saldo)
    for token in sorted(unknown):
        detail.violations.append(
            ledger.violation_at(
                e, f'unknown mwst: token "{token}" — see the VAT guide', code="vat-token-unknown"
            )
        )


def _bezugsteuer(
    e: data.Transaction,
    p: data.Posting,
    tax: Decimal,
    tokens: frozenset[str],
    cfg: config.Config,
    current: bool,
    t: _Totals,
    detail: _Detail,
) -> None:
    """Reverse charge on a foreign supply (Art. 45 ff. MWSTG) — Ziffer 383/382."""
    # The vintage decides the rate, as for turnover: an `old_rate` supply
    # booked in 2024+ files under 382 at the old rate.
    key = (_rate_class(p.account, tokens, cfg), current)
    t.bezug_tax[key] = t.bezug_tax.get(key, Decimal("0")) + tax
    original, currency, rate = _original(p, tax)
    detail.bezugsteuer_lines.append(
        VatLine(
            str(e.date),
            e.payee or "",
            e.narration or "",
            original,
            currency,
            rate,
            tax,
            BEZUGSTEUER_ZIFFERN[0 if current else 1],
        )
    )


def _input_vat(
    e: data.Transaction,
    p: data.Posting,
    n: Decimal,
    tokens: frozenset[str],
    codes: dict[str, str],
    price_map: bc_prices.PriceMap,
    cfg: config.Config,
    t: _Totals,
    detail: _Detail,
) -> None:
    """Deductible input VAT — Ziffern 400/405, or a tagged 410/415/420."""
    if cfg.vat_method == "saldo":
        # The SSS already compensates the input tax (Art. 37 MWSTG): purchases
        # are booked gross and the form has no 400-479 block at all.
        detail.violations.append(
            ledger.violation_at(
                e,
                "input VAT is not deductible under the Saldosteuersatz method — book gross",
                code="vat-saldo-input",
                posted=n,
            )
        )
        t.input_left_out += n
        return
    ziffer = _input_ziffer(e, p, tokens, codes, price_map, cfg)
    tagged = any(name in tokens for name in INPUT_ZIFFERN)
    if ziffer in MINUS_ZIFFERN:
        _acc(t.inputs, ziffer, -n)  # a credit becomes a positive magnitude
    elif n == 0:
        return
    elif n < 0 and not tagged and not _is_credit_note(e, p, codes):
        detail.violations.append(
            ledger.violation_at(
                e,
                "InputVAT credited without a credit note — tag it "
                'mwst: "vorsteuerkorrektur" (415) or "vorsteuerkuerzung" (420); '
                "input VAT booked before VAT liability is reversed on the day "
                "liability starts (vat_registered_since)",
                code="vat-input-credit",
                posted=n,
            )
        )
        t.input_left_out += n
        return
    else:
        # A supplier credit note's credit reduces it, in the period it is
        # booked (Art. 41 Abs. 2 MWSTG).
        _acc(t.inputs, ziffer, n)
    if detail.input_split is not None and e.date >= detail.input_split:
        misplaced = _input_account_check(e, p, n, ziffer, codes)
        if misplaced is not None:
            detail.violations.append(misplaced)
    original, currency, rate = _original(p, abs(n))
    detail.vat_lines.append(
        VatLine(str(e.date), e.payee or "", e.narration or "", original, currency, rate, n, ziffer)
    )


def _untagged_side_income(
    e: data.Transaction,
    p: data.Posting,
    n: Decimal,
    code: str | None,
    price_map: bc_prices.PriceMap,
    detail: _Detail,
) -> None:
    """Class 7/8 income may be Entgelt (exempt rent, a Nebenbetrieb) or not
    (Schadenersatz, a released provision); its code can't say which, and
    Ziffer 200 must count every Entgelt. Listed, left out as before."""
    currency = p.units.currency if p.units is not None else "CHF"
    detail.violations.append(
        ledger.violation_at(
            e,
            f"income on {code} outside 3000–3899 without a mwst: tag — tag it exempt, "
            "taxable, donation, subvention or not_entgelt so Ziffer 200 is complete",
            code="vat-turnover-untagged",
            posted=ledger.rappen(ledger.to_chf(Amount(-n, currency), e.date, price_map)),
        )
    )


def _is_credit_note(e: data.Transaction, p: data.Posting, codes: dict[str, str]) -> bool:
    """An InputVAT credit that reduces a purchase: an expense or investment
    leg is credited alongside it. (Input VAT moved *into* cost debits one.)"""
    for q in e.postings:
        if q is p or q.units is None or q.units.number is None or q.units.number >= 0:
            continue
        code = codes.get(q.account)
        if q.account.startswith("Expenses:") or (
            code is not None and any(_in(code, lo, hi) for lo, hi in INPUT_COUNTER_CODES)
        ):
            return True
    return False


def _turnover(
    e: data.Transaction,
    p: data.Posting,
    n: Decimal,
    tokens: frozenset[str],
    codes: dict[str, str],
    price_map: bc_prices.PriceMap,
    cfg: config.Config,
    state: _TxnState,
    t: _Totals,
    detail: _Detail,
) -> None:
    """One income posting → its section-I line, and its share of Ziffer 299.

    A customer advance counts as well. A payment received before the invoice
    is declared in the period it arrives — with its VAT when domestic (Art. 40
    Abs. 1 Bst. c MWSTG), in Ziffer 200/221 when the place of supply is abroad
    (MWST-Info 15 Ziff. 1.3, "Zahlungseingänge aus … zukünftigen Leistungen,
    die nicht in Rechnung gestellt wurden"). The invoice later debits the
    advance back, which deducts it, so its period declares only the remainder.
    """
    acct = p.account
    code = codes.get(acct)
    if acct in cfg.advances:
        if acct == cfg.advances_export:
            tokens = tokens | {"export"}  # by identity, not by a marker in its name
        # Classified as the income it becomes: that account's markers carry
        # the rate class, exemption, option and Saldosteuersatz.
        acct = cfg.mirrored_income(acct)
        code = codes.get(acct)
    bucket = turnover_bucket(acct, code, tokens, cfg, state.vat_bearing)
    if bucket is None:
        if _in(code, *SIDE_CODES) and "not_entgelt" not in tokens:
            _untagged_side_income(e, p, n, code, price_map, detail)
        return  # income, but not Entgelt — outside the return
    currency = p.units.currency if p.units is not None else "CHF"
    chf = ledger.to_chf(Amount(-n, currency), e.date, price_map)
    line = RevenueLine(str(e.date), e.payee or "", -n, currency, chf)

    if bucket in FLOW_ZIFFERN:  # Nicht-Entgelte: section III, not Ziffer 200
        _acc(t.flows, FLOW_ZIFFERN[bucket], chf)
        line.ziffer = FLOW_ZIFFERN[bucket]
        detail.other_revenue.append(line)
        return

    if "optioned" in tokens or (cfg.optioned_marker and cfg.optioned_marker in acct):
        _acc(t.turnover, "205", chf)  # memo only — an opted supply stays taxable
        bucket = "taxable"

    state.has_turnover = True
    if bucket == "reduction":
        # Gross turnover was declared when the sale was booked; the reduction
        # is a deduction (positive on the form) that also shrinks its rate row.
        _acc(t.turnover, "235", -chf)
    else:
        t.gross += chf
        if bucket != "taxable":
            _acc(t.turnover, TURNOVER_ZIFFERN[bucket], chf)

    if bucket not in ("taxable", "reduction"):
        line.ziffer = TURNOVER_ZIFFERN[bucket]
        (detail.export if bucket == "export" else detail.other_revenue).append(line)
        return

    rate_class = _rate_class(acct, tokens, cfg)
    key = (rate_class, state.current)
    t.nets[key] = t.nets.get(key, Decimal("0")) + chf
    state.expected_tax += chf * _rate_on(state.current, rate_class)
    granted = _saldo_for(acct, tokens, cfg) if cfg.vat_method == "saldo" else None
    if granted is not None:
        sss_key = (granted.name, state.current)
        t.sss_nets[sss_key] = t.sss_nets.get(sss_key, Decimal("0")) + chf
    if abs(chf) > state.weight:
        state.weight, state.rate_class, state.bucket = abs(chf), rate_class, bucket
        state.sss = granted.name if granted is not None else ""
    line.rate_class = rate_class
    if bucket == "reduction":
        line.ziffer = "235"
        detail.other_revenue.append(line)
    else:
        line.ziffer = _vintage_ziffer(rate_class, state.current)
        detail.domestic.append(line)


def _saldo_gross(e: data.Transaction, state: _TxnState, t: _Totals, detail: _Detail) -> None:
    """Fold the transaction's output VAT into its gross Entgelt (SSS only).

    Under the Saldosteuersatz method the declared values are *inclusive* of
    MWST (MWST-Info 12, Ziff. 18.1.1), so the statutory VAT a sale charged is
    part of Ziffer 200 — and the VAT a credit note reversed is part of the
    Ziffer 235 deduction. Both follow the transaction's dominant income leg,
    which is the single place that decides taxable vs. reduction.
    """
    if not state.posted_tax:
        return
    if not state.has_turnover:
        detail.violations.append(
            ledger.violation_at(
                e,
                "output VAT without turnover — the SSS form taxes the gross Entgelt, "
                "so it must be booked to an income account",
                code="vat-output-no-turnover",
                posted=state.posted_tax,
            )
        )
        return
    key = (state.sss, state.current)
    t.sss_nets[key] = t.sss_nets.get(key, Decimal("0")) + state.posted_tax
    if state.bucket == "reduction":
        _acc(t.turnover, "235", -state.posted_tax)
    else:
        t.gross += state.posted_tax


def _check(
    e: data.Transaction, state: _TxnState, t: _Totals, detail: _Detail, *, implied: bool
) -> None:
    """Count the transaction's output VAT, and flag it if net × rate disagrees.

    ``implied``: VAT with no income leg at all (a fixed-asset sale, a manual
    correction) declares the Entgelt it implies at the standard rate — the
    form has no tax without turnover. The SSS reports it instead
    (:func:`_saldo_gross`).
    """
    if not state.posted_tax and not state.expected_tax:
        return
    t.output_vat += state.posted_tax
    if state.has_turnover:
        if abs(state.posted_tax - state.expected_tax) > _tolerance(state.expected_tax):
            rate = _rate_on(state.current, state.rate_class) * 100
            detail.violations.append(
                ledger.violation_at(
                    e,
                    f"output VAT does not match net × {rate:.1f} %",
                    code="vat-mismatch",
                    expected=ledger.rappen(state.expected_tax),
                    posted=state.posted_tax,
                )
            )
    elif implied:
        net = ledger.rappen(state.posted_tax / _rate_on(state.current, "standard"))
        key = ("standard", state.current)
        t.nets[key] = t.nets.get(key, Decimal("0")) + net
        t.gross += net
        ziffer = _vintage_ziffer("standard", state.current)
        detail.domestic.append(RevenueLine(str(e.date), e.payee or "", net, "CHF", net, ziffer))
        # Reached only by a supply booked off income, or a misbooking: say which.
        file, line = ledger.location(e.meta)
        detail.notices.append(
            f"{f'{file}:{line} ' if file else ''}{e.date} {e.payee or e.narration}: output VAT "
            f"{ui.money(state.posted_tax)} CHF with no income leg is declared as "
            f"{ui.money(net)} CHF turnover at the standard rate. Confirm it is a supply (an "
            'asset sale), or rebook it on InputVAT tagged mwst: "vorsteuerkorrektur" '
            "(Ziffer 415)."
        )


def _original(p: data.Posting, chf: Decimal) -> tuple[Decimal, str, Decimal]:
    """(amount, currency, CHF rate) — e.g. "7.52 CHF @@ 8.10 EUR" → 8.10 EUR."""
    if p.price is not None and p.price.number is not None:
        original = (chf * p.price.number).quantize(Decimal("0.01"))
        rate = (chf / original) if original else Decimal("0")
        return original, p.price.currency, rate
    currency = p.units.currency if p.units is not None else "CHF"
    return chf, currency, Decimal("1")


def _saldo_rows(t: _Totals, d0: Date, d1: Date, cfg: config.Config) -> list[RateRow]:
    """The Saldosteuersatz turnover lines — Ziffern 323 (and 322 for 2023).

    One row per granted rate and vintage. The base is the Entgelt **incl.
    MWST**; the tax is base x SSS, the multiplication the form does for you
    (MWST-Info 12, Ziff. 18.1.4).
    """
    rows: list[RateRow] = []
    for current in (True, False):
        in_force = (d1 >= RATE_CHANGE) if current else (d0 < RATE_CHANGE)
        for granted in cfg.saldo:
            key = (granted.name, current)
            base = ledger.rappen(t.sss_nets.get(key, Decimal("0")))
            if not in_force and not base:
                continue
            rows.append(
                RateRow(
                    ziffer=SALDO_ZIFFERN[0 if current else 1],
                    rate_class="saldo",
                    rate=granted.rate,
                    net=base,
                    tax=ledger.rappen(base * granted.rate),
                    current=current,
                    label=granted.name,
                    activity=granted.activity,
                )
            )
    return rows


def _check_inputs(t: _Totals) -> None:
    """Every InputVAT movement was deducted, or reported and left out."""
    deducted = sum(t.inputs.get(k, Decimal("0")) for k in ("400", "405", "410"))
    deducted -= sum(t.inputs.get(k, Decimal("0")) for k in MINUS_ZIFFERN)
    ledger.invariant(
        deducted == t.input_moved - t.input_left_out,
        f"input VAT {deducted} ≠ InputVAT moved {t.input_moved} − left out {t.input_left_out}",
    )


def _settle_299(rows: list[RateRow], z299: Decimal, detail: _Detail, date_to: str) -> None:
    """Make the rate rows add up to Ziffer 299, or report what's missing.

    Rounding moves z200, each of the six deductions and each row net by at
    most 0.005: a residual within that is rounding, and lands on the
    largest row. Anything beyond is turnover that landed in no row.
    """
    residual = z299 - sum((r.net for r in rows), Decimal("0"))
    if rows and residual and abs(residual) <= Decimal("0.005") * (7 + len(rows)):
        largest = max(rows, key=lambda r: abs(r.net))
        largest.net += residual
        largest.tax = ledger.rappen(largest.net * largest.rate)  # the form multiplies
        return
    if residual:
        detail.violations.append(
            Violation(
                date_to,
                "",
                "",
                "Ziffer 299 ≠ the turnover rows' total — turnover landed nowhere",
                z299,
                z299 - residual,
                code="vat-turnover-total",
            )
        )


# p10: allow R4 -- most of it is the flat zNNN fields the JSON contract pins, one per line
def _assemble(
    date_from: str,
    date_to: str,
    d0: Date,
    d1: Date,
    t: _Totals,
    detail: _Detail,
    cfg: config.Config,
) -> MwstReport:
    """Totals, cross-checks, and the flat Ziffer fields the JSON contract pins."""
    saldo = cfg.vat_method == "saldo"
    _check_inputs(t)

    # The form takes Rappen: every Ziffer is rounded once, and the form's
    # own sums (289, 299, 399, 479, 500) are taken over the rounded figures.
    def z(key: str) -> Decimal:
        return ledger.rappen(t.turnover.get(key, Decimal("0")))

    rows = _saldo_rows(t, d0, d1, cfg) if saldo else _rate_rows(t.nets, d0, d1)
    # The net is what the form asks for, derived once per rate from the tax
    # posted; its tax then equals that posting to the Rappen.
    bezug: list[RateRow] = []
    for (rate_class, current), posted in sorted(t.bezug_tax.items(), reverse=True):
        rate = _rate_on(current, rate_class)
        net = ledger.rappen(posted / rate)
        ziffer = BEZUGSTEUER_ZIFFERN[0 if current else 1]
        bezug.append(RateRow(ziffer, rate_class, rate, net, ledger.rappen(net * rate), current))

    def row(ziffer: str, index: int) -> Decimal:
        total = Decimal("0")
        for r in (*rows, *bezug):
            if r.ziffer == ziffer:
                total += r.net if index == 0 else r.tax
        return total

    z200 = ledger.rappen(t.gross)
    z289 = sum((z(k) for k in ("220", "221", "225", "230", "235", "280")), Decimal("0"))
    z299 = z200 - z289
    _settle_299(rows, z299, detail, date_to)
    # Summed unrounded, rounded once (eCH-0217 Kap. 6.2.1): the portal
    # recomputes 500/510 this way, so a sum of rounded rows could be a Rappen off.
    z399 = ledger.rappen(sum((r.net * r.rate for r in (*rows, *bezug)), Decimal("0")))
    z400, z405, z410, z415, z420 = (
        ledger.rappen(t.inputs.get(k, Decimal("0"))) for k in ("400", "405", "410", "415", "420")
    )
    z479 = z400 + z405 + z410 - z415 - z420
    z500 = z399 - z479
    return MwstReport(
        date_from=date_from,
        date_to=date_to,
        z200=z200,
        z205=z("205"),
        z220=z("220"),
        z221=z("221"),
        z225=z("225"),
        z230=z("230"),
        z235=z("235"),
        z280=z("280"),
        z289=z289,
        z299=z299,
        z302_net=row("302", 0),
        z302_tax=row("302", 1),
        z303_net=row("303", 0),
        z303_tax=row("303", 1),
        z312_net=row("312", 0),
        z312_tax=row("312", 1),
        z313_net=row("313", 0),
        z313_tax=row("313", 1),
        z342_net=row("342", 0),
        z342_tax=row("342", 1),
        z343_net=row("343", 0),
        z343_tax=row("343", 1),
        z382_net=row("382", 0),
        z382_tax=row("382", 1),
        z383_net=row("383", 0),
        z383_tax=row("383", 1),
        z399=z399,
        z400=z400,
        z405=z405,
        z410=z410,
        z415=z415,
        z420=z420,
        z479=z479,
        z500=z500,
        z510=-z500 if z500 < 0 else Decimal("0.00"),
        z322_net=row("322", 0),
        z322_tax=row("322", 1),
        z323_net=row("323", 0),
        z323_tax=row("323", 1),
        z900=ledger.rappen(t.flows.get("900", Decimal("0"))),
        z910=ledger.rappen(t.flows.get("910", Decimal("0"))),
        vat_method=cfg.vat_method,
        form=FORMS.get(cfg.vat_method, ""),
        output_vat=ledger.rappen(t.output_vat),
        rate_rows=rows,
        bezug_rows=bezug,
        violations=detail.violations,
        vat_lines=detail.vat_lines,
        bezugsteuer_lines=detail.bezugsteuer_lines,
        domestic=detail.domestic,
        export=detail.export,
        other_revenue=detail.other_revenue,
    )


# ── render ────────────────────────────────────────────────────────────────────

_SECTION_I: tuple[tuple[str, str, bool], ...] = (
    ("205", "davon optierte Leistungen (Art. 22)", False),
    ("220", "Von der Steuer befreite Leistungen (Art. 23)", False),
    ("221", "Leistungen im Ausland (Ort der Leistung im Ausland)", True),
    ("225", "Übertragung im Meldeverfahren (Art. 38)", False),
    ("230", "Von der Steuer ausgenommene Inlandleistungen (Art. 21)", False),
    ("235", "Entgeltsminderungen (Skonti, Rabatte, Verluste)", False),
    ("280", "Diverses", False),
)

_INPUT_ROWS: tuple[tuple[str, str, bool], ...] = (
    ("400", "Vorsteuer auf Material- und Dienstleistungsaufwand", True),
    ("405", "Vorsteuer auf Investitionen und übrigem Betriebsaufwand", True),
    ("410", "Einlageentsteuerung (Art. 32)", False),
    ("415", "Vorsteuerkorrekturen (Art. 30/31)", False),
    ("420", "Vorsteuerkürzungen (Art. 33 Abs. 2)", False),
)


def render(
    report: MwstReport, console: Console | None = None, cfg: config.Config | None = None
) -> None:
    cfg = cfg or config.get()
    console = console or ui.console
    console.print()
    console.rule(f"[bold]MWST-Abrechnung[/]   {report.date_from} – {report.date_to}")
    method = METHOD_NAMES.get(report.vat_method, report.vat_method).split(" (")[0]
    console.print(
        f"{cfg.entity_name} · {method} · {report.form}",
        style="muted",
        justify="center",
    )
    if report.liable_from and (report.liable_from, report.liable_to) != (
        report.date_from,
        report.date_to,
    ):
        console.print(
            f"liable {report.liable_from} – {report.liable_to} only",
            style="muted",
            justify="center",
        )
    console.print()
    console.print(_main_table(report))
    for notice in report.notices:
        console.print(f"[warn]![/] {notice}")

    if report.violations:
        console.print()
        console.print(
            ui.violations_table(
                report.violations,
                "Prüfung — Buchungen, die so nicht ins Formular passen",
                lang="de",
            )
        )
    if report.vat_lines:
        console.print()
        console.print(
            _vat_table(report.vat_lines, report.z479, "Vorsteuer (Input VAT) — Ziffern 400–420")
        )
    if report.vat_method == "saldo" and report.bezugsteuer_tax:
        console.print()
        console.print(
            "[muted]Bezugsteuer is owed at the statutory rate and is not deductible under "
            "the SSS method — it is a cost.[/]"
        )
    if report.bezugsteuer_lines:
        console.print()
        console.print(
            _vat_table(
                report.bezugsteuer_lines,
                report.bezugsteuer_tax,
                "Bezugsteuer (reverse charge) — Ziffern 383/382",
            )
        )
    if report.domestic or report.export or report.other_revenue:
        console.print()
        console.print(_revenue_table(report))
    console.print()


def _main_table(report: MwstReport) -> Table:
    """The Form-310 Ziffern, in the order the ESTV portal asks for them."""
    main = Table(box=box.SIMPLE_HEAVY, pad_edge=False, expand=False)
    main.add_column("Ziffer", justify="right", style="ziffer", no_wrap=True)
    main.add_column("Position")
    main.add_column("Umsatz CHF", justify="right", no_wrap=True)
    main.add_column("Steuer CHF", justify="right", no_wrap=True)
    values: dict[str, Decimal] = {
        "205": report.z205,
        "220": report.z220,
        "221": report.z221,
        "225": report.z225,
        "230": report.z230,
        "235": report.z235,
        "280": report.z280,
        "400": report.z400,
        "405": report.z405,
        "410": report.z410,
        "415": report.z415,
        "420": report.z420,
    }
    _form_row(main, "200", "Total der vereinbarten Entgelte (weltweit)", report.z200)
    for ziffer, label, always in _SECTION_I:
        if always or values[ziffer]:
            _form_row(main, ziffer, label, values[ziffer])
    _form_row(main, "289", "Total Abzüge", report.z289)
    _form_row(main, "299", "Steuerbarer Gesamtumsatz", report.z299)
    main.add_section()
    _tax_rows(main, report)
    # The Saldosteuersatz form has no total-tax line and no input-VAT block:
    # part II goes straight from the turnover rows and the Bezugsteuer to the
    # Steuerforderung (MWST-Info 12, Ziff. 18.1.1 and 18.1.4).
    if report.vat_method != "saldo":
        _form_row(main, "399", "Total geschuldete Steuer", None, report.z399)
        main.add_section()
        for ziffer, label, always in _INPUT_ROWS:
            if always or values[ziffer]:
                shown = -values[ziffer] if ziffer in MINUS_ZIFFERN else values[ziffer]
                _form_row(main, ziffer, label, None, shown)
        _form_row(main, "479", "Total Vorsteuer", None, report.z479)
    main.add_section()
    owed = report.z500 >= 0
    _form_row(
        main,
        "500" if owed else "510",
        "Zu bezahlender Betrag" if owed else "Guthaben der steuerpflichtigen Person",
        None,
        report.z500 if owed else report.z510,
        style="owe" if owed else "refund",
    )
    if report.z900 or report.z910:
        main.add_section()
        if report.z900:
            _form_row(
                main, "900", "Subventionen, Tourismusabgaben u.a. (Art. 18 II a–c)", report.z900
            )
        if report.z910:
            _form_row(
                main, "910", "Spenden, Dividenden, Schadenersatz (Art. 18 II d–l)", report.z910
            )
    return main


def _form_row(
    main: Table,
    z: str,
    label: str,
    umsatz: Decimal | None = None,
    steuer: Decimal | None = None,
    style: str | None = None,
) -> None:
    u = ui.money(umsatz) if umsatz is not None else ""
    s = ui.money(steuer) if steuer is not None else ""
    if style:
        label, u, s = (f"[{style}]{x}[/]" if x else x for x in (label, u, s))
    main.add_row(z, label, u, s)


def _tax_rows(main: Table, report: MwstReport) -> None:
    """Section II's turnover rows by rate and vintage, then the Bezugsteuer."""
    for r in report.rate_rows:
        vintage = "" if r.current else " (bis 31.12.2023)"
        if r.rate_class == "saldo":
            name = f"Leistungen zum Saldosteuersatz {r.label} %"
        else:
            _new, _old, long_label, short = RATE_ZIFFERN[r.rate_class]
            name = f"{long_label if r.current else short} {r.rate * 100:.1f} %"
        _form_row(main, r.ziffer, f"{name}{vintage}", r.net, r.tax)
    d0 = Date.fromisoformat(report.date_from)
    d1 = Date.fromisoformat(report.date_to)
    for current in (True, False):
        tax = report.z383_tax if current else report.z382_tax
        in_force = (d1 >= RATE_CHANGE) if current else (d0 < RATE_CHANGE)
        if not tax and not in_force:
            continue
        net = report.z383_net if current else report.z382_net
        label = "Bezugsteuer (Art. 45 ff. MWSTG)" if current else "Bezugsteuer (bis 31.12.2023)"
        _form_row(main, BEZUGSTEUER_ZIFFERN[0 if current else 1], label, net, tax)


def _vat_table(lines: list[VatLine], total: Decimal, title: str) -> Table:
    t = Table(
        box=box.SIMPLE,
        title=title,
        title_justify="left",
        title_style="bold",
    )
    t.add_column("Datum", style="muted", no_wrap=True)
    t.add_column("Payee")
    t.add_column("Narration")
    t.add_column("Ziffer", style="ziffer", justify="right", no_wrap=True)
    t.add_column("Original", justify="right", no_wrap=True)
    t.add_column("Kurs CHF", justify="right", no_wrap=True)
    t.add_column("CHF", justify="right", no_wrap=True)
    for r in lines:
        t.add_row(
            r.date,
            r.payee,
            r.narration,
            r.ziffer,
            f"{r.original:,.2f} {r.currency}",
            f"{r.rate:.5f}" if r.currency != "CHF" else "—",
            ui.money(r.chf),
        )
    t.add_section()
    t.add_row("", "", "[bold]Total[/]", "", "", "", f"[bold]{ui.money(total)}[/]")
    return t


# Group titles stay short: they sit in the (no-wrap) date column, so a long
# one would squeeze the payee out of an 80-column terminal.
_REVENUE_GROUPS: tuple[tuple[str, str], ...] = (
    ("220", "Exporte (Art. 23)"),
    ("225", "Meldeverfahren (Art. 38)"),
    ("230", "Ausgenommen (Art. 21)"),
    ("235", "Entgeltsminderungen"),
    ("280", "Diverses"),
    ("900", "Subventionen u.a."),
    ("910", "Spenden, Dividenden u.a."),
)


def _revenue_table(report: MwstReport) -> Table:
    t = Table(
        box=box.SIMPLE,
        title="Umsatz (Revenue)",
        title_justify="left",
        title_style="bold",
    )
    t.add_column("Datum", style="muted", no_wrap=True)
    t.add_column("Payee")
    t.add_column("Original", justify="right", no_wrap=True)
    t.add_column("CHF", justify="right", no_wrap=True)

    def group(title: str, rows: list[RevenueLine], subtotal: Decimal, ziffer: str) -> None:
        t.add_row(f"[bold]{title}[/]", "", "", "")
        for r in rows:
            t.add_row(r.date, r.payee, f"{r.original:,.2f} {r.currency}", ui.money(r.chf))
        t.add_row("", "", f"[muted]Ziffer {ziffer}[/]", f"[bold]{ui.money(subtotal)}[/]")

    def group_saldo() -> None:
        t.add_row("[bold]Inland (steuerbar, brutto)[/]", "", "", "")
        for r in report.domestic:
            t.add_row(r.date, r.payee, f"{r.original:,.2f} {r.currency}", ui.money(r.chf))
        t.add_row("", "", "[muted]+ MWST (gesetzl. Satz)[/]", ui.money(report.output_vat))
        t.add_row("", "", "[muted]Ziffer 299[/]", f"[bold]{ui.money(report.z299)}[/]")

    if report.vat_method == "saldo":
        # Under SSS the declared Entgelt includes the statutory MWST, so show
        # it as its own line or the group would not add up to Ziffer 299.
        group_saldo()
    else:
        group("Inland (steuerbar)", report.domestic, report.z299, "299")
    if report.export:
        t.add_section()
        group("Ausland (Export, zero-rated)", report.export, report.z221, "221")
    totals: dict[str, Decimal] = {
        "220": report.z220,
        "225": report.z225,
        "230": report.z230,
        "235": report.z235,
        "280": report.z280,
        "900": report.z900,
        "910": report.z910,
    }
    for ziffer, title in _REVENUE_GROUPS:
        rows = [r for r in report.other_revenue if r.ziffer == ziffer]
        if not rows:
            continue
        t.add_section()
        group(title, rows, totals[ziffer], ziffer)
    return t
