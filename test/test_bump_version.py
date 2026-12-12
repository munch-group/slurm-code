"""Tests for scripts/bump_version.py."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "bump_version.py"
_spec = importlib.util.spec_from_file_location("bump_version", SCRIPT)
bv = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = bv  # dataclasses looks the module up while creating classes
_spec.loader.exec_module(bv)


def parse(text: str) -> bv.Version:
    """Parse ``X.Y.Z[.rcN]`` into a Version."""
    base, _, rc = text.partition(".rc")
    major, minor, patch = map(int, base.split("."))
    return bv.Version(major, minor, patch, int(rc) if rc else None)


@pytest.mark.parametrize(
    "old, flags, new",
    [
        ("0.22.0", ["--major"], "1.0.0"),
        ("0.22.3", ["--minor"], "0.23.0"),
        ("0.22.0", ["--patch"], "0.22.1"),
        ("0.22.0", ["--minor", "--pre"], "0.23.0.rc1"),
        ("0.22.0", ["--patch", "--pre"], "0.22.1.rc1"),
        ("0.23.0.rc1", ["--pre"], "0.23.0.rc2"),
        ("0.23.0.rc3", ["--release"], "0.23.0"),
        ("0.22.1.rc2", ["--patch"], "0.22.2"),
        ("0.22.1.rc2", ["--minor", "--pre"], "0.23.0.rc1"),
    ],
)
def test_bump(tmp_path: Path, old: str, flags: list[str], new: str) -> None:
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text(f'[project]\nname = "x"\nversion = "{old}"\n')
    assert bv.main([*flags, "--file", str(pyproject)]) == 0
    assert pyproject.read_text() == f'[project]\nname = "x"\nversion = "{new}"\n'


@pytest.mark.parametrize(
    "old, flags",
    [
        ("0.22.0", []),                       # no flag
        ("0.22.0", ["--pre"]),                # rc of an already released version
        ("0.22.0", ["--release"]),            # nothing to release
        ("0.22.0.rc1", ["--patch", "--release"]),
        ("0.22.0.rc1", ["--pre", "--release"]),
    ],
)
def test_invalid_combinations(tmp_path: Path, old: str, flags: list[str]) -> None:
    pyproject = tmp_path / "pyproject.toml"
    original = f'[project]\nversion = "{old}"\n'
    pyproject.write_text(original)
    assert bv.main([*flags, "--file", str(pyproject)]) == 1
    assert pyproject.read_text() == original


def test_major_and_minor_are_mutually_exclusive(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        bv.main(["--major", "--minor", "--file", str(tmp_path / "pyproject.toml")])


def test_only_project_version_is_changed(tmp_path: Path) -> None:
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text(
        '[build-system]\nversion = "9.9.9"\n\n'
        '[project]\nname = "x"\nversion = "1.2.3"\n\n'
        '[project.urls]\nHomepage = "https://example.org"\n\n'
        '[tool.other]\nversion = "1.2.3"\n'
    )
    bv.main(["--patch", "--file", str(pyproject)])
    text = pyproject.read_text()
    assert 'version = "9.9.9"' in text
    assert '[project]\nname = "x"\nversion = "1.2.4"' in text
    assert text.endswith('[tool.other]\nversion = "1.2.3"\n')


def test_missing_project_version(tmp_path: Path) -> None:
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text('[project]\nname = "x"\n\n[tool.x]\nversion = "1.0.0"\n')
    assert bv.main(["--patch", "--file", str(pyproject)]) == 1


def test_version_str_roundtrip() -> None:
    for text in ["0.1.0", "1.2.3.rc4"]:
        assert str(parse(text)) == text
