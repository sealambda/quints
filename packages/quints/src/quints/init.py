"""Scaffold a new quints project: questionnaire answers → a runnable ledger.

This is deterministic on purpose. ``quints`` is a tool; the AI is always a
*caller* of it, never a callee. So ``init`` emits a **backbone** — the parts
of a Swiss entity's books that are a published standard, not a judgement
call: the directory layout, ``quints.toml``, a ``pyproject.toml`` (so ``uv
sync`` makes plain ``bean-check``/``fava`` work, not only ``quints``), the
statutory accounts (InputVAT / OutputVAT / Bezugsteuer / VAT-due, FX
gain/loss) and a KMU Kontenrahmen skeleton. The ledger follows the reference
layout: ``main.bean`` holds options and includes, the chart lives in
``accounts.bean``, transactions in ``books/<year>.bean`` (one file per fiscal
year, glob-included).

The legal form (``gmbh``, ``ag``, ``einzelfirma``) follows the official KMU
Kontenrahmen, which prints per-form variants only for Klasse 28 (equity): a
GmbH/AG gets share capital (2800), an Einzelunternehmen gets owner's equity
(2800), capital contributions (2820) and the Privat account (2850). The form
also names the account namespace (``:CH:GmbH:``, ``:CH:AG:``,
``:CH:Einzelfirma:``). Every entity account is opened with a four-digit
``kmu:`` code (one the chart behind :func:`quints.kmu.kmu_name` names) so
``quints.plugins.kmu`` and the statutory statements work out of the box.

The **leaves** — business-specific income/expense sub-trees, importer rules —
are left for an agent (Claude Code, Codex, the Agent SDK) to tailor by
conversation, guided by the ``AGENTS.md`` this emits into the project.

The compute layer (:func:`plan`) is presentation-free: answers in, an ordered
list of :class:`ScaffoldFile` out, no I/O. :func:`write` does the I/O. Running
:func:`plan` with ``include_samples=True`` produces the repo's ``examples/``
project, which doubles as the CI smoke test — so the example is regenerated,
never hand-maintained. The samples include an ``invoicing/`` set (issuer,
customer registry, a domestic QR-bill and a reverse-charge export invoice)
tied to the demo quarter's bookings, so ``quints invoice`` reconciles clean.
"""

from __future__ import annotations

import json
import re
import tomllib
from dataclasses import dataclass, field
from datetime import date as Date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from . import __version__, config, kmu, ledger

# Accounts the backbone adds beyond the configurable set in `config.Config`,
# written in the GmbH namespace; `_sub` re-homes them for other legal forms.
_IT_HOSTING = "Expenses:CH:GmbH:IT:Hosting"
_BOOKKEEPING = "Expenses:CH:GmbH:Admin:Bookkeeping"
_PRIMARY_BANK = "Assets:CH:GmbH:Current:UBS:CHF"
_WISE_EUR = "Assets:CH:GmbH:Current:Wise:EUR"
_FIXED_ASSETS = "Assets:CH:GmbH:FixedAssets:Equipment"

# What `quints close depreciation` reads off a fixed-asset open directive.
# 25% is the Normalsatz for Geschäftsmobiliar in the ESTV's Merkblatt A/1995
# (declining balance); the pro-memoria franc is the Swiss convention for
# keeping a written-off asset visible in the books.
_DEPRECIATION_NOTE = (
    "Fixed assets: `quints close depreciation --year <year>` prints the",
    "year's write-down from the metadata below, and `quints close check`",
    "verifies it was booked. Rates are the ESTV Merkblatt A/1995 maxima",
    "(percent of book value; halve them for linear depreciation). Laptops",
    'and other IT go under kmu: "1520" with category "it-equipment" (40%).',
)
_DEPRECIATION_META = (
    ("depreciation", "declining", 'or "linear" — cost / useful_life_years'),
    ("depreciation_rate", "25", "percent; Merkblatt A/1995 max for this category"),
    ("depreciation_category", "furniture", "Geschäftsmobiliar und Einrichtungen"),
    ("residual", "1", "the pro-memoria franc this never depreciates below"),
)

_KNOWN_IMPORTERS = ("ubs", "yapeal", "wise", "stripe")
_CI = ("github", "gitlab", "none")


@dataclass(frozen=True)
class Answers:
    """The questionnaire result — everything ``plan`` needs, nothing more."""

    entity_name: str = "Example GmbH"
    legal_form: str = "gmbh"  # key into config.LEGAL_FORMS
    vat_method: str = "effective"  # key into config.VAT_METHODS
    # The Saldosteuersätze the ESTV granted, in per cent ("6.2"); required
    # when vat_method is "saldo", rejected otherwise.
    saldo_rates: tuple[str, ...] = ()
    # False for a business below the registration threshold (Art. 10 MWSTG):
    # no VAT accounts in use, no VAT on invoices, nothing to file.
    vat_registered: bool = True
    vat_registered_since: Date | None = Date(2026, 1, 1)
    operating_currency: str = "CHF"
    report_language: str = "en"
    importers: tuple[str, ...] = ()  # subset of _KNOWN_IMPORTERS
    include_samples: bool = False
    ci: str = "github"  # one of _CI: where the books' checks run


@dataclass(frozen=True)
class Question:
    """One thing ``quints init`` has to be told, and where the answer comes from.

    The interactive questionnaire and ``quints init --questions`` both read
    :data:`QUESTIONS`, so a caller that cannot be prompted (an agent, a
    script) is shown exactly what a human at a terminal is asked.
    """

    key: str  # the Answers field, and the answers.toml key
    flag: str  # the CLI flag that answers it
    prompt: str  # what the interactive questionnaire asks
    choices: tuple[str, ...] = ()  # () = free text
    asked_if: str = ""  # "" = always
    source: str = ""  # where the answer is found — it is never a guess


QUESTIONS: tuple[Question, ...] = (
    Question(
        "legal_form",
        "--legal-form",
        "Legal form (gmbh/ag/einzelfirma)",
        choices=tuple(config.LEGAL_FORMS),
        source="The commercial-register entry (zefix.ch). A freelancer or sole "
        "proprietor without a company is an einzelfirma. Partnerships are not "
        "supported.",
    ),
    Question(
        "entity_name",
        "--name",
        "Entity name",
        source="The name as registered (zefix.ch); for an Einzelfirma without an "
        "entry, the owner's name.",
    ),
    Question(
        "report_language",
        "--lang",
        f"Report language ({'/'.join(config.REPORT_LANGUAGES)})",
        choices=config.REPORT_LANGUAGES,
        source="A preference: the language of statements and VAT reports. "
        "Any command overrides it with --lang.",
    ),
    Question(
        "vat_registered_since",
        "--vat-registered-since",
        "VAT-registered since (YYYY-MM-DD, or 'no' if below the CHF 100'000 threshold)",
        source="The start of tax liability on the ESTV's registration "
        "confirmation; the UID register (uid.admin.ch) shows whether the business "
        "is in the VAT register. 'no' when it is not registered (Art. 10 MWSTG).",
    ),
    Question(
        "vat_method",
        "--vat-method",
        "VAT method (effective/saldo)",
        choices=tuple(config.VAT_METHODS),
        asked_if="VAT-registered",
        source="saldo only if the ESTV approved the Saldosteuersatz method for "
        "this business (Art. 37 MWSTG); otherwise effective.",
    ),
    Question(
        "saldo_rates",
        "--saldo-rate",
        "Saldosteuersatz/-sätze granted by the ESTV, in per cent "
        "(comma-separated; see SR 641.202.62)",
        asked_if="vat_method is saldo",
        source="The rate or rates on the ESTV's approval of the Saldosteuersatz method.",
    ),
    Question(
        "importers",
        "--importers",
        "Statement importers to pre-configure (comma-separated, optional)",
        choices=_KNOWN_IMPORTERS,
        source="The banks and payment providers the business holds accounts "
        "with. Leave out any that is not listed; importers can be added to "
        "quints.toml later.",
    ),
    Question(
        "ci",
        "--ci",
        "CI to set up (github/gitlab/none)",
        choices=_CI,
        source="Where the books repository is hosted: github runs `quints check` on "
        "every change and builds the statements monthly; gitlab does the same with "
        "a Code Quality report; none writes no CI file.",
    ),
    Question(
        "include_samples",
        "--samples",
        "Book a demo quarter",
        choices=("true", "false"),
        source="Only for a test drive: it books invented transactions and a "
        "sample issuer. Leave it off for real books.",
    ),
)


def answers_from_mapping(raw: dict[str, Any]) -> Answers:
    """Build :class:`Answers` from a parsed ``answers.toml`` mapping.

    Keys mirror the field names; unknown keys are ignored, missing keys keep
    their default. ``vat_registered_since`` accepts a ``datetime.date`` (TOML
    date literal) or an ISO string; ``importers`` is a list of names.
    """
    d = Answers()
    since = raw.get("vat_registered_since", d.vat_registered_since)
    if isinstance(since, str):
        since = Date.fromisoformat(since)
    importers = tuple(raw.get("importers", d.importers))
    return Answers(
        entity_name=raw.get("entity_name", d.entity_name),
        legal_form=str(raw.get("legal_form", d.legal_form)).lower(),
        vat_method=raw.get("vat_method", d.vat_method),
        saldo_rates=tuple(str(r) for r in raw.get("saldo_rates", d.saldo_rates)),
        vat_registered=bool(raw.get("vat_registered", d.vat_registered)),
        vat_registered_since=since,
        operating_currency=raw.get("operating_currency", d.operating_currency),
        report_language=raw.get("report_language", d.report_language),
        importers=importers,
        include_samples=raw.get("include_samples", d.include_samples),
        ci=str(raw.get("ci", d.ci)).lower(),
    )


