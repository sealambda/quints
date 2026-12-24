# quints.toml

Everything entity-specific lives in `quints.toml`, next to `main.bean`.
`quints init` writes it fully populated. VAT *rates* are not in it: they are
law and ship date-ranged in code.

quints takes the first of: `--config <path>`; the `quints.toml` beside the
ledger you pass with `-f`, or in the nearest directory above it;
`./quints.toml`; the built-in defaults. So
`quints vat report -f ~/books/main.bean` uses `~/books/quints.toml` from
anywhere.

An unknown section or key, or a value of the wrong kind, stops the command
and names the problem, with the closest known key. A typo never falls back
to a default:

```text
quints.toml:
  [entity] vat_methd is not a quints.toml key — did you mean vat_method?
  [entity] vat_registered = 'no' must be true or false
```

`quints init` writes this first line. Taplo (Even Better TOML) then checks
every key in the editor; add it to a `quints.toml` written earlier. See
[Check the books as you edit](../guides/editing.md).

```toml
#:schema https://sealambda.github.io/quints/schema/quints.schema.json
```

## `[entity]`

```toml
[entity]
name = "Jane Doe"
legal_form = "einzelfirma"          # gmbh | ag | einzelfirma
vat_method = "effective"            # effective | saldo (Saldosteuersatz)
vat_registered_since = 2026-01-01   # the first day of VAT liability
operating_currency = "CHF"
```

The VAT keys describe the entity's registration:

| Key | Meaning | Default |
|---|---|---|
| `vat_registered` | `false` for a business that is not registered (below the threshold): no return, no VAT on invoices | `true` |
| `vat_registered_since` | the first day of liability. Reports clamp to it; invoices dated before it carry no VAT | none: liable for as far back as the books go |
| `vat_registered_until` | the last day of liability, after deregistering | none: still registered |
| `vat_method` | the method the registration **started** with. A later switch is a `[[vat.change]]` | `effective` |

The steps and the law behind each key:
[Register, switch method, deregister](../guides/vat-registration.md).

## `[ledger]`

```toml
[ledger]
main = "main.bean"
prices = "prices.bean"
```

## `[accounts]`

Account names mirror `accounts.bean`: change them in both files together.

```toml
[accounts]
entity_marker = ":CH:Einzelfirma:"  # scopes KMU statements and the plugin
input_vat = "Assets:CH:Einzelfirma:Tax:InputVAT"  # and every sub-account of it
output_vat = "Liabilities:CH:Einzelfirma:Tax:OutputVAT"
bezugsteuer = "Liabilities:CH:Einzelfirma:Tax:Bezugsteuer"
payable_vat = "Liabilities:CH:Einzelfirma:Tax:PayableVAT"
receivable = "Assets:CH:Einzelfirma:Receivable:Trade"
payable = "Liabilities:CH:Einzelfirma:Payable:Trade"
income_prefix = "Income:CH:Einzelfirma"
export_marker = ":Export"             # Ziffer 221 (Ort der Leistung im Ausland)
export_goods_marker = ":ExportGoods"  # Ziffer 220 (Exporte, Art. 23)
exempt_marker = ":Exempt"             # Ziffer 230 (ausgenommen, Art. 21)
optioned_marker = ":Optioned"         # Ziffer 205 (Option nach Art. 22)
reduced_marker = ":Reduced"           # 2.6 % rate class → Ziffer 313
lodging_marker = ":Lodging"           # 3.8 % Beherbergung → Ziffer 343
income_domestic = "Income:CH:Einzelfirma:Consulting:External:Domestic"
income_export = "Income:CH:Einzelfirma:Consulting:External:Export"
advances_domestic = "Liabilities:CH:Einzelfirma:Advances:Domestic"  # pro forma payments
advances_export = "Liabilities:CH:Einzelfirma:Advances:Export"
disbursements = "Assets:CH:Einzelfirma:Receivable:Disbursements"  # outlays in a customer's name
fx_gain = "Income:CH:Einzelfirma:FX:CurrencyGain"
fx_loss = "Expenses:CH:Einzelfirma:FX:CurrencyLoss"
rounding_income = "Income:CH:Einzelfirma:Rounding"
```

The markers match substrings of the account name, most specific first, and
route income to a Form-310 Ziffer or an Art. 25 rate class. Unmarked income
under `income_prefix` is domestic turnover at the standard rate. Set a
marker to `""` to disable it. A `mwst:` tag on a transaction or posting
overrides the markers, and the account's `kmu:` code supplies the rest
(Erlösminderungen → Ziffer 235, the 400/405 split). See
[How quints fills the VAT return](vat-rules.md).

## `[vat]`

The effective method with quarterly filing needs no `[vat]` section.
Anything else goes here: the filing period, the granted Saldosteuersätze,
and every later change.

