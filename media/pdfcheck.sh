#!/usr/bin/env bash
# Validate the sample invoices, statements and a replacement voucher against
# the standards they claim (invoices PDF/A-3a, statements and voucher PDF/A-2a,
# all PDF/UA-1; see `compile_pdf` in quints/pdf.py) with veraPDF, the
# reference validator. Typst accepting the export is not proof of conformance.
# Entry point: `make pdfcheck`; CI runs it on every PR.
#
# Requires: docker, and a synced workspace venv (`uv sync`).
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
VERAPDF="verapdf/cli:v1.30.3"
export PATH="$REPO/.venv/bin:$PATH"
# `quints init` commits the scaffold: give it an identity, and keep the
# developer's global git config (signing, hooks) out of the way.
export GIT_CONFIG_GLOBAL=/dev/null
export GIT_AUTHOR_NAME=quints GIT_AUTHOR_EMAIL=quints@example.com
export GIT_COMMITTER_NAME=quints GIT_COMMITTER_EMAIL=quints@example.com

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
(
  cd "$work"
  quints init books --samples --yes >/dev/null
  cd books
  # Both layouts: the Swiss QR-bill page and the EUR export with its EPC code.
  quints invoice invoicing/invoices/acme-2026-07.yaml -o "$work/out/qr-bill.pdf" >/dev/null
  quints invoice invoicing/invoices/globex-2026-08.yaml -o "$work/out/export.pdf" >/dev/null
  quints report statements --year 2026 -o "$work/out/statements.pdf" >/dev/null
  # The one sample expense with no input VAT leg; above the limit, hence the flag.
  quints replacement-voucher "books/2026.bean:$(grep -n 'Treuhand Muster' books/2026.bean | cut -d: -f1)" \
    --claimant "Ada Muster" --purpose "Bookkeeping" --reason "Receipt lost" \
    --payment-proof "Bank statement" --confirm-over-limit >/dev/null
  cp documents/Expenses/CH/GmbH/Admin/Bookkeeping/*.RV-2026-1.pdf "$work/out/voucher.pdf"
)
# veraPDF exits non-zero when any file fails a profile.
verapdf() {
  docker run --rm --platform linux/amd64 -v "$work/out:/data" "$VERAPDF" --format text "$@"
}
# The invoices are A-3: they carry their Factur-X XML as an embedded file.
verapdf -f 3a /data/qr-bill.pdf /data/export.pdf
verapdf -f 2a /data/statements.pdf /data/voucher.pdf
verapdf -f ua1 /data/qr-bill.pdf /data/export.pdf /data/statements.pdf /data/voucher.pdf
