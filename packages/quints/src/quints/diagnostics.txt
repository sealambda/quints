# Diagnostics: what each problem means

`quints check` gives every problem a code, a severity and, when there is
one, a file and line. This page says what each code means and how to fix
it. The SARIF output links each code here.

!!! abstract "Applies if"
    - **Legal form:** any. Nothing here differs.
    - **VAT status:** any. The `vat-…` codes of `check` appear only for a
      period you were registered for and have not settled yet. The two limit
      codes come from `quints vat liability`, for any year you were
      registered in. Not registered, you see none of them.
    - **VAT method:** effective or Saldosteuersatz. Three codes appear only
      under the Saldosteuersatz: `vat-saldo-input`,
      `vat-output-no-turnover` and `vat-saldo-limit`.
    - **Filing period:** quarter, half-year or year. It decides which VAT
      returns `check` runs: every one not settled yet. `vat-annual-limit`
      appears only for annual filing.

## How to read a diagnostic

```bash
quints check
```

A problem prints as `path:line: message [code]`, a warning as
`path:line: warning: message [code]`, with the path relative to the
repository root. One with no single place in the books prints as
`quints: message [code]`.

- An **error** fails `quints check` (exit 1): a statement or a VAT return
  would be wrong.
- A **warning** is a judgement call. It exits 0, unless you pass `--strict`.

The reports (`quints report …`, `quints vat report`) list the same problems
under their figures, and in `--json` under `violations`, each with its
`code`, `severity`, `file` and `line`.

`check` runs the VAT returns of the periods not settled yet. A settled
period is corrected by a counter-entry in a later one, so its problems no
longer fail `check`. `quints vat report` for that period still lists them.

```bash
quints explain vat-mismatch
quints check --review
quints check --fix
```

- `quints explain <code>` prints a code's entry from this page, from the
  installed package: no network. Without a code it lists them all.
