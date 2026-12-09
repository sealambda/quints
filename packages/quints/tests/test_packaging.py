"""What every distribution ships, checked on whatever is installed: the source
tree under `make check`, the built wheels under `make wheel-test`."""

from __future__ import annotations

import ast
import importlib
import re
import tomllib
from importlib.resources import files
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
# The building blocks: published on their own, and required by quints.
BLOCKS = sorted(
    p
    for p in (REPO / "packages").iterdir()
    if p.name.startswith(("beangulp-", "beanprice-")) and (p / "pyproject.toml").is_file()
)


def _module(package: Path) -> str:
    return package.name.replace("-", "_")


@pytest.mark.parametrize("package", ["quints", *map(_module, BLOCKS)])
def test_the_package_ships_its_type_marker(package: str) -> None:
    # Without py.typed a type checker ignores the package's annotations.
    assert files(package).joinpath("py.typed").is_file()


@pytest.mark.parametrize("block", BLOCKS, ids=lambda p: p.name)
def test_quints_requires_the_block_version_it_is_tested_with(block: Path) -> None:
    """The suite only ever runs quints on the blocks of this workspace. A lower
    bound below that would let PyPI pair a new quints with an older block that
    nothing has tested."""
    version = tomllib.loads((block / "pyproject.toml").read_text())["project"]["version"]
    quints = tomllib.loads((REPO / "packages/quints/pyproject.toml").read_text())
    (requirement,) = (
        r for r in quints["project"]["dependencies"] if re.split(r"[\[>]", r)[0] == block.name
    )
    assert requirement.endswith(f">={version}"), (
        f"packages/quints/pyproject.toml: {requirement!r} should end with >={version}"
    )


@pytest.mark.parametrize("block", BLOCKS, ids=lambda p: p.name)
def test_readme_snippets_import_names_that_exist(block: Path) -> None:
    """The README is the block's documentation on PyPI. Its snippets need files
    and credentials, so they are not run, but a renamed class must not survive
    in them: every name a snippet imports from the block exists."""
    readme = (block / "README.md").read_text()
    snippets = re.findall(r"^```python\n(.*?)^```", readme, flags=re.MULTILINE | re.DOTALL)
    for snippet in snippets:
        for node in ast.walk(ast.parse(snippet)):
            if not isinstance(node, ast.ImportFrom) or not node.module:
                continue
            if node.module.split(".")[0] != _module(block):
                continue
            module = importlib.import_module(node.module)
            for alias in node.names:
                assert hasattr(module, alias.name), (
                    f"{block.name}/README.md imports {alias.name} from {node.module}"
                )
