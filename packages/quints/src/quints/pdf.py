"""One PDF pipeline for every document quints prints: invoices, statements, vouchers.

A document is a Typst template that starts with ``#import "brand.typ": *``, and
the context it reads as ``data.json``. :func:`compile_pdf` adds the brand to the
context, copies the logo, finds the fonts and compiles.

Typst is imported when a document compiles, never before: loading the books or
the config must not pay for it.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Mapping
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints

BRAND_TEMPLATE = Path(__file__).parent / "brand.typ"
# Always on the search path: the default brand families (Geist, Geist Mono,
# Newsreader) plus Liberation Sans — the templates' last-resort fallback and
# the only face the QR-bill payment part is allowed to use that we can ship.
# See fonts/README.md.
BUNDLED_FONTS = Path(__file__).parent / "fonts"
BUNDLED_FAMILIES = frozenset({"Geist", "Geist Mono", "Newsreader", "Liberation Sans"})


# Every hex form Typst's `rgb()` takes: RGB, RGBA, RRGGBB, RRGGBBAA. `accent`
# used to be a bare `str` handed straight to `rgb()`, so anything shorthand that
# rendered before still loads; only strings Typst would have rejected anyway are
# caught here, and now at config-load time instead of mid-render.
HexColor = Annotated[
    str, StringConstraints(pattern=r"^#([0-9A-Fa-f]{3,4}|[0-9A-Fa-f]{6}|[0-9A-Fa-f]{8})$")
]


class Brand(BaseModel):
    """Typography and colour tokens the template renders with.

    The defaults are Sealambda's brand — the Tyrian palette and the three OFL
    families bundled with the package (Geist body, Newsreader title, Geist
    Mono figures), so an unconfigured issuer still gets a designed invoice
    with fixed-width, digit-aligned amounts. An issuer with their own palette
    and families overrides them all.
    """

    accent: HexColor = "#6b1f4a"  # title, amount due, leading rules
    font: str = "Geist"
    font_display: str | None = "Newsreader"  # title/wordmark family; None → `font`
    font_display_stretch: int = 100  # CSS-style font-stretch % (125 → Expanded cut)
    # Title weight. Not every display family ships every cut — Mona Sans
    # Expanded starts at Medium, so asking for "regular" silently drops back to
    # the normal-width face; a serif title usually wants "regular".
    font_display_weight: Literal["regular", "medium", "semibold", "bold"] = "regular"
    font_mono: str | None = "Geist Mono"  # figures, IBAN, reference; None → `font`
    font_dir: str | None = None  # bundled fonts dir passed to typst (repo-relative)
    logo: str | None = None
    logo_height: float = 12.0  # mm, as placed in the header
    credit: bool = True  # the small "Made with quints" line under the body; false drops it
    # Where the recipient's address prints, for posting in a window envelope:
    # the side the window is on, and how far down the sheet the first line
    # starts. The defaults show through every standard Swiss and DIN window
    # (docs/guides/invoicing.md § Post it in a window envelope).
    address_window: Literal["right", "left"] = "right"
    address_top: float = Field(default=57.0, ge=45, le=75)  # mm from the sheet's top edge

    ink: HexColor = "#1c1618"  # body copy
    subtle: HexColor = "#655753"  # labels and secondary text
    rule: HexColor = "#cfbdb7"  # hairlines
    panel: HexColor = "#ede4e0"  # fill behind bounded blocks


def brand_context(brand: Brand, logo: str | None) -> dict[str, str | float | bool | None]:
    """The brand tokens a template reads (`logo` is the copied file's name)."""
    return {
        "accent": brand.accent,
        "font": brand.font,
        "font_display": brand.font_display or brand.font,
        "display_stretch": brand.font_display_stretch,
        "display_weight": brand.font_display_weight,
        "font_mono": brand.font_mono or brand.font,
        "ink": brand.ink,
        "subtle": brand.subtle,
        "rule": brand.rule,
        "panel": brand.panel,
        "logo": logo,
        "logo_height": brand.logo_height,
        "credit": brand.credit,
        "address_window": brand.address_window,
        "address_top": brand.address_top,
    }


def fonts(brand: Brand) -> tuple[list[Path], bool]:
    """(font search path, whether machine-installed fonts are switched off).

    With them on, a variable font installed on one machine shadows the bundled
    (or issuer-shipped) static cuts of the same family and every weight silently
    collapses to its default instance: the same document then renders differently
    on a colleague's machine. Only a brand that names a family neither we nor
    the issuer ship keeps them on.
    """
    font_dir = brand.font_dir
    issuer_fonts = [Path(font_dir)] if font_dir and Path(font_dir).is_dir() else []
    # Ours first so the guaranteed fallback is always resolvable; the
    # issuer's own families win on name, not on search order.
    named = {brand.font, brand.font_display or brand.font, brand.font_mono or brand.font}
    return [BUNDLED_FONTS, *issuer_fonts], bool(issuer_fonts) or named <= BUNDLED_FAMILIES


def compile_pdf(
    template: Path,
    context: Mapping[str, object],
    out: Path,
    work: Path,
    brand: Brand,
    *,
    standard: Literal["a-2a", "a-3a"] = "a-2a",
    dated: date | None = None,
) -> Path:
    """Compile ``template`` with ``context`` to ``out``, in the scratch directory
    ``work``, where the caller has put any other file the template places.

    PDF/A plus PDF/UA-1, never a silent plain-PDF fallback: what quints prints
    is kept, readable, for ten years (Art. 958f OR, Art. 70 MWSTG). Level A
    (tagged, Unicode text, alt text on every image) over B: the archive copy
    stays searchable and its text extractable, and a screen reader can read it.

    ``dated`` sets the PDF's date instead of the moment of rendering: the same
    document then renders to the same bytes, so an archived copy can be checked
    by rendering it again.
    """
    import typst

    logo = None
    if brand.logo and Path(brand.logo).exists():
        logo = "logo" + Path(brand.logo).suffix
        shutil.copy(brand.logo, work / logo)
    data = {**context, "brand": brand_context(brand, logo)}
    (work / "data.json").write_text(json.dumps(data, ensure_ascii=False, indent=2))
    shutil.copy(BRAND_TEMPLATE, work)
    main = shutil.copy(template, work)
    out.parent.mkdir(parents=True, exist_ok=True)
    font_paths, only_bundled = fonts(brand)
    midnight = datetime(dated.year, dated.month, dated.day, tzinfo=UTC) if dated else None
    typst.compile(
        str(main),
        output=str(out),
        root=str(work),
        font_paths=[str(p) for p in font_paths],
        ignore_system_fonts=only_bundled,
        pdf_standards=[standard, "ua-1"],
        timestamp=int(midnight.timestamp()) if midnight else None,
    )
    return out