def load_answers(path: Path) -> Answers:
    """Parse a TOML answer-file into :class:`Answers`."""
    with open(path, "rb") as fh:
        return answers_from_mapping(tomllib.load(fh))


@dataclass(frozen=True)
class ScaffoldFile:
    """One file to materialise, path relative to the project root."""

    path: Path
    content: str


@dataclass(frozen=True)
class _Account:
    name: str
    code: str  # four-digit KMU Kontenrahmen code
    currencies: tuple[str, ...] = ()  # () = no constraint (multi-currency)
    meta: tuple[tuple[str, str, str], ...] = ()  # extra (key, value, comment) metadata
    note: tuple[str, ...] = ()  # comment lines above the open directive


class InitError(ValueError):
    """Answers that cannot produce a valid project."""


# ── the backbone ─────────────────────────────────────────────────────────────


def _component(answers: Answers) -> str:
    """The account-name component for the legal form, e.g. ``GmbH``."""
    return config.LEGAL_FORMS[answers.legal_form]


def _sub(name: str, component: str) -> str:
    """Re-home a default (GmbH-namespaced) account name to the legal form."""
    return name.replace(":CH:GmbH", f":CH:{component}")


def _open_date(answers: Answers) -> Date:
    """The day the books start: 1 January of the first year.

    Registration and the start of the books are separate facts — a business
    that registers for VAT in April has been trading since January — so the
    accounts open at the start of the registration's year, not on its date.
    """
    since = answers.vat_registered_since if answers.vat_registered else None
    return Date(since.year if since else 2026, 1, 1)


def _cfg(answers: Answers) -> config.Config:
    """The `config.Config` the emitted `quints.toml` resolves to."""
    base = config.Config()
    c = _component(answers)
    return config.Config(
        entity_name=answers.entity_name,
        legal_form=answers.legal_form,
        vat_method=answers.vat_method,
        vat_registered=answers.vat_registered,
        vat_registered_since=answers.vat_registered_since if answers.vat_registered else None,
        operating_currency=answers.operating_currency,
        report_language=answers.report_language,
        input_vat=_sub(base.input_vat, c),
        output_vat=_sub(base.output_vat, c),
        bezugsteuer=_sub(base.bezugsteuer, c),
        payable_vat=_sub(base.payable_vat, c),
        income_prefix=_sub(base.income_prefix, c),
        entity_marker=f":CH:{c}:",
        fx_gain=_sub(base.fx_gain, c),
        fx_loss=_sub(base.fx_loss, c),
        receivable=_sub(base.receivable, c),
        payable=_sub(base.payable, c),
        rounding_income=_sub(base.rounding_income, c),
        income_domestic=_sub(base.income_domestic, c),
        income_export=_sub(base.income_export, c),
        advances_domestic=_sub(base.advances_domestic, c),
        advances_export=_sub(base.advances_export, c),
        disbursements=_sub(base.disbursements, c),
        saldo_difference=_sub(base.saldo_difference, c),
        bezugsteuer_expense=_sub(base.bezugsteuer_expense, c),
        saldo=tuple(config.SaldoRate(Decimal(spec) / 100) for spec in sorted(answers.saldo_rates)),
        depreciation_account=_sub(base.depreciation_account, c),
    )


def _equity(answers: Answers) -> list[_Account]:
    """The Klasse-28 block for the legal form (the official per-form variant).

    Juristische Personen open share capital (2800); an Einzelunternehmen has
    no share capital or statutory reserves — owner's equity (2800), capital
    contributions/withdrawals (2820) and the Privat account (2850) instead.
    """
    c = _component(answers)
    oc = answers.operating_currency
    if answers.legal_form == "einzelfirma":
        return [
            _Account(f"Equity:CH:{c}:Capital", "2800", (oc,)),
            _Account(f"Equity:CH:{c}:Contributions", "2820", (oc,)),
            _Account(f"Equity:CH:{c}:Private", "2850", (oc,)),
        ]
    return [_Account(f"Equity:CH:{c}:Capital:Share", "2800", (oc,))]


def _backbone(answers: Answers) -> list[_Account]:
    """The KMU account skeleton, deduped, in a stable order.

    Every account carries a ``kmu:`` code that :func:`quints.kmu.kmu_name`
    names for the legal form, so the statutory statements name it and the
    plugin accepts it.
    """
    cfg = _cfg(answers)
    c = _component(answers)
    oc = answers.operating_currency
    accounts: list[_Account] = [
        _Account(_sub(_PRIMARY_BANK, c), "1020", ("CHF",)),
        _Account(cfg.receivable, "1100"),
        _Account(cfg.disbursements, "1190"),
        # The chart's two input-tax accounts: quints warns when a purchase's
        # VAT is on the wrong one (vat-input-account).
        _Account(f"{cfg.input_vat}:Material", "1170", (oc,)),
        _Account(cfg.input_vat, "1171", (oc,)),
        _Account(cfg.payable, "2000"),
        _Account(cfg.advances_domestic, "2030"),
        _Account(cfg.advances_export, "2030"),
        _Account(
            _sub(_FIXED_ASSETS, c),
            "1510",
            (oc,),
            meta=_DEPRECIATION_META,
            note=_DEPRECIATION_NOTE,
        ),
        _Account(cfg.output_vat, "2200", (oc,)),
        _Account(cfg.bezugsteuer, "2200", (oc,)),
        _Account(cfg.payable_vat, "2201", (oc,)),  # Abrechnungskonto MWST
        *_equity(answers),
        _Account(cfg.income_domestic, "3400"),
        _Account(cfg.income_export, "3400"),
        _Account(_sub(_IT_HOSTING, c), "6570"),
        _Account(cfg.depreciation_account, "6800", (oc,)),
        _Account(cfg.fx_loss, "6900", (oc,)),
        _Account(cfg.rounding_income, "6950", (oc,)),
        _Account(cfg.fx_gain, "6950", (oc,)),
    ]
    if answers.vat_method == "saldo" and answers.vat_registered:
        # The SSS pays the input tax back through the rate, so the reverse
        # charge is a cost and the gap between the VAT invoiced and the SSS
        # owed is revenue. InputVAT stays opened but unused — a later switch
        # to the effective method needs it, and `vat report` flags any use.
        accounts += [
            _Account(cfg.saldo_difference, "3600", (oc,)),
            _Account(cfg.bezugsteuer_expense, "6700", (oc,)),
        ]
    if "yapeal" in answers.importers:
        d = config.YapealImport()
        accounts.append(_Account(_sub(d.account, c), "1020", (d.currency,)))
    if "wise" in answers.importers:
        for ccy, acct in config.WiseImport().accounts:
            accounts.append(_Account(_sub(acct, c), "1020", (ccy,)))
        accounts.append(_Account(_sub(config.WiseImport().fees_account, c), "6940"))
    if "stripe" in answers.importers:
        for ccy, acct in config.StripeImport().accounts:
            accounts.append(_Account(_sub(acct, c), "1020", (ccy,)))
        accounts.append(_Account(_sub(config.StripeImport().fees_account, c), "6940"))
    # The demo quarter settles a EUR reverse-charge purchase, so it needs a
    # EUR bank even when the Wise importer is off, and books one supplier
    # bill, so it needs somewhere to book it.
    if answers.include_samples:
        accounts.append(_Account(_sub(_WISE_EUR, c), "1020", ("EUR",)))
        accounts.append(_Account(_sub(_BOOKKEEPING, c), "6530"))

    seen: set[str] = set()
    unique: list[_Account] = []
    for a in accounts:
        if a.name not in seen:
            seen.add(a.name)
            unique.append(a)
    return unique


# ── .bean rendering ──────────────────────────────────────────────────────────


def _open_directive(open_date: Date, account: _Account, form: str) -> str:
    constraint = f" {','.join(account.currencies)}" if account.currencies else ""
    name = kmu.kmu_name(account.code, "en", form)
    lines = [f"; {line}" if line else ";" for line in account.note]
    lines.append(f"{open_date} open {account.name}{constraint}")
    lines.append(f'  kmu: "{account.code}"  ; {name}')
    lines += [
        f'  {key}: "{value}"' + (f"  ; {comment}" if comment else "")
        for key, value, comment in account.meta
    ]
    return "\n".join(lines) + "\n"


def _main_bean(answers: Answers) -> str:
    cfg = _cfg(answers)
    year = _open_date(answers).year
    return "\n".join(
        [
            f"; {answers.entity_name} — books managed with quints (https://github.com/sealambda/quints)",
            ";",
            "; Generated by `quints init`. Layout:",
            ";   accounts.bean      chart of accounts (KMU Kontenrahmen)",
            ";   commodities.bean   currencies and their price sources",
            ";   prices.bean        FX rates — refresh with `quints prices sync`",
            f";   books/{year}.bean    transactions, one file per fiscal year",
            "; Validate with `quints check`; after `uv sync`, plain",
            "; `bean-check main.bean` and `fava main.bean` work too.",
            "",
            f'plugin "quints.plugins.kmu" "{cfg.entity_marker}"',
            "; A #replacement-voucher entry keeps its voucher and carries no input VAT.",
            f'plugin "quints.plugins.replacement_voucher" "{cfg.input_vat}"',
            'plugin "fava.plugins.link_documents"',
            "; The same entry booked twice is an error (a statement imported twice).",
            'plugin "beancount.plugins.noduplicates"',
            "",
            f'{_open_date(answers)} custom "fava-extension" "quints.fava"',
            "",
            'include "accounts.bean"',
            'include "commodities.bean"',
            'include "prices.bean"',
            'include "books/*.bean"',
            "",
            f'option "title" "{answers.entity_name}"',
            f'option "operating_currency" "{answers.operating_currency}"',
            'option "documents" "documents/"',
            "",
        ]
    )


