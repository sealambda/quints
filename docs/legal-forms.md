# Legal forms

The legal form decides the account namespace and the equity block. The rest
of the chart (VAT, receivables, income, expenses) is the same for every
form. Pick it when you scaffold the books.

!!! abstract "Applies if"
    - **Legal form:** an Einzelunternehmen (sole proprietorship, freelancer),
      a GmbH or an AG.[^forms] These are the three families the Swiss KMU
      Kontenrahmen prints an equity variant for.[^kmu]
    - **VAT status:** any. The legal form and the VAT registration are
      independent.
    - **Not covered:** Kollektiv- and Kommanditgesellschaft (per-partner
      capital blocks), Genossenschaft, Verein, Stiftung. `quints init`
      rejects them.

| `--legal-form` | Entity | Account namespace |
|---|---|---|
| `einzelfirma` | Einzelunternehmen — sole proprietorship, freelancer | `:CH:Einzelfirma:` |
| `gmbh` | GmbH | `:CH:GmbH:` |
| `ag` | AG | `:CH:AG:` |

## What changes: Klasse 28 (equity)

quints scaffolds the official variant:

=== "Einzelfirma"

    The Einzelfirma variant:

    ```beancount
    2026-01-01 open Equity:CH:Einzelfirma:Capital CHF
      kmu: "2800"  ; Equity at the beginning of the financial year
    2026-01-01 open Equity:CH:Einzelfirma:Contributions CHF
      kmu: "2820"  ; Capital contributions and capital withdrawals
    2026-01-01 open Equity:CH:Einzelfirma:Private CHF
      kmu: "2850"  ; Private account
    ```

    No share capital and no statutory reserves. Private withdrawals go
    through 2850. The owner is not an employee of the business, so what you
    take out is not a salary expense: the profit is your income.[^owner]

    Your own Säule 3a contributions are private: book them to 2850, never
    to an expense.[^3a] Your own AHV/IV/EO contributions are a deduction on
    your personal tax return.[^ahv] Whether the Ausgleichskasse invoice goes
    to 2850 or to an expense is for you and your Treuhänder to decide. Pick
    one and book every invoice the same way.

=== "GmbH / AG"

    The GmbH and AG variant:

    ```beancount
    2026-01-01 open Equity:CH:GmbH:Capital:Share CHF
      kmu: "2800"  ; Share capital
    ```

    2800 renders as *Stammkapital* (GmbH) or *Aktienkapital* (AG) on German
    statements. An owner-manager is employed by the company, so their salary
    is a Klasse-5 personnel expense.

## What follows from the form

- Every account name carries the namespace: `Assets:CH:Einzelfirma:Current:…`
- `quints.toml` records it: `legal_form` in `[entity]`, `entity_marker` and
  all account names in `[accounts]`.
- `main.bean` passes the marker to the validation plugin:
  `plugin "quints.plugins.kmu" ":CH:Einzelfirma:"`.
- The Bilanz labels the equity section per form (Eigenkapital /
  Stammkapital / Aktienkapital), in English, German, French and Italian.

## Changing form later

There's no migration command. Rename the namespace in `accounts.bean`,
`books/*.bean` and `quints.toml` together, and swap the Klasse-28 block for
the target form's variant. `quints check` tells you when you're done.

[^forms]: GmbH: Art. 772 ff. OR; AG: Art. 620 ff. OR; Kollektiv- and Kommanditgesellschaft: Art. 552 ff. and 594 ff. OR. An Einzelunternehmen with at least CHF 100'000 turnover must be entered in the commercial register (Art. 931 Abs. 1 OR). [SR 220](https://www.fedlex.admin.ch/eli/cc/27/317_321_377/de#art_931).
[^kmu]: The Schweizer Kontenrahmen KMU, edition 2023, published by [SwissAccounting (formerly veb.ch)](https://swissaccounting.org/kontenrahmen). Klasse 28 is the equity class, with one variant per legal-form family.
[^owner]: The profit of an Einzelunternehmen is the owner's income from self-employment, taxed as such: Art. 18 Abs. 1 DBG, [SR 642.11](https://www.fedlex.admin.ch/eli/cc/1991/1184_1184_1184/de#art_18).
[^3a]: Art. 33 Abs. 1 Bst. e DBG: the contributions to the gebundene Selbstvorsorge are deducted from the owner's income, not from the business's profit. [SR 642.11](https://www.fedlex.admin.ch/eli/cc/1991/1184_1184_1184/de#art_33).
[^ahv]: Art. 33 Abs. 1 Bst. d DBG, [SR 642.11](https://www.fedlex.admin.ch/eli/cc/1991/1184_1184_1184/de#art_33).
