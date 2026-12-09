"""Statement imports → staging drafts (docs/plans/02).

Importers never write to ``books/``: drafts land in ``staging/`` (git-ignored)
where a human (or agent, via the reconcile workflow) completes the counter leg,
decides VAT treatment, links the document, and cut-pastes into the ledger.

Dedup is two-layered:

- the importers themselves skip source references (``bank_ref:`` / ``wise_id:``
  / ``stripe_id:``) already present in the ledger — re-imports are idempotent
  once entries carry references;
- entries booked **before** the importers existed carry no reference, so a
  second pass drops drafts whose cash-account posting matches an existing one
  by amount within a ±3-day window (reported, so the match is auditable).

``fetch_stripe_invoices`` files the customer **invoice** PDF (Stripe's
``invoice_pdf``) into ``inbox/`` for each charge. That is the document with the
customer's name, address and tax number on it, which is what substantiates the
place of supply behind an export booking; the payment itself is already
evidenced by the ``stripe_id:`` reference on the draft, so no payment receipt
is needed. Stripe does not reliably link an invoice to the balance transaction
that settles it, so the pairing is correlated and ties are refused.

Nobody names what a statement is: :func:`run` offers each file to every
``[import.*]`` section of quints.toml, and exactly one must claim it. A bank
account's statements are read as camt.053 (one file per day) or MT940, Wise's
as the API's JSON or as the camt.053 files Wise offers for download.

Wise statements are fetched through the SCA-capable client in
``beangulp_wise`` and saved as JSON next to the drafts — every import stays
auditable and replayable offline. Credentials come from ``.env``:
``QUINTS_WISE_API_TOKEN`` and ``QUINTS_WISE_PRIVATE_KEY`` (path to the RSA key
whose public half is registered in Wise → Settings → API tokens).
"""

from __future__ import annotations

import json
import os
import re
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date as TodayDate
from decimal import Decimal
from itertools import groupby
from pathlib import Path
from typing import Protocol, TypeVar

from beancount.core import data
from beancount.core.amount import Amount
from beancount.parser import printer

from beangulp_camt import Importer as CamtImporter
from beangulp_camt import UbsImporter as UbsCamtImporter
from beangulp_camt import WiseImporter as WiseCamtImporter
from beangulp_mt940 import Importer as Mt940Importer
from beangulp_stripe import (
    CHARGE_TYPES,
    CREATED_TOLERANCE_SECONDS,
    FEE_TYPES,
    InvoiceMatch,
    StripeClient,
    StripeError,
    correlate_invoices,
)
from beangulp_stripe import Importer as StripeImporter
from beangulp_wise import Importer as WiseImporter
from beangulp_wise import ScaChallenge, WiseClient, merge_conversions
from beangulp_yapeal import Importer as YapealImporter

from . import config, ledger, payables, settlement
from . import receivables as recv_mod
from .invoice.model import slugify

LEGACY_WINDOW_DAYS = 3
_PAYABLE_TOL = Decimal("0.005")  # Rappen-level equality on a cleared bill
# What a human must confirm on a draft. The printer skips `__` keys;
# _write_staging writes it above the entry as a `;` comment.
_NOTE = "__note__"
DEFAULT_STAGING = Path("staging")


_Section = TypeVar("_Section", config.YapealImport, config.WiseImport, config.StripeImport)


def _require(section: _Section | None, name: str, *keys: str) -> _Section:
    """The importer's entity data ([import.<name>] in quints.toml) is config."""
    if section is None:
        raise ValueError(f"[import.{name}] is not configured — add it to quints.toml")
    for key in keys:
        if getattr(section, key) in (None, ""):
            raise ValueError(f"[import.{name}] needs '{key}' in quints.toml")
    return section


# Rule flags: '*' = clearing legs that are complete as drafted; '!' = direct
# expenses that still need a VAT decision and a linked document before books/.


def bank_importers(bank: config.BankImport) -> tuple[CamtImporter, CamtImporter, Mt940Importer]:
    """One bank account in every format its statements come in, under one key.

    The first that accepts a statement reads it: a bank's own importer takes
    what that bank issued, and the standard one any other bank's camt.053.
    """

    def camt(importer: type[CamtImporter]) -> CamtImporter:
        return importer(
            bank.account,
            iban=bank.iban,
            currency=bank.currency,
            meta_key="bank_ref",
            payee_rules=bank.rules,
        )

    return (
        camt(UbsCamtImporter),
        camt(CamtImporter),
        Mt940Importer(
            bank.account,
            iban=bank.iban,
            currency=bank.currency,
            meta_key="bank_ref",
            payee_rules=bank.rules,
        ),
    )


def yapeal_importer(cfg: config.Config | None = None) -> YapealImporter:
    s = _require((cfg or config.get()).import_yapeal, "yapeal")
    return YapealImporter(
        s.account,
        iban=s.iban,
        currency=s.currency,
        meta_key="bank_ref",
        payee_rules=s.rules,
    )


def wise_importer(cfg: config.Config | None = None) -> WiseImporter:
    s = _require((cfg or config.get()).import_wise, "wise")
    return WiseImporter(
        s.account_map,
        fees_account=s.fees_account,
        holder=s.holder,
        meta_key="wise_id",
        payee_rules=s.rules,
    )


def wise_camt_importer(cfg: config.Config | None = None) -> WiseCamtImporter:
    """The Wise balances from the camt.053 download, drafted as the JSON is."""
    s = _require((cfg or config.get()).import_wise, "wise")
    return WiseCamtImporter(
        s.account_map,
        fees_account=s.fees_account,
        holder=s.holder,
        meta_key="wise_id",
        payee_rules=s.rules,
    )


