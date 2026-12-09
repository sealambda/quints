// quints replacement voucher — data-driven (reads data.json), one page, one
// language. Same brand tokens, families and header as the invoice and the
// statements (see invoice/template.typ): accent leads, mono carries what is
// matched on (the reference, the amount), small tracked capitals carry labels.
#let d = json("data.json")
#let L = d.labels
#let V = d.voucher
#let accent = rgb(d.brand.accent)
#let ink = rgb(d.brand.ink)
#let subtle = rgb(d.brand.subtle)
#let rule = rgb(d.brand.rule)
#let panel = rgb(d.brand.panel)
#let body = (d.brand.font, "Liberation Sans", "Arial")
#let display = (d.brand.font_display, d.brand.font, "Liberation Sans", "Arial")
#let mono = (d.brand.font_mono, d.brand.font, "Liberation Mono", "Courier New")

#let disp(it, size: 10pt, fill: ink) = text(
  font: display, size: size, weight: d.brand.display_weight, fill: fill,
  ..(if d.brand.display_stretch != 100 { (stretch: d.brand.display_stretch * 1%) } else { (:) }),
)[#it]
#let label(it, fill: subtle) = text(size: 7pt, weight: "medium", tracking: 0.1em, fill: fill)[#upper(it)]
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

// ── Header: wordmark left, company identity right — as on the invoice ──
#grid(columns: (1fr, auto), column-gutter: 10mm,
  align(left + top,
    if d.brand.logo != none {
      image(d.brand.logo, height: d.brand.logo_height * 1mm, alt: d.issuer.name)
    } else {
      disp(d.issuer.name, size: 17pt)
    }
  ),
  // Without an issuer file the name on the left is all there is to print.
  align(right + top, if d.issuer.address.len() > 0 [
    #set text(size: 7.5pt, fill: subtle)
    #set par(leading: 0.55em)
    #text(fill: ink, weight: "medium")[#d.issuer.name] \
    #d.issuer.address.join(linebreak())
    #if d.issuer.vat_id not in (none, "") [ \ #d.issuer.vat_id ]
  ]),
)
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

// ── Attestation: signed by the person who paid ────────────────────────
#block(breakable: false)[
  #L.attestation
  #v(18mm)
  // The date is printed; the space above the second rule is for the signature.
  #let sign-here = line(length: 100%, stroke: 0.5pt + subtle)
  #grid(columns: (48mm, 1fr), column-gutter: 10mm, row-gutter: 2mm, align: bottom,
    tab(V.created), [],
    sign-here, sign-here,
    label(L.signed), [#label(L.signature) #h(2mm) #V.claimant],
  )
]
