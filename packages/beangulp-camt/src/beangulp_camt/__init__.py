"""beangulp importers for ISO 20022 bank-to-customer account reports.

That is the ``camt.053`` statement banks deliver, and its two siblings:
``camt.052`` (the account during the day) and ``camt.054`` (notifications).

The package has three layers, each built only on the one before:

- :mod:`beangulp_camt.iso20022` reads the messages as the standard defines
  them, in any version from ``.02`` on. It knows no bank and no beancount.
- :class:`Importer` drafts beancount entries from what the standard holds:

  - Every booked entry (``Ntry``) becomes a transaction draft dated by its
    **booking date**, the date the closing balance counts it on. Pending and
    zero-amount entries are skipped.
  - The bank's entry reference (``AcctSvcrRef``) becomes metadata
    (``camt_ref:`` by default). ``extract()`` skips references already in the
    existing ledger, so re-running an import is safe.
  - A collective booking is split into its transactions when they add up to
    the entry, so each payment can clear its own invoice; otherwise the entry
    is drafted whole.
  - The payee is the counterparty the bank names; the narration is what the
    payer wrote (free text, QR or creditor reference), or the booking text.
  - The closing balance (``CLBD``) becomes a ``balance`` assertion.
  - ``payee_rules``, an iterable of ``(regex, account, flag)``, draft the
    counter leg; anything unmatched keeps the review flag and the cash leg
    only. A rule is matched against the payee, the counterparty's account,
    the narration and the booking text.

- A specialisation is a subclass of :class:`Importer` for a bank or provider
  that does something its own way: :class:`UbsImporter`, :class:`WiseImporter`.
  It overrides the methods :class:`Importer` documents for that, and nothing
  private.
"""

from . import iso20022
from .importer import Importer, Movement
from .ubs import UbsImporter
from .wise import WiseImporter

__all__ = ["Importer", "Movement", "UbsImporter", "WiseImporter", "iso20022"]
