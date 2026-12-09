"""What every distribution ships, checked on whatever is installed: the source
tree under `make check`, the built wheels under `make wheel-test`."""

from __future__ import annotations

from importlib.resources import files

import pytest


@pytest.mark.parametrize(
    "package",
    [
        "quints",
        "beangulp_camt",
        "beangulp_mt940",
        "beangulp_stripe",
        "beangulp_wise",
        "beangulp_yapeal",
        "beanprice_bazg",
    ],
)
def test_the_package_ships_its_type_marker(package: str) -> None:
    # Without py.typed a type checker ignores the package's annotations.
    assert files(package).joinpath("py.typed").is_file()