def stripe_importer(cfg: config.Config | None = None) -> StripeImporter:
    s = _require((cfg or config.get()).import_stripe, "stripe", "account_id")
    return StripeImporter(
        s.account_map,
        fees_account=s.fees_account,
        tax_account=s.tax_account,
        account_id=s.account_id,
        meta_key="stripe_id",
        payee_rules=s.rules,
    )


# ── shared pipeline ──────────────────────────────────────────────────────────


@dataclass
class ImportResult:
    source: str
    out_path: Path | None = None
    drafts: list[data.Transaction] = field(default_factory=list)  # written to staging
    balances: list[data.Balance] = field(default_factory=list)  # closing-balance assertions
    skipped_ref: int = 0  # deduped by reference metadata
    legacy_matches: list[tuple[data.Transaction, TodayDate]] = field(
        default_factory=list
    )  # (draft, booked date) pairs
    receivable_matches: list[tuple[str, data.Transaction]] = field(
        default_factory=list
    )  # (invoice number, draft)
    payable_matches: list[tuple[str, data.Transaction]] = field(
        default_factory=list
    )  # (bill number, draft)
    vat_matches: list[tuple[str, data.Transaction]] = field(
        default_factory=list
    )  # (VAT-<period> link, draft)
    fee_tax_periods: list[str] = field(default_factory=list)  # YYYY-MM, see _fee_tax_periods
    # The ledger's loader errors: entries it dropped can't dedup, so drafts may repeat them.
    violations: list[ledger.Violation] = field(default_factory=list)
    # Source refs of drafts an earlier import already left in staging/.
    already_staged: list[str] = field(default_factory=list)


def _cash_pool(
    entries: Sequence[data.Directive], accounts: set[str]
) -> list[tuple[TodayDate, Decimal, str]]:
    """Mutable pool of (date, amount, account) cash postings for legacy matching."""
    pool: list[tuple[TodayDate, Decimal, str]] = []
    for e in entries:
        if not isinstance(e, data.Transaction):
            continue
        for p in e.postings:
            if p.account in accounts and p.units is not None and p.units.number is not None:
                pool.append((e.date, p.units.number, p.account))
    return pool


def _split(
    result: ImportResult,
    extracted: Sequence[data.Directive],
    pool: list[tuple[TodayDate, Decimal, str]],
) -> None:
    """Sort extracted entries into drafts / legacy matches / balance assertions."""
    for entry in extracted:
        if isinstance(entry, data.Balance):
            result.balances.append(entry)
            continue
        if not isinstance(entry, data.Transaction):
            continue
        cash = entry.postings[0]
        if cash.units is None or cash.units.number is None:
            result.drafts.append(entry)  # no amount to match on — review by hand
            continue
        cash_number = cash.units.number
        match = next(
            (
                (d, n, a)
                for d, n, a in pool
                if a == cash.account
                and n == cash_number
                and abs((d - entry.date).days) <= LEGACY_WINDOW_DAYS
            ),
            None,
        )
        if match:
            pool.remove(match)  # a booked posting can absorb only one draft
            result.legacy_matches.append((entry, match[0]))
        else:
            result.drafts.append(entry)


def match_receivables(
    result: ImportResult, existing: Sequence[data.Directive], cfg: config.Config
) -> None:
    """Link incoming drafts to open invoices (docs/plans/02 §2.1).

    `quints invoice` derives the QRR (QR-bill) and SCOR/RF (SEPA) references
    deterministically from the invoice number, so a payment carrying either —
    or the plain number — identifies its invoice exactly. A reference that
    fits more than one open invoice matches nothing: the draft stays `!` for
    a human, which is the only honest outcome.

    Only a referenced payment of exactly the open amount is complete as
    drafted (`*`). Every other allocation is drafted `!` with a `;` comment
    saying what was assumed:

    - an overpayment whose excess is exactly the customer's other open
      invoices, oldest first, is split across them by posting-level
      `invoice:`;
    - any other amount stays on the referenced invoice (Art. 86 OR: the
      debtor named the debt), its difference stated, never written off;
    - a payment with no reference from a payee with open invoices goes to
      the debt that fell due first (Art. 87 OR), what is left untagged so
      `reconcile` still reports it.

    Amounts allocated by earlier drafts of the same import are spent: two
    payments never settle the same open amount twice."""
    from .match import find_invoice, payment_text, reference_index

    opens = recv_mod.compute_from_entries(existing, TodayDate.today(), cfg)
    if not opens:
        return
    index = reference_index(opens)
    left = {(o.number, o.currency): o.open_amount for o in opens}

    for i, draft in enumerate(result.drafts):
        cash = draft.postings[0]
        if cash.units is None or cash.units.number is None or cash.units.number <= 0:
            continue  # only incoming payments clear receivables
        paid, ccy = cash.units.number, cash.units.currency
        hit = find_invoice(index, *payment_text(draft))
        if hit is None:
            # No reference: never overrule a payee rule that routed the leg elsewhere.
            if len(draft.postings) == 2 and draft.postings[1].account != cfg.receivable:
                continue
            alloc, note = _by_due_date(draft.payee, opens, left, paid, ccy)
        elif hit.number is None:
            continue  # an ambiguous reference — `quints match` says why
        else:
            alloc, note = _by_reference(hit.number, opens, left, paid, ccy)
        matched = _clear_invoices(draft, alloc, note, cfg) if alloc else None
        if matched is None:
            continue  # nothing to allocate, or an ambiguous shape — still flagged for review
        for number, amount in alloc:
            if (number, ccy) in left:
                left[number, ccy] -= amount
        result.drafts[i] = matched
        result.receivable_matches.append((alloc[0][0], matched))


