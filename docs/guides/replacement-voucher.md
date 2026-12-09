# Document an expense with a lost receipt

A small expense whose receipt is gone still needs a voucher.[^belege] The
person who paid attests it on a replacement voucher (Eigenbeleg), and
`quints replacement-voucher` prints, files and links that voucher.

!!! abstract "Applies if"
    - **Legal form:** Einzelfirma, GmbH or AG. Same steps for all three.
    - **VAT status and method:** any. The expense is booked gross in every
      case. Under the effective method that gives up the input VAT of this
      one expense. Not registered, or under the Saldosteuersatz, you book
      gross anyway.
    - **Period:** any. A voucher covers one transaction, never several.
    - **The expense:** small, paid and booked. A supplier who can send the
      invoice again is not a case for this page: ask for the duplicate.

## 1. Look for the receipt first

A replacement voucher is the last resort: you write it yourself, so it
proves less than the supplier's receipt. Ask the merchant for a duplicate,
search the mailbox, check the card provider's portal.

If an AI agent keeps the books, this step is yours. The scaffolded
`AGENTS.md` and the `book-expense` skill tell the agent to report the gap
and stop: it never runs the command below on its own, and never makes up
the answers.

## 2. Book the expense gross

```beancount
2026-08-12 * "Kiosk Müller" "Coffee with a client"
  Expenses:CH:GmbH:Travel           12.50 CHF
  Assets:CH:GmbH:Current:UBS:CHF   -12.50 CHF
```

