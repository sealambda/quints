"""scripts/release-check.sh: a release never ships a changed package unbumped.

Each test builds a throwaway repository with one release tag and runs the
script in it, as `make release-check` and publish.yaml do.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "release-check.sh"
IDENTITY = ("-c", "user.name=t", "-c", "user.email=t@example.com")


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *IDENTITY, *args], check=True, capture_output=True)  # noqa: S603, S607 — test fixture


def _package(repo: Path, name: str, version: str, code: str = "") -> None:
    src = repo / "packages" / name / "src"
    src.mkdir(parents=True, exist_ok=True)
    (src / "mod.py").write_text(code)
    (src.parent / "pyproject.toml").write_text(
        f'[project]\nname = "{name}"\nversion = "{version}"\n'
    )


def _commit(repo: Path, message: str) -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", message)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """quints 1.0.0 and block 0.1.0, released as v1.0.0."""
    _git(tmp_path, "init", "-q")
    _package(tmp_path, "quints", "1.0.0")
    _package(tmp_path, "block", "0.1.0")
    _commit(tmp_path, "release")
    _git(tmp_path, "tag", "v1.0.0")
    return tmp_path


def _check(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 — the repository's own script
        [str(SCRIPT), *args], cwd=repo, capture_output=True, text=True, check=False
    )


def test_a_changed_package_without_a_bump_fails(repo: Path) -> None:
    _package(repo, "quints", "1.1.0", "x = 1\n")
    _package(repo, "block", "0.1.0", "x = 1\n")
    _commit(repo, "change both, bump quints only")

    result = _check(repo)

    assert result.returncode == 1
    assert "packages/block changed since v1.0.0 but is still 0.1.0" in result.stderr


def test_bumped_packages_pass_before_and_on_the_tag(repo: Path) -> None:
    _package(repo, "quints", "1.1.0", "x = 1\n")
    _package(repo, "block", "0.1.1", "x = 1\n")
    _commit(repo, "change and bump both")

    assert _check(repo).returncode == 0
    _git(repo, "tag", "v1.1.0")
    assert _check(repo, "v1.1.0").returncode == 0


def test_an_untouched_package_needs_no_bump(repo: Path) -> None:
    _package(repo, "quints", "1.1.0", "x = 1\n")
    _commit(repo, "quints only")

    assert _check(repo).returncode == 0


def test_the_tag_must_be_the_quints_version(repo: Path) -> None:
    _package(repo, "quints", "1.1.0", "x = 1\n")
    _commit(repo, "bump quints")
    _git(repo, "tag", "v1.2.0")

    result = _check(repo, "v1.2.0")

    assert result.returncode == 1
    assert "the tag is v1.2.0, but packages/quints is v1.1.0" in result.stderr


def test_a_version_that_is_tagged_already_fails(repo: Path) -> None:
    (repo / "README.md").write_text("docs only\n")
    _commit(repo, "docs")

    result = _check(repo)

    assert result.returncode == 1
    assert "v1.0.0 is tagged already" in result.stderr