def _oldest_first(invoices: Sequence[recv_mod.OpenInvoice]) -> list[recv_mod.OpenInvoice]:
    """By the date each fell due — the invoice date where no `due:` is recorded."""
    return sorted(invoices, key=lambda o: (o.due_date or o.invoice_date, o.number))


def _by_reference(
    number: str,
    opens: Sequence[recv_mod.OpenInvoice],
    left: dict[tuple[str, str], Decimal],
    paid: Decimal,
    ccy: str,
) -> tuple[list[tuple[str, Decimal]], str | None]:
    """A payment quoting ``number``: its allocation and what a human must confirm."""
    inv = next((o for o in opens if o.number == number and o.currency == ccy), None)
    if inv is None:
        other = next(o.currency for o in opens if o.number == number)
        return [(number, paid)], f"paid in {ccy}, {number} is open in {other} — check the amount"
    diff = paid - left[number, ccy]
    if abs(diff) <= _PAYABLE_TOL:
        return [(number, paid)], None
    if diff < 0:
        return [(number, paid)], f"short-paid {number} by {-diff:.2f} {ccy}"
    others = _oldest_first(
        [
            o
            for o in opens
            if o.payee == inv.payee
            and o.currency == ccy
            and o.number != number
            and left[o.number, ccy] > _PAYABLE_TOL
        ]
    )
    covered: list[tuple[str, Decimal]] = []
    for o in others:
        covered.append((o.number, left[o.number, ccy]))
        total = sum((a for _, a in covered), Decimal("0"))
        if abs(total - diff) <= _PAYABLE_TOL:
            applied = ", ".join(f"{n} {a:.2f}" for n, a in covered)
            note = f"overpaid {number} by {diff:.2f} {ccy} — applied to older open {applied}"
            return [(number, paid - total), *covered], note
        if total > diff:
            break
    return [(number, paid)], f"overpaid {number} by {diff:.2f} {ccy} — no open invoice explains it"


def _by_due_date(
    payee: str | None,
    opens: Sequence[recv_mod.OpenInvoice],
    left: dict[tuple[str, str], Decimal],
    paid: Decimal,
    ccy: str,
) -> tuple[list[tuple[str, Decimal]], str | None]:
    """An unreferenced payment, applied as Art. 87 OR applies it.

    The payee is identified the way `match_payables` identifies a supplier:
    its name contains, or is contained in, the invoice's payee. Open invoices
    of more than one payee fitting the name identify none of them."""
    from .match import similarity

    fits = [
        o
        for o in opens
        if o.currency == ccy
        and left[o.number, ccy] > _PAYABLE_TOL
        and similarity(payee, o.payee) == 1.0
    ]
    if not fits or len({o.payee for o in fits}) > 1:
        return [], None
    rest, shared = paid, False
    alloc: list[tuple[str, Decimal]] = []
    for _, same_day in groupby(_oldest_first(fits), key=lambda o: o.due_date or o.invoice_date):
        group = list(same_day)
        owed = sum((left[o.number, ccy] for o in group), Decimal("0"))
        if rest >= owed:
            alloc += [(o.number, left[o.number, ccy]) for o in group]
            rest -= owed
        else:  # Art. 87 Abs. 2: debts due the same day share the payment pro rata
            shares = [(left[o.number, ccy] * rest / owed).quantize(Decimal("0.01")) for o in group]
            shares[-1] = rest - sum(shares[:-1], Decimal("0"))
            alloc += [(o.number, s) for o, s in zip(group, shares, strict=True) if s]
            rest, shared = Decimal("0"), len(group) > 1
        if rest <= _PAYABLE_TOL:
            break
    used = {n for n, _ in alloc}
    applied = ", ".join(f"{n} {a:.2f}" for n, a in alloc)
    note = (
        f"no invoice reference — applied to the debt due first (Art. 87 Abs. 1 OR): {applied} {ccy}"
    )
    if shared:
        note += "; same-day debts shared pro rata (Art. 87 Abs. 2 OR)"
    if any(o.due_date is None for o in fits if o.number in used):
        note += "; no due: recorded, ordered by invoice date"
    if rest > _PAYABLE_TOL:
        note += f"; {rest:.2f} {ccy} left without an invoice"
    return alloc, note


def _clear_invoices(
    draft: data.Transaction,
    alloc: list[tuple[str, Decimal]],
    note: str | None,
    cfg: config.Config,
) -> data.Transaction | None:
    """The draft as the payment clearing ``alloc``; None if its shape is ambiguous.

    One invoice taking the whole payment keeps the elided clearing leg and the
    transaction-level `invoice:`. Anything else gets one receivable posting
    per invoice, each with its own `invoice:` (which overrides the
    transaction's), plus an untagged posting for what no invoice took."""
    cash = draft.postings[0]
    if len(draft.postings) > 2 or cash.units is None or cash.units.number is None:
        return None
    ccy = cash.units.currency
    alloc = list(alloc)
    rest = cash.units.number - sum((a for _, a in alloc), Decimal("0"))
    if abs(rest) <= _PAYABLE_TOL:
        alloc[-1] = (alloc[-1][0], alloc[-1][1] + rest)  # Rappen dust rides on the last leg
        rest = Decimal("0")
    meta = dict(draft.meta or {})
    if note:
        meta[_NOTE] = note
    if len(alloc) == 1 and not rest:
        meta["invoice"] = alloc[0][0]
        legs = [data.Posting(cfg.receivable, None, None, None, None, None)]
    else:
        legs = [
            data.Posting(cfg.receivable, Amount(-a, ccy), None, None, None, {"invoice": n})
            for n, a in alloc
        ]
        if rest:
            legs.append(data.Posting(cfg.receivable, Amount(-rest, ccy), None, None, None, None))
    # A lone ^link would claim the untagged remainder for its invoice.
    links = set() if rest else {n for n, _ in alloc}
    return draft._replace(
        flag="!" if note else "*",
        meta=meta,
        links=frozenset(draft.links or ()) | links,
        postings=[cash, *legs],
    )


