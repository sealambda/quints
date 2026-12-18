"""Replacement vouchers (Eigenbeleg): a stand-in for a receipt that is gone.

Every booking needs a voucher (Art. 957a Abs. 2 Ziff. 2 OR). When the receipt
of a small expense is lost, the person who paid attests what was bought, why,
and why there is no receipt. ``quints replacement-voucher`` prints that as one
PDF for one transaction, files it under ``documents/`` and links it from the
booking: tag, ``^RV-<year>-<n>`` link, ``document:`` and ``payment_proof:``.

Such an entry never carries input VAT: a voucher the business writes itself is
not the supplier's invoice (Art. 26 MWSTG). :func:`find` refuses one, and the
loader plugin (:mod:`quints.plugins.replacement_voucher`) keeps it that way.
The two house limits are warnings of ``quints check`` (:func:`review`).
"""

from __future__ import annotations

import json
import re
import shutil
import tempfile
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from datetime import date as Date
from decimal import Decimal
from pathlib import Path

from beancount.core import convert, data
from beancount.core import prices as bc_prices

from . import config, diagnostics, ledger

TAG = "replacement-voucher"
PROOF = "payment_proof"  # metadata: what evidences the payment (a statement and its line)
TEMPLATE = Path(__file__).parent / "replacement_voucher.typ"

# One entry per language a voucher prints in, each with the full key set (a
# test enforces parity). `title`, `notice` and `attestation` are legally
# load-bearing: have a native speaker review a new entry before it ships.
LABELS: dict[str, dict[str, str]] = {
    "de": {
        "title": "EIGENBELEG",
        "notice": "Kein Vorsteuerabzug (Art. 26 MWSTG)",
        "reference": "Buchungsreferenz",
        "created": "Erstellt am",
        "date": "Datum der Ausgabe",
        "merchant": "Zahlungsempfänger",
        "amount": "Betrag brutto",
        "claimant": "Ausgabe getätigt von",
        "purpose": "Verwendungszweck",
        "reason": "Grund für fehlenden Beleg",
        "payment_proof": "Zahlungsnachweis",
        "attestation": "Ich bestätige, dass ich diese Ausgabe für das Unternehmen getätigt "
        "habe, dass die Angaben auf diesem Beleg richtig und vollständig sind und dass der "
        "Originalbeleg nicht vorliegt und nicht wiederbeschafft werden konnte.",
        "unsigned": "Elektronisch erstellt, ohne Unterschrift",
    },
    "fr": {
        "title": "PIÈCE JUSTIFICATIVE INTERNE",
        "notice": "Aucune déduction de l'impôt préalable (art. 26 LTVA)",
        "reference": "Référence comptable",
        "created": "Établie le",
        "date": "Date de la dépense",
        "merchant": "Bénéficiaire du paiement",
        "amount": "Montant brut",
        "claimant": "Dépense effectuée par",
        "purpose": "Motif professionnel",
        "reason": "Raison de l'absence de justificatif",
        "payment_proof": "Preuve de paiement",
        "attestation": "Je confirme avoir effectué cette dépense pour l'entreprise, que les "
        "indications figurant sur cette pièce sont exactes et complètes, et que le "
        "justificatif original fait défaut et n'a pas pu être obtenu à nouveau.",
        "unsigned": "Établie électroniquement, sans signature",
    },
    "it": {
        "title": "GIUSTIFICATIVO PROPRIO",
        "notice": "Nessuna deduzione dell'imposta precedente (art. 26 LIVA)",
        "reference": "Riferimento contabile",
        "created": "Emesso il",
        "date": "Data della spesa",
        "merchant": "Beneficiario del pagamento",
        "amount": "Importo lordo",
        "claimant": "Spesa sostenuta da",
        "purpose": "Scopo commerciale",
        "reason": "Motivo della mancanza del giustificativo",
        "payment_proof": "Prova di pagamento",
        "attestation": "Confermo di aver sostenuto questa spesa per l'azienda, che le "
        "indicazioni riportate su questo giustificativo sono esatte e complete e che il "
        "giustificativo originale non è disponibile e non è stato possibile riottenerlo.",
        "unsigned": "Emesso elettronicamente, senza firma",
    },
}


@dataclass(frozen=True)
class Voucher:
    """One transaction a voucher may be written for, and the number it gets."""

    txn: data.Transaction
    number: str  # RV-<year>-<n>: the ^link, and the reference the PDF prints
    amount: Decimal  # gross, in `currency`
    currency: str
    chf: Decimal  # the same in CHF, which the limit is measured in


def _expenses(txn: data.Transaction) -> list[data.Posting]:
    return [p for p in txn.postings if p.account.split(":", 1)[0] == "Expenses"]


