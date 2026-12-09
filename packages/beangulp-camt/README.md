# beangulp-camt

[beangulp](https://github.com/beancount/beangulp) importers for ISO 20022
**camt.053** bank statements: the XML statement Swiss banks deliver (Swiss
Payment Standards), and the one Wise exports. Tested against UBS Switzerland
and Wise statements. No dependencies beyond beancount and beangulp.

Any message version is read (`camt.053.001.02` to `.10`): they differ in where
a few fields sit, and each field is read wherever it is. Swiss banks deliver
`.08` since November 2026; Wise exports `.10`.

## What it does

- Drafts one beancount transaction per booked entry (`Ntry`), dated by its
  **booking date**: the date the bank's closing balance counts it on. Pending
  and zero-amount entries are skipped.
- Stores the bank's entry reference (`AcctSvcrRef`) as `camt_ref:` metadata.
  `extract()` skips references already present in the existing ledger, so
  **re-running an import is safe**. An entry without a reference is never
  skipped; if it is imported twice, the closing `balance` assertion fails.
- Splits a collective booking into its transactions, with references
  `<ref>/1`, `<ref>/2`, …, when they add up to the entry. Each payment can then
  clear its own invoice. A collective booking the bank does not break down is
  drafted whole.
- Takes the payee from the counterparty the bank names: the creditor of a
  debit, the debtor of a credit. UBS names the merchant of a card payment
  only in the booking text (`Debit card payment // card // merchant`), so its
  last part is used there.
- Takes the narration from what the payer wrote: free text, the QR reference
  or creditor reference (`RF…`), and its additional text. Without any, the
  bank's booking text.
- Emits a `balance` assertion from the closing booked balance (`CLBD`), dated
  the day after (beancount balances are beginning-of-day).
- Optional `payee_rules` draft the counter leg: an iterable of
  `(regex, account, flag)` matched case-insensitively against the payee, the
  counterparty's account (its IBAN, where it has one), the narration and the
  booking text. Unmatched entries keep the `!` review flag and the cash leg
  only.
- Refuses a file with statements for more than one account unless `iban=`
  picks one, and any XML with a document type declaration.

## Usage

```python
from beangulp_camt import Importer

importer = Importer(
    "Assets:Bank:Checking",
    iban="CH93 0076 2011 6238 5295 7",  # identify() filter, optional; its start is enough
    payee_rules=(
        (r"client ag", "Assets:Receivable", "*"),
        (r"hosting", "Expenses:IT:Hosting", "!"),
    ),
)
entries = importer.extract("statement.xml", existing=ledger_entries)
```

Works standalone (as above) or as a regular importer in a beangulp
`import_config.py`:

```python
import beangulp
from beangulp_camt import Importer, WiseImporter

importers = [
    Importer("Assets:Bank:Checking", iban="CH93 0076 2011 6238 5295 7"),
    Importer("Assets:Bank:Savings", iban="CH56 0483 5012 3456 7800 9"),
    WiseImporter({"EUR": "Assets:Wise:EUR"}, fees_account="Expenses:BankFees:Wise"),
]

if __name__ == "__main__":
    beangulp.Ingest(importers)()
```

`python import_config.py extract downloads/` then hands each file to the
importer of its account. Give every `Importer` its `iban=` here: without one
it accepts any camt.053 file, Wise's too, and beangulp refuses a file that two
importers accept.

Duplicates are found by reference only. beangulp's own comparison of date and
amount is switched off, because it would drop a second payment of the same
amount a day after the first.

## Wise

Wise fills the same format its own way, so it has its own importer:

```python
from beangulp_camt import WiseImporter

importer = WiseImporter(
    {"EUR": "Assets:Wise:EUR", "USD": "Assets:Wise:USD"},  # one account per currency
    fees_account="Expenses:BankFees:Wise",
    holder="Example GmbH",  # identify() filter, optional
)
```

Download the statement in Wise under Statements and reports → Statements, in
the format CAMT.053. Several balances at once come as a ZIP with one file per
currency.

- The entry's id is its bank transaction code (`CARD-…`, `TRANSFER-…`), the id
  the Wise API calls `referenceNumber`. It is stored as `wise_id:`, so it
  deduplicates against a ledger imported with
  [beangulp-wise](https://pypi.org/project/beangulp-wise/).
- A card hold and its release share one id. An id is therefore skipped only
  as often as the ledger already carries it, oldest entry first.
- A fee is posted to `fees_account` inside the transaction it belongs to, in
  both of Wise's layouts: with the fee inside the entry (the default), and
  with "fees shown separately", where it is an entry of its own.
- The payee is read from Wise's English booking text where Wise names no
  party (`Card transaction of … issued by …`, `Received money from …`).
- The payment reference of an outgoing payment is added to the narration. Wise
  cuts it to 35 characters.
- An export that runs to today closes at the coming midnight. That balance is
  not final, so it is not asserted: export up to yesterday to get the
  assertion.
- The two legs of a conversion are marked `conversion: "true"`.
  `beangulp_wise.merge_conversions` joins them when they share an id.

## Limits

- Dates are the calendar days the bank wrote. A timestamp is not shifted to
  another time zone.
- The exchange details of an entry (`AmtDtls`, `CcyXchg`) and its charges
  (`Chrgs`) are not read, except Wise's fee.
- Statements wrapped in a SWIFT envelope (the bank-to-bank flavour) are not
  recognised.