def match_payables(
    result: ImportResult, existing: Sequence[data.Directive], cfg: config.Config
) -> None:
    """Link outgoing drafts to open supplier bills — the payables mirror.

    A supplier bill is booked on receipt against the payables account; the
    bank payment clears it. On a match the draft's counter leg becomes that
    clearing, linked `^<bill>` with `bill:` metadata and flagged `*`.

    Applied only where the evidence identifies one bill and nothing else:
    the payment quotes the supplier's own reference (a creditor reference
    spells their invoice number out), or exactly one open bill carries that
    amount in that currency, the payee names match, and the payment falls in
    the window after the bill date. Weaker evidence stays a candidate that
    `quints match` reports with its reasons and a human decides — the same
    refusal to guess `match_receivables` makes on a colliding reference.
    """
    from .match import (
        PAYMENT_WINDOW_DAYS,
        bill_reference_index,
        find_invoice,
        payment_text,
        similarity,
    )

    opens = payables.compute_from_entries(existing, TodayDate.today(), cfg)
    if not opens:
        return
    index = bill_reference_index(opens)
    by_number = {b.number: b for b in opens}

    for i, draft in enumerate(result.drafts):
        cash = draft.postings[0]
        if cash.units is None or cash.units.number is None or cash.units.number >= 0:
            continue  # only outgoing payments clear payables
        paid = -cash.units.number
        hit = find_invoice(index, *payment_text(draft))
        bill = by_number.get(hit.number) if hit and hit.number else None
        note = None
        if bill is not None and bill.currency != cash.units.currency:
            note = f"paid in {cash.units.currency}, {bill.number} is open in {bill.currency}"
        elif bill is not None and abs(paid - bill.open_amount) > _PAYABLE_TOL:
            diff = paid - bill.open_amount
            how = "overpaid" if diff > 0 else "short-paid"
            note = f"{how} {bill.number} by {abs(diff):.2f} {cash.units.currency}"
        if bill is None:
            fits = [
                b
                for b in opens
                if b.currency == cash.units.currency
                and abs(b.open_amount - paid) <= _PAYABLE_TOL
                and 0 <= (draft.date - b.bill_date).days <= PAYMENT_WINDOW_DAYS
                and similarity(draft.payee, b.payee) == 1.0
            ]
            if len(fits) != 1:
                continue  # nothing, or nothing that tells two bills apart
            bill = fits[0]
        matched = _clear_bill(draft, bill, cfg, note)
        if matched is None:
            continue  # ambiguous shape — leave the draft unmatched, still flagged
        result.drafts[i] = matched
        result.payable_matches.append((bill.number, matched))


def _clear_bill(
    draft: data.Transaction, bill: payables.OpenBill, cfg: config.Config, note: str | None = None
) -> data.Transaction | None:
    """The draft as the payment clearing ``bill``; None if its shape is ambiguous.

    A ``note`` (an amount the bill doesn't explain) leaves it `!` for a human."""
    postings = list(draft.postings)
    if len(postings) == 1:
        # Only the cash leg is known — add the elided payable clearing
        # posting so the matched draft still balances.
        postings.append(data.Posting(cfg.payable, None, None, None, None, None))
    elif len(postings) == 2:
        postings[1] = postings[1]._replace(account=cfg.payable)
    else:
        return None
    meta = dict(draft.meta or {})
    meta["bill"] = bill.number
    if note:
        meta[_NOTE] = note
    # A fallback key (`Google · 24.13`) is no valid ^link; `bill:` carries it.
    link = set() if bill.keyed_by == payables.KEY_FALLBACK else {bill.number}
    return draft._replace(
        flag="!" if note else "*",
        meta=meta,
        links=frozenset(draft.links or ()) | link,
        postings=postings,
    )


def match_vat(result: ImportResult, existing: Sequence[data.Directive], cfg: config.Config) -> None:
    """Link VAT payments to the filed period they settle.

    A settlement and its payment share a ``^VAT-<period>`` link — that is how
    `quints vat status` tells a paid period from an open one; an unlinked
    payment nets the total but leaves its period listed as owed. A payee rule
    can route the ESTV debit to PayableVAT, but it cannot know the period.
    The amount does: a draft already counter-booked to PayableVAT is linked
    to the one open period whose balance it clears exactly — an ESTV refund
    of a Ziffer-510 credit the same way, the other sign. Two periods owing
    the same amount identify neither; the draft stays unlinked for a human.
    """
    opens, _, _, _ = settlement.outstanding(Path(), TodayDate.today(), cfg, list(existing))
    for i, draft in enumerate(result.drafts):
        if len(draft.postings) != 2 or draft.postings[1].account != cfg.payable_vat:
            continue  # only a draft the rules already routed to PayableVAT
        if any(lk.startswith("VAT-") for lk in draft.links or ()):
            continue
        cash = draft.postings[0].units
        if cash is None or cash.number is None or cash.currency != cfg.operating_currency:
            continue
        paid = cash.number
        fits = [liab for liab in opens if abs(liab.owed + paid) <= _PAYABLE_TOL]
        if len(fits) != 1:
            continue
        opens.remove(fits[0])  # a period is paid once
        matched = draft._replace(flag="*", links=frozenset(draft.links or ()) | {fits[0].period})
        result.drafts[i] = matched
        result.vat_matches.append((fits[0].period, matched))


