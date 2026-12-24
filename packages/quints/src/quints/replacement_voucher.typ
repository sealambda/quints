// quints replacement voucher — data-driven (reads data.json), one page, one
// language. Tokens, families, labels and header come from brand.typ: accent
// leads, mono carries what is matched on (the reference, the amount).
#import "brand.typ": *
#let L = d.labels
#let V = d.voucher
#let fig(it, weight: "regular") = text(font: mono, weight: weight, number-width: "tabular")[#it]
#let tab(it) = text(number-width: "tabular")[#it]
#let pairs(..rows) = grid(
  columns: (48mm, 1fr), column-gutter: 3mm, row-gutter: 7pt, align: bottom,
  ..rows.pos().map(r => (label(r.at(0)), r.at(1))).flatten(),
)

#set document(title: d.document.title, ..(if d.issuer.name != "" { (author: d.issuer.name) } else { (:) }))
#set page(paper: "a4", margin: (x: 20mm, top: 16mm, bottom: 24mm))
#set text(font: body, size: 9.5pt, fill: ink, lang: d.lang, region: "CH")
#set par(justify: false, leading: 0.65em)
#show heading.where(level: 1): it => block(below: 5mm, disp(it.body, size: 25pt, fill: accent))

#header
#v(4mm)
#line(length: 100%, stroke: 0.5pt + rule)
#v(10mm)

= #L.title
// The one thing a reader of this voucher must not miss.
#block(width: 100%, fill: panel, inset: (x: 4mm, y: 3mm), stroke: (left: 2pt + accent))[
  #text(weight: "medium", fill: accent)[#L.notice]
]
#v(7mm)

#pairs(
  (L.reference, fig(V.reference, weight: "medium")),
  (L.created, tab(V.created)),
  (L.date, tab(V.date)),
  (L.merchant, V.merchant),
  (L.amount, fig(V.currency + " " + V.amount, weight: "medium")),
  (L.claimant, V.claimant),
)
#v(4mm)
#line(length: 100%, stroke: 0.5pt + rule)

// ── What the claimant states, in their own words ──────────────────────
#for (name, value) in ((L.purpose, V.purpose), (L.reason, V.reason), (L.payment_proof, V.payment_proof)) {
  v(5mm)
  label(name)
  v(-1.5mm)
  par(value)
}
#v(4mm)
#line(length: 100%, stroke: 0.5pt + rule)
#v(6mm)

// ── Attestation: named and dated. Nobody signs: a voucher needs no form
// (Art. 957a Abs. 3 OR), and an empty line would read as a missing signature.
#block(breakable: false)[
  #L.attestation
  #v(5mm)
  #text(weight: "medium")[#V.claimant], #tab(V.created)
  #v(-1mm)
  #label(L.unsigned)
]
