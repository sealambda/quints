# Bundled fonts

Always added to the Typst font search path (searched recursively), so the
default documents render identically on every machine — no system font ever
decides how a document looks unless `[brand]` in quints.toml names one.

Five families, one per directory, all static cuts (variable fonts are
deliberately avoided: a variable font shadows same-named statics and collapses
every weight to its default instance):

- `bricolage-grotesque/` — Bricolage Grotesque, the default `[brand] font` and
  `font_display` (text and title), in the four weights `font_display_weight`
  takes. The files are upstream's own static cuts.
- `geist-mono/` — Geist Mono, the default `[brand] font_mono`: every figure,
  IBAN and reference, so amount columns align on the digit.
- `geist/` and `newsreader/` — Geist and Newsreader, the default text and title
  faces until 0.28, for books that name them.
- `liberation/` — Liberation Sans, the last-resort fallback behind every
  configured family, and the one face the Swiss QR-bill payment part
  may use that we can ship: the Implementation Guidelines permit only Arial,
  Frutiger, Helvetica and Liberation Sans, and Liberation Sans is metric-
  compatible with Arial, which the `qrbill` library sizes its text boxes for.

Licenses: Bricolage Grotesque (Atelier Triay), Geist / Geist Mono (Vercel) and
Newsreader (Production Type) under the SIL Open Font License 1.1 — `OFL.txt` in
each directory. Liberation Fonts 2.1.5, SIL Open Font License 1.1 —
`liberation/LICENSE`.
