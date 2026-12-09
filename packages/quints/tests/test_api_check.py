"""scripts/api-check.sh: a building block that breaks its API says so in its version.

Each test builds a throwaway repository with one release tag and runs the
script in it, as `make api-check` does.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "api-check.sh"
IDENTITY = ("-c", "user.name=t", "-c", "user.email=t@example.com")
# griffe is a dev dependency: it sits beside the interpreter that runs the tests.
ENV = {**os.environ, "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}"}


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *IDENTITY, *args], check=True, capture_output=True)  # noqa: S603, S607 — test fixture


def _block(repo: Path, version: str, code: str) -> None:
    module = repo / "packages" / "beangulp-x" / "src" / "beangulp_x"
    module.mkdir(parents=True, exist_ok=True)
    (module / "__init__.py").write_text(code)
    (module.parents[1] / "pyproject.toml").write_text(
        f'[project]\nname = "beangulp-x"\nversion = "{version}"\n'
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", f"beangulp-x {version}")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """beangulp-x 0.1.0 with one public function, released as v1.0.0."""
    _git(tmp_path, "init", "-q")
    _block(tmp_path, "0.1.0", "def read(path: str) -> str:\n    return path\n")
    _git(tmp_path, "tag", "v1.0.0")
    return tmp_path


def _check(repo: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 — the repository's own script
        [str(SCRIPT)], cwd=repo, env=ENV, capture_output=True, text=True, check=False
    )


def test_a_removed_function_needs_a_new_minor_version(repo: Path) -> None:
    _block(repo, "0.1.1", "def load(path: str) -> str:\n    return path\n")

    result = _check(repo)

    assert result.returncode == 1
    assert "read: Public object was removed" in result.stderr
    assert "is 0.1.1, after 0.1.0: bump its minor version" in result.stderr


def test_a_break_with_a_new_minor_version_passes(repo: Path) -> None:
    _block(repo, "0.2.0", "def load(path: str) -> str:\n    return path\n")

    result = _check(repo)

    assert result.returncode == 0
    assert "0.1.0 -> 0.2.0 says so" in result.stdout


def test_an_addition_needs_no_bump(repo: Path) -> None:
    _block(
        repo,
        "0.1.0",
        "def read(path: str) -> str:\n    return path\n\n\ndef load() -> None: ...\n",
    )

    assert _check(repo).returncode == 0