```toml
[vat]
period = "half-year"    # quarter | half-year | year
accounting_basis = "agreed"  # the only basis quints computes on; optional

# The Saldosteuersätze the ESTV granted you. The first entry without a
# marker is the default; `marker` sends an income sub-account to another
# rate, and `mwst: "sss=1.3"` pins a single booking.
[[vat.saldo]]
rate = 6.2
activity = "12345"      # the portal's code for it; `quints vat export` needs it

[[vat.saldo]]
rate = 1.3
marker = ":Handel"
activity = "12346"
```

`period` sets the period grid `quints close check` expects. The effective
method files quarterly and the Saldosteuersatz half-yearly; either may file
annually on request.[^periods] A `rate` the ESTV can't grant is rejected at
load: the permitted list is law,[^sss-rates] so it ships in quints, dated.
An optional `label` renames a rate for the `mwst: "sss=<label>"` tag; the
default is the rate in per cent (`6.2`).

`accounting_basis` can only be `agreed`: quints computes on agreed
Entgelte by transaction date. Set it to `received` and quints refuses to
load, rather than file returns on the wrong basis. Collected-revenue
accounting (vereinnahmte Entgelte) is not supported.

### `[[vat.change]]`

A later change of method, filing period or granted rates, dated:

```toml
[[vat.change]]
from = 2027-01-01          # always a 1 January — the start of a tax period
method = "saldo"           # optional: effective | saldo
period = "half-year"       # optional: quarter | half-year | year
saldo = [{ rate = 6.2 }]   # optional: the rates granted from that date
```

- **Order:** list entries oldest first.
- **Inheritance:** each entry keeps what it doesn't name from the phase
  before it.
- **A change of method** resets `period` to that method's default and drops
  the previous rates.
- **Validation:** `quints.toml` fails to load when `from` isn't a 1 January,
  when an entry is out of order, when it names no change, or when a switch
  comes before the minimum stay (three years on the effective method, one
  tax period on the Saldosteuersatz).[^switch] The error names the earliest
  legal date.

With `vat_method = "saldo"`, `[accounts]` also carries the two accounts only
that method books to:

```toml
[accounts]
saldo_difference = "Income:CH:Einzelfirma:VAT:SaldoDifference"
bezugsteuer_expense = "Expenses:CH:Einzelfirma:Tax:Bezugsteuer"
```

The first takes the gap between the VAT your invoices collected and the SSS
you owe. The second takes the reverse charge, which the SSS does not pay
back. Both are kept out of the return by name, so a hand-written settlement
can't file them wrongly. See [File your VAT return](../guides/vat.md).

## `[invoice]`

```toml
[invoice]
gap_check_from = 2027-01-01    # check number gaps only from this issue date
credit = true                  # "Made with quints" line under the body
address_window = "right"       # the envelope window's side: right | left
address_top = 57               # mm from the sheet's top edge to the address, 45 to 75
```