- `--review` adds three warnings about what is still to do:
  [`flag-pending`](#flag-pending), [`document-missing`](#document-missing)
  and [`balance-stale`](#balance-stale). Books mid-year always have some, so
  the plain check leaves them out.
- `--fix` applies the fixes that need no judgement, then checks again. Today
  that is one: [`invoice-unhashed`](#invoice-unhashed). In `--json`, a
  problem that has a fix carries it under `fix`.
- `--base-ref <REF>` reports only the problems the books at that git revision
  don't have: what your change brought. See
  [Check the books as you edit](../guides/editing.md).

## ledger

Error. Beancount rejected an entry, and none of the `ledger-…` codes below
names why: a transaction that doesn't balance, a posting to an account that
was never opened, a currency the account doesn't allow. What beancount
rejects is left out of every figure. Fix the entry at the line given. The
text output shows the entry under the message.

## ledger-syntax

Error. A line is not beancount: a mistyped date, an amount without a
currency, a missing quote. Beancount skips the whole entry, so it is left
out of every figure. Fix the line given.

## ledger-load

Error. A file could not be read: an `include` that matches no file, a
plugin that doesn't import. Every entry of that file is missing from every
figure. Fix the path in `main.bean`.

## ledger-balance

Error. A `balance` assertion fails: the account doesn't hold what the bank
statement says on that date. An entry is missing, booked twice, or has the
wrong amount. The message gives both figures. Fix the entries before the
assertion's date, not the assertion.

## ledger-duplicate

Error. The same entry is booked twice: same date, payee, narration and
postings. A statement was imported twice, or a draft pasted twice. Delete
one. Two real payments that look alike need something that tells them
apart: the bank's reference in the narration, or a `^link`. Only books that
load `plugin "beancount.plugins.noduplicates"` get this check: `quints init`
adds the line, older books add it to `main.bean`.

## kmu-missing

Error. An account of the entity is opened without a `kmu:` code, or with one
that isn't four digits. The statements group accounts by that code. Add it
to the `open` directive, e.g. `kmu: "6570"`.

## rate-missing

Error. An amount in a foreign currency has no CHF rate on its date, so it is
left out of the statements or the VAT return. Run `quints prices sync`, or
book the amount with its rate (`@` or `@@`). Only accounts of the entity
need a rate: those that contain `entity_marker` in `quints.toml`.

## kmu-unmapped

Error. The account's `kmu:` code lands in no row of the statement that holds
it: Income and Expenses in the Erfolgsrechnung, the other accounts in the
Bilanz. Its amounts are left out. Use a code of the KMU Kontenrahmen that
the statement has a row for, on the `open` directive the diagnostic points
at.

## statements-mismatch

Error. The Bilanz result differs from the Erfolgsrechnung result plus the
unrealised FX. Double entry makes them equal for every account both
statements see, so one statement misses something: usually a
`kmu-unmapped` or `rate-missing` reported next to it. Fix those first.
`check` compares the two statements from 1 January to the latest
transaction.

## vat-leg-currency

Warning. A VAT leg (output VAT, input VAT or Bezugsteuer) is booked in a
foreign currency. The return counts it at its CHF value, but a foreign
balance left on a VAT account never clears with the settlement. Book VAT
legs in CHF: `quints vat convert` gives the amount.

## vat-token-unknown

Error. A `mwst:` tag holds a word quints doesn't know, so the posting may
land under the wrong Ziffer. Use one of the tags in
[How quints fills the VAT return](vat-rules.md).

## vat-saldo-input

Error. Input VAT is booked under the Saldosteuersatz method. The flat rate
already compensates the input VAT, and the form has no input VAT block.
Book purchases gross, without an input VAT leg.

## vat-input-credit

Error. Input VAT is credited without a credit note on the same
transaction. Tag it `mwst: "vorsteuerkorrektur"` (Ziffer 415) or
`mwst: "vorsteuerkuerzung"` (Ziffer 420). Input VAT booked before the
liability began is reversed on the day it starts.

## vat-input-account

Warning. The books keep input VAT on the two accounts of the KMU chart, and
this leg is on the wrong one. KMU 1170 holds the input VAT of purchases on
Kontenklasse 4 (Ziffer 400). KMU 1171 holds the rest: investments and other
operating expenses (Ziffer 405). The return is right either way, because
the purchase decides the Ziffer. Post the leg to the other account:
[How quints fills the VAT return](vat-rules.md#input-vat-400-vs-405).

## vat-turnover-untagged

Error. Income outside codes 3000–3899 carries no `mwst:` tag. It may be
Entgelt (exempt rent, a side business) or not (damages, a released
provision), and Ziffer 200 must count every Entgelt. Tag it `exempt`,
`taxable`, `donation`, `subvention` or `not_entgelt`.

## vat-output-no-turnover

Error. Under the Saldosteuersatz method, output VAT is booked without
turnover on the same transaction. The form taxes the gross Entgelt, so book
the sale to an income account.

## vat-mismatch

Error. The output VAT a sale posts differs from its net × the rate by more
than a few Rappen. Common causes: the old rate applied by habit, a missing
VAT leg, VAT on an exempt supply. Fix the booking; the message names the
rate quints expected.

## vat-turnover-total

Error. Ziffer 299 differs from the total of the turnover rows: turnover
landed in no row of the return. Look for income on an account the VAT
markers in `quints.toml` don't classify.

## vat-saldo-limit

Warning, from `quints vat liability`. A year under the Saldosteuersatz
method passed one of its limits: CHF 5'024'000 turnover or CHF 108'000 tax
at the granted rates (Art. 37 Abs. 1 MWSTG). The turnover is Ziffer 299
plus the exports of Ziffer 220, including VAT. Ask the ESTV or your
Treuhänder whether you can keep the method. The sources are in
[Register, switch method, deregister](../guides/vat-registration.md#3-choose-the-method).

## vat-annual-limit

Warning, from `quints vat liability`. A year filed annually passed
CHF 5'005'000 turnover (Ziffer 299 plus 220), the limit for annual filing
(Art. 35 Abs. 1bis Bst. b MWSTG). Ask the ESTV or your Treuhänder whether
you can keep filing once a year.

## due-unreadable

Warning. A `due:` on a bill or a VAT settlement isn't a date, so it is
listed without one. Write `due: YYYY-MM-DD`.

## receivable-untracked

Warning. The receivables account holds an amount with no invoice id: an
opening balance or a payment without `invoice:` or a `^link`. The open list
then disagrees with the account balance. Link the posting to its invoice.

## invoice-hash

Error. A filed invoice PDF no longer matches the `sha256:` booked with it:
someone changed an issued invoice. Restore the file from git, or reissue it
(`quints invoice --reissue`) and book the new hash.

## invoice-duplicate

Error. Two transactions book the same invoice number. Each issued invoice
has one number, booked once.

## invoice-order

Error. An invoice is dated before the invoice preceding it in its series.
Check the number or the date.

## invoice-unfiled

Warning. A booking carries the hash of an invoice PDF that is not under
`documents/`. File the PDF there.

## invoice-unhashed

Warning. A booking names its invoice PDF without a `sha256:`. Run
`quints check --fix`: it books the hash of the PDF filed under `documents/`.
If the PDF isn't filed yet, `quints invoice` on the invoice file renders it
and prints the line to add.

## invoice-gap

Warning. Numbers are missing between two invoices of a series. Swiss law
doesn't ask for gapless numbers, but an auditor asks about the gap. If the
gaps belong to a numbering scheme you have left, set `gap_check_from` in
[`[invoice]`](configuration.md#invoice) to the day the new series starts.

## voucher-input-vat

Error. A `#replacement-voucher` transaction posts to the input VAT account.
No input VAT is reclaimed on a replacement voucher (Art. 26 MWSTG / LTVA /
LIVA): you wrote it yourself, it is not the supplier's invoice. Remove the
input VAT leg and book the full amount to the expense. See
[Document an expense with a lost receipt](../guides/replacement-voucher.md).
Only books that load `plugin "quints.plugins.replacement_voucher"` get this
check and the next one: `quints init` adds the line, older books add it to
`main.bean`.

## voucher-unlinked

Error. A `#replacement-voucher` transaction has no `document:` link to its
voucher, or no `payment_proof:` naming what evidences the payment.
`quints replacement-voucher` writes both. If the lines were deleted, restore
them from git.

## voucher-amount

Warning. A replacement voucher is above `max_amount` of
[`[replacement_voucher]`](configuration.md#replacement_voucher): CHF 20
unless you changed it, measured on the expense's CHF value. An auditor asks
about a large expense with no receipt. Look for a duplicate of the receipt.
If there is none, the warning stays: it is a house limit, not law.

## voucher-count

Warning. A calendar year has more replacement vouchers than `max_per_year`
of [`[replacement_voucher]`](configuration.md#replacement_voucher): 10
unless you changed it. The diagnostic points at the first one over the
limit. Receipts go missing too often: fix how they are collected.

## flag-pending

Warning, with `--review` only. A transaction is still flagged `!`: an
importer draft or an allocation nobody confirmed. Complete it, then flag it
`*`. `quints close check` fails the year while one is left.

## document-missing

Warning, with `--review` only. An income or expense transaction of the
current year links no document: no `document:` on the transaction or on a
posting. File the receipt or the invoice under `documents/` and link it. The
entries quints prints itself (VAT settlements, FX revaluation, depreciation,
rounding) need none. Earlier years are `quints close check`'s to list.

## balance-stale

Warning, with `--review` only. A bank account has postings more than 92 days
after its last `balance` assertion, so a quarter of statements is booked
with nothing checked against the bank. Add an assertion from the latest
statement: `2026-10-01 balance <account> <amount> CHF`. It holds at the
start of its date. The diagnostic points at the account's `open` directive.

## What quints doesn't do here

- **No fix that needs judgement.** `--fix` never changes an amount, an
  account or a tag. A wrong VAT leg (`vat-mismatch`) has two honest fixes,
  the VAT or the net, and quints can't tell which: you decide.
- **No inline suppression.** A problem in an open period can't be marked as
  accepted: fix it, or settle the period if the return is filed. A settled
  period's problems no longer fail `check`.
- **No severity overrides.** The severity of each code is fixed. `--strict`
  is the one switch: warnings fail too.