# The source-reference metadata each importer stamps on its drafts.
_REF_KEYS = ("bank_ref", "wise_id", "stripe_id")


def _already_staged(drafts: Sequence[data.Transaction], out_dir: Path) -> list[str]:
    """Refs of ``drafts`` already sitting in a staging file from an earlier run."""
    staged = "\n".join(f.read_text(encoding="utf-8") for f in sorted(out_dir.glob("*.bean")))
    refs = [
        f'{key}: "{value}"'
        for d in drafts
        for key in _REF_KEYS
        if (value := (d.meta or {}).get(key)) is not None
    ]
    return [ref for ref in refs if ref in staged]  # as printer.format_entry writes it


def note(draft: data.Transaction) -> str | None:
    """What a human must confirm about how the draft was matched, if anything."""
    value = (draft.meta or {}).get(_NOTE)
    return str(value) if value else None


def _comment(draft: data.Transaction) -> str:
    text = note(draft)
    return f"; {text}\n" if text else ""


def _write_staging(result: ImportResult, out_dir: Path, source: str) -> None:
    """Write the drafts to a new staging file — never over an earlier one.

    staging/ is git-ignored, so an overwritten draft file is gone for good.
    """
    if not (result.drafts or result.balances):
        return
    out_dir.mkdir(exist_ok=True)
    result.already_staged = _already_staged(result.drafts, out_dir)
    lines = [
        f"; drafts from {result.source} — review, complete, move to books/, delete\n",
        "; legs to fill: counter account, VAT (InputVAT/Bezugsteuer/none), document:\n\n",
        *(_comment(entry) + printer.format_entry(entry) + "\n" for entry in result.drafts),
        *(printer.format_entry(balance) for balance in result.balances),
    ]
    stem = f"{TodayDate.today().isoformat()}-{source}"
    # Every taken name matches the glob, so among one more candidate than
    # there are matches, one is free.
    for n in range(len(list(out_dir.glob(f"{stem}*.bean"))) + 1):
        out = out_dir / (f"{stem}.bean" if n == 0 else f"{stem}-{n + 1}.bean")
        try:
            ledger.atomic_write(out, "".join(lines), overwrite=False)
        except FileExistsError:
            continue
        result.out_path = out
        return
    raise ValueError(f"{out_dir}: another process keeps taking the staging file names")


class _Identifies(Protocol):
    def identify(self, filepath: str) -> bool: ...


@dataclass
class _Source:
    """One [import.*] section: what claims a statement, and what drafts it."""

    section: str  # as quints.toml heads it
    importers: Sequence[_Identifies]
    run: Callable[[list[Path]], ImportResult]


def _sources(cfg: config.Config, ledger_path: Path, out_dir: Path) -> list[_Source]:
    def bank(b: config.BankImport) -> _Source:
        return _Source(
            f"[import.bank.{b.name}]",
            bank_importers(b),
            lambda paths: run_bank(b, paths, ledger_path, out_dir, cfg),
        )

    sources = [bank(b) for b in cfg.import_banks]
    if cfg.import_yapeal:
        sources.append(
            _Source(
                "[import.yapeal]",
                (yapeal_importer(cfg),),
                lambda paths: run_yapeal(paths, ledger_path, out_dir, cfg),
            )
        )
    if cfg.import_wise:
        sources.append(
            _Source(
                "[import.wise]",
                (wise_importer(cfg), wise_camt_importer(cfg)),
                lambda paths: run_wise(paths, ledger_path, out_dir, cfg),
            )
        )
    if cfg.import_stripe:
        sources.append(
            _Source(
                "[import.stripe]",
                (stripe_importer(cfg),),
                lambda paths: run_stripe(paths, ledger_path, out_dir, cfg),
            )
        )
    return sources


def run(
    statements: Sequence[Path],
    ledger_path: Path,
    out_dir: Path = DEFAULT_STAGING,
    cfg: config.Config | None = None,
) -> list[ImportResult]:
    """Draft every statement under the account or service it belongs to.

    Each file is offered to every ``[import.*]`` section, and exactly one must
    claim it. All files are placed before any is drafted, so a file nobody
    claims leaves staging/ as it was.
    """
    cfg = cfg or config.get()
    sources = _sources(cfg, ledger_path, out_dir)
    configured = ", ".join(source.section for source in sources) or "none"
    routed: dict[int, list[Path]] = {}
    for statement in statements:
        claims = [
            n
            for n, source in enumerate(sources)
            if any(importer.identify(str(statement)) for importer in source.importers)
        ]
        if not claims:
            raise ValueError(
                f"{statement} is not a statement for any account in quints.toml "
                f"(configured: {configured})"
            )
        if len(claims) > 1:
            both = " and ".join(sources[n].section for n in claims)
            raise ValueError(f"{statement} fits {both} — tell them apart in quints.toml")
        routed.setdefault(claims[0], []).append(statement)
    return [sources[n].run(paths) for n, paths in sorted(routed.items())]