def chf_value(txn: data.Transaction, price_map: bc_prices.PriceMap) -> Decimal:
    """The expense legs in CHF on the transaction's date."""
    return sum(
        (ledger.to_chf(convert.get_weight(p), txn.date, price_map) for p in _expenses(txn)),
        Decimal("0"),
    )


def find(ledger_path: Path, where: str, cfg: config.Config) -> Voucher:
    """The transaction at ``where`` — ``FILE:LINE``, as ``quints check`` prints it
    or as the shell completes it from the working directory.

    Raises :class:`ValueError` for anything a voucher must not be written for.
    """
    name, _, line = where.rpartition(":")
    if not name or not line.isdigit():
        raise ValueError(
            f"{where!r} is not FILE:LINE — name the transaction as `quints check` does, "
            "e.g. books/2026.bean:27"
        )
    # `quints check` prints paths from the repository root, or from the checkout on
    # a CI runner; a person in the books' folder types them from where they are.
    paths = (diagnostics.absolute(name, ledger_path.parent).resolve(), Path(name).resolve())
    entries, _ = ledger.load_entries(ledger_path)
    txns = [e for e in entries if isinstance(e, data.Transaction)]
    txn = next(
        (
            e
            for path in paths
            for e in txns
            if e.meta.get("lineno") == int(line)
            and Path(str(e.meta.get("filename"))).resolve() == path
        ),
        None,
    )
    if txn is None:
        raise ValueError(
            f"no transaction starts at {where} — give the file and the line of its date"
        )
    if TAG in (txn.tags or ()):
        raise ValueError(f"{where} already has a replacement voucher: it is tagged #{TAG}")
    if any(cfg.is_input_vat(p.account) for p in txn.postings):
        raise ValueError(
            f"{where} posts to {cfg.input_vat}: Swiss VAT law does not allow reclaiming "
            "input VAT on a replacement voucher (Art. 26 MWSTG / LTVA / LIVA) — it is not "
            "an invoice from the supplier. Book the expense gross, without the input VAT "
            "leg, then run this again"
        )
    amounts = [p.units for p in _expenses(txn) if p.units is not None]
    currencies = {a.currency for a in amounts}
    amount = sum((a.number or Decimal("0") for a in amounts), Decimal("0"))
    if len(currencies) != 1 or amount <= 0:
        raise ValueError(
            f"{where} is not one expense in one currency — a replacement voucher states "
            "a single gross amount"
        )
    if not (txn.payee or txn.narration):
        raise ValueError(f"{where} names no payee — a replacement voucher states the merchant")
    try:
        chf = chf_value(txn, bc_prices.build_price_map(entries))
    except ledger.RateUnavailable as exc:
        raise ValueError(f"{exc} — run `quints prices sync`") from None
    year = txn.date.year
    taken = [
        int(m[1])
        for e in txns
        for link in e.links or ()
        if (m := re.fullmatch(rf"RV-{year}-(\d+)", link))
    ]
    return Voucher(txn, f"RV-{year}-{max(taken, default=0) + 1}", amount, currencies.pop(), chf)


def render(
    voucher: Voucher,
    out: Path,
    *,
    claimant: str,
    purpose: str,
    reason: str,
    payment_proof: str,
    lang: str,
    on: Date,
    issuer_path: Path,
    cfg: config.Config,
) -> Path:
    """The voucher as a one-page PDF in ``lang``, dated ``on``.

    Same pipeline as the statements: context → ``data.json`` → ``typst.compile``
    (PDF/A-2a + PDF/UA-1), with the issuer's identity and brand when
    ``issuer_path`` exists, else the entity name alone.
    """
    # Imported here: the loader plugin imports this module on every load of the
    # books, and must not pay for Typst and pydantic.
    import typst
    from babel.dates import format_date

    from .invoice.model import Brand, load_issuer, money
    from .invoice.render import brand_context, fonts

    issuer = load_issuer(issuer_path) if issuer_path.exists() else None
    brand = issuer.brand if issuer else Brand()
    labels, locale, txn = LABELS[lang], f"{lang}_CH", voucher.txn
    name = issuer.name if issuer else cfg.entity_name
    work = Path(tempfile.mkdtemp(prefix="quints-voucher-"))
    try:
        logo = None
        if brand.logo and Path(brand.logo).exists():
            logo = "logo" + Path(brand.logo).suffix
            shutil.copy(brand.logo, work / logo)
        ctx = {
            "lang": lang,
            "labels": labels,
            "document": {"title": f"{labels['title']} {voucher.number} · {name}"},
            "issuer": {
                "name": name,
                "address": issuer.address if issuer else [],
                "vat_id": issuer.vat_id if issuer else None,
            },
            "brand": brand_context(brand, logo),
            "voucher": {
                "reference": voucher.number,
                "created": format_date(on, format="medium", locale=locale),
                "date": format_date(txn.date, format="medium", locale=locale),
                "merchant": txn.payee or txn.narration,
                "amount": money(voucher.amount, locale),
                "currency": voucher.currency,
                "claimant": claimant,
                "purpose": purpose,
                "reason": reason,
                "payment_proof": payment_proof,
            },
        }
        (work / "data.json").write_text(json.dumps(ctx, ensure_ascii=False, indent=2))
        shutil.copy(TEMPLATE, work / TEMPLATE.name)
        out.parent.mkdir(parents=True, exist_ok=True)
        font_paths, only_bundled = fonts(brand)
        # Archival like the statements, and dated `on` like the invoice: the
        # same voucher renders to the same bytes (see `invoice.render._compile`).
        typst.compile(
            str(work / TEMPLATE.name),
            output=str(out),
            root=str(work),
            font_paths=[str(p) for p in font_paths],
            ignore_system_fonts=only_bundled,
            pdf_standards=["a-2a", "ua-1"],
            timestamp=int(datetime(on.year, on.month, on.day, tzinfo=UTC).timestamp()),
        )
        return out
    finally:
        shutil.rmtree(work, ignore_errors=True)


