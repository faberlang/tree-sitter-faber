#!/usr/bin/env python3
"""Parse every fixture with the pinned tree-sitter CLI; fail on any ERROR node.

Token-level drift in the generated grammar (for example a newer upstream glyph
the grammar does not tokenize yet) shows up here as an ERROR node and a
non-zero `tree-sitter parse` exit, even when the highlight contract fixtures
happen to avoid the construct.
"""

from __future__ import annotations

import sys
import xml.etree.ElementTree as ET
from pathlib import Path

from check_highlight_contract import REPO_ROOT, run_tree_sitter_xml

FIXTURES_DIR = REPO_ROOT / "fixtures"


def main() -> int:
    if not FIXTURES_DIR.is_dir():
        print(f"error: missing fixtures directory {FIXTURES_DIR}", file=sys.stderr)
        return 1
    fixtures = sorted(FIXTURES_DIR.glob("*.fab"))
    if not fixtures:
        print("error: no fixtures found", file=sys.stderr)
        return 1

    issues: list[str] = []
    for path in fixtures:
        source = path.read_text(encoding="utf-8")
        try:
            root = run_tree_sitter_xml(REPO_ROOT, source)
        except Exception as err:  # noqa: BLE001 - reported per fixture below
            issues.append(f"{path.name}: parse failed: {err}")
            continue
        errors = sum(1 for _ in root.iter("ERROR"))
        missing = sum(1 for _ in root.iter("MISSING"))
        if errors or missing:
            issues.append(
                f"{path.name}: {errors} ERROR / {missing} MISSING node(s)"
            )

    if issues:
        print("fixture parse failures:")
        for issue in issues:
            print(f"  - {issue}")
        return 1
    print(f"fixture parse ok ({len(fixtures)} file(s), 0 ERROR / 0 MISSING nodes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