def _accounts_bean(answers: Answers) -> str:
    cfg = _cfg(answers)
    open_date = _open_date(answers)
    lines: list[str] = [
        f"; Chart of accounts — Swiss KMU Kontenrahmen. Every *{cfg.entity_marker}* account",
        "; must carry the four-digit kmu: code it rolls up to (enforced by",
        "; quints.plugins.kmu). Extend the chart by adding more open directives;",
        "; see AGENTS.md and `quints report konten`.",
        "",
    ]
    for account in _backbone(answers):
        lines.append(_open_directive(open_date, account, answers.legal_form).rstrip("\n"))
    return "\n".join(lines).rstrip("\n") + "\n"


def _commodities_bean(answers: Answers) -> str:
    open_date = _open_date(answers)
    currencies: set[str] = {answers.operating_currency}
    for account in _backbone(answers):
        currencies.update(account.currencies)
    ordered = sorted(currencies, key=lambda ccy: (ccy != answers.operating_currency, ccy))
    lines: list[str] = [
        "; Currencies in use. Non-CHF commodities carry the beanprice source",
        "; (official BAZG/EZV daily CHF rates) that `quints prices sync` and",
        "; `bean-price` read.",
        "",
    ]
    for ccy in ordered:
        lines.append(f"{open_date} commodity {ccy}")
        if ccy != "CHF":
            lines.append(f'  price: "CHF:beanprice_bazg/{ccy}"')
    return "\n".join(lines) + "\n"


def _books_bean(answers: Answers) -> str:
    year = _open_date(answers).year
    header = (
        f"; {year} — transactions for the fiscal year. Reviewed importer drafts\n"
        f"; move here from staging/. main.bean includes books/*.bean, so a new\n"
        f"; year just needs a new books/<year>.bean file.\n"
    )
    if not answers.include_samples:
        return header
    return header + "\n" + _sample_quarter(answers) + "\n"


def _txn(header: str, postings: list[tuple[str, str, str]], width: int) -> list[str]:
    lines = [header]
    for account, number, rest in postings:
        lines.append(f"  {account:<{width}}{number:>10} {rest}")
    return lines


def _sample_quarter(answers: Answers) -> str:
    """A small, balancing quarter of activity so every command has data.

    Mirrors the conventions in test_mwst: a domestic sale with 8.1% output
    VAT, a zero-rated EUR export, and a EUR reverse-charge purchase
    (Bezugsteuer). Amounts are literals — deterministic, no rate lookups.

    One supplier bill stays open so `quints payables` has something to show.
    It carries no VAT on purpose — the supplier is under the CHF 100'000
    registration threshold, which is the common case for a micro-company's
    smaller suppliers, and it keeps the demo quarter's VAT return the one
    the docs print.
    """
    cfg = _cfg(answers)
    c = _component(answers)
    year = _open_date(answers).year
    bank = _sub(_PRIMARY_BANK, c)
    registered = answers.vat_registered
    sale, sale_total = _sample_sale(cfg, registered)
    opening_header, opening_equity = _sample_opening(answers.legal_form, c, year)
    txns: list[tuple[str, list[tuple[str, str, str]]]] = [
        (
            opening_header,
            [
                (bank, "20000.00", "CHF"),
                (opening_equity, "-20000.00", "CHF"),
            ],
        ),
        (
            f'{year}-07-02 * "Acme AG" "Consulting — July" ^INV{year}014',
            sale,
        ),
        (
            f'{year}-07-20 * "Acme AG" "Payment INV{year}014" ^INV{year}014',
            [
                (bank, sale_total, "CHF"),
                (cfg.receivable, f"-{sale_total}", "CHF"),
            ],
        ),
        (
            f'{year}-08-05 * "Globex Ltd" "Export consulting" ^INV{year}015',
            [
                (cfg.receivable, "500.00", "EUR"),
                (cfg.income_export, "-500.00", "EUR"),
            ],
        ),
        (
            f'{year}-08-12 * "Foreign SaaS" "Cloud hosting'
            + (' (reverse charge)"' if registered else '"'),
            _sample_hosting(answers, cfg, c),
        ),
        (
            f'{year}-08-20 * "Treuhand Muster" "Bookkeeping — first half" ^TM-{year}-4711\n'
            f"  ; a supplier under the VAT registration threshold: no input VAT to\n"
            f"  ; reclaim. Left unpaid, so `quints payables` has something to show.\n"
            f'  bill: "TM-{year}-4711"  ; the supplier\'s own invoice number\n'
            f"  due: {year}-09-19       ; what the aging is measured against",
            [
                (_sub(_BOOKKEEPING, c), "480.00", "CHF"),
                (cfg.payable, "-480.00", "CHF"),
            ],
        ),
    ]
    width = max(len(account) for _, postings in txns for account, _, _ in postings) + 3
    lines: list[str] = ["; ── sample activity (remove once you book your own) ───────────────────"]
    for header, postings in txns:
        lines.append("")
        lines.extend(_txn(header, postings, width))
    return "\n".join(lines)


Legs = list[tuple[str, str, str]]  # (account, amount, currency [+ price])


def _sample_sale(cfg: config.Config, registered: bool) -> tuple[Legs, str]:
    """The domestic sale and its total. Not registered: the sale carries no
    VAT (Art. 27 MWSTG)."""
    if not registered:
        legs = [(cfg.receivable, "1000.00", "CHF"), (cfg.income_domestic, "-1000.00", "CHF")]
        return legs, "1000.00"
    legs = [
        (cfg.receivable, "1081.00", "CHF"),
        (cfg.income_domestic, "-1000.00", "CHF"),
        (cfg.output_vat, "-81.00", "CHF"),
    ]
    return legs, "1081.00"


def _sample_hosting(answers: Answers, cfg: config.Config, c: str) -> Legs:
    """The foreign service. Not registered, it is booked gross: Bezugsteuer only
    starts above CHF 10'000 of such purchases a year (Art. 45 Abs. 2 Bst. b MWSTG)."""
    if not answers.vat_registered:
        return [(_sub(_IT_HOSTING, c), "100.00", "EUR"), (_sub(_WISE_EUR, c), "-100.00", "EUR")]
    return [
        (_sub(_IT_HOSTING, c), "100.00", "EUR"),
        # Under the SSS method the self-assessed tax is a cost, not a
        # deduction (Art. 37 MWSTG) — see the VAT guide.
        (
            cfg.bezugsteuer_expense if answers.vat_method == "saldo" else cfg.input_vat,
            "7.53",
            "CHF @@ 8.10 EUR",
        ),
        (cfg.bezugsteuer, "-7.53", "CHF @@ 8.10 EUR"),
        (_sub(_WISE_EUR, c), "-100.00", "EUR"),
    ]


def _sample_opening(legal_form: str, c: str, year: int) -> tuple[str, str]:
    """The opening entry's header and its equity account, per legal form."""
    if legal_form == "einzelfirma":
        return f'{year}-01-02 * "Owner" "Capital contribution"', f"Equity:CH:{c}:Contributions"
    return f'{year}-01-02 * "Founders" "Share capital paid in"', f"Equity:CH:{c}:Capital:Share"


def _prices_bean(answers: Answers) -> str:
    header = (
        "; FX rates (CHF per unit). Populate with `quints prices sync`\n"
        "; (official BAZG/EZV daily rates).\n"
    )
    if not answers.include_samples:
        return header
    year = _open_date(answers).year
    return header + "\n".join(
        [
            "",
            f"{year}-07-01 price EUR 0.93 CHF",
            f"{year}-08-01 price EUR 0.94 CHF",
            "",
        ]
    )


# ── invoicing samples ────────────────────────────────────────────────────────

# The sample issuer is Sealambda GmbH — the tool's maker, whose brand
# (bundled fonts, palette, wordmark) is also the rendering default. Its public
# identity is real, on purpose: the demo invoice is a finished, real-looking
# document, and every scaffold quietly builds the brand. The AGENTS.md
# checklist tells users to replace all of it before issuing.
_SAMPLE_VAT_ID = "CHE-267.359.056 MWST"

# Bank details are the exception — never a real account. A scaffold is copied,
# pasted and published; an account number in it is an invitation to send money
# to the tool's maker by accident, and to fraud by intent. These are the
# standard documentation IBANs (ISO 13616 for CH/DE, the SIX QR-bill
# Implementation Guidelines example for the QR-IBAN), so they pass every check
# quints makes while belonging to nobody. Each BIC matches its IBAN's
# institution — the sample has to model the thing it teaches.
# QR-IID 30000 is PostFinance's, like the regular sample IBAN below. The SIX
# Guidelines' own sample (CH44 3199 9123 0008 8901 2) sits on 31999, which no
# bank owns — validators that check the bank master (UBS's QR-bill portal, for
# one) reject it, so it cannot be used to try the QR-reference scenario out.
_SAMPLE_QR_IBAN = "CH57 3000 0123 0008 8901 2"
_SAMPLE_CHF_IBAN = "CH93 0076 2011 6238 5295 7"  # the documentation IBAN for CH
_SAMPLE_CHF_BIC = "POFICHBEXXX"  # PostFinance — IID 00762, as above
_SAMPLE_CHF_BANK = "PostFinance AG, Bern"
_SAMPLE_EUR_IBAN = "DE89 3704 0044 0532 0130 00"  # the documentation IBAN for DE
_SAMPLE_EUR_BIC = "COBADEFFXXX"  # Commerzbank — BLZ 37040044, as above
_SAMPLE_EUR_BANK = "Commerzbank AG, Köln"
_SAMPLE_CUSTOMER_VAT_ID = "IE1234567T"  # checksum-valid fake — the customers stay demo