`credit`, `address_window` and `address_top` show their defaults. The window
keys are explained in
[Post it in a window envelope](../guides/invoicing.md#post-it-in-a-window-envelope).

With `gap_check_from` unset, every series is checked for gaps from its first
invoice. Set it when you change numbering schemes, so the gaps of the series
you left stop warning. See
[Change the numbering scheme](../guides/invoicing.md#change-the-numbering-scheme).

## `[payables]`

```toml
[payables]
default_terms_days = 30    # due date for a bill that carries no `due:`
```

`quints payables` ages open supplier bills against their due date: the `due:`
metadata on the bill transaction, or its date plus these terms.

## `[prices]`

```toml
[prices]
source = "ecbrates"             # beanprice source module (default: beanprice_bazg)
currencies = ["EUR"]            # priced against operating_currency (default: USD, EUR)
tickers = { EUR = "EUR-CHF" }   # only where the source's ticker differs
```

`quints prices sync` reads the `price:` metadata in `commodities.bean`. This
section only matters for a ledger that declares none: see
[FX rates](../guides/fx.md).

## `[report]`

```toml
[report]
language = "en"    # or "de", "fr", "it"; --lang overrides per command
```

## `[brand]`

The look of every PDF quints prints: invoices, payment reminders,
statements and replacement vouchers.

```toml
[brand]
logo = "brand/wordmark.svg"    # SVG, PNG or JPEG; without it, your name is set in type
logo_height = 9                # mm
accent = "#9b131c"
```

| Key | Meaning | Default |
|---|---|---|
| `accent` | the one saturated colour: a single line or bar on each page, never text | `#9b131c` |
| `ink` | text | `#1a1514` |
| `subtle` | labels and secondary text | `#4c433f` |
| `rule` | hairlines | `#d2c8c1` |
| `panel` | the fill behind bounded blocks | `#f1ece8` |
| `font` | text, and the title unless you set `font_display` | `Bricolage Grotesque` |
| `font_display` | the title, and your name when there is no logo | the same as `font` |
| `font_display_weight` | `regular`, `medium`, `semibold` or `bold` | `bold` |
| `font_display_stretch` | the title's width in per cent, for a family with a wide cut (`125`) | `100` |
| `font_mono` | every figure, IBAN and reference | `Geist Mono` |
| `font_dir` | a folder with your own font files | none |
| `logo` | an image file | none |
| `logo_height` | mm | `12` |

- **Paths:** `logo` and `font_dir` are relative to the directory of
  `quints.toml`, wherever you run quints from.
- **Colours:** `#rgb`, `#rgba`, `#rrggbb` or `#rrggbbaa`.
- **Fonts:** the default families ship with quints, so a document renders
  identically on every machine. For your own, put the files in a folder and
  set `font_dir`: that also keeps machine-installed fonts off, so the font on
  one machine cannot change the document on another. Without `font_dir`, a
  family quints doesn't ship has to be installed on the machine.
- **`font_mono`** keeps amount columns aligned on the digit. Any monospace
  works, or a face with tabular figures. It does not follow `font`.
- **Errors:** a missing `logo`, a missing `font_dir` and a family that is not
  available each stop the document, and the message names the key. They are
  checked when a PDF renders, so every other command keeps working.

The Swiss QR-bill payment part keeps its own typography: the standard
prescribes it.

## `[close]`

```toml
[close]
depreciation_account = "Expenses:CH:Einzelfirma:Depreciation"   # KMU 6800
method = "direct"                   # or "indirect": credit a Wertberichtigung (15x9)
prorata = "full"                    # or "months" in the year of acquisition
receivable_review_days = 90         # open longer at year end → Delkredere review
```

Defaults for the year-end close. Per-asset rates and methods live on the
fixed-asset `open` directives: see [Close the year](../guides/year-end.md).

## `[replacement_voucher]`

```toml
[replacement_voucher]
max_amount = 20      # CHF, gross, per voucher
max_per_year = 10    # vouchers per calendar year
```

House limits for vouchers that stand in for a lost receipt. Above either,
`quints check` warns, and `quints replacement-voucher` asks before it writes
one above `max_amount`. Neither is law: see
[Document an expense with a lost receipt](../guides/replacement-voucher.md).

## `[import.*]`

One section per account or service. `quints import <statement>` offers each
file to all of them, and the one whose account the file names takes it. Rules
are `[payee regex, counter account, flag]` triples: `*` books the draft as
complete, `!` leaves it flagged for your VAT decision and a linked document.

```toml
[import.bank.ubs]                   # one per bank account; the name is yours
account = "Assets:CH:Einzelfirma:Current:UBS:CHF"
iban = "CH9300762011623852957"      # claims its statements (camt.053 and MT940)
rules = [
    ['\backme\b', "Assets:CH:Einzelfirma:Receivable:Trade", "*"],
    ["cloudflare", "Expenses:CH:Einzelfirma:IT:Hosting", "!"],
]

[import.yapeal]
account = "Assets:CH:Einzelfirma:Current:Yapeal:CHF"
iban = "CH9300762011623852957"      # optional — matched against file content
rules = []

[import.wise]
fees_account = "Expenses:CH:Einzelfirma:BankFees:Wise"
holder = "Jane Doe"                 # filter multi-profile API tokens
rules = []

[import.wise.accounts]
CHF = "Assets:CH:Einzelfirma:Current:Wise:CHF"
EUR = "Assets:CH:Einzelfirma:Current:Wise:EUR"

[import.stripe]
account_id = "acct_XXXXXXXXXXXX"    # guard: refuse a key for another account
fees_account = "Expenses:CH:Einzelfirma:BankFees:Stripe"
tax_account = "Assets:CH:Einzelfirma:Tax:InputVAT"
rules = []

[import.stripe.accounts]
EUR = "Assets:CH:Einzelfirma:Current:Stripe:EUR"
```

`[import.bank.<name>]` needs `account` and `iban`. It also takes `currency`,
for a bank that keeps several currencies under one IBAN: without it, the
statement's own currency is used. The name labels the staging file
(`staging/<date>-<name>.bean`).

`[import.yapeal]` also takes `currency` (default `CHF`).

API credentials never go in `quints.toml`. They live in `.env`
(`QUINTS_WISE_API_TOKEN`, `QUINTS_WISE_PRIVATE_KEY`, `QUINTS_STRIPE_API_KEY`),
which the scaffold gitignores. The Stripe key is a restricted one with
*Balance transaction sources: Read* and *Charges: Read*, plus *Invoices: Read*
for `quints import stripe --invoices`.

## Debugging

A problem in your own files (a malformed IBAN, an invoice that doesn't
balance) prints as one `ERROR:` line on stderr, with exit code 1. Set
`QUINTS_TRACEBACK=1` to get the Python traceback instead, when the error
looks like a bug in quints.

[^periods]: Art. 35 Abs. 1 and 1bis Bst. b MWSTG, Art. 35a MWSTG. [fedlex](https://www.fedlex.admin.ch/eli/cc/2009/615/de#art_35).
[^sss-rates]: [SR 641.202.62](https://www.fedlex.admin.ch/eli/cc/2024/500/de), in force since 1 January 2025.
[^switch]: Art. 37 Abs. 4 MWSTG, Art. 34 Abs. 2 MWSTG. [fedlex](https://www.fedlex.admin.ch/eli/cc/2009/615/de#art_37).
