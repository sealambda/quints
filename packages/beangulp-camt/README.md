# beangulp-camt

[beangulp](https://github.com/beancount/beangulp) importers for ISO 20022
bank-to-customer account reports: the **camt.053** statement a bank delivers,
and its siblings camt.052 and camt.054.

- `Importer` reads what the standard defines, so it serves any bank that
  follows it.
- `UbsImporter` and `WiseImporter` add what those two do their own way.
- A bank that needs more gets a subclass of a few lines: see
  [Supporting another bank](#supporting-another-bank).

No dependencies beyond beancount and beangulp.

## What is read

| Message | What it is | Read |
| --- | --- | --- |
| camt.053 | The statement: booked entries and the balances they add up to | By default |
| camt.052 | The account during the day: entries may be pending, balances are optional | With `messages=` |
| camt.054 | A notification: single bookings, or the payments of a collective one. No balances | With `messages=` |

All three carry the same entries, so one importer reads them.

**Versions `.02` to `.14`**, that is every one from 2009 to 2026. The fields
this package reads moved twice, in `.03` and in `.07`, and each is read
wherever its version puts it. Nothing is validated against a schema: a file a
bank fills loosely is still read.

**A wrapped document** is found too: a `Document` inside an application header
or an envelope (as on the Swift network), or several in one file. So is a
national namespace around the same message, as Austrian banks use.

What a guideline adds to the standard, as far as it concerns a reader:

| Guideline | Version | What to know | Tested with |
| --- | --- | --- | --- |
| Switzerland: [Swiss Payment Standards](https://www.six-group.com/dam/download/banking-services/standardization/sps/ig-cash-management-sps-2026-en.pdf) | `.08` only, since November 2026 | One account per file. A collective booking comes with its payments, or as a total whose payments are in a camt.054 | UBS |
| Germany: [DK, Anlage 3](https://www.ebics.de/de/datenformate) | `.08`, the only format since November 2025 | EBICS delivers a ZIP with one file per statement: unzip it first | Not yet |
| Netherlands, Belgium, France, Finland | `.02` in the national guides | A file may hold several accounts in Belgium and France: `iban=` picks one | Not yet |
| CGI-MP (corporate banking worldwide) | `.02` and `.08` | A file may hold several statements | Not yet |
| Italy: CBI | Its own elements around a `.02` statement | Not read. A subclass can override `read()` | Not yet |

"Not yet" means the importer follows the standard those files follow, and
nobody has run a real one through it. A statement from your bank, with names
and numbers replaced, is the most useful thing you can send.

## What the importer does

- Drafts one beancount transaction per booked entry (`Ntry`), dated by its
  **booking date**: the date the bank's closing balance counts it on. Pending
  and zero-amount entries are skipped.
- Stores the bank's reference for the entry (`AcctSvcrRef`) as `camt_ref:`
  metadata. `extract()` skips references already present in the existing
  ledger, so **re-running an import is safe**. Where an entry has no
  reference of its own, that of its one transaction is used.
  `NOTPROVIDED` and `NONREF` are not references. An entry without any is never
  skipped; if it is imported twice, the closing `balance` assertion fails.
- Splits a collective booking into its payments when they add up to the entry.
  Each payment can then clear its own invoice. It is stored under the bank's
  reference for that payment, and under `<reference>/1`, `<reference>/2`, …
  where the payments have none of their own. A collective booking the bank
  does not break down is drafted whole.
- Takes the payee from the counterparty the bank names: the creditor of a
  debit, the debtor of a credit, or the ultimate one where only that is named.
- Takes the narration from what the payer wrote: free text, the QR reference
  or creditor reference (`RF…`), and its additional text. Without any, the
  bank's booking text.
- Emits a `balance` assertion from the closing booked balance (`CLBD`), dated
  the day after (beancount balances are beginning-of-day). The interim
  balance of a page of a long statement is not asserted.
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
from beangulp_camt import Importer, UbsImporter, WiseImporter

importers = [
    UbsImporter("Assets:UBS:Checking", iban="CH93 0076 2011 6238 5295 7"),
    Importer("Assets:Bank:Savings", iban="CH56 0483 5012 3456 7800 9"),
    WiseImporter({"EUR": "Assets:Wise:EUR"}, fees_account="Expenses:BankFees:Wise"),
]

if __name__ == "__main__":
    beangulp.Ingest(importers)()
```

`python import_config.py extract downloads/` then hands each file to the
importer of its account. Give every `Importer` its `iban=` here: without one
it accepts any statement, Wise's too, and beangulp refuses a file that two
importers accept.

Duplicates are found by reference only. beangulp's own comparison of date and
amount is switched off, because it would drop a second payment of the same
amount a day after the first.

### Reports and notifications

```python
Importer("Assets:Bank:Checking", iban="…", messages=("camt.052", "camt.053"))
```

- A booking is recognised across messages by its reference. The Swiss
  guideline and CGI-MP ask a bank to keep it the same in all three. Check
  that yours does before you import two kinds for one account.
- A camt.052 or camt.054 has no closing balance, so nothing asserts that the
  drafts are complete.
- Where the statement gives only the total of a collective booking and a
  camt.054 gives its payments, import one of the two. The total and the
  payments carry different references, so both would be drafted.

## UBS

`UbsImporter` is `Importer` plus one thing: UBS names the merchant of a card
payment only in the booking text (`Debit card payment // card // merchant`),
so its last part becomes the payee where the statement names no party.

It accepts only statements UBS issued: those whose servicer's BIC starts with
`UBSW`.

## Wise

Wise fills the same format its own way:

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

## Supporting another bank

Try `Importer` first: a bank that follows the standard needs nothing more.
Where yours does something its own way, subclass `Importer` and override the
method that decides it. Each receives the standard's own elements, as
[`xml.etree.ElementTree`](https://docs.python.org/3/library/xml.etree.elementtree.html)
elements without a namespace, so a path reads as the bank's documentation
writes it.

| Method | Decides | `Importer` |
| --- | --- | --- |
| `read(filepath)` | Which statements a file holds | Every `Stmt` (`Rpt`, `Ntfctn`) of the camt documents in it |
| `ledger_account(statement)` | Whether a statement is this importer's, and its ledger account | By `iban=` and `currency=` |
| `reference(entry)` | The id a re-import is recognised by | `AcctSvcrRef` |
| `booking_text(entry)` | The bank's description of an entry | `AddtlNtryInf` |
| `payee(transaction, amount, booking_text)` | The payee | The party the statement names |
| `charge(entry, currency)` | The bank's charge inside the amount, posted to `fees_account` | None |
| `movements(statement)` | What is drafted from a statement, as a list of `Movement` | One per booked entry, a collective one split |
| `counter(movement)` | The counter account and flag of a draft | The first of `payee_rules` that matches |

`beangulp_camt.iso20022` has the readers they build on: `text`, `signed`,
`day`, `servicer`, `account_id`, `counterparty`, `counterparty_account`,
`remittance`.

A bank that identifies an entry by `NtryRef` and leaves `AcctSvcrRef` empty:

```python
from beangulp_camt import Importer
from beangulp_camt.iso20022 import servicer, text


class ExampleBankImporter(Importer):
    def ledger_account(self, statement):
        if not servicer(statement).startswith("EXMP"):  # the bank's BIC
            return None
        return super().ledger_account(statement)

    def reference(self, entry):
        return text(entry, "NtryRef")
```

`UbsImporter` and `WiseImporter` are written this way, against these methods
only: `beangulp_camt/ubs.py` is the short one to copy. To add your bank to the
package, send a module like it, a statement with names and numbers replaced,
and a test that reads it.

## Limits

- Dates are the calendar days the bank wrote. A timestamp is not shifted to
  another time zone.
- The exchange details of an entry (`AmtDtls`, `CcyXchg`) and its charges
  (`Chrgs`) are not read, except Wise's fee.
- Bank transaction codes (`BkTxCd`), ISO's or a national one such as the
  German GVC, are not read. A payee rule cannot match on them.
- A ZIP is not opened, and a statement spread over several files is not put
  back together: each file is read on its own.
- Version `.01` (2007) is not read. Its messages are laid out differently.
