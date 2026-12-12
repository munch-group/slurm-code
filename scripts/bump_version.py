#!/usr/bin/env python
"""Bump the version in pyproject.toml.

Only the ``version`` key of the ``[project]`` table is changed. Versions have
the form ``MAJOR.MINOR.PATCH`` with an optional release-candidate suffix
``.rcN``, which matches the tag patterns in .github/workflows.
"""
from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass, replace
from pathlib import Path

EPILOG = """
Examples:

  Development cycle (with release candidates):
    bump_version.py --minor --pre    # 0.22.0     -> 0.23.0.rc1
    bump_version.py --pre            # 0.23.0.rc1 -> 0.23.0.rc2
    bump_version.py --release        # 0.23.0.rc2 -> 0.23.0

  Standard version bumps (without prerelease):
    bump_version.py --major          # 0.22.0 -> 1.0.0
    bump_version.py --minor          # 0.22.0 -> 0.23.0
    bump_version.py --patch          # 0.22.0 -> 0.22.1

  Abandoning a release candidate for the next version:
    bump_version.py --patch          # 0.22.1.rc2 -> 0.22.2

Notes:
  - Give at most one of --major, --minor and --patch.
  - Bumping major or minor resets the lower components to 0.
  - --pre alone increments the rc number of a release candidate.
  - --release removes the rc suffix and cannot be combined with other flags.
"""

VERSION_RE = re.compile(
    r'^(?P<prefix>version\s*=\s*")'
    r"(?P<major>\d+)\.(?P<minor>\d+)\.(?P<patch>\d+)(?:\.rc(?P<rc>\d+))?"
    r'(?P<suffix>")',
    re.MULTILINE,
)


@dataclass(frozen=True)
class Version:
    """A ``MAJOR.MINOR.PATCH[.rcN]`` version."""

    major: int
    minor: int
    patch: int
    rc: int | None = None

    def __str__(self) -> str:
        base = f"{self.major}.{self.minor}.{self.patch}"
        return base if self.rc is None else f"{base}.rc{self.rc}"


def bump(version: Version, part: str | None, pre: bool, release: bool) -> Version:
    """Return the version that follows ``version``.

    Parameters
    ----------
    version :
        The current version.
    part :
        ``"major"``, ``"minor"``, ``"patch"`` or None.
    pre :
        Make the result a release candidate.
    release :
        Turn a release candidate into the final release.

    Returns
    -------
    :
        The new version.

    Raises
    ------
    ValueError
        If the flags are inconsistent with each other or with ``version``.
    """
    if release:
        if part or pre:
            raise ValueError("--release cannot be combined with other flags")
        if version.rc is None:
            raise ValueError(f"{version} is not a release candidate")
        return replace(version, rc=None)

    if part is None:
        if not pre:
            raise ValueError("Specify at least one flag")
        if version.rc is None:
            raise ValueError(
                f"{version} is a final release; use --pre with --major, "
                "--minor or --patch to start a release candidate for the next version"
            )
        return replace(version, rc=version.rc + 1)

    if part == "major":
        new = Version(version.major + 1, 0, 0)
    elif part == "minor":
        new = Version(version.major, version.minor + 1, 0)
    elif part == "patch":
        new = Version(version.major, version.minor, version.patch + 1)
    else:
        raise ValueError(f"Unknown version part: {part}")
    return replace(new, rc=1 if pre else None)


def find_project_version(content: str) -> re.Match[str]:
    """Find the ``version`` line of the ``[project]`` table in pyproject.toml text.

    Parameters
    ----------
    content :
        The text of pyproject.toml.

    Returns
    -------
    :
        The match for the version line.

    Raises
    ------
    ValueError
        If there is no ``[project]`` table or it has no matching version.
    """
    header = re.search(r"^\[project\][ \t]*$", content, re.MULTILINE)
    if header is None:
        raise ValueError("No [project] table found")
    next_table = re.compile(r"^\[", re.MULTILINE).search(content, header.end())
    end = next_table.start() if next_table else len(content)
    match = VERSION_RE.search(content, header.end(), end)
    if match is None:
        raise ValueError("No version of the form X.Y.Z[.rcN] in the [project] table")
    return match


def bump_file(path: Path, part: str | None, pre: bool, release: bool) -> tuple[Version, Version]:
    """Bump the ``[project]`` version in ``path`` in place.

    Parameters
    ----------
    path :
        Path to pyproject.toml.
    part, pre, release :
        As for `bump`.

    Returns
    -------
    :
        The old and the new version.
    """
    content = path.read_text()
    match = find_project_version(content)
    old = Version(
        int(match["major"]),
        int(match["minor"]),
        int(match["patch"]),
        int(match["rc"]) if match["rc"] else None,
    )
    new = bump(old, part, pre, release)
    line = f"{match['prefix']}{new}{match['suffix']}"
    path.write_text(content[: match.start()] + line + content[match.end() :])
    return old, new


def main(argv: list[str] | None = None) -> int:
    """Command-line entry point."""
    parser = argparse.ArgumentParser(
        description="Semantic versioning bump of the [project] version in pyproject.toml",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parts = parser.add_mutually_exclusive_group()
    parts.add_argument("--major", dest="part", action="store_const", const="major",
                       help="Bump major version number")
    parts.add_argument("--minor", dest="part", action="store_const", const="minor",
                       help="Bump minor version number")
    parts.add_argument("--patch", dest="part", action="store_const", const="patch",
                       help="Bump patch version number")
    parser.add_argument("--pre", action="store_true", help="Add or bump release-candidate suffix")
    parser.add_argument("--release", action="store_true", help="Remove release-candidate suffix")
    parser.add_argument("--file", type=Path, default=Path("pyproject.toml"),
                        help="File to edit (default: pyproject.toml)")
    args = parser.parse_args(argv)

    try:
        old, new = bump_file(args.file, args.part, args.pre, args.release)
    except (ValueError, OSError) as err:
        print(f"Error: {err}", file=sys.stderr)
        return 1
    print(f"Version bump: {old} -> {new} ({args.file})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