def _as_one_statement(
    files: Sequence[Sequence[data.Directive]], ref_key: str
) -> list[data.Directive]:
    """Several files of one account, read as one statement.

    A booking two files carry (a day downloaded twice, an MT940 that overlaps
    the daily camt.053) is drafted once. Within one file two entries may share
    a reference (a hold and its release), so a reference is drafted as often
    as the file that repeats it most. Only the latest closing balance is
    asserted: a balance per day is noise once the last one holds.
    """
    drafted: Counter[str] = Counter()
    txns: list[data.Transaction] = []
    latest: dict[str, data.Balance] = {}
    for entries in files:
        in_file: Counter[str] = Counter()
        for entry in entries:
            if isinstance(entry, data.Balance):
                if entry.account not in latest or entry.date >= latest[entry.account].date:
                    latest[entry.account] = entry
            elif isinstance(entry, data.Transaction):
                ref = entry.meta.get(ref_key)
                if isinstance(ref, str):
                    in_file[ref] += 1
                    if in_file[ref] <= drafted[ref]:
                        continue
                    drafted[ref] += 1
                txns.append(entry)
    return [*sorted(txns, key=lambda t: t.date), *latest.values()]


def _run_account(
    name: str,
    account: str,
    importers: Sequence[CamtImporter | Mt940Importer | YapealImporter],
    statements: Path | Sequence[Path],
    ledger_path: Path,
    out_dir: Path,
    cfg: config.Config,
) -> ImportResult:
    """Draft one account's statements, however many files and formats they come in."""
    paths = [statements] if isinstance(statements, Path) else list(statements)
    chosen: list[tuple[Path, CamtImporter | Mt940Importer | YapealImporter]] = []
    for statement in paths:
        importer = next((i for i in importers if i.identify(str(statement))), None)
        if importer is None:
            raise ValueError(f"{statement} is not a statement for {account}")
        chosen.append((statement, importer))

    existing, problems = ledger.load(ledger_path)
    raw: data.Directives = []  # without ledger dedup, to count reference skips
    deduped: list[data.Directives] = []
    for statement, importer in chosen:
        raw += importer.extract(str(statement), existing=[])
        deduped.append(importer.extract(str(statement), existing=existing))

    result = ImportResult(source=", ".join(str(s) for s in paths), violations=problems)
    result.skipped_ref = _txn_count(raw) - sum(map(_txn_count, deduped))
    extracted = _as_one_statement(deduped, "bank_ref")
    _split(result, extracted, _cash_pool(existing, {account}))
    match_receivables(result, existing, cfg)
    match_payables(result, existing, cfg)
    match_vat(result, existing, cfg)
    _write_staging(result, out_dir, name)
    return result


def run_bank(
    bank: config.BankImport,
    statements: Path | Sequence[Path],
    ledger_path: Path,
    out_dir: Path = DEFAULT_STAGING,
    cfg: config.Config | None = None,
) -> ImportResult:
    """Draft a bank account from camt.053 (one file per day) or MT940 statements."""
    importers = bank_importers(bank)
    return _run_account(
        bank.name, bank.account, importers, statements, ledger_path, out_dir, cfg or config.get()
    )


def run_yapeal(
    statements: Path | Sequence[Path],
    ledger_path: Path,
    out_dir: Path = DEFAULT_STAGING,
    cfg: config.Config | None = None,
) -> ImportResult:
    """Draft the Yapeal account from its CSV statements."""
    cfg = cfg or config.get()
    yapeal = _require(cfg.import_yapeal, "yapeal")
    importers = (yapeal_importer(cfg),)
    return _run_account("yapeal", yapeal.account, importers, statements, ledger_path, out_dir, cfg)


def run_wise(
    statements: list[Path],
    ledger_path: Path,
    out_dir: Path = DEFAULT_STAGING,
    cfg: config.Config | None = None,
) -> ImportResult:
    cfg = cfg or config.get()
    wise = _require(cfg.import_wise, "wise")
    importers = (wise_importer(cfg), wise_camt_importer(cfg))
    chosen: list[tuple[Path, WiseImporter | WiseCamtImporter]] = []
    for statement in statements:
        importer = next((i for i in importers if i.identify(str(statement))), None)
        if importer is None:
            raise ValueError(
                f"{statement} is not a Wise balance statement (the API's JSON or a "
                f"camt.053 file) for {wise.holder} in {sorted(wise.account_map)}"
            )
        chosen.append((statement, importer))

    existing, problems = ledger.load(ledger_path)
    raw: data.Directives = []  # without ledger dedup, to count reference skips
    deduped: data.Directives = []
    for statement, importer in chosen:
        raw += importer.extract(str(statement), existing=[])
        deduped += importer.extract(str(statement), existing=existing)

    result = ImportResult(source=", ".join(str(s) for s in statements), violations=problems)
    result.skipped_ref = _txn_count(raw) - _txn_count(deduped)
    _split(result, merge_conversions(deduped), _cash_pool(existing, set(wise.account_map.values())))
    match_receivables(result, existing, cfg)
    match_payables(result, existing, cfg)
    match_vat(result, existing, cfg)
    _write_staging(result, out_dir, "wise")
    return result


def run_stripe(
    statements: list[Path],
    ledger_path: Path,
    out_dir: Path = DEFAULT_STAGING,
    cfg: config.Config | None = None,
) -> ImportResult:
    cfg = cfg or config.get()
    importer = stripe_importer(cfg)
    stripe = _require(cfg.import_stripe, "stripe", "account_id")
    for statement in statements:
        if not importer.identify(str(statement)):
            raise ValueError(
                f"{statement} is not a Stripe balance-transactions file for "
                f"{stripe.account_id} in {sorted(stripe.account_map)}"
            )

    existing, problems = ledger.load(ledger_path)
    raw: data.Directives = []  # without ledger dedup, to count reference skips
    deduped: data.Directives = []
    for statement in statements:
        raw += importer.extract(str(statement), existing=[])
        deduped += importer.extract(str(statement), existing=existing)

    result = ImportResult(source=", ".join(str(s) for s in statements), violations=problems)
    result.skipped_ref = _txn_count(raw) - _txn_count(deduped)
    _split(result, deduped, _cash_pool(existing, set(stripe.account_map.values())))
    match_receivables(result, existing, cfg)
    match_payables(result, existing, cfg)
    match_vat(result, existing, cfg)
    result.fee_tax_periods = _fee_tax_periods(statements)
    _write_staging(result, out_dir, "stripe")
    return result


