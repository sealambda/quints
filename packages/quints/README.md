# quints

![Sealambda quints](https://raw.githubusercontent.com/sealambda/quints/main/docs/assets/banner.svg)

Swiss bookkeeping as plain text: VAT (MWST) returns, QR-bill invoices and
statutory statements for a GmbH, AG or Einzelfirma, on
[beancount](https://github.com/beancount/beancount) and
[Fava](https://github.com/beancount/fava).

![quints init scaffolds sample books, quints check validates them, and quints vat report prints the Form-310 VAT return](https://raw.githubusercontent.com/sealambda/quints/main/docs/assets/quickstart.gif)

**Docs: [sealambda.github.io/quints](https://sealambda.github.io/quints/).**
Every command shown there runs in the test suite.

## Install

```bash
uv tool install quints        # or: pipx install quints  /  pip install quints
quints init my-books --samples --yes
cd my-books
quints vat report -p 2026-Q3
```

Needs Python 3.11+. Typst, for the PDFs, comes bundled.

## What it does

- **VAT (MWST)**: the registration threshold, the return Ziffer by Ziffer
  under the effective or the Saldosteuersatz method, its eCH-0217 XML for
  the ESTV portal, settlement entries, what is filed but unpaid, and
  Bezugsteuer (Art. 45 ff. MWSTG).
  Registration, a method switch and deregistration are dated, and every
  period is computed under the rules in force for it.
- **Invoicing**: Swiss QR-bill and export invoices as PDF/A with embedded
  Factur-X data, in German, French, Italian, English or Spanish. SCOR
  references by default, QRR on request. Credit notes, discounts,
  pass-through items, recurring invoices and payment reminders. Each invoice
  is cross-checked against its booking in the ledger.
- **Open items**: receivables and payables aged by due date, in their own
  currency and consolidated.
- **Statement importers**: bank accounts (camt.053 or MT940, tested with
  UBS), Yapeal, Wise and Stripe draft into a `staging/` area, never straight
  into your books. `quints import <statement>` finds the account each file
  belongs to. Re-imports are idempotent, and payments are matched to open
  invoices by reference or amount.
- **Statutory statements**: Bilanz and Erfolgsrechnung (OR Art. 959a/959b)
  by KMU Kontenrahmen code, in English, German, French or Italian, in the
  terminal or as PDF.
- **Year-end**: a closing checklist, the depreciation entry and the FX
  revaluation (Art. 960 ff. OR), at official BAZG/EZV rates via
  [beanprice-bazg](https://pypi.org/project/beanprice-bazg/).
- **One gate**: `quints check` validates the ledger, the statements and
  every VAT return not settled yet, and reports each problem at its file and
  line: in the terminal, in CI (GitHub, GitLab, Azure, SARIF) and in an
  editor (`quints lsp`).
- **Fava extension**: a review panel inside the UI you already run.

quints is deterministic and every reporting command takes `--json`, so an AI
coding agent can drive it. `quints init` ships the playbook and the skills
for one. quints never calls a model itself.

Everything entity-specific (accounts, VAT registration, importer rules) lives
in a `quints.toml` next to your ledger. VAT rates are law, not configuration,
and ship date-ranged in code.

## License

GPL-2.0-only, the license beancount itself uses. quints is not
professional tax or legal advice and comes without warranty. You, or your
Treuhänder, stay responsible for what you file and sign.

The account names in `kontenrahmen.toml` are the Schulkontenrahmen KMU by
Mattle, Helbling and Pfaff, ©
[SwissAccounting](https://www.swissaccounting.org/kontenrahmen), Zürich. They
are reproduced with the source acknowledged, which is what the publisher asks.