# Sealambda wordmark, outlined (paths, no live <text>), scaffolded so the sample
# documents carry a real logo.
_WORDMARK_SVG = (Path(__file__).parent / "init_assets" / "wordmark.svg").read_text()


def _modeline(schema: str) -> str:
    """A yaml-language-server modeline pointing at the hosted JSON Schema, so
    editors and agents get field-level validation without running `quints
    schema` first. The schemas are published by the docs build."""
    return f"# yaml-language-server: $schema={config.DOCS_URL}/schema/{schema}.schema.json"


def _issuer_yaml(answers: Answers) -> str:
    # A business that is not VAT-registered prints no VAT number (Art. 27
    # MWSTG): the sample keeps the bare UID, without the MWST suffix.
    vat_id = _SAMPLE_VAT_ID if answers.vat_registered else _SAMPLE_VAT_ID.removesuffix(" MWST")
    return "\n".join(
        [
            _modeline("issuer"),
            "# Issuer identity for `quints invoice` — name, address, VAT ID, and one",
            "# bank account per invoicing currency. The identity is the tool maker's,",
            "# so the demo renders a finished invoice; the accounts are documentation",
            "# IBANs and belong to nobody. Replace every field before issuing.",
            "name: Sealambda GmbH",
            "address:",
            "  - Sulzerstrasse 1",
            "  - 4528 Zuchwil",
            f"vat_id: {vat_id}",
            "email: receivables@sealambda.com",
            'phone: "+41 76 297 79 35"',
            "# Sample accounts — the standard documentation IBANs, valid but",
            "# belonging to nobody. Replace all of them with your own.",
            "bank:",
            "  CHF:",
            "    # Every CHF QR-bill is paid into this account with ONE of two reference",
            "    # schemes — the account decides which. When to use which:",
            "    # https://sealambda.github.io/quints/guides/payment-references/",
            "    #",
            "    # A) Swiss QR reference (QRR) — the default as soon as a QR-IBAN is present.",
            "    #    The payer's bank refuses any payment to a QR-IBAN without a valid",
            "    #    reference, so every payment arrives matchable. Needs the QR-IBAN (a",
            "    #    second account number your bank issues; this sample carries",
            "    #    PostFinance's QR-IID 30000) and the six-digit identification the bank",
            "    #    assigns you (UBS: BESR-ID). Uncomment both lines to switch:",
            f"    # qr_iban: {_SAMPLE_QR_IBAN}",
            '    # qr_reference_id: "123456"',
            "    #",
            "    # B) Creditor reference (SCOR, RF…) — what the regular IBAN alone gives you:",
            "    #    it spells out the invoice number and is valid in CHF and EUR and in",
            "    #    SEPA. To keep it after adding a QR-IBAN, uncomment:",
            "    # reference: scor",
            "    #",
            "    # The regular IBAN stays either way — CHF paid from abroad needs it.",
            f"    iban: {_SAMPLE_CHF_IBAN}",
            f"    bic: {_SAMPLE_CHF_BIC}",
            f"    bank_name: {_SAMPLE_CHF_BANK}",
            "  EUR:",
            "    # Regular IBAN — foreign transfers can't use the QR-bill scheme.",
            f"    iban: {_SAMPLE_EUR_IBAN}",
            "    # BIC is mandatory here: an export invoice won't render without",
            "    # one, and a payer who guesses it gets the transfer returned.",
            "    # Ask your bank — `quints iban` checks the pair. bank_name is",
            "    # optional and lets the payer sanity-check the BIC.",
            f"    bic: {_SAMPLE_EUR_BIC}",
            f"    bank_name: {_SAMPLE_EUR_BANK}",
            "",
        ]
    )


def _customers_yaml(_answers: Answers) -> str:
    return "\n".join(
        [
            _modeline("customers"),
            "# Customer registry — invoices reference these entries by key. A customer",
            "# is a flat entry, or a dated `versions` history for address changes.",
            "acme:",
            "  name: Acme AG",
            "  address:",
            "    - Bahnhofstrasse 1",
            "    - 8001 Zürich",
            "globex:",
            "  name: Globex Ltd",
            "  country: IE",
            "  # Reverse-charge exports must carry the customer's VAT number.",
            f"  vat_id: {_SAMPLE_CUSTOMER_VAT_ID}",
            "  address:",
            "    - 1 Liffey Street",
            "    - Dublin 1",
            "",
        ]
    )


def _invoice_acme_yaml(answers: Answers) -> str:
    year = _open_date(answers).year
    return "\n".join(
        [
            _modeline("invoice"),
            f"# Sample domestic invoice — a Swiss QR-bill. It ties to the ^INV{year}014",
            f"# booking in books/{year}.bean "
            + (
                "(net 1'000.00 + 8.1% VAT = 1'081.00), so"
                if answers.vat_registered
                else "(1'000.00 — not VAT-registered, so no VAT), so"
            ),
            "# `quints invoice` cross-checks it clean against the ledger.",
            f"number: INV{year}014",
            "kind: domestic",
            "currency: CHF",
            f"issue_date: {year}-07-02",
            f"supply: {year}-07  # the supply period: a month, a day, or {{from:, to:}}",
            "customer: acme",
            "# The customer's own reference for this invoice — their PO number. It is",
            "# printed next to the invoice number and travels in the QR-bill's structured",
            "# billing information, so their accounts-payable software can match it.",
            f"customer_reference: PO-{year}-118",
            "items:",
            "  - description: Consulting — July",
            "    quantity: 1",
            "    unit_price: 1000.00",
            "    unit: Pauschal",
            "locale: de_CH",
            "",
        ]
    )


def _invoice_globex_yaml(answers: Answers) -> str:
    year = _open_date(answers).year
    return "\n".join(
        [
            _modeline("invoice"),
            "# Sample export invoice — foreign currency, reverse charge, no QR part.",
            f"# Ties to the ^INV{year}015 booking in books/{year}.bean (500.00 EUR).",
            f"number: INV{year}015",
            "kind: export",
            "currency: EUR",
            f"issue_date: {year}-08-05",
            f"supply: {year}-08",
            "customer: globex",
            "items:",
            "  - description: Export consulting",
            "    quantity: 1",
            "    unit_price: 500.00",
            "locale: en",
            "",
        ]
    )


# ── project metadata rendering ───────────────────────────────────────────────