def _txn_count(entries: Sequence[data.Directive]) -> int:
    return sum(1 for e in entries if isinstance(e, data.Transaction))


def fetch_wise(
    interval_start: str,
    interval_end: str,
    out_dir: Path = DEFAULT_STAGING,
    cfg: config.Config | None = None,
) -> list[Path]:
    """Download one statement.json per currency balance into ``out_dir``."""
    wise = _require((cfg or config.get()).import_wise, "wise", "holder")
    holder = wise.holder
    if not holder:  # unreachable: _require checked, but narrows the Optional
        raise ValueError("[import.wise] needs 'holder' in quints.toml")
    _load_env()
    token = os.environ.get("QUINTS_WISE_API_TOKEN")
    if not token:
        raise ScaChallenge("QUINTS_WISE_API_TOKEN is not set (.env)")
    pem = None
    key_path = os.environ.get("QUINTS_WISE_PRIVATE_KEY")
    if key_path and Path(key_path).exists():
        pem = Path(key_path).read_bytes()

    client = WiseClient(token, private_key_pem=pem)
    profile = client.profile_id(holder)
    paths: list[Path] = []
    out_dir.mkdir(exist_ok=True)
    for balance in client.balances(profile):
        currency = balance["currency"]
        if not isinstance(currency, str) or currency not in wise.account_map:
            continue
        balance_id = balance["id"]
        if not isinstance(balance_id, int):
            raise ValueError(f"Wise balance for {currency} has a non-integer id: {balance_id!r}")
        statement = client.balance_statement(
            profile,
            balance_id,
            currency,
            f"{interval_start}T00:00:00.000Z",
            f"{interval_end}T23:59:59.999Z",
        )
        path = out_dir / f"wise-{currency.lower()}-{interval_start}-{interval_end}.json"
        ledger.atomic_write(path, json.dumps(statement, indent=1))
        paths.append(path)
    return paths


def fetch_stripe(
    interval_start: str,
    interval_end: str,
    out_dir: Path = DEFAULT_STAGING,
    cfg: config.Config | None = None,
) -> list[Path]:
    """Download balance transactions (+ balance snapshot) into ``out_dir``.

    Saved as one JSON wrapper the importer reads back — auditable and
    replayable offline, same convention as Wise. The balance snapshot (and
    with it the assertion) is only meaningful when the window extends to
    today, so it is included only then.
    """
    import datetime as dt

    stripe = _require((cfg or config.get()).import_stripe, "stripe", "account_id")
    _load_env()
    key = os.environ.get("QUINTS_STRIPE_API_KEY")
    if not key:
        raise StripeError("QUINTS_STRIPE_API_KEY is not set (.env)")

    client = StripeClient(key)
    account = client.account()
    if account.get("id") != stripe.account_id:
        raise StripeError(
            f"this key belongs to {account.get('id')}, expected {stripe.account_id} "
            "([import.stripe] account_id) — wrong Stripe account"
        )

    def _ts(day: str, end: bool) -> int:
        moment = dt.datetime.fromisoformat(day).replace(tzinfo=dt.UTC)
        if end:
            moment += dt.timedelta(days=1)
        return int(moment.timestamp()) - (1 if end else 0)

    wrapper: dict[str, object] = {
        "account": {"id": account.get("id")},
        "data": client.balance_transactions(_ts(interval_start, False), _ts(interval_end, True)),
    }
    today = TodayDate.today()
    if TodayDate.fromisoformat(interval_end) >= today:
        snapshot = client.balance()
        wrapper["balance"] = {
            "as_of": today.isoformat(),
            "available": snapshot.get("available") or [],
            "pending": snapshot.get("pending") or [],
        }

    out_dir.mkdir(exist_ok=True)
    path = out_dir / f"stripe-{interval_start}-{interval_end}.json"
    ledger.atomic_write(path, json.dumps(wrapper, indent=1))
    return [path]


# Invoice numbers go into a filename verbatim (the convention keeps them
# readable); anything that could change the path is replaced.
_FILENAME_SAFE = re.compile(r"[^A-Za-z0-9._-]+")


@dataclass
class InvoiceDoc:
    """One Stripe customer invoice PDF, filed into ``inbox/``."""

    name: str
    path: Path  # under inbox/, or wherever it turned out to be filed already
    number: str
    customer: str
    txn_id: str  # the balance transaction it documents
    matched_by: str  # how the two were paired: "id" or "amount+time"
    skipped: bool  # already in inbox/ or documents/, so not downloaded again


def _stripe_transactions(statements: Sequence[Path]) -> list[dict[str, object]]:
    """Balance transactions out of staged Stripe JSON (wrapper or bare array)."""
    transactions: list[dict[str, object]] = []
    for statement in statements:
        document = json.loads(statement.read_text())
        batch = document if isinstance(document, list) else document.get("data")
        if isinstance(batch, list):
            transactions.extend(t for t in batch if isinstance(t, dict))
    return transactions


