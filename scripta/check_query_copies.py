#!/usr/bin/env python3
"""Require the two highlight query copies to stay byte-identical.

`queries/highlights.scm` (tree-sitter CLI) and `languages/faber/highlights.scm`
(Zed) must agree exactly: they are generated as copies, and a drift between
them means the CLI and Zed surfaces silently highlight differently.
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
QUERY_COPY_PATHS = (
    REPO_ROOT / "queries" / "highlights.scm",
    REPO_ROOT / "languages" / "faber" / "highlights.scm",
)


def check_query_copies_agree() -> list[str]:
    issues: list[str] = []
    primary = QUERY_COPY_PATHS[0]
    if not primary.is_file():
        return [f"missing highlight query {primary.relative_to(REPO_ROOT)}"]
    expected = primary.read_bytes()
    for copy in QUERY_COPY_PATHS[1:]:
        if not copy.is_file():
            issues.append(f"missing highlight query {copy.relative_to(REPO_ROOT)}")
            continue
        if copy.read_bytes() != expected:
            issues.append(
                f"{copy.relative_to(REPO_ROOT)} differs from "
                f"{primary.relative_to(REPO_ROOT)}; the two highlight query "
                "copies must stay identical (regenerate instead of editing one)"
            )
    return issues


def main() -> int:
    issues = check_query_copies_agree()
    if issues:
        print("highlight query copies disagree:")
        for issue in issues:
            print(f"  - {issue}")
        return 1
    print(
        "highlight query copies ok ({})".format(
            " == ".join(str(path.relative_to(REPO_ROOT)) for path in QUERY_COPY_PATHS)
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
