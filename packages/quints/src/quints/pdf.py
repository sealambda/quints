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
from dataclasses import asdict
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from .config import Brand, ConfigError

if TYPE_CHECKING:
    import typst

BRAND_TEMPLATE = Path(__file__).parent / "brand.typ"
# Always on the search path: the default brand families (Bricolage Grotesque,
# Geist Mono), Geist and Newsreader for books that name them, and Liberation
# Sans — the templates' last-resort fallback and the only face the QR-bill
# payment part is allowed to use that we can ship. See fonts/README.md.
BUNDLED_FONTS = Path(__file__).parent / "fonts"


def _missing(brand: Brand, fonts: typst.Fonts) -> str | None:
    """The first [brand] key whose family isn't in ``fonts``. Typst ignores case."""
    families = {family.lower() for family in fonts.families()}
    keys = ("font", "font_display", "font_mono")
    return next((key for key in keys if getattr(brand, key).lower() not in families), None)


def _fonts(brand: Brand) -> typst.Fonts:
    """The fonts a document may use: ours, plus the brand's `font_dir`.

    Machine-installed fonts stay off. With them on, a variable font installed on
    one machine shadows the static cuts of the same family and every weight
    silently collapses to its default instance: the same document then renders
    differently on a colleague's machine. Only a brand without a `font_dir` that
    names a family we don't ship turns them on.

    Typst replaces a family it can't find without a word, so one is an error here.
    """
    import typst

    if brand.font_dir and not brand.font_dir.is_dir():
        raise ConfigError(
            f"[brand] font_dir: {brand.font_dir} is not a directory — "
            "the path is relative to quints.toml"
        )
    # Ours first so the guaranteed fallback is always resolvable; the brand's
    # own families win on name, not on search order.
    paths = [str(p) for p in (BUNDLED_FONTS, brand.font_dir) if p]
    fonts = typst.Fonts(include_system_fonts=False, font_paths=paths)
    if brand.font_dir is None and _missing(brand, fonts):
        fonts = typst.Fonts(include_system_fonts=True, font_paths=paths)
    if key := _missing(brand, fonts):
        where = (
            f"it is not in {brand.font_dir}, and machine-installed fonts are off while "
            f"font_dir is set. Available: {', '.join(fonts.families())}"
            if brand.font_dir
            else "quints doesn't ship it and it is not installed on this machine. "
            "Put its files in a folder and set [brand] font_dir"
        )
        raise ConfigError(f"[brand] {key}: no font family {getattr(brand, key)!r} — {where}")
    return fonts


def _place_logo(brand: Brand, work: Path) -> str | None:
    """Copy the logo beside the template; its name there, or None without one."""
    if brand.logo is None:
        return None
    if not brand.logo.is_file():
        raise ConfigError(
            f"[brand] logo: there is no file {brand.logo} — the path is relative to quints.toml"
        )
    return Path(shutil.copy(brand.logo, work / f"logo{brand.logo.suffix}")).name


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

    fonts = _fonts(brand)
    look = asdict(brand) | {"logo": _place_logo(brand, work), "font_dir": None}
    data = {**context, "brand": look}
    (work / "data.json").write_text(json.dumps(data, ensure_ascii=False, indent=2))
    shutil.copy(BRAND_TEMPLATE, work)
    main = shutil.copy(template, work)
    out.parent.mkdir(parents=True, exist_ok=True)
    midnight = datetime(dated.year, dated.month, dated.day, tzinfo=UTC) if dated else None
    typst.compile(
        str(main),
        output=str(out),
        root=str(work),
        font_paths=fonts,
        pdf_standards=[standard, "ua-1"],
        timestamp=int(midnight.timestamp()) if midnight else None,
    )
    return out