No input VAT leg, whatever the method. A voucher you write yourself is not
the supplier's invoice,[^invoice] so quints refuses to write one for a
transaction that posts to `input_vat` of
[`[accounts]`](../reference/configuration.md#accounts). Remove the leg and
book the full amount to the expense.

## 3. Find the entry

```bash
quints check --review
```

The entry is listed as [`document-missing`](../reference/diagnostics.md#document-missing),
with the file and line it starts at: `books/2026.bean:41`. That is how you
name it in the next step. A path from the folder you are in works too.

## 4. Write the voucher

```bash
quints replacement-voucher books/2026.bean:<line> \
  --claimant "Ada Muster" \
  --purpose "Coffee with the CFO of Acme AG, Q3 review, Zürich HB" \
  --reason "Vending kiosk, no receipt printed" \
  --payment-proof "Company card statement 2026-08, line 14" \
  --lang de
```

| Flag | What the claimant states |
|---|---|
| `--claimant` | who incurred the expense |
| `--purpose` | what was bought and why: the trip, the client, the event |
| `--reason` | why there is no receipt |
| `--payment-proof` | what evidences the payment: a reference or a path, e.g. the card statement and its line |

A flag you leave out is asked for at the terminal. Without a terminal, the
command fails and writes nothing.

- `--lang` is `de`, `fr` or `it`. The default is `language` of
  [`[report]`](../reference/configuration.md#report) when it is one of the
  three, else `de`. There is no English voucher.
- `--date` dates the voucher. The default is today.
- Above CHF 20, the command warns and asks before it writes. Without a
  terminal, pass `--confirm-over-limit`.

The PDF is one page, PDF/A-2a, in one language: the title, the notice that
no input VAT is deducted, your company, the voucher's date and reference,
the expense's date, payee and gross amount, the three statements, and a
line for the claimant to sign. It is filed with the other documents of the
expense account:
`documents/Expenses/CH/GmbH/Travel/2026-08-12.kiosk-m-ller.RV-2026-1.pdf`.

The transaction gets three lines:

```beancount
2026-08-12 * "Kiosk Müller" "Coffee with a client"
  #replacement-voucher ^RV-2026-1
  document: "2026-08-12.kiosk-m-ller.RV-2026-1.pdf"
  payment_proof: "Company card statement 2026-08, line 14"
  Expenses:CH:GmbH:Travel           12.50 CHF
  Assets:CH:GmbH:Current:UBS:CHF   -12.50 CHF
```

`RV-2026-1` is the voucher's number: the next free one of the expense's
year, printed on the PDF as its reference.

## 5. Sign it, then check

The claimant signs the voucher: on paper, scanned back over the filed file,
or electronically. The law prescribes no form for it:[^form] the signature
is your evidence of who attests. Only a qualified electronic signature
equals a handwritten one.[^qes] A signed git commit does not replace it: it
shows which key committed the file, not that the claimant read and confirmed
it.

Keep the voucher for ten years after the end of the fiscal year, like every
voucher.[^keep] The file is enough: you need not keep the paper.[^carrier]
What the archive must show for that is in
[Keep the books for ten years](year-end.md#keep-the-books-for-ten-years).

```bash
quints check
```

`check` holds every `#replacement-voucher` transaction to four rules:

| Code | Severity | Rule |
|---|---|---|
| [`voucher-input-vat`](../reference/diagnostics.md#voucher-input-vat) | error | no posting to the input VAT account |
| [`voucher-unlinked`](../reference/diagnostics.md#voucher-unlinked) | error | a `document:` link and a `payment_proof:` |
| [`voucher-amount`](../reference/diagnostics.md#voucher-amount) | warning | at most CHF 20 gross, or its CHF value |
| [`voucher-count`](../reference/diagnostics.md#voucher-count) | warning | at most 10 vouchers in a calendar year |

The two limits are house rules, not law. Change them under
[`[replacement_voucher]`](../reference/configuration.md#replacement_voucher).

The two errors come from a beancount plugin, so `bean-check` and Fava report
them too. `quints init` adds it to `main.bean`. Older books add the line,
with their own `input_vat` account:

```beancount
plugin "quints.plugins.replacement_voucher" "Assets:CH:GmbH:Tax:InputVAT"
```

```bash
quints explain voucher-input-vat
```

## What quints doesn't do here

- **No input VAT on other evidence.** The law does not tie the proof of
  input tax to one kind of document.[^evidence] quints does not weigh
  evidence: it refuses input VAT on every replacement voucher. To claim it
  on what you do have, book the expense without the tag and ask your
  Treuhänder.
- **No bundling.** One voucher, one transaction. Several lost receipts are
  several vouchers.
- **No English voucher.** The PDF is in German, French or Italian.
- **No signature, no hash.** quints prints the line to sign on. It does not
  record that the PDF was signed, and does not hash it: the signed scan
  replaces the file.
- **No foreign-currency total in CHF.** The PDF states the amount in the
  currency of the expense. Only the limit is measured in CHF, at the rate in
  `prices.bean`.
- **No fiscal year other than the calendar year.** The yearly count and the
  voucher numbers follow the calendar year of the transaction.
- **No judgement on the deduction.** Whether the tax office accepts the
  expense is not something a voucher settles.

[^belege]: Art. 957a Abs. 2 Ziff. 2 OR: "der Belegnachweis für die einzelnen Buchungsvorgänge". Abs. 3 counts as a voucher every written record needed to follow the transaction behind a booking. [SR 220, fedlex](https://www.fedlex.admin.ch/eli/cc/27/317_321_377/de#art_957_a).
[^invoice]: Art. 26 Abs. 2 MWSTG lists what an invoice states, the supplier's name and VAT number among it. Art. 28 Abs. 1 Bst. a MWSTG lets a taxable person deduct the domestic tax invoiced to it. [SR 641.20, fedlex](https://www.fedlex.admin.ch/eli/cc/2009/615/de#art_26). French: LTVA, Italian: LIVA. quints encodes the refusal in `quints.replacement_voucher.find` and in the plugin `quints.plugins.replacement_voucher`.
[^form]: Art. 957a Abs. 3 OR counts records "auf Papier oder in elektronischer oder vergleichbarer Form" as vouchers. Art. 958f Abs. 2 OR asks for a signature on two documents only, the annual report and the audit report. [fedlex](https://www.fedlex.admin.ch/eli/cc/27/317_321_377/de#art_958_f).
[^qes]: Art. 14 Abs. 2bis OR: "Der eigenhändigen Unterschrift gleichgestellt ist die mit einem qualifizierten Zeitstempel verbundene qualifizierte elektronische Signatur". [fedlex](https://www.fedlex.admin.ch/eli/cc/27/317_321_377/de#art_14).
[^keep]: Art. 958f Abs. 1 OR: "Die Geschäftsbücher und die Buchungsbelege … sind während zehn Jahren aufzubewahren. Die Aufbewahrungsfrist beginnt mit dem Ablauf des Geschäftsjahres." [fedlex](https://www.fedlex.admin.ch/eli/cc/27/317_321_377/de#art_958_f).
[^carrier]: Art. 958f Abs. 3 OR: "Die Geschäftsbücher und die Buchungsbelege können auf Papier, elektronisch oder in vergleichbarer Weise aufbewahrt werden", as long as they match the underlying facts and can be made readable at any time. For VAT, Art. 122 MWSTV refers to the same rules. [fedlex](https://www.fedlex.admin.ch/eli/cc/2009/828/de#art_122).
[^evidence]: Art. 81 Abs. 3 MWSTG: free assessment of evidence. [fedlex](https://www.fedlex.admin.ch/eli/cc/2009/615/de#art_81).
