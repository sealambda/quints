// What every quints document shares: the brand's tokens and families, the
// display face, labels, and the header. pdf.py copies this file beside the
// template, which starts with `#import "brand.typ": *`. `set` and `show` rules
// don't cross an import: each template keeps its own.
//
// No family name, hex colour or asset path is hard-coded here or in a template:
// all of it is `[brand]` in quints.toml, read from `data.json`. The tokens are:
//   accent  — the one saturated colour: one line or bar a page, never text
//   ink     — text                 subtle — labels and secondary text
//   rule    — hairlines            panel  — fill behind bounded blocks
// and three families: `font` (body), `font_display` (title), `font_mono` —
// identifiers that are matched on (invoice no., IBAN, account code) and amounts.
// `font_mono` defaults to the bundled Geist Mono; any family may be swapped in
// (tabular figures are requested either way).
#let d = json("data.json")
#let accent = rgb(d.brand.accent)
#let ink = rgb(d.brand.ink)
#let subtle = rgb(d.brand.subtle)
#let rule = rgb(d.brand.rule)
#let panel = rgb(d.brand.panel)
#let body = (d.brand.font, "Liberation Sans", "Arial")
#let display = (d.brand.font_display, d.brand.font, "Liberation Sans", "Arial")
#let mono = (d.brand.font_mono, d.brand.font, "Liberation Mono", "Courier New")

// Display face. `stretch` is only passed when the brand actually asks for a
// width other than normal: a font with no wdth axis fails to match against an
// explicit stretch and silently falls back to the body face.
#let disp(it, size: 10pt, fill: ink) = text(
  font: display, size: size, weight: d.brand.font_display_weight, fill: fill,
  ..(if d.brand.font_display_stretch != 100 { (stretch: d.brand.font_display_stretch * 1%) } else { (:) }),
)[#it]

// A title or a company name, set smaller when one word is wider than its column:
// a word can't wrap, and would run into the address beside it. The German
// "Zahlungserinnerung" does in most bold faces.
#let fit(words, size: 25pt, width: 170mm) = context {
  let longest = calc.max(..words.split(" ").map(w => measure(disp(w, size: size)).width))
  disp(words, size: size * calc.min(1, width / longest))
}

// Small tracked capitals: every label in a document, at one size.
#let label(it, fill: subtle) = text(size: 7pt, weight: "medium", tracking: 0.1em, fill: fill)[#upper(it)]

// Header: wordmark left, issuer identity right (on an invoice, Art. 26 Abs. 2
// lit. a MWSTG). Only the invoice passes an email and a phone number.
#let header = grid(columns: (1fr, auto), column-gutter: 10mm,
  align(left + top,
    if d.brand.logo != none {
      image(d.brand.logo, height: d.brand.logo_height * 1mm, alt: d.issuer.name)
    } else {
      layout(room => fit(d.issuer.name, size: 17pt, width: room.width))
    }
  ),
  // Without an issuer file the name on the left is all there is to print.
  align(right + top, if d.issuer.address.len() > 0 [
    #let email = d.issuer.at("email", default: none)
    #let phone = d.issuer.at("phone", default: none)
    #set text(size: 7.5pt, fill: subtle)
    #set par(leading: 0.55em)
    #text(fill: ink, weight: "medium")[#d.issuer.name] \
    #d.issuer.address.join(linebreak())
    #if d.issuer.vat_id not in (none, "") [ \ #d.issuer.vat_id ]
    #if email != none [ \ #link("mailto:" + email)[#email] ]
    #if phone != none [ \ #phone ]
  ]),
)