def _fee_tax_periods(statements: Sequence[Path]) -> list[str]:
    """Months whose Stripe fee debit carries VAT (``fee_details`` type ``tax``).

    Stripe's own monthly tax invoice is the document for that VAT, and it has
    no API at all — Dashboard only, published by the 10th of the next month. So
    the import can't fetch it; it can only say which months need one pulled by
    hand before the quarterly VAT close.
    """
    import datetime as dt

    periods: set[str] = set()
    for txn in _stripe_transactions(statements):
        if txn.get("type") not in FEE_TYPES:
            continue
        details = txn.get("fee_details")
        if not isinstance(details, list):
            continue
        if not any(isinstance(d, dict) and d.get("type") == "tax" for d in details):
            continue
        created = txn.get("created")
        if isinstance(created, int):
            periods.add(dt.datetime.fromtimestamp(created, tz=dt.UTC).strftime("%Y-%m"))
    return sorted(periods)


def is_complete_pdf(payload: bytes) -> bool:
    """A PDF header up front and its ``%%EOF`` marker at the end.

    Readers look for the marker within the last 1024 bytes (PDF 1.7
    reference, Implementation note 18), so that is where a complete file has it.
    """
    return payload.startswith(b"%PDF-") and b"%%EOF" in payload[-1024:]


def already_filed(root: Path, name: str) -> Path | None:
    """Where ``name`` is already filed as a complete PDF — inbox/ or documents/.

    Documents move from ``inbox/`` to ``documents/`` once booked, so checking
    the inbox alone would re-download every invoice that has been filed. A
    truncated file (an interrupted download) doesn't count: it is fetched again.
    """
    candidates = [root / "inbox" / name]
    documents = root / "documents"
    if documents.is_dir():
        candidates += sorted(documents.rglob(name))
    for path in candidates:
        if path.is_file() and is_complete_pdf(path.read_bytes()):
            return path
    return None


def fetch_stripe_invoices(
    statements: Sequence[Path],
    ledger_path: Path,
    cfg: config.Config | None = None,
) -> list[InvoiceDoc]:
    """File each charge's customer invoice PDF into ``inbox/``.

    The balance transactions come from the statements just imported, so the
    correlation runs against exactly what was booked, and invoices are listed
    only over the window those transactions span. A charge with no invoice is
    normal and silent (payouts, refunds and monthly fee debits have none); a
    charge that could belong to more than one invoice raises
    :class:`StripeError`, because filing a PDF against the wrong entry is worse
    than filing none.

    The key is checked against ``[import.stripe] account_id`` first: a key for
    another account would list another entity's invoices, and those correlate
    against these charges just as well.

    Names follow the ledger convention ``YYYY-MM-DD.payee.narrative.ext`` with
    the invoice number as the narrative — the same shape ``quints invoice``
    files its own PDFs under, so ``quints inbox`` and ``quints match`` read the
    hints. Anything already in ``inbox/`` or ``documents/`` is left alone, so
    re-runs download nothing.
    """

    stripe = _require((cfg or config.get()).import_stripe, "stripe", "account_id")
    transactions = _stripe_transactions(statements)
    created = [
        t.get("created")
        for t in transactions
        if t.get("type") in CHARGE_TYPES and isinstance(t.get("created"), int)
    ]
    if not created:
        return []

    _load_env()
    key = os.environ.get("QUINTS_STRIPE_API_KEY")
    if not key:
        raise StripeError("QUINTS_STRIPE_API_KEY is not set (.env)")
    client = StripeClient(key)
    # The statements were checked against the configured account, but the key
    # in .env is a different object — a key for another account would list
    # another entity's invoices and correlate them against these charges.
    account = client.account()
    if account.get("id") != stripe.account_id:
        raise StripeError(
            f"this key belongs to {account.get('id')}, expected {stripe.account_id} "
            "([import.stripe] account_id) — wrong Stripe account"
        )
    window = [c for c in created if isinstance(c, int)]
    invoices = client.invoices(
        min(window) - CREATED_TOLERANCE_SECONDS,
        max(window) + CREATED_TOLERANCE_SECONDS,
    )

    matches, ambiguities = correlate_invoices(transactions, invoices)
    if ambiguities:
        raise StripeError(
            "cannot tell which invoice documents which charge — nothing filed:\n  "
            + "\n  ".join(ambiguities)
        )

    root = ledger_path.resolve().parent
    docs = [_file_invoice(client, match, root) for match in matches]
    docs.sort(key=lambda d: d.name)  # the name leads with the date, so: chronological
    return docs


def _file_invoice(client: StripeClient, match: InvoiceMatch, root: Path) -> InvoiceDoc:
    """One invoice PDF into ``inbox/`` — unless a complete copy is filed already."""
    import datetime as dt

    date = dt.datetime.fromtimestamp(match.created, tz=dt.UTC).date()
    number = _FILENAME_SAFE.sub("-", match.number)
    name = f"{date.isoformat()}.{slugify(match.customer)}.{number}.pdf"
    filed = already_filed(root, name)
    if filed is not None:
        return InvoiceDoc(name, filed, number, match.customer, match.txn_id, match.matched_by, True)
    payload = client.document(match.pdf_url)
    if not is_complete_pdf(payload):
        raise StripeError(
            f"invoice {match.number}: the download is not a complete PDF "
            f"({len(payload)} bytes) — nothing filed for it; run the import again"
        )
    inbox_dir = root / "inbox"
    inbox_dir.mkdir(exist_ok=True)
    path = inbox_dir / name
    ledger.atomic_write(path, payload)  # may replace a truncated earlier download
    return InvoiceDoc(name, path, number, match.customer, match.txn_id, match.matched_by, False)


def _load_env(path: Path = Path(".env")) -> None:
    """Minimal .env loader (no new dependency); never overrides real env."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip())
