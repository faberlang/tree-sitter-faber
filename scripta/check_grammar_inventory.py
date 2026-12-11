#!/usr/bin/env python3
"""Check the upstream grammar coverage inventory against the pinned grammar rows.

Every rule id in `grammar/sources/grammar.jsonl` (faber-grammar/v1) must carry
exactly one disposition in `scripta/grammar_inventory.json`:

- `generated`: the generator consumes that row's production when emitting
  `grammar.js`. Proven by membership in `LOWERED_RULE_IDS` in
  `scripta/generate_grammar.py` — the check fails if either side of the match
  is missing (marked generated but not lowered, or lowered but not marked).
- `editor-owned`: deliberately not lowered from upstream (recovery behaviour,
  lexical gaps, ambiguity resolution, highlighting-only structure). Requires a
  non-empty `reason`; a `fixture` reference must point at an existing file.
- `pending`: not yet classified. Optional free-text `note`; an `assigned`
  reference marks rows already claimed by a scheduled lowering slice.

Fails when an upstream id has no inventory entry, an inventory entry names an
id that no longer exists upstream, an editor-owned row lacks its reason or
references a missing fixture, or a `generated` claim does not match the
generator's lowering set.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
INVENTORY_PATH = REPO_ROOT / "scripta" / "grammar_inventory.json"
INVENTORY_SCHEMA = "grammar-coverage-inventory/v1"
INVENTORY_TOP_LEVEL_KEYS = {"schema", "upstream", "rows"}
ENTRY_KEYS = {"disposition", "reason", "fixture", "note", "assigned"}
DISPOSITIONS = ("editor-owned", "generated", "pending")
ASSIGNED_RE = re.compile(r"^#\d+$")

# Family labels for the scheduled lowering slices, for the summary only.
ASSIGNED_LABELS = {
    "#9": "declaration lowering slice",
    "#10": "record construction / field assignment slice",
    "#11": "arithmetic/comparison expression slice",
}


def load_lowered_ids() -> frozenset[str]:
    """Rule ids the generator actually lowers (importable single source)."""
    import generate_grammar

    return frozenset(generate_grammar.LOWERED_RULE_IDS)


def load_inventory() -> dict:
    try:
        inventory = json.loads(INVENTORY_PATH.read_text(encoding="utf-8"))
    except json.JSONDecodeError as err:
        raise SystemExit(f"error: {INVENTORY_PATH}: not valid JSON: {err.msg} (line {err.lineno})")
    if not isinstance(inventory, dict):
        raise SystemExit(f"error: {INVENTORY_PATH}: top level must be a JSON object")
    return inventory


def check_entry(rule_id: str, entry: object, problems: list[str]) -> str | None:
    """Validate one inventory entry; returns the disposition when well-formed."""
    where = f"{rule_id}"
    if not isinstance(entry, dict):
        problems.append(f"{where}: entry must be a JSON object")
        return None
    unexpected = sorted(set(entry) - ENTRY_KEYS)
    if unexpected:
        problems.append(f"{where}: unknown entry field(s) {', '.join(unexpected)}")
    disposition = entry.get("disposition")
    if disposition not in DISPOSITIONS:
        problems.append(
            f"{where}: disposition must be one of {', '.join(DISPOSITIONS)} (got {disposition!r})"
        )
        return None
    if disposition == "editor-owned":
        reason = entry.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            problems.append(f"{where}: editor-owned entry needs a non-empty reason")
        fixture = entry.get("fixture")
        if fixture is not None:
            if not isinstance(fixture, str) or not fixture:
                problems.append(f"{where}: fixture must be a non-empty repo-relative path")
            elif not (REPO_ROOT / fixture).is_file():
                problems.append(f"{where}: fixture reference does not exist: {fixture}")
        if "assigned" in entry:
            problems.append(f"{where}: assigned is a pending-only field")
    elif disposition == "pending":
        assigned = entry.get("assigned")
        if assigned is not None:
            if not isinstance(assigned, str) or not ASSIGNED_RE.match(assigned):
                problems.append(f"{where}: assigned must look like '#<issue number>' (got {assigned!r})")
        if "reason" in entry or "fixture" in entry:
            problems.append(f"{where}: reason/fixture are editor-owned-only fields")
    else:  # generated
        if "assigned" in entry:
            problems.append(f"{where}: assigned is a pending-only field")
        if "reason" in entry or "fixture" in entry:
            problems.append(f"{where}: reason/fixture are editor-owned-only fields")
    return disposition


def main() -> int:
    from radix_vocab import UpstreamInputError, describe_source, load_grammar_rows, resolve_source_root

    try:
        source = resolve_source_root(None)
        rows = load_grammar_rows(source)
        lowered = load_lowered_ids()
        inventory = load_inventory()
    except (FileNotFoundError, UpstreamInputError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1

    problems: list[str] = []
    unexpected_top = sorted(set(inventory) - INVENTORY_TOP_LEVEL_KEYS)
    if unexpected_top:
        problems.append(f"unknown top-level field(s) {', '.join(unexpected_top)}")
    if inventory.get("schema") != INVENTORY_SCHEMA:
        problems.append(
            f"schema must be {INVENTORY_SCHEMA!r} (got {inventory.get('schema')!r})"
        )
    rows_map = inventory.get("rows")
    if not isinstance(rows_map, dict):
        problems.append("rows must be a JSON object keyed by rule id")
        rows_map = {}

    dispositions: dict[str, str] = {}
    for rule_id, entry in rows_map.items():
        disposition = check_entry(rule_id, entry, problems)
        if disposition is not None:
            dispositions[rule_id] = disposition

    upstream_ids = {row.id for row in rows}
    missing = sorted(upstream_ids - set(dispositions))
    stale = sorted(set(dispositions) - upstream_ids)
    if missing:
        listed = ", ".join(missing)
        problems.append(
            f"{len(missing)} upstream id(s) have no inventory entry "
            f"(new upstream rows must be reviewed first): {listed}"
        )
    if stale:
        listed = ", ".join(stale)
        problems.append(
            f"{len(stale)} inventory entry/entries name id(s) that no longer exist upstream: {listed}"
        )

    marked_generated = {rule_id for rule_id, d in dispositions.items() if d == "generated"}
    unproved = sorted(marked_generated - lowered)
    unlisted = sorted(lowered - marked_generated)
    if unproved:
        problems.append(
            f"{len(unproved)} id(s) marked generated but not lowered by generate_grammar.py "
            f"(LOWERED_RULE_IDS): {', '.join(unproved)}"
        )
    if unlisted:
        problems.append(
            f"{len(unlisted)} id(s) lowered by generate_grammar.py (LOWERED_RULE_IDS) but not marked "
            f"generated in the inventory: {', '.join(unlisted)}"
        )

    if problems:
        print("inventory check failures:")
        for problem in problems:
            print(f"  - {problem}")
        return 1

    counts = {name: 0 for name in DISPOSITIONS}
    for disposition in dispositions.values():
        counts[disposition] += 1
    assigned_counts: dict[str, int] = {}
    for rule_id, entry in rows_map.items():
        ref = entry.get("assigned") if isinstance(entry, dict) else None
        if dispositions.get(rule_id) == "pending" and isinstance(ref, str):
            assigned_counts[ref] = assigned_counts.get(ref, 0) + 1
    fixtures = sum(
        1
        for rule_id, entry in rows_map.items()
        if dispositions.get(rule_id) == "editor-owned" and isinstance(entry, dict) and "fixture" in entry
    )
    unassigned_pending = counts["pending"] - sum(assigned_counts.values())

    print(f"upstream: {describe_source(source)} ({len(rows)} rows)")
    print(f"inventory: {INVENTORY_PATH.relative_to(REPO_ROOT)}")
    print(f"  generated: {counts['generated']}")
    print(f"  editor-owned: {counts['editor-owned']} ({fixtures} with fixture references)")
    print(
        f"  pending: {counts['pending']} "
        f"({sum(assigned_counts.values())} assigned, {unassigned_pending} unassigned)"
    )
    for ref in sorted(assigned_counts):
        label = ASSIGNED_LABELS.get(ref, "")
        suffix = f" ({label})" if label else ""
        print(f"    {ref}: {assigned_counts[ref]} rows assigned{suffix}")
    if lowered:
        print(f"lowered by LOWERED_RULE_IDS: {', '.join(sorted(lowered))}")
    else:
        print("lowered by LOWERED_RULE_IDS: none (no upstream production is lowered yet)")
    print("ok: every upstream row has exactly one inventory disposition")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