def issue(
    ledger_path: Path,
    voucher: Voucher,
    *,
    claimant: str,
    purpose: str,
    reason: str,
    payment_proof: str,
    lang: str,
    on: Date,
    cfg: config.Config,
) -> Path:
    """Render the voucher, file it, and link it from its transaction.

    Filed like every document: ``documents/<Expense/Account>/<date>.<payee>.<number>.pdf``.
    The ledger gets three lines below the transaction's first, the way
    ``quints check --fix`` inserts one.

    shortcut: files under ``documents/`` beside the ledger; read
    ``option "documents"`` if anyone keeps them elsewhere.
    """
    from .invoice.model import slugify

    txn, root = voucher.txn, ledger_path.parent
    slug = slugify(txn.payee or txn.narration or "", "expense")
    name = f"{txn.date}.{slug}.{voucher.number}.pdf"
    folder = root.joinpath("documents", *_expenses(txn)[0].account.split(":"))
    # The number is new to the ledger, so a PDF already at this path is the
    # leftover of a run that failed before the ledger was written.
    out = render(
        voucher,
        folder / name,
        claimant=claimant,
        purpose=purpose,
        reason=reason,
        payment_proof=payment_proof,
        lang=lang,
        on=on,
        issuer_path=root / "invoicing" / "issuer.yaml",
        cfg=cfg,
    )
    path, header = Path(str(txn.meta["filename"])), int(txn.meta["lineno"])
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    below = lines[header]  # a transaction with a posting has a line below its first
    indent = below[: len(below) - len(below.lstrip(" \t"))] or "  "
    added = (
        f"#{TAG} ^{voucher.number}",
        f'document: "{name}"',
        f"{PROOF}: {json.dumps(payment_proof, ensure_ascii=False)}",
    )
    lines.insert(header, "".join(f"{indent}{line}\n" for line in added))
    ledger.atomic_write(path, "".join(lines))
    return out


def review(
    entries: data.Directives, cfg: config.Config, price_map: bc_prices.PriceMap
) -> list[ledger.Violation]:
    """The house limits as warnings, each located at its transaction.

    A voucher above ``voucher_max_amount`` CHF, and a calendar year with more
    than ``voucher_max_per_year`` of them, reported once at the first one over.
    """
    vouchers = [e for e in entries if isinstance(e, data.Transaction) and TAG in (e.tags or ())]
    totals = Counter(e.date.year for e in vouchers)
    seen: Counter[int] = Counter()
    out: list[ledger.Violation] = []
    for e in vouchers:
        try:
            chf = chf_value(e, price_map)
        except ledger.RateUnavailable:
            chf = Decimal("0")  # the audit reports it as rate-missing
        if chf > cfg.voucher_max_amount:
            out.append(
                ledger.violation_at(
                    e,
                    f"replacement voucher of CHF {chf:.2f} is above the limit of CHF "
                    f"{cfg.voucher_max_amount:.2f} — an auditor will ask about it: look "
                    "for a duplicate of the receipt",
                    code="voucher-amount",
                    severity="warning",
                )
            )
        year = e.date.year
        seen[year] += 1
        if seen[year] == cfg.voucher_max_per_year + 1:
            out.append(
                ledger.violation_at(
                    e,
                    f"{totals[year]} replacement vouchers in {year}, above the limit of "
                    f"{cfg.voucher_max_per_year} — receipts go missing too often",
                    code="voucher-count",
                    severity="warning",
                )
            )
    return out
