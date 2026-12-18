"""Plugin: a ``#replacement-voucher`` transaction stays what its voucher says.

``quints replacement-voucher`` writes a voucher for a receipt that is gone
and tags the booking. This plugin guarantees the tag never drifts from what
it promises. On a tagged transaction, both are errors:

- a posting to the input VAT account: a voucher the business writes itself is
  not the supplier's invoice, so no input VAT is reclaimed on it (Art. 26
  MWSTG / LTVA / LIVA);
- no ``document:`` link to the voucher, or no ``payment_proof:`` naming what
  evidences the payment.

Enable in main.bean:  plugin "quints.plugins.replacement_voucher"
(optionally with the input VAT account, ``[accounts] input_vat`` of
quints.toml: ``plugin "quints.plugins.replacement_voucher"
"Assets:CH:AG:Tax:InputVAT"``; ``quints init`` emits the one matching the
chosen legal form.)

The amount and yearly-count limits are warnings, which beancount does not
have: ``quints check`` reports those (:func:`quints.replacement_voucher.review`).
"""

from __future__ import annotations

from typing import Any, NamedTuple

from beancount.core import data

from ..config import Config
from ..ledger import has_document
from ..replacement_voucher import PROOF, TAG

__plugins__ = ("validate_replacement_vouchers",)


class VoucherInputVatError(NamedTuple):
    source: data.Meta
    message: str
    entry: data.Transaction


class VoucherUnlinkedError(NamedTuple):
    source: data.Meta
    message: str
    entry: data.Transaction


def validate_replacement_vouchers(
    entries: data.Entries, _options_map: dict[str, Any], input_vat: str | None = None
):
    input_vat = input_vat or Config().input_vat
    errors: list[VoucherInputVatError | VoucherUnlinkedError] = []
    for entry in entries:
        if not isinstance(entry, data.Transaction) or TAG not in (entry.tags or ()):
            continue
        # A sub-account is input VAT too: the chart's 1170 beside 1171.
        if any((p.account + ":").startswith(input_vat + ":") for p in entry.postings):
            errors.append(
                VoucherInputVatError(
                    entry.meta,
                    f"#{TAG} posts to {input_vat} — input VAT cannot be reclaimed on a "
                    "replacement voucher (Art. 26 MWSTG / LTVA / LIVA): book the expense "
                    "gross, without the input VAT leg",
                    entry,
                )
            )
        missing = [
            what
            for what, present in (
                ("a `document:` link to the voucher", has_document(entry)),
                (f"a `{PROOF}:` reference", bool(entry.meta.get(PROOF))),
            )
            if not present
        ]
        if missing:
            errors.append(
                VoucherUnlinkedError(
                    entry.meta,
                    f"#{TAG} has no {' and no '.join(missing)} — "
                    "`quints replacement-voucher` writes both",
                    entry,
                )
            )
    return entries, errors
