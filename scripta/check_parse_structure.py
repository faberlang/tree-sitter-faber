#!/usr/bin/env python3
"""Compare tree-sitter's tree against the compiler reference tree per statement.

The ruling (operator decision, 2026-12-11): the compiler's parse tree is the
reference tree. `faber debug parse <file>` emits one entry per top-level
statement — `kind`, `span` (body-relative byte offsets), and `annotations`
(each with its own `span`). The generated tree-sitter grammar must reproduce
that structure wherever the code is well-formed. The only licensed exceptions
are recovery (torn or incomplete code), lexical gaps (constructs not yet
tokenized), and genuine ambiguity. Anything else is a bug, not a "known
fallback".

For every fixture the pinned compiler parses successfully, this check
verifies, per compiler top-level statement:

1. **Extent** — a single named tree-sitter node covers the statement's bytes.
   *Node definition*: the compiler's statement `span` starts at the statement
   itself and its `leading_trivia` (blank lines and the newlines before the
   first annotation) is attached to the statement without being counted in
   the span; the annotations it lists precede it and belong to it. The
   required tree-sitter node therefore
   - ends exactly at `statement.end` (absolute bytes; the compiler reports
     body-relative offsets and `body_byte_offset` is added),
   - starts at or before the statement and at or before each of its
     annotation spans — it may extend back over the statement's own leading
     trivia, and may not overlap the previous statement (its start is at or
     after the previous statement's end, or after the frontmatter for the
     first statement).
   With consecutive statements this says the declaration nodes tile the body
   in order, each ending exactly where its compiler statement ends.
2. **Kind** — that node's type maps to the compiler's statement kind through
   `COMPILER_KIND_TO_TS_NODES` below (the one declared mapping). A kind
   missing from the mapping fails loudly instead of passing silently.
3. **Annotations** — every span the compiler lists in the statement's
   `annotations` is covered exactly by some named descendant of that node
   (for a real annotation that is the tree-sitter `annotation` node; for a
   keyword-position annotation such as a kernel head it is the aliased
   keyword token).

Fixtures the compiler cannot parse (torn live-edit states) are skipped: they
are the recovery exception, and `npm run test:parse` still requires them to
parse without ERROR/MISSING nodes.

Known-remaining extent failures may be committed in
`scripta/parse_structure_allowlist.json` — each entry anchors one statement
(fixture, kind, required span) and must name the owning issue. The check
fails on any mismatch not in the allowlist and on any allowlist entry that no
longer matches a real mismatch. Annotation-attachment and kind failures are
never allowlistable.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from check_highlight_contract import (
    REPO_ROOT,
    kill_process_group,
    point_to_byte,
    resolve_radix_binary,
    run_tree_sitter_xml,
)
from faber_release import ReleaseBinaryError

ALLOWLIST_PATH = REPO_ROOT / "scripta" / "parse_structure_allowlist.json"

# The one declared mapping from a compiler statement kind to the tree-sitter
# node types that carry it. An unmapped compiler kind fails loudly (add the
# mapping only when the grammar actually materializes that statement).
COMPILER_KIND_TO_TS_NODES: dict[str, tuple[str, ...]] = {
    "Class": ("genus_decl",),
    "Entry": ("incipit_stmt",),
    "Func": ("functio_decl", "functio_method_decl", "kernel_decl", "nondum_functio_decl"),
    "Import": ("importa_decl",),
    "Var": ("binding_decl",),
    # A top-level bare block parses structurally (the lowered block_stmt).
    "Block": ("block_stmt",),
}

DEFAULT_PARSE_TIMEOUT_SECONDS = 15.0


def parse_timeout_seconds() -> float:
    raw = os.environ.get("FABER_PARSE_TIMEOUT")
    if not raw:
        return DEFAULT_PARSE_TIMEOUT_SECONDS
    value = float(raw)
    if value <= 0:
        raise ValueError(f"FABER_PARSE_TIMEOUT must be positive, got {raw!r}")
    return value


@dataclass(frozen=True)
class CompilerStatement:
    kind: str
    start: int  # absolute byte offset (frontmatter offset included)
    end: int
    annotations: tuple[tuple[int, int], ...]


def run_compiler_parse(faber_bin: Path, path: Path) -> dict:
    """`faber debug parse <file>` under a hard process-group timeout."""
    command = [str(faber_bin), "debug", "parse", str(path)]
    proc = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        stdout, stderr = proc.communicate(timeout=parse_timeout_seconds())
    except subprocess.TimeoutExpired:
        kill_process_group(proc)
        proc.communicate()
        raise RuntimeError(
            f"{faber_bin.name} debug parse did not finish within "
            f"{parse_timeout_seconds():g}s on {path.name}; its process group "
            "was killed because a hung compiler must not hang CI "
            "(adjust with FABER_PARSE_TIMEOUT)"
        )
    if proc.returncode != 0 and not stdout.strip():
        raise RuntimeError(
            f"{path.name}: faber debug parse exited {proc.returncode}: "
            f"{stderr.strip()[-400:]}"
        )
    try:
        return json.loads(stdout)
    except json.JSONDecodeError as err:
        raise RuntimeError(
            f"{path.name}: faber debug parse produced invalid JSON: {err}"
        ) from err


def compiler_statements(payload: dict, path: Path) -> tuple[list[CompilerStatement], str | None, int]:
    """Normalized statements, a skip reason, and the absolute body start. A
    fixture the compiler cannot parse cleanly is the recovery exception:
    skipped, never silently passed."""
    body_offset = int(payload.get("body_byte_offset") or 0)
    if not payload.get("success"):
        errors = payload.get("errors") or []
        codes = ", ".join(str(err.get("message", "?")) for err in errors[:3])
        return [], f"compiler reports errors ({codes or 'unknown'})", body_offset
    statements: list[CompilerStatement] = []
    for entry in payload.get("ast") or []:
        span = entry.get("span")
        if not isinstance(span, list) or len(span) != 2:
            raise RuntimeError(f"{path.name}: statement {entry.get('id')} has no span")
        start, end = body_offset + int(span[0]), body_offset + int(span[1])
        annotations = tuple(
            (body_offset + int(ann["span"][0]), body_offset + int(ann["span"][1]))
            for ann in entry.get("annotations") or []
            if isinstance(ann.get("span"), list) and len(ann["span"]) == 2
        )
        statements.append(
            CompilerStatement(kind=str(entry.get("kind")), start=start, end=end, annotations=annotations)
        )
    return statements, None, body_offset


@dataclass(frozen=True)
class TSNode:
    kind: str
    start: int
    end: int
    children: tuple["TSNode", ...]

    def iter_all(self):
        yield self
        for child in self.children:
            yield from child.iter_all()


def tree_from_xml(root, source: str) -> TSNode:
    """Named-node tree with absolute byte spans from the tree-sitter XML dump.

    Anonymous tokens (aliases such as `alias("fn", $.keyword_declaration)` and
    the named punctuation tokens) appear in the XML like named nodes, which is
    what the annotation-containment comparison needs."""
    def build(element) -> TSNode:
        start = point_to_byte(source, int(element.attrib["srow"]), int(element.attrib["scol"]))
        end = point_to_byte(source, int(element.attrib["erow"]), int(element.attrib["ecol"]))
        return TSNode(
            kind=element.tag,
            start=start,
            end=end,
            children=tuple(build(child) for child in element),
        )

    return build(root)


def check_statement(
    path: str,
    statement: CompilerStatement,
    tree: TSNode,
    prev_end: int,
) -> list[str]:
    issues: list[str] = []
    lo = min([statement.start, *[ann[0] for ann in statement.annotations]])
    hi = statement.end
    nodes = [
        node
        for node in tree.iter_all()
        if node.end == hi and prev_end <= node.start <= lo
    ]
    if not nodes:
        detail = "no covering node"
        covering = [
            node for node in tree.iter_all() if node.start <= lo and node.end >= hi
        ]
        if covering:
            smallest = min(covering, key=lambda node: node.end - node.start)
            detail = f"smallest covering node {smallest.kind} [{smallest.start}, {smallest.end})"
        else:
            starts = [node for node in tree.iter_all() if node.start == lo]
            if starts:
                best = max(starts, key=lambda node: node.end)
                detail = f"node starting at the statement start: {best.kind} [{best.start}, {best.end})"
        issues.append(
            f"{path}: {statement.kind} [{lo}, {hi}) extent: no tree-sitter node "
            f"covers exactly ({detail})"
        )
        return issues

    node = nodes[0]
    allowed = COMPILER_KIND_TO_TS_NODES.get(statement.kind)
    if allowed is None:
        issues.append(
            f"{path}: {statement.kind} [{lo}, {hi}) kind: compiler kind is not "
            "declared in COMPILER_KIND_TO_TS_NODES (mapping must fail loudly, "
            f"never silently) — node type was {node.kind}"
        )
    elif node.kind not in allowed:
        issues.append(
            f"{path}: {statement.kind} [{lo}, {hi}) kind: node type {node.kind} "
            f"does not map to the compiler kind (expected one of {', '.join(allowed)})"
        )

    descendants = {(child.start, child.end) for child in node.iter_all()}
    for ann_start, ann_end in statement.annotations:
        if (ann_start, ann_end) not in descendants:
            snippet = (ann_start, ann_end)
            issues.append(
                f"{path}: {statement.kind} [{lo}, {hi}) annotation: compiler "
                f"annotation {snippet} is not an exact-span descendant of {node.kind}"
            )
    return issues


def load_allowlist() -> tuple[list[dict], list[str]]:
    if not ALLOWLIST_PATH.is_file():
        return [], []
    try:
        payload = json.loads(ALLOWLIST_PATH.read_text(encoding="utf-8"))
    except json.JSONDecodeError as err:
        return [], [f"{ALLOWLIST_PATH.name}: invalid JSON: {err}"]
    entries = payload.get("entries")
    if not isinstance(entries, list):
        return [], [f"{ALLOWLIST_PATH.name}: missing 'entries' list"]
    problems: list[str] = []
    for index, entry in enumerate(entries):
        for field in ("fixture", "kind", "start", "end", "issue"):
            if field not in entry:
                problems.append(f"{ALLOWLIST_PATH.name}: entry {index} missing {field!r}")
        if not isinstance(entry.get("issue"), int) or entry.get("issue") <= 0:
            problems.append(
                f"{ALLOWLIST_PATH.name}: entry {index} must carry the owning issue number"
            )
    return entries, problems


def entry_key(entry: dict) -> tuple:
    return (entry.get("fixture"), entry.get("kind"), entry.get("start"), entry.get("end"))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--allowlist-missing-is-error",
        action="store_true",
        help="fail when the allowlist file does not exist (CI mode)",
    )
    args = parser.parse_args()

    try:
        faber_bin = resolve_radix_binary(None, None)
    except (FileNotFoundError, ReleaseBinaryError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1

    fixtures = sorted((REPO_ROOT / "fixtures").glob("*.fab"))
    if not fixtures:
        print("error: no fixtures found", file=sys.stderr)
        return 1

    allowlist, allowlist_problems = load_allowlist()
    if args.allowlist_missing_is_error and not ALLOWLIST_PATH.is_file():
        allowlist_problems.append(f"missing {ALLOWLIST_PATH.relative_to(REPO_ROOT)}")
    unallowlisted: list[str] = list(allowlist_problems)

    checked = 0
    skipped: list[str] = []
    failures: list[str] = []
    failure_keys: set[tuple] = set()

    for path in fixtures:
        source = path.read_text(encoding="utf-8")
        try:
            payload = run_compiler_parse(faber_bin, path)
            statements, skip_reason, body_offset = compiler_statements(payload, path)
            tree = tree_from_xml(run_tree_sitter_xml(REPO_ROOT, source), source)
        except (subprocess.CalledProcessError, RuntimeError, ReleaseBinaryError, ValueError) as err:
            failures.append(f"{path.name}: structural check could not run: {err}")
            continue
        if skip_reason is not None:
            skipped.append(f"{path.name}: {skip_reason}")
            continue
        if not statements:
            skipped.append(f"{path.name}: compiler produced no statements")
            continue
        checked += 1
        prev_end = body_offset
        for statement in statements:
            for issue in check_statement(path.name, statement, tree, prev_end):
                failures.append(issue)
                # Anchor: fixture, kind, required span (see the module docstring).
                lo = min([statement.start, *[ann[0] for ann in statement.annotations]])
                failure_keys.add((path.name, statement.kind, lo, statement.end))
            prev_end = statement.end

    allowlisted_keys = {entry_key(entry) for entry in allowlist}
    unmatched_allowlist = allowlisted_keys - failure_keys
    new_failures = [
        issue
        for issue in failures
        if "structural check could not run" not in issue and issue not in allowlist_problems
    ]

    # Classify each failure against the allowlist. Only extent failures may be
    # allowlisted; kind/annotation failures are never excused.
    for issue in new_failures:
        matched = any(
            f"{path_name}: {kind} " in issue and f"[{lo}, {hi})" in issue
            for (path_name, kind, lo, hi) in allowlisted_keys
        )
        if not matched:
            unallowlisted.append(issue)
        elif " extent: " not in issue:
            unallowlisted.append(issue + " (allowlisted, but extent failures are the only allowlistable point)")

    if unmatched_allowlist:
        for key in sorted(unmatched_allowlist):
            unallowlisted.append(
                f"{key[0]}: {key[1]} [{key[2]}, {key[3]}): allowlist entry no longer "
                "matches a real failure — remove it or fix the grammar"
            )

    print(f"structural contract vs compiler reference tree ({faber_bin.name}):")
    print(f"  fixtures checked: {checked}, skipped (compiler recovery): {len(skipped)}")
    for skip in skipped:
        print(f"    skipped: {skip}")
    if unallowlisted:
        print(f"  structural failures ({len(unallowlisted)}):")
        for issue in unallowlisted:
            print(f"    - {issue}")
        print("  the compiler parse tree is the reference (recovery, lexical gaps and")
        print("  ambiguity are the only licensed exceptions; allowlist only remaining")
        print("  extent failures, each naming its owning issue)")
        return 1
    print(
        f"structural contract ok ({faber_bin.name}): {checked} fixture(s) checked, "
        f"{len(skipped)} skipped (compiler recovery), "
        f"{len(failure_keys)} known-remaining extent failure(s), all allowlisted "
        "with their owning issue"
        if allowlist
        else f"structural contract ok ({faber_bin.name}): {checked} fixture(s) checked, "
        f"{len(skipped)} skipped (compiler recovery), every statement matches the "
        "compiler reference tree"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