def _slug(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug or "bookkeeping"


def _pyproject_toml(answers: Answers) -> str:
    return "\n".join(
        [
            "# `uv sync` installs quints — which brings beancount, fava, the statement",
            "# importers, and the BAZG price source along as its own dependencies — so",
            "# the standard beancount toolchain (`bean-check main.bean`, `fava",
            "# main.bean`, `bean-query`) works in this repo, not only the quints CLI.",
            "[project]",
            f'name = "{_slug(answers.entity_name)}"',
            'version = "0.1.0"',
            'requires-python = ">=3.11"',
            "dependencies = [",
            '    "quints",',
            "]",
            "",
            "[tool.uv]",
            "package = false",
            "",
        ]
    )


# (marker key, value attribute, comment) for the [accounts] VAT block.
_MARKERS: tuple[tuple[str, str], ...] = (
    ("export_marker", "Ziffer 221 (Ort der Leistung im Ausland)"),
    ("export_goods_marker", "Ziffer 220 (Exporte, Art. 23)"),
    ("exempt_marker", "Ziffer 230 (ausgenommen, Art. 21)"),
    ("optioned_marker", "Ziffer 205 (Option nach Art. 22)"),
    ("reduced_marker", "2.6 % rate class → Ziffer 313"),
    ("lodging_marker", "3.8 % Beherbergung → Ziffer 343"),
)


def _marker_lines(cfg: config.Config) -> list[str]:
    """The VAT marker assignments, comments aligned in one column."""
    pairs = [(f'{key} = "{getattr(cfg, key)}"', comment) for key, comment in _MARKERS]
    width = max(len(assignment) for assignment, _ in pairs) + 2
    return [f"{assignment:<{width}}# {comment}" for assignment, comment in pairs]


# p10: allow R4 -- a line-per-key template of quints.toml, top to bottom
def _quints_toml(answers: Answers) -> str:
    cfg = _cfg(answers)
    since = answers.vat_registered_since
    lines: list[str] = [
        f"#:schema {config.DOCS_URL}/schema/quints.schema.json",
        "# quints.toml — everything entity-specific lives here, next to main.bean.",
        "# Account names mirror accounts.bean; change them in both files together.",
        "",
        "[entity]",
        f'name = "{answers.entity_name}"',
        f'legal_form = "{answers.legal_form}"           # gmbh | ag | einzelfirma',
    ]
    if not answers.vat_registered:
        lines += [
            "# Not VAT-registered: below the CHF 100'000 threshold (Art. 10 MWSTG).",
            "# `quints vat liability` tracks the threshold. When you register, set",
            "# vat_registered = true, vat_registered_since and vat_method — see",
            f"# {config.DOCS_URL}/guides/vat-registration/",
            "vat_registered = false",
        ]
    else:
        lines.append(f'vat_method = "{answers.vat_method}"            # effective | saldo')
        if since is not None:
            lines.append(
                f"vat_registered_since = {since.isoformat()}   # earlier periods are pre-liability"
            )
    lines += [
        f'operating_currency = "{answers.operating_currency}"',
        "",
        "[ledger]",
        'main = "main.bean"',
        'prices = "prices.bean"',
        "",
        "# `quints prices sync` reads the commodity price metadata in",
        "# commodities.bean (same as bean-price). A [prices] section here only",
        "# matters for ledgers that declare none — see the FX guide.",
        "",
        "[accounts]",
        f'entity_marker = "{cfg.entity_marker}"         # scopes KMU statements and the plugin',
        f'input_vat = "{cfg.input_vat}"',
        f'output_vat = "{cfg.output_vat}"',
        f'bezugsteuer = "{cfg.bezugsteuer}"',
        f'payable_vat = "{cfg.payable_vat}"',
        f'receivable = "{cfg.receivable}"',
        f'payable = "{cfg.payable}"',
        f'income_prefix = "{cfg.income_prefix}"',
        "# Income sub-account markers route turnover to a Form-310 Ziffer, and",
        "# the rate markers pick the Art. 25 rate class. A `mwst:` metadata tag",
        "# on a transaction or posting overrides them — see the VAT guide.",
        *_marker_lines(cfg),
        f'income_domestic = "{cfg.income_domestic}"',
        f'income_export = "{cfg.income_export}"',
        f'advances_domestic = "{cfg.advances_domestic}"  # pro forma payments, until invoiced',
        f'advances_export = "{cfg.advances_export}"',
        f'disbursements = "{cfg.disbursements}"  # outlays in a customer\'s name, until invoiced',
        *_saldo_account_lines(answers, cfg),
        f'fx_gain = "{cfg.fx_gain}"',
        f'fx_loss = "{cfg.fx_loss}"',
        f'rounding_income = "{cfg.rounding_income}"',
        *_vat_section(answers),
        "",
        "[report]",
        f'language = "{answers.report_language}"  # or "de", "fr", "it"; --lang overrides',
        *_brand_section(answers),
        "",
        "# Year-end close (`quints close check` / `quints close depreciation`).",
        "# Depreciation rates and methods live on the fixed-asset accounts in",
        "# accounts.bean; this is only what they default to.",
        "[close]",
        f'depreciation_account = "{cfg.depreciation_account}"   # KMU 6800',
        'method = "direct"                   # or "indirect": credit a Wertberichtigung (15x9)',
        'prorata = "full"                    # or "months" in the year of acquisition',
        "receivable_review_days = 90         # open longer at year end → Delkredere review",
    ]
    for importer in answers.importers:
        lines.append("")
        lines.append(_import_section(importer, answers))
    return "\n".join(lines).rstrip("\n") + "\n"


def _brand_section(answers: Answers) -> list[str]:
    """``[brand]`` — the samples ship a logo; the defaults need no section."""
    if not answers.include_samples:
        return []
    return [
        "",
        "# The look of every PDF: invoices, statements, vouchers. Colours and fonts",
        "# default to the bundled Sealambda brand; the logo is opted into by path,",
        "# relative to this file. Every key:",
        f"# {config.DOCS_URL}/reference/configuration/#brand",
        "[brand]",
        'logo = "brand/wordmark.svg"',
        "logo_height = 9   # mm",
    ]


def _saldo_account_lines(answers: Answers, cfg: config.Config) -> list[str]:
    """The two accounts only the Saldosteuersatz method books to."""
    if answers.vat_method != "saldo" or not answers.vat_registered:
        return []
    return [
        "# SSS only: the gap between the VAT invoiced and the SSS owed, and",
        "# the reverse charge that the SSS does not pay back.",
        f'saldo_difference = "{cfg.saldo_difference}"',
        f'bezugsteuer_expense = "{cfg.bezugsteuer_expense}"',
    ]


def _vat_section(answers: Answers) -> list[str]:
    """``[vat]`` — only the Saldosteuersatz method needs anything here.

    The effective method's quarterly period is the default, so an effective
    project's quints.toml stays exactly as it was.
    """
    if answers.vat_method != "saldo" or not answers.vat_registered:
        return []
    cfg = _cfg(answers)
    lines = [
        "",
        "[vat]",
        "# quarter | half-year | year. The Saldosteuersatz method files",
        "# half-yearly (Art. 35 MWSTG); annual settlement is on request",
        "# (Art. 35 Abs. 1bis Bst. b MWSTG, turnover up to CHF 5.005 Mio.).",
        f'period = "{cfg.period_kind}"',
        "",
        "# The Saldosteuersätze the ESTV granted you (Art. 37 MWSTG; the",
        "# permitted values are law — Verordnung der ESTV, SR 641.202.62).",
        "# The first entry without a marker is the default rate; add a",
        "# `marker` to send an income sub-account to another rate, or tag one",
        '# booking with `mwst: "sss=<rate>"`.',
    ]
    for granted in cfg.saldo:
        lines += ["[[vat.saldo]]", f"rate = {granted.name}"]
    return lines


def _import_section(importer: str, answers: Answers) -> str:
    c = _component(answers)
    if importer == "ubs":
        return "\n".join(
            [
                "# A bank account's statements (camt.053 or MT940) → staging/. '*' = booked",
                "# as drafted, '!' = still needs a VAT decision + linked document before it",
                "# reaches your books. The name after `bank.` is yours; add a section per",
                "# account, and `quints import <statement>` finds the one by its IBAN.",
                "[import.bank.ubs]",
                f'account = "{_sub(_PRIMARY_BANK, c)}"',
                'iban = "CH9300762011623852957"   # your IBAN, as the statement names it',
                "rules = [",
                f'    [\'\\bacme\\b\', "{_sub("Assets:CH:GmbH:Receivable:Trade", c)}", "*"],',
                "]",
            ]
        )
    if importer == "yapeal":
        d = config.YapealImport()
        return "\n".join(
            [
                "# Yapeal CSV statements → staging/. '*' = booked as drafted, '!' = still",
                "# needs a VAT decision + linked document before it reaches your books.",
                "[import.yapeal]",
                f'account = "{_sub(d.account, c)}"',
                'iban = "CH9300762011623852957"   # optional — matched against file content',
                "rules = [",
                f'    [\'\\bacme\\b\', "{_sub("Assets:CH:GmbH:Receivable:Trade", c)}", "*"],',
                "]",
            ]
        )
    if importer == "wise":
        d = config.WiseImport()
        rows = "\n".join(f'{ccy} = "{_sub(acct, c)}"' for ccy, acct in d.accounts)
        return "\n".join(
            [
                "# Fetching (`quints import wise --fetch`) needs QUINTS_WISE_API_TOKEN",
                "# (and QUINTS_WISE_PRIVATE_KEY for SCA-protected profiles) in .env.",
                "[import.wise]",
                f'fees_account = "{_sub(d.fees_account, c)}"',
                "rules = [",
                f'    ["cloudflare", "{_sub(_IT_HOSTING, c)}", "!"],',
                "]",
                "",
                "[import.wise.accounts]",
                rows,
            ]
        )
    if importer == "stripe":
        d = config.StripeImport()
        rows = "\n".join(f'{ccy} = "{_sub(acct, c)}"' for ccy, acct in d.accounts)
        return "\n".join(
            [
                "# Fetching needs QUINTS_STRIPE_API_KEY in .env (a restricted key with",
                "# Balance transaction sources: Read and Charges: Read, plus Invoices:",
                "# Read to download customer invoice PDFs with --invoices).",
                "[import.stripe]",
                'account_id = "acct_XXXXXXXXXXXX"   # guard: refuse a key for another account',
                f'fees_account = "{_sub(d.fees_account, c)}"',
                f'tax_account = "{_sub(d.tax_account, c)}"   # VAT inside Stripe\'s own fees',
                "rules = [",
                f'    [\'\\bpayout\\b\', "{_sub(_WISE_EUR, c)}", "*"],',
                "]",
                "",
                "[import.stripe.accounts]",
                rows,
            ]
        )
    raise InitError(f"unknown importer {importer!r} (known: {', '.join(_KNOWN_IMPORTERS)})")


# ── AGENTS.md — the AI-first payload ─────────────────────────────────────────

# Per-importer usage lines for AGENTS.md — command first, credentials after,
# so an agent can run the roster without probing quints.toml or .env.
_IMPORTER_USAGE = {
    "ubs": (
        "`quints import <statement> …` — the camt.053 files (`.xml`, one per "
        "day) or the MT940 export from e-banking, for any `[import.bank.*]` "
        "account; no credentials."
    ),
    "yapeal": (
        "`quints import <statement.csv>` — the CSV export from Yapeal e-banking; no credentials."
    ),
    "wise": (
        "`quints import wise --fetch --from <date> --to <date>` — needs "
        "`QUINTS_WISE_API_TOKEN` in `.env` (plus `QUINTS_WISE_PRIVATE_KEY` for "
        "SCA-protected profiles; the key pair lives in `.wise/`, git-ignored). "
        "Without a token: `quints import wise <statement.xml> …`, the CAMT.053 "
        "statements downloaded from Wise."
    ),
    "stripe": (
        "`quints import stripe --fetch --from <date> --to <date>` — needs "
        "`QUINTS_STRIPE_API_KEY` in `.env` (a restricted read-only key for the "
        "`[import.stripe]` account). Add `--invoices` to file each charge's "
        "customer invoice PDF into `inbox/` (needs *Invoices: Read* on the key)."
    ),
}


# The draft-completion sentence, verbatim per method: the effective wording is
# byte-identical to what the scaffold has always emitted.
_AGENTS_VAT_STEP = {
    "effective": (
        "   Complete the counter leg, decide the VAT treatment (InputVAT /\n"
        "   Bezugsteuer / none), link the source document, flip `!` to `*`, and move"
    ),
    "saldo": (
        "   Complete the counter leg, decide the VAT treatment (Bezugsteuer or\n"
        "   none — never InputVAT), link the source document, flip `!` to `*`, and move"
    ),
    "none": (
        "   Complete the counter leg (gross — these books are not VAT-registered,\n"
        "   so no VAT legs), link the source document, flip `!` to `*`, and move"
    ),
}


def _vat_key(answers: Answers) -> str:
    return answers.vat_method if answers.vat_registered else "none"


def _agents_vat_step(answers: Answers) -> str:
    """How a staging draft is completed — the VAT options depend on the method."""
    return _AGENTS_VAT_STEP.get(_vat_key(answers), _AGENTS_VAT_STEP["effective"])


_PERIOD_EXAMPLE = {"quarter": "{year}-Q3", "half-year": "{year}-H2", "year": "{year}"}
_PERIOD_WORD = {"quarter": "quarterly", "half-year": "half-yearly", "year": "annually"}


def _agents_vat_section(answers: Answers) -> str:
    """What the agent must know about the VAT status before booking anything."""
    guide = f"{config.DOCS_URL}/guides/vat-registration/"
    if not answers.vat_registered:
        return f"""## VAT status — read before booking

These books are **not VAT-registered** (`vat_registered = false` in
`quints.toml`). Book everything gross — no InputVAT, OutputVAT or Bezugsteuer
postings — and `quints invoice` issues invoices without VAT, as the law
requires of a business that is not registered.

Run `quints vat liability` at least every quarter and at the year end: it
totals the turnover that counts towards the CHF 100'000 threshold and says
whether registration is due. When it is, the owner registers with the ESTV;
you then record the date in `quints.toml`. The steps:
{guide}
"""
    cfg = _cfg(answers)
    method = "Saldosteuersatz" if answers.vat_method == "saldo" else "effective"
    since = answers.vat_registered_since
    example = _PERIOD_EXAMPLE[cfg.period_kind].format(year=_open_date(answers).year)
    registered = f"VAT-registered since {since}" if since else "VAT-registered"
    return f"""## VAT status — read before booking

These books are {registered}, on the **{method} method**,
filing **{_PERIOD_WORD[cfg.period_kind]}**:

```bash
quints vat report -p {example}
quints vat settle -p {example}
```

The first computes the return, the second prints the entry that closes it.
Both list the *notices* a period carries — first or last return, a switch of
method — with what to book for it.

A company's VAT situation changes over its life. Record each change in
`quints.toml` **before** you book the period it affects: a switch of method
or filing period is a `[[vat.change]]` from a 1 January, deregistration is
`vat_registered_until`. quints then computes every period under the rules in
force for it — never adjust a past period by hand. The steps:
{guide}
"""


def _agents_vat_note(answers: Answers) -> str:
    """One saldo-only sentence in the money-out loop; empty for effective."""
    if answers.vat_method != "saldo" or not answers.vat_registered:
        return ""
    return (
        "\n   These books use the **Saldosteuersatz method**: input VAT is never\n"
        "   deducted, so book purchases **gross** — no InputVAT posting.\n"
        "   Bezugsteuer on foreign services is still owed at the statutory rate\n"
        "   but is a cost, not a deduction (`quints vat convert --bezugsteuer`\n"
        "   prints the right pair). `quints vat report` flags any InputVAT."
    )


def _agents_vat_json(answers: Answers) -> str:
    if not answers.vat_registered:
        return f"quints vat liability --at {_open_date(answers).year}-12-31 --json"
    example = _PERIOD_EXAMPLE[_cfg(answers).period_kind].format(year=_open_date(answers).year)
    return f"quints vat report -p {example} --json\nquints vat status --json"


def _agents_import_step(answers: Answers) -> str:
    if not answers.importers:
        return (
            "1. Draft bank/PSP activity into `staging/` with `quints import`. No\n"
            "   importer is configured yet — add an `[import.<name>]` section to\n"
            "   `quints.toml` (supported: bank.<yours>, yapeal, wise, stripe)."
        )
    lines = ["1. Draft bank/PSP activity into `staging/`. Configured importers:"]
    lines += [f"   - {_IMPORTER_USAGE[name]}" for name in answers.importers]
    return "\n".join(lines)


def _agents_sample_section(answers: Answers) -> str:
    if not answers.include_samples:
        return ""
    year = _open_date(answers).year
    lines = [
        "",
        "## Sample data — replace before the books are real",
        "",
        "The scaffold seeded a demo quarter so every command has data. Before",
        "booking real activity:",
        "",
        "- [ ] `invoicing/issuer.yaml` — the identity is Sealambda's (name, VAT ID)",
        "      and the bank accounts are the standard documentation IBANs, valid but",
        "      nobody's. Replace all of it with your own — invoices ask to be paid",
        "      into whatever is in this file.",
        "- [ ] `brand/wordmark.svg` — Sealambda's logo. Replace it with yours, or",
        "      delete it and the `logo` line under `[brand]` in `quints.toml`: a",
        "      logo that is named but missing stops every PDF.",
        "- [ ] `invoicing/customers.yaml` — replace the demo customers (acme, globex).",
        f"- [ ] `invoicing/invoices/acme-{year}-07.yaml` and `globex-{year}-08.yaml` beside",
        "      it — delete the demo invoices.",
        f"- [ ] `books/{year}.bean` — delete the block marked *sample activity*.",
        "- [ ] `prices.bean` — drop the demo EUR rates, then `quints prices sync`.",
    ]
    if "ubs" in answers.importers:
        lines.append("- [ ] `quints.toml` — the placeholder IBAN under `[import.bank.ubs]`.")
    if "yapeal" in answers.importers:
        lines.append("- [ ] `quints.toml` — the placeholder IBAN under `[import.yapeal]`.")
    return "\n".join(lines) + "\n"


# p10: allow R4 -- one f-string template: AGENTS.md as the agent reads it
def _agents_md(answers: Answers) -> str:
    cfg = _cfg(answers)
    marker = cfg.entity_marker
    year = _open_date(answers).year
    bank = _sub(_PRIMARY_BANK, _component(answers))
    # The sample supplier bill in the money-out loop, laid out like the
    # entries `_sample_quarter` writes.
    expense = _sub(_BOOKKEEPING, _component(answers))
    bill_legs = "\n".join(
        _txn("", [(expense, "480.00", "CHF"), (cfg.payable, "-480.00", "CHF")], len(expense) + 3)[
            1:
        ]
    )
    skills = ", ".join(f"`{src.parent.name}`" for src in _skill_sources())
    return f"""# Working on {answers.entity_name}'s books with an AI agent

These are plain-text ([beancount](https://beancount.github.io)) books managed
with [`quints`](https://github.com/sealambda/quints). **`quints` is a
deterministic tool — you drive it, it never calls a model.** Your job is to
extend and maintain the ledger; `quints` validates and reports on it.

## Setup

`uv sync` once — it installs quints, which brings beancount and fava along.
Then `uv run quints check` (or activate the venv and call `quints` and the
standard beancount tools directly).

This project is a git repository; `quints init` committed the pristine
scaffold. Work in reviewable steps: `git diff` before moving drafts into
`books/`, commit once `quints check` passes — the history is the audit trail.

The recurring jobs have step-by-step skills in `.agents/skills/` and
`.claude/skills/`: {skills}.
After upgrading quints, `quints skills install` refreshes them.

## Confidential data

These are the company's books: its customers, suppliers, bank balances and
their documents, some of them personal data. Whatever you read here goes to
your model provider. Read what the task needs, never open `.env` or `.wise/`,
and never send the books to a service the company hasn't approved. Keep the
git remote private.

## Layout

- `main.bean` — options, plugins, includes; the entry point every tool loads.
  `plugin "quints.plugins.kmu"` is enabled: every `*{marker}*` account
  **must** be opened with a four-digit `kmu:` code (Swiss KMU Kontenrahmen).
- `accounts.bean` — the chart of accounts (all `open` directives).
- `books/{year}.bean` — transactions, one file per fiscal year. `main.bean`
  includes `books/*.bean`, so a new year just needs a new file.
- `commodities.bean` — currencies; `prices.bean` — FX rates, refresh with
  `quints prices sync`.
- `quints.toml` — entity config (name, legal form, VAT, importer rules). VAT
  *rates* are law and live in code, not here.
- `staging/` — importer drafts land here (git-ignored, transient).
- `inbox/` — incoming source documents, not yet filed.
- `documents/` — filed documents, mirroring the account tree as
  `documents/<Account/Tree>/YYYY-MM-DD.payee.description.pdf`. Committed:
  the ledger links to these files (`fava.plugins.link_documents`).
- `invoicing/` — issuer identity (`issuer.yaml`), customer registry
  (`customers.yaml`), one YAML per issued invoice in `invoices/`.
- `brand/` — logo and fonts. `[brand]` in `quints.toml` names them, and sets
  the colours and typefaces of every PDF: invoices, statements, vouchers.

{_agents_vat_section(answers)}
## Extending the chart of accounts (the part that needs judgement)

Add income/expense sub-trees for this business as `open` directives in
`accounts.bean`, each with the KMU code it rolls up to, e.g.:

```beancount
{_open_date(answers)} open Expenses:CH:{_component(answers)}:Marketing:Ads CHF
  kmu: "6600"  ; Advertising expense
```

See the codes already in use:

```bash
quints report konten --year {year}
```

Pick codes from the KMU Kontenrahmen; `quints check` fails on a `{marker}`
account with no valid `kmu:` code.

## The loop — money out (statements → books)

{_agents_import_step(answers)}
2. Review each draft in `staging/`. A draft is a flagged (`!`) transaction
   with only the cash leg known:

```beancount
{year}-07-20 ! "ACME AG" "Payment order"
  {bank}  -250.00 CHF
```

{_agents_vat_step(answers)}
   it into `books/{year}.bean`. `quints match` scores staging drafts and
   inbox documents against invoices, bookings and open supplier bills.{_agents_vat_note(answers)}

3. A **supplier bill** is booked when it arrives, not when it is paid:
   against `{cfg.payable}`, with the supplier's own
   invoice number in `bill:` and the payment term in `due:`.

```beancount
{year}-08-20 * "Treuhand Muster" "Bookkeeping" ^BILL-4711
  bill: "BILL-4711"
  due: {year}-09-19
{bill_legs}
```

   The bank draft that pays it clears the liability — matched to the bill,
   its counter leg becomes that clearing. `quints payables` shows what is
   still owed, aged by due date.
4. **Always** `quints check` before you consider the books consistent. It
   checks the ledger, the statements and every VAT return not settled yet.
   Each problem names its `file:line` and a code, and this says what a code
   means and how to fix it, offline:

```bash
quints explain vat-mismatch
```

   `quints check --fix` applies the fixes that need no judgement.
   `quints check --review` also lists what is still to review: `!` flags,
   entries with no document, bank balances not asserted for a quarter.

**A receipt is missing?** Stop and tell the user which transaction has no
document, so a person can look for a duplicate first: the merchant, the
mailbox, the card provider. Only when there is none does that person attest a
replacement voucher with `quints replacement-voucher`: who paid, what for, why
the receipt is gone, what proves the payment. Never run it on your own and
never make up its answers. Such an entry is booked gross, with no input VAT.

After each edit, check what the edit brought:
`quints check --review --strict --base-ref HEAD` reports only the problems
the last commit doesn't have. In Claude Code, `.claude/settings.json` runs it
for you after every edit; any other agent runs it itself.

## The loop — money in (invoice → receivable → payment)

1. Describe the invoice as a YAML file in `invoicing/invoices/` (each carries a
   `$schema` modeline, so schema-aware editors validate it as you type).
2. `quints invoice invoicing/invoices/<file>.yaml` renders the PDF into `documents/`
   under the income account and cross-checks the total against the ledger.
   Not booked yet? It prints the receivable draft to paste into
   `books/{year}.bean`.
3. The payment arrives with the next bank import; the draft is matched to
   the open invoice by its QR/SCOR reference. Only an exact amount is
   drafted `*`. A short payment, an overpayment, or a payment with no
   reference is drafted `!` with a `;` comment saying how it was allocated:
   confirm it with a human before it moves to books. `quints receivables`
   shows what is still open.

Export invoices carry a full SEPA/SWIFT instruction and will not render
without a `bic` under the currency's account in `invoicing/issuer.yaml` —
never invent one, ask the account holder's bank. `quints iban` checks the
IBAN/BIC pairs already configured (`quints iban <IBAN> --bic <BIC>` checks a
new one) and exits non-zero if anything is off.

## The loop — year-end (closing {year})

Run `quints prices sync` first (it needs network), then work the checklist:

```bash
quints close check --year {year}
quints fx revalue --at {year}-12-31
quints close depreciation --year {year}
```

`close check` lists what still stands between these books and a closed year —
VAT periods settled and paid, no `!` drafts, a bank balance assertion dated
1 January {year + 1} or later, FX revaluation and depreciation booked — and
names the command that fixes each one. It reports and exits 0; `--strict`
makes a failing item exit 1, which is the flag to gate on. The other two
print entries to review and paste into `books/{year}.bean`; run them again
afterwards and the delta is zero. Finish with
`quints report statements --year {year}` for the Treuhänder's PDF.

Depreciation is driven by metadata on the fixed-asset `open` directives in
`accounts.bean` (`depreciation:`, `depreciation_rate:`, `residual:`), never by
a number you invent — the maxima are the ESTV Merkblatt A/1995 Normalsätze.

## Machine-readable surfaces (prefer these over scraping text)

Every reporting command takes `--json` — stable keys, ISO dates, decimal
strings. Each problem, under `errors`/`warnings` in `check` and under
`violations` in the reports, carries `code`, `severity`, `file` and `line`:

```bash
quints check --json
{_agents_vat_json(answers)}
quints close check --year {year} --json
quints report bilanz --at {year}-12-31 --json
quints receivables --json
quints payables --json
```

JSON Schemas for the invoicing files are hosted at
{config.DOCS_URL}/schema/ (`quints schema` writes them
locally to `invoicing/schema/`).

Never invent VAT numbers or rates — compute them with `quints vat report`.
Whether VAT applies at all is `quints vat liability`'s call, not a guess.
{_agents_sample_section(answers)}"""


def _ci_files(answers: Answers) -> list[ScaffoldFile]:
    """The CI that runs `quints check`, pinned to the quints that wrote it."""
    pin = f"v{__version__}"
    if answers.ci == "github":
        return [ScaffoldFile(Path(".github/workflows/books.yml"), _GITHUB_CI.format(pin=pin))]
    if answers.ci == "gitlab":
        return [ScaffoldFile(Path(".gitlab-ci.yml"), _GITLAB_CI)]
    return []


_GITHUB_CI = """\
# The books' CI, written by `quints init`. `quints check` runs on every pull
# request and push; the statements are built monthly and on demand. Both are
# pinned to the quints release that wrote this file: bump the two tags together
# (or pin both to that release's commit SHA, if your policy asks for SHAs).
# Books inside a larger repository: move this file to its root's
# .github/workflows/, and give the check `working-directory: <the books' path>`.
name: books

on:
  pull_request:
  push:
    branches: [main]
  schedule:
    - cron: "0 6 1 * *"
  workflow_dispatch:

permissions: {{}}

concurrency:
  group: ${{{{ github.workflow }}}}-${{{{ github.ref }}}}
  cancel-in-progress: ${{{{ github.event_name == 'pull_request' }}}}

jobs:
  check:
    name: quints check
    if: ${{{{ github.event_name == 'pull_request' || github.event_name == 'push' }}}}
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    permissions:
      contents: read
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          persist-credentials: false
      - uses: sealambda/quints/actions/check@{pin} # zizmor: ignore[unpinned-uses]

  statements:
    name: Statements
    if: ${{{{ github.event_name == 'schedule' || github.event_name == 'workflow_dispatch' }}}}
    permissions:
      contents: read
    uses: sealambda/quints/.github/workflows/statements.yml@{pin} # zizmor: ignore[unpinned-uses]
"""

_GITLAB_CI = """\
# The books' CI, written by `quints init`. `quints check` runs on every merge
# request and default-branch push and reports to Code Quality; the statements
# are built on a schedule or on demand. quints comes from uv.lock (`uv lock`).
image: ghcr.io/astral-sh/uv:python3.13-bookworm-slim

check:
  rules:
    - if: $CI_PIPELINE_SOURCE == "merge_request_event"
    - if: $CI_COMMIT_BRANCH == $CI_DEFAULT_BRANCH && $CI_PIPELINE_SOURCE == "push"
  script:
    - uv sync --frozen
    - uv run --frozen quints check --output-format gitlab --output-file gl-code-quality.json
  artifacts:
    when: always
    reports:
      codequality: gl-code-quality.json

statements:
  rules:
    - if: $CI_PIPELINE_SOURCE == "schedule" || $CI_PIPELINE_SOURCE == "web"
  script:
    - uv sync --frozen
    - uv run --frozen quints check
    - uv run --frozen quints report bundle --year "$(date -u +%Y)" --lang en,de --out statements
  artifacts:
    paths:
      - statements/
"""


def _claude_settings() -> str:
    """Claude Code runs the check after each edit it makes. Exit 2 hands the
    problems the edit brought back to the model; the rest of the books' state
    is `quints check`'s and CI's to report."""
    command = (
        'cd "$CLAUDE_PROJECT_DIR" && '
        "uv run quints check --review --strict --base-ref HEAD 1>&2 || exit 2"
    )
    hook = {"type": "command", "command": command, "timeout": 60, "statusMessage": "quints check"}
    settings = {"hooks": {"PostToolUse": [{"matcher": "Edit|Write", "hooks": [hook]}]}}
    return json.dumps(settings, indent=2) + "\n"


def _claude_md() -> str:
    # Claude Code auto-loads CLAUDE.md; the @-include pulls AGENTS.md into
    # context so the instructions work without the agent going looking.
    return "@AGENTS.md\n"


# The agent skills ship in the package; agent_plugin/ is also the Claude Code
# plugin the repo's .claude-plugin/marketplace.json points at. They are static:
# AGENTS.md says who the entity is, a skill says how a job is done.
_SKILLS = Path(__file__).parent / "agent_plugin" / "skills"
# Claude Code reads .claude/skills/, Codex .agents/skills/; no one directory
# serves both, so each skill is written twice.
_SKILL_DIRS = (Path(".agents/skills"), Path(".claude/skills"))


def _skill_sources() -> list[Path]:
    return sorted(_SKILLS.glob("*/SKILL.md"))


def skill_files() -> list[ScaffoldFile]:
    """This version's agent skills, once per skill directory."""
    return [
        ScaffoldFile(base / src.relative_to(_SKILLS), src.read_text())
        for base in _SKILL_DIRS
        for src in _skill_sources()
    ]


def _gitignore() -> str:
    return "\n".join(
        [
            "# quints working directories. documents/ (filed sources and rendered",
            "# invoices) is deliberately NOT ignored — the ledger links to it.",
            "/staging/",
            ".env",
            "__pycache__/",
            ".venv/",
            ".DS_Store",
            ".wise/",  # Wise SCA signing keys
            "",
        ]
    )


# ── plan / write ─────────────────────────────────────────────────────────────


def plan(answers: Answers) -> list[ScaffoldFile]:
    """Answers → the ordered set of files to materialise. Pure, no I/O."""
    _validate(answers)
    year = _open_date(answers).year
    invoicing: list[ScaffoldFile] = []
    if answers.include_samples:
        # One QR-bill and one export invoice, reconciling against the sample
        # quarter — so `quints invoice` is testable out of the box.
        invoicing = [
            ScaffoldFile(Path("invoicing/issuer.yaml"), _issuer_yaml(answers)),
            ScaffoldFile(Path("brand/wordmark.svg"), _WORDMARK_SVG),
            ScaffoldFile(Path("invoicing/customers.yaml"), _customers_yaml(answers)),
            ScaffoldFile(
                Path(f"invoicing/invoices/acme-{year}-07.yaml"), _invoice_acme_yaml(answers)
            ),
            ScaffoldFile(
                Path(f"invoicing/invoices/globex-{year}-08.yaml"), _invoice_globex_yaml(answers)
            ),
        ]
    files = [
        ScaffoldFile(Path("quints.toml"), _quints_toml(answers)),
        ScaffoldFile(Path("pyproject.toml"), _pyproject_toml(answers)),
        ScaffoldFile(Path("main.bean"), _main_bean(answers)),
        ScaffoldFile(Path("accounts.bean"), _accounts_bean(answers)),
        ScaffoldFile(Path("commodities.bean"), _commodities_bean(answers)),
        ScaffoldFile(Path("prices.bean"), _prices_bean(answers)),
        ScaffoldFile(Path(f"books/{year}.bean"), _books_bean(answers)),
        *invoicing,
        ScaffoldFile(Path("AGENTS.md"), _agents_md(answers)),
        ScaffoldFile(Path("CLAUDE.md"), _claude_md()),
        ScaffoldFile(Path(".claude/settings.json"), _claude_settings()),
        *skill_files(),
        ScaffoldFile(Path(".gitignore"), _gitignore()),
        *_ci_files(answers),
        ScaffoldFile(Path("inbox/.gitkeep"), ""),
        ScaffoldFile(Path("staging/.gitkeep"), ""),
        ScaffoldFile(Path("documents/.gitkeep"), ""),
    ]
    return files


def _validate_preferences(answers: Answers) -> None:
    """The answers that are a pick from a list, not a fact about the business."""
    if answers.report_language not in config.REPORT_LANGUAGES:
        raise InitError(
            f"unknown report_language {answers.report_language!r} — "
            f"supported: {', '.join(config.REPORT_LANGUAGES)}"
        )
    if answers.ci not in _CI:
        raise InitError(f"unknown ci {answers.ci!r} — supported: {', '.join(_CI)}")


def _validate(answers: Answers) -> None:
    if answers.legal_form not in config.LEGAL_FORMS:
        raise InitError(
            f"unknown legal_form {answers.legal_form!r} — supported: "
            f"{', '.join(config.LEGAL_FORMS)} (the KMU Kontenrahmen's Klasse-28 "
            f"variants; Personengesellschaft is not supported yet)"
        )
    if answers.vat_method not in config.VAT_METHODS:
        raise InitError(
            f"unknown vat_method {answers.vat_method!r} — "
            f"supported: {', '.join(config.VAT_METHODS)}"
        )
    if not answers.vat_registered and (answers.vat_method != "effective" or answers.saldo_rates):
        raise InitError(
            "a business that is not VAT-registered has no VAT method yet — choose it "
            "(and apply for any Saldosteuersatz) when you register"
        )
    if answers.vat_method == "saldo" and not answers.saldo_rates:
        raise InitError(
            "vat_method 'saldo' needs the Saldosteuersätze the ESTV granted you, "
            'e.g. saldo_rates = ["6.2"] (SR 641.202.62)'
        )
    if answers.vat_method != "saldo" and answers.saldo_rates:
        raise InitError("saldo_rates is only meaningful with vat_method 'saldo'")
    for spec in answers.saldo_rates:
        try:
            percent = Decimal(spec)
        except InvalidOperation:
            raise InitError(f"saldo rate {spec!r} is not a number") from None
        if not ledger.is_saldo_rate(percent / 100):
            permitted = ", ".join(f"{r * 100:g}" for r in ledger.SALDO_RATES[0][1])
            raise InitError(
                f"{spec} is not a Saldosteuersatz — the ESTV grants one of "
                f"{permitted} (Verordnung der ESTV, SR 641.202.62)"
            )
    _validate_preferences(answers)
    unknown = [i for i in answers.importers if i not in _KNOWN_IMPORTERS]
    if unknown:
        raise InitError(
            f"unknown importer(s) {', '.join(unknown)} (known: {', '.join(_KNOWN_IMPORTERS)})"
        )


@dataclass
class WriteResult:
    written: list[Path] = field(default_factory=list)
    skipped: list[Path] = field(default_factory=list)


def write(target: Path, files: list[ScaffoldFile], *, force: bool = False) -> WriteResult:
    """Materialise ``files`` under ``target``. Never overwrites unless ``force``."""
    result = WriteResult()
    for f in files:
        dest = target / f.path
        if dest.exists() and not force:
            result.skipped.append(dest)
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        ledger.atomic_write(dest, f.content)
        result.written.append(dest)
    return result


@dataclass(frozen=True)
class GitResult:
    initialized: bool  # a fresh repository was created
    committed: bool  # the pristine scaffold is the initial commit
    detail: str = ""  # why a step was skipped or failed, for the caller to show


# Local git steps on a fresh scaffold take well under a second; the bound is
# for a hang — a signing prompt, a hook waiting on input. PENDING CONFIRMATION.
GIT_TIMEOUT_SECONDS = 60
_INITIAL_COMMIT = "Scaffold books with quints init"


def init_git(target: Path, paths: list[Path]) -> GitResult:
    """``git init`` + an initial commit of the scaffold files ``paths``.

    The repository is what makes agent edits reviewable — diff before drafts
    move into ``books/``, revert when a change was wrong — and the initial
    commit makes "what did the agent change" answerable from day one. Only
    the files ``quints init`` wrote are committed: anything already in the
    directory (a .env, a spreadsheet) stays untracked. A ``target`` already
    inside a work tree (e.g. scaffolding a subdirectory of an existing repo)
    is left alone.
    """
    import shutil
    import subprocess

    git = shutil.which("git")
    if git is None:
        return GitResult(False, False, "git not installed")

    def run(*args: str) -> subprocess.CompletedProcess[str] | str:
        """The finished step, or why it didn't finish."""
        try:
            return subprocess.run(  # noqa: S603 — fixed argv, git resolved via shutil.which
                [git, "-C", str(target), *args],
                check=False,  # the caller reads the return code and reports it
                capture_output=True,
                text=True,
                timeout=GIT_TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired:
            return f"git {args[0]} timed out after {GIT_TIMEOUT_SECONDS} s"

    inside = run("rev-parse", "--is-inside-work-tree")
    if isinstance(inside, str):
        return GitResult(False, False, inside)
    if inside.returncode == 0 and inside.stdout.strip() == "true":
        return GitResult(False, False, "already inside a git repository")
    created = run("init", "--quiet")
    if isinstance(created, str) or created.returncode != 0:
        failed = created if isinstance(created, str) else created.stderr.strip()
        return GitResult(False, False, failed or "git init failed")
    relative = [str(p.relative_to(target)) for p in paths]
    # The scaffold's own .gitignore excludes some of what it wrote (staging/):
    # ask git which of the files are committable instead of guessing.
    listed = run("ls-files", "-z", "--others", "--exclude-standard", "--", *relative)
    if isinstance(listed, str) or listed.returncode != 0:
        failed = listed if isinstance(listed, str) else listed.stderr.strip()
        return GitResult(True, False, failed or "git ls-files failed")
    committable = [name for name in listed.stdout.split("\0") if name]
    for step in (("add", "--", *committable), ("commit", "--quiet", "-m", _INITIAL_COMMIT)):
        done = run(*step)
        if isinstance(done, str):
            return GitResult(True, False, done)
        if done.returncode != 0:
            # A failed commit is most likely a missing git identity: the
            # scaffold stays staged for the user to commit.
            return GitResult(True, False, done.stderr.strip() or f"git {step[0]} failed")
    return GitResult(True, True)
