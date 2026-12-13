#!/usr/bin/env python3
"""Compare Radix lex tokens with tree-sitter leaves on Faber source files."""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

from check_query_copies import check_query_copies_agree
from faber_release import ReleaseBinaryError, pinned_faber_binary
from radix_vocab import fetch_pinned_corpus

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RADIX_ROOT = REPO_ROOT.parent / "radix"
TREE_SITTER_CLI = ("npx", "--yes", "tree-sitter-cli@0.24.7")
HIGHLIGHT_QUERY_PATHS = (
    REPO_ROOT / "queries" / "highlights.scm",
    REPO_ROOT / "languages" / "faber" / "highlights.scm",
)
INVALID_QUERY_NODE = "definitely_impossible_faber_node"

_LATIN_KEYWORD_SPELLINGS: set[str] | None = None

IGNORE_RADIX_KINDS = {
    "Eof",
    "Newline",
    "Error",
}

BOOLEAN_KINDS = {"Verum", "Falsum"}

VISIBILITY_ANNOTATION_NAMES = {"privata", "publica", "protecta"}

DECL_KEYWORD_KINDS = {
    "Discretio",
    "Fixum",
    "Functio",
    "Genus",
    "Implendum",
    "Importa",
    "Magnitudo",
    "Ordo",
    "Proba",
    "Probandum",
    "Sit",
    "Typus",
    "Varia",
    "Abstractus",
    "Ceteri",
    "Curata",
    "Errata",
    "Exitus",
    "Generis",
    "Iacit",
    "Immutata",
    "Nexum",
    "Optiones",
    "Prae",
    "Privata",
    "Protecta",
    "Publica",
    "Implet",
    "Sub",
    "Sponte",
}

CONTROL_KEYWORD_KINDS = {
    "Casu",
    "Ceterum",
    "Custodi",
    "Discerne",
    "Dum",
    "Elige",
    "Ergo",
    "Fac",
    "Itera",
    "Secus",
    "Si",
    "Sic",
    "Sin",
    "Perge",
    "Redde",
    "Rumpe",
    "Tacet",
    "Adfirma",
    "Cape",
    "Iace",
    "Mori",
    "Cede",
    "Ad",
    "Argumenta",
    "Cura",
    "Emitte",
    "Incipiet",
    "Incipit",
    "Meus",
    "Tuus",
}

BUILTIN_TYPE_WORDS = set(
    json.loads((REPO_ROOT / "scripta" / "vocabulary.json").read_text(encoding="utf-8"))["builtin_type"]
)


@dataclass(frozen=True)
class Leaf:
    start: int
    end: int
    kind: str


def point_to_byte(source: str, row: int, col: int) -> int:
    offset = 0
    for line in source.splitlines(keepends=True)[:row]:
        offset += len(line.encode("utf-8"))
    line = source.splitlines(keepends=True)[row] if row < len(source.splitlines(keepends=True)) else ""
    line_bytes = line.encode("utf-8")
    return offset + min(col, len(line_bytes))


def slice_bytes(source: str, start: int, end: int) -> str:
    return source.encode("utf-8")[start:end].decode("utf-8")


def char_to_byte(source: str, index: int) -> int:
    return len(source[:index].encode("utf-8"))


def radix_root(explicit: Path | None) -> Path:
    if explicit is not None:
        return explicit.resolve()
    env = os.environ.get("RADIX_ROOT")
    if env:
        return Path(env).resolve()
    return DEFAULT_RADIX_ROOT.resolve()


def resolve_radix_binary(faber_bin: Path | None, radix_root_arg: Path | None) -> Path:
    """Oracle binary resolution: --faber-bin/$FABER_BIN > checkout > release pin.

    A maintainer `--radix-root`/`$RADIX_ROOT` checkout keeps working (the binary
    is `<root>/target/debug/radix`, as before) but is never required: without
    one, the oracle is the pinned public release binary from
    `faber_release.py` (sha256-verified, cached under `.faber-bin/`).
    """
    if faber_bin is not None:
        return faber_bin.resolve()
    env_bin = os.environ.get("FABER_BIN")
    if env_bin:
        return Path(env_bin).resolve()
    if radix_root_arg is not None or os.environ.get("RADIX_ROOT"):
        binary = radix_root(radix_root_arg) / "target" / "debug" / "radix"
        if not binary.is_file():
            raise FileNotFoundError(
                f"missing radix binary at {binary}; build with cargo build -p radix --bin radix "
                "(or unset RADIX_ROOT to use the pinned public release oracle)"
            )
        return binary
    return pinned_faber_binary()


def corpus_root(explicit: Path | None) -> Path:
    """Corpus sample resolution: explicit > $FABER_CORPUS_ROOT > checkout > pin.

    Same precedence spirit as the binary: an explicit path or the maintainer
    `$RADIX_ROOT` checkout wins; otherwise the audited corpus sample comes from
    the pinned public export (`radix_vocab.CORPUS_AUDIT_PATHS`), so nothing in
    CI reads a private checkout.
    """
    if explicit is not None:
        return explicit.resolve()
    env = os.environ.get("FABER_CORPUS_ROOT")
    if env:
        return Path(env).resolve()
    if os.environ.get("RADIX_ROOT"):
        return radix_root(None) / "corpus"
    pinned = fetch_pinned_corpus()
    if not pinned.is_dir():
        raise FileNotFoundError(f"missing pinned corpus directory: {pinned}")
    return pinned


def peel_frontmatter(source: str) -> tuple[str, int]:
    if not source.startswith("+++"):
        return source, 0
    lines = source.splitlines(keepends=True)
    if not lines or not lines[0].startswith("+++"):
        return source, 0
    # The opening delimiter may carry a language tag (`+++ toml`), and the
    # closing one names the code language (`+++ faber`) — the compiler and the
    # generated grammar both accept the tagged form (pinned corpus uses it).
    cursor = len(lines[0])
    for line in lines[1:]:
        if line.strip("\r\n").startswith("+++"):
            return source[cursor + len(line) :], cursor + len(line)
        cursor += len(line)
    return source, 0


def normalize_radix_kind(raw: str) -> tuple[str, str | None]:
    if raw.startswith("Ident(") or raw.startswith("Underscore("):
        return "identifier", None
    if raw.startswith("Integer(") or raw.startswith("Float(") or raw.startswith("FloatText"):
        return "number", None
    if raw.startswith("String(") or raw.startswith("AsciiString(") or raw.startswith("BacktickString("):
        return "string", None
    if raw.startswith("OctetiString("):
        return "octeti_string", None
    if raw.startswith("LineComment("):
        return "line_comment", None
    if raw.startswith("RetiredGlyph"):
        # 1.35 scans retired glyphs (`≤ ≥ ⤒ ⤓ ᵀ · ≠`) only to emit a
        # retirement diagnostic; the generated grammar does not tokenize them.
        return "ignore", None

    base = raw.split("(", 1)[0]
    if base in IGNORE_RADIX_KINDS:
        return "ignore", None
    if base in BOOLEAN_KINDS:
        return "boolean", None
    if base == "At" or raw == "At":
        return "operator", None
    if base in DECL_KEYWORD_KINDS:
        return "keyword_declaration", None
    if base in CONTROL_KEYWORD_KINDS:
        return "keyword_control", None
    if base.endswith("String"):
        return "string", None
    if base in {
        "LParen",
        "RParen",
        "LBrace",
        "RBrace",
        "LBracket",
        "RBracket",
        "Comma",
        "Colon",
        "Semicolon",
    }:
        return "punctuation", None
    if base in {
        "Plus",
        "Minus",
        "Star",
        "Slash",
        "Percent",
        "Dot",
        "DotDot",
        "Ellipsis",
        "Bang",
        "Question",
        "Maximum",
        "Minimum",
        "Therefore",
        "AwaitAssign",
        "Transfer",
        "MiddleDot",
        "Cross",
        "CircledTimes",
        "CircledDot",
        "CircledDivide",
        "Obelus",
        "Transpose",
        "Nabla",
        "Cap",
        "ElementOf",
        "NotElementOf",
        "UpTack",
        "Check",
        "Ballot",
        "Pilcrow",
        # 1.35 scan surface (probe of `faber debug lex` over every glyph in
        # SCAN_GLYPH_LITERALS): quantifiers, set ordering/comparison, radical
        # and rounding brackets, coalesce, negation, shaped conversion.
        "Coalesce",
        "ForAll",
        "Exists",
        "Pi",
        "Sigma",
        "Subset",
        "Supset",
        "SubsetEq",
        "SupsetEq",
        "SquareBelow",
        "SquareAbove",
        "SquareBelowEq",
        "SquareAboveEq",
        "Satisfies",
        "NotSatisfies",
        "LogicalNot",
        "SinkInto",
        "RadicalSqrt",
        "RadicalCbrt",
        "RadicalFourth",
        "CeilOpen",
        "CeilClose",
        "FloorOpen",
        "FloorClose",
    } or base.startswith(
        ("Eq", "Lt", "Gt", "Bang", "Question", "Bitwise", "Post", "Arrow", "Exit", "Assign", "Cup", "Conversio", "Verte", "Approx", "Fuzzy")
    ):
        return "operator", None
    if base.endswith(")"):
        base = raw.split("(", 1)[0]
    return "keyword_other", base


def latin_keyword_spellings() -> tuple[set[str], set[str]]:
    """Keyword + boolean spellings: Latin registry plus the en/la locale packs.

    The radix `lex` CLI (no locale pack) deliberately returns every registered
    keyword as `Ident` — the parser claims keywords by identity. The tree-sitter
    grammar classifies them as keywords (and `verum`/`falsum` as booleans), so
    the contract comparison must do the same on the radix side, using the same
    registry and locale packs the grammar generator reads (the union vocabulary;
    locale surfaces are sealed in Radix but not in a context-free grammar).
    """
    global _LATIN_KEYWORD_SPELLINGS
    if _LATIN_KEYWORD_SPELLINGS is None:
        from radix_vocab import load_vocabulary, resolve_source_root

        # Mirror generate_grammar.py exactly: annotation names/modifiers are
        # NOT keyword rules in the grammar (they lex as annotation nodes and
        # normalize to `type_or_ident`, except visibility names).
        # resolve_source_root: $RADIX_ROOT checkout when set, otherwise the
        # pinned public export — never a private-checkout default path.
        vocab = load_vocabulary(resolve_source_root(None))
        _LATIN_KEYWORD_SPELLINGS = (
            set(
                vocab["keyword_control"]
                + vocab["keyword_declaration"]
                + vocab["keyword_other"]
            ),
            set(vocab["boolean"]),
        )
    return _LATIN_KEYWORD_SPELLINGS


def radix_kind_for_ident(text: str, span_text: str) -> str:
    _keywords, _booleans = latin_keyword_spellings()
    if span_text in _booleans:
        return "boolean"
    if span_text in _keywords:
        return "keyword"
    if span_text in BUILTIN_TYPE_WORDS:
        return "builtin_type"
    return "identifier"


DEFAULT_LEX_TIMEOUT_SECONDS = 15.0


def lex_timeout_seconds() -> float:
    raw = os.environ.get("FABER_LEX_TIMEOUT")
    if not raw:
        return DEFAULT_LEX_TIMEOUT_SECONDS
    value = float(raw)  # ValueError propagates as a loud per-file issue
    if value <= 0:
        raise ValueError(f"FABER_LEX_TIMEOUT must be positive, got {raw!r}")
    return value


def kill_process_group(proc: subprocess.Popen) -> None:
    """SIGKILL the whole process group (start_new_session makes pgid == pid)."""
    try:
        if hasattr(os, "killpg"):
            os.killpg(proc.pid, signal.SIGKILL)
        else:  # pragma: no cover - non-POSIX fallback
            proc.kill()
    except ProcessLookupError:
        pass


def run_radix_lex(radix_bin: Path, body: str) -> list[Leaf]:
    """Lex `body` with the oracle binary under a hard timeout.

    The oracle command is `faber debug lex` (the top-level `lex` command was
    removed after 1.24; it lives on under `faber debug`, same JSON document
    shape). The binary runs in its own process group so a hung dump (some
    compiler checks hang on pathological inputs) cannot hang CI: on timeout
    the whole group is SIGKILLed and the check fails with a clear message.
    """
    timeout = lex_timeout_seconds()
    command = [str(radix_bin), "debug", "lex", "-"]
    proc = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        stdout, stderr = proc.communicate(input=body, timeout=timeout)
    except subprocess.TimeoutExpired:
        kill_process_group(proc)
        proc.communicate()
        raise RuntimeError(
            f"{radix_bin.name} debug lex did not finish within {timeout:g}s; "
            "its process group was killed because a hung lexer must not hang CI "
            "(adjust with FABER_LEX_TIMEOUT)"
        )
    if proc.returncode != 0:
        raise subprocess.CalledProcessError(proc.returncode, command, output=stdout, stderr=stderr)
    try:
        payload = json.loads(stdout)
    except json.JSONDecodeError as err:
        raise RuntimeError(
            f"{radix_bin.name} debug lex produced invalid JSON: {err}"
        ) from err

    tokens = [
        token
        for token in payload["tokens"]
        if token["span"][0] >= 0 and token["span"][1] > token["span"][0]
        and normalize_radix_kind(token["kind"])[0] != "ignore"
    ]
    leaves: list[Leaf] = []
    prev_was_at = False
    in_braced_annotation = False
    prev_raw = ""
    for index, token in enumerate(tokens):
        kind_raw = token["kind"]
        start = token["span"][0]
        end = token["span"][1]
        kind, _ = normalize_radix_kind(kind_raw)
        if kind == "identifier":
            span_text = slice_bytes(body, start, end)
            next_text = (
                slice_bytes(body, tokens[index + 1]["span"][0], tokens[index + 1]["span"][1])
                if index + 1 < len(tokens)
                else ""
            )
            if in_braced_annotation and prev_raw in {"LBrace", "Comma"} and next_text == "=":
                # Braced-annotation field key (`@ cli { type = bool }`): the
                # grammar lexes it as annotation_modifier/identifier even when
                # the word is a keyword spelling in some locale (type, fragment).
                kind = "type_or_ident"
            elif prev_raw in {"Dot", "QuestionDot", "BangDot"}:
                # Member name: the grammar's `member_access` rule lexes the word
                # after `.`/`?.`/`!.` as an identifier, never a keyword.
                kind = "type_or_ident"
            elif prev_was_at:
                # Annotation-name position: the grammar lexes the word after
                # `@` as `known_annotation_name` → type_or_ident, except the
                # visibility names (privata/publica/protecta) which stay
                # keywords — mirror that contract on the radix side.
                kind = "keyword" if span_text in VISIBILITY_ANNOTATION_NAMES else "type_or_ident"
            else:
                kind = radix_kind_for_ident(span_text, span_text)
        leaves.append(Leaf(start, end, kind))
        if kind_raw == "LBrace" and index >= 2 and tokens[index - 2]["kind"] == "At":
            in_braced_annotation = True
        elif kind_raw == "RBrace":
            in_braced_annotation = False
        prev_was_at = kind_raw == "At"
        prev_raw = kind_raw
    return leaves


def run_tree_sitter_leaves(
    repo_root: Path,
    source: str,
    *,
    temp_dir: Path | None = None,
    tree_sitter_cli: tuple[str, ...] = TREE_SITTER_CLI,
) -> list[Leaf]:
    root = run_tree_sitter_xml(
        repo_root,
        source,
        temp_dir=temp_dir,
        tree_sitter_cli=tree_sitter_cli,
    )
    leaves: list[Leaf] = []
    skip = {
        "faber_newline",
        "program",
        "frontmatter",
        "annotation",
        "braced_annotation",
        "annotation_field",
        "annotation_arguments",
        "annotation_argument",
        "annotation_name",
        "member_access",
        "grouped_expr",
    }
    # The lowered declaration rules (scripta/generate_grammar.py) are
    # structural wrappers around the same token leaves; descend into them so
    # the leaf-kind comparison stays token-for-token against the radix lexer.
    try:
        import generate_grammar

        skip = set(skip) | set(generate_grammar.LOWERED_RULE_IDS)
    except ImportError:
        pass

    for element in root.iter():
        kind = element.tag
        if kind in skip:
            continue
        if "srow" not in element.attrib:
            continue
        start = point_to_byte(source, int(element.attrib["srow"]), int(element.attrib["scol"]))
        end = point_to_byte(source, int(element.attrib["erow"]), int(element.attrib["ecol"]))
        if end <= start:
            continue
        leaves.append(Leaf(start, end, kind))

    leaves.sort(key=lambda leaf: (leaf.start, leaf.end, leaf.kind))
    return leaves


def run_tree_sitter_xml(
    repo_root: Path,
    source: str,
    *,
    temp_dir: Path | None = None,
    tree_sitter_cli: tuple[str, ...] = TREE_SITTER_CLI,
) -> ET.Element:
    with tempfile.NamedTemporaryFile(
        "w",
        suffix=".fab",
        delete=False,
        dir=temp_dir,
        encoding="utf-8",
    ) as handle:
        handle.write(source)
        temp_path = Path(handle.name)

    try:
        proc = subprocess.run(
            [*tree_sitter_cli, "parse", "-x", str(temp_path)],
            cwd=repo_root,
            check=True,
            capture_output=True,
            text=True,
        )
        xml_text = proc.stdout
        if "<?xml" not in xml_text:
            raise RuntimeError("tree-sitter XML output missing")

        return ET.fromstring(xml_text[xml_text.index("<?xml") :])
    finally:
        temp_path.unlink(missing_ok=True)


def element_start(source: str, element: ET.Element) -> int:
    return point_to_byte(source, int(element.attrib["srow"]), int(element.attrib["scol"]))


def element_end(source: str, element: ET.Element) -> int:
    return point_to_byte(source, int(element.attrib["erow"]), int(element.attrib["ecol"]))


def summarize_process_output(stdout: str, stderr: str) -> str:
    output = "\n".join(part.strip() for part in (stdout, stderr) if part.strip())
    if not output:
        return "no command output"
    return output[-1200:]


def run_highlight_query(query_path: Path, files: list[Path]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [*TREE_SITTER_CLI, "query", str(query_path), *[str(path) for path in files]],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    )


def check_highlight_queries(files: list[Path]) -> list[str]:
    issues: list[str] = []
    if not files:
        return ["no Faber files selected for highlight query validation"]

    for query_path in HIGHLIGHT_QUERY_PATHS:
        if not query_path.is_file():
            issues.append(f"missing highlight query file {query_path.relative_to(REPO_ROOT)}")
            continue
        try:
            run_highlight_query(query_path, files)
        except subprocess.CalledProcessError as err:
            detail = summarize_process_output(err.stdout, err.stderr)
            issues.append(f"{query_path.relative_to(REPO_ROOT)} failed tree-sitter query validation: {detail}")
    return issues


def check_invalid_highlight_query_probe(files: list[Path]) -> list[str]:
    if not files:
        return ["no Faber files selected for invalid highlight query probe"]

    with tempfile.NamedTemporaryFile("w", suffix=".scm", delete=False, encoding="utf-8") as handle:
        handle.write(f"({INVALID_QUERY_NODE}) @error\n")
        query_path = Path(handle.name)

    try:
        proc = subprocess.run(
            [*TREE_SITTER_CLI, "query", str(query_path), str(files[0])],
            cwd=REPO_ROOT,
            check=False,
            capture_output=True,
            text=True,
        )
    finally:
        query_path.unlink(missing_ok=True)

    output = f"{proc.stdout}\n{proc.stderr}"
    if proc.returncode == 0:
        return ["invalid highlight query probe unexpectedly passed"]
    if f"Invalid node type {INVALID_QUERY_NODE}" not in output:
        return [f"invalid highlight query probe failed with unexpected diagnostic: {summarize_process_output(proc.stdout, proc.stderr)}"]
    return []


def normalize_compare_kind(kind: str, text: str | None = None) -> str:
    if kind.startswith("keyword_"):
        return "keyword"
    if kind in {"ascii_string", "backtick_string", "octeti_string", "guillemet_string"}:
        return "string"
    if kind == "known_annotation_name" and text in VISIBILITY_ANNOTATION_NAMES:
        return "keyword"
    if kind in {
        "identifier",
        "builtin_type",
        "annotation_value_type",
        "known_annotation_name",
        "annotation_modifier",
    }:
        return "type_or_ident"
    if kind in {"hash", "at_sign", "eq_sign"}:
        return "operator"
    if kind in {"lbrace", "rbrace", "comma_sign"}:
        return "punctuation"
    return kind


def compare_leaves(path: Path, source: str, radix_leaves: list[Leaf], ts_leaves: list[Leaf]) -> list[str]:
    issues: list[str] = []
    radix_kinds = [normalize_compare_kind(leaf.kind) for leaf in radix_leaves]
    ts_kinds = [
        normalize_compare_kind(leaf.kind, slice_bytes(source, leaf.start, leaf.end))
        for leaf in ts_leaves
    ]

    if radix_kinds != ts_kinds:
        mismatch_at = next(
            (index for index, pair in enumerate(zip(radix_kinds, ts_kinds)) if pair[0] != pair[1]),
            min(len(radix_kinds), len(ts_kinds)),
        )
        issues.append(
            f"{path}: kind sequence mismatch at index {mismatch_at}: "
            f"radix={radix_kinds[max(0, mismatch_at - 2) : mismatch_at + 3]} "
            f"tree-sitter={ts_kinds[max(0, mismatch_at - 2) : mismatch_at + 3]}"
        )
    return issues


def multiline_braced_annotation_ranges(source: str) -> list[tuple[int, int]]:
    ranges: list[tuple[int, int]] = []
    pattern = re.compile(r"@\s+[A-Za-z_][A-Za-z0-9_]*\s*\{", re.MULTILINE)
    for match in pattern.finditer(source):
        depth = 0
        for index in range(match.end() - 1, len(source)):
            char = source[index]
            if char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    end = index + 1
                    if "\n" in source[match.start() : end]:
                        ranges.append((match.start(), end))
                    break
    return ranges


def check_structural_annotation_contract(path: Path, source: str, root: ET.Element) -> list[str]:
    issues: list[str] = []
    expected_ranges = multiline_braced_annotation_ranges(source)
    if not expected_ranges:
        return issues

    braced_nodes = [element for element in root.iter("braced_annotation")]
    for start, end in expected_ranges:
        snippet = source[start:end].splitlines()[0].strip()
        brace_start = source.index("{", start, end)
        brace_start_byte = char_to_byte(source, brace_start)
        end_byte = char_to_byte(source, end)
        containing = [
            element
            for element in braced_nodes
            if element_start(source, element) <= brace_start_byte
            and element_end(source, element) >= end_byte
        ]
        if not containing:
            issues.append(
                f"{path}: multiline braced annotation {snippet!r} did not parse as braced_annotation"
            )
            continue
        fields = list(containing[0].iter("annotation_field"))
        expected_field_count = source[start:end].count("=")
        if len(fields) < expected_field_count:
            issues.append(
                f"{path}: multiline braced annotation {snippet!r} parsed {len(fields)} annotation_field node(s), expected at least {expected_field_count}"
            )
    return issues


def textmate_annotation_tokens() -> tuple[list[tuple[str, str, tuple[str, ...]]], list[str]]:
    grammar_path = REPO_ROOT / "grammars" / "fab.tmLanguage.json"
    fixture_path = REPO_ROOT / "fixtures" / "annotations.fab"
    grammar = json.loads(grammar_path.read_text(encoding="utf-8"))
    repository = grammar["repository"]
    annotation = repository["annotation"]
    issues: list[str] = []

    if "match" in annotation:
        issues.append("TextMate annotation rule still uses whole-line match")
    if "begin" not in annotation or "end" not in annotation:
        issues.append("TextMate annotation rule must use begin/end")
    if issues:
        return [], issues

    tokens: list[tuple[str, str, tuple[str, ...]]] = []
    for line in fixture_path.read_text(encoding="utf-8").splitlines():
        if not line.lstrip().startswith("@"):
            continue
        at_index = line.index("@")
        scopes = ("source.faber", annotation["name"])
        if "beginCaptures" in annotation:
            capture = annotation["beginCaptures"].get("0", {})
            capture_name = capture.get("name")
            if capture_name:
                tokens.append((line, "@", scopes + (capture_name,)))
        tokens.extend(tokenize_textmate_patterns(repository, annotation.get("patterns", []), line, at_index + 1, scopes))
    return tokens, issues


def tokenize_textmate_patterns(
    repository: dict,
    patterns: list[dict],
    line: str,
    start: int,
    scopes: tuple[str, ...],
) -> list[tuple[str, str, tuple[str, ...]]]:
    tokens: list[tuple[str, str, tuple[str, ...]]] = []
    pos = start
    while pos < len(line):
        match = first_textmate_match(repository, patterns, line, pos, scopes)
        if match is None:
            pos += 1
            continue
        text, token_scopes, end = match
        tokens.append((line, text, token_scopes))
        pos = max(end, pos + 1)
    return tokens


def first_textmate_match(
    repository: dict,
    patterns: list[dict],
    line: str,
    pos: int,
    scopes: tuple[str, ...],
) -> tuple[str, tuple[str, ...], int] | None:
    for pattern in patterns:
        include = pattern.get("include")
        if include:
            if not include.startswith("#"):
                continue
            rule = repository[include[1:]]
            nested = rule.get("patterns", [rule])
            match = first_textmate_match(repository, nested, line, pos, scopes)
            if match is not None:
                return match
            continue

        if "match" in pattern:
            compiled = re.compile(pattern["match"])
            found = compiled.match(line, pos)
            if found is None or found.end() <= pos:
                continue
            return found.group(0), scopes + (pattern["name"],), found.end()

        if "begin" in pattern and "end" in pattern:
            begin = re.compile(pattern["begin"])
            found = begin.match(line, pos)
            if found is None:
                continue
            end = re.compile(pattern["end"]).search(line, found.end())
            token_end = end.end() if end is not None else len(line)
            return line[pos:token_end], scopes + (pattern["name"],), token_end
    return None


def check_textmate_annotation_scopes() -> list[str]:
    tokens, issues = textmate_annotation_tokens()
    if issues:
        return issues

    expected = [
        ("@ json", "@", "keyword.operator.faber"),
        ("@ json", "json", "entity.other.attribute-name.faber"),
        ("@ nondum", "nondum", "entity.other.attribute-name.faber"),
        ("@ privata", "privata", "entity.other.attribute-name.faber"),
        ('    @ json { nomen = "wire" }', "json", "entity.other.attribute-name.faber"),
        ('    @ json { nomen = "wire" }', "nomen", "variable.parameter.faber"),
        ('    @ json { nomen = "wire" }', '"wire"', "string.quoted.double.faber"),
        ('@ cli "demo"', "cli", "entity.other.attribute-name.faber"),
        ('@ cli "demo"', '"demo"', "string.quoted.double.faber"),
        ('@ versio "0.1.0"', "versio", "entity.other.attribute-name.faber"),
        ('@ versio "0.1.0"', '"0.1.0"', "string.quoted.double.faber"),
        (
            '@ optio verbose longum "verbose" typus bivalens descriptio "Verbose output"',
            "optio",
            "entity.other.attribute-name.faber",
        ),
        (
            '@ optio verbose longum "verbose" typus bivalens descriptio "Verbose output"',
            "longum",
            "variable.parameter.faber",
        ),
        (
            '@ optio verbose longum "verbose" typus bivalens descriptio "Verbose output"',
            "descriptio",
            "variable.parameter.faber",
        ),
        (
            '@ optio verbose longum "verbose" typus bivalens descriptio "Verbose output"',
            '"Verbose output"',
            "string.quoted.double.faber",
        ),
    ]
    for line, text, scope in expected:
        if not any(
            token_line == line
            and token_text == text
            and "meta.annotation.faber" in token_scopes
            and scope in token_scopes
            for token_line, token_text, token_scopes in tokens
        ):
            issues.append(
                f"TextMate annotation scope missing on {line!r} for {text!r}: expected {scope}"
            )
    return issues


def check_vocabulary_contract() -> list[str]:
    vocab_path = REPO_ROOT / "scripta" / "vocabulary.json"
    vocab = json.loads(vocab_path.read_text(encoding="utf-8"))
    issues: list[str] = []

    for word in ("privata", "protecta", "publica"):
        if word not in vocab["keyword_declaration"]:
            issues.append(f"vocabulary missing declaration keyword {word!r}")
        if word not in vocab["annotation_name"]:
            issues.append(f"vocabulary missing annotation name {word!r}")

    if "nihil" not in vocab["keyword_other"]:
        issues.append("vocabulary must classify 'nihil' as keyword_other")
    if "nihil" in vocab["builtin_type"]:
        issues.append("vocabulary must not classify 'nihil' as builtin_type")

    return issues


# Fixture -> {word: tree-sitter node kind}. The radix side of the leaf comparison
# classifies words by the same vocabulary the grammar is generated from, so it
# cannot catch a locale spelling that silently stopped being a keyword; these
# expectations pin real spellings (from radix/locale/<id>/pack.toml) to node kinds.
LOCALE_FIXTURE_EXPECTATIONS = {
    "locale-en.fab": {
        "fn": "keyword_declaration",
        "const": "keyword_declaration",
        "mut": "keyword_declaration",
        "return": "keyword_control",
        "if": "keyword_control",
        "else": "keyword_control",
        "do": "keyword_control",
        "catch": "keyword_control",
        "throw": "keyword_control",
        "main": "keyword_control",
        "print": "keyword_other",
        "null": "keyword_other",
        "none": "keyword_other",
        "true": "boolean",
        "int": "builtin_type",
        "string": "builtin_type",
        "bool": "builtin_type",
        "void": "builtin_type",
    },
    "async-channel-device.fab": {
        "fiet": "keyword_other",
        "fiunt": "keyword_other",
        "exspecta": "keyword_other",
        "cede": "keyword_other",
        "sit": "keyword_declaration",
        "varia": "keyword_declaration",
        "incipit": "keyword_control",
        "machina": "keyword_other",
        "idonea": "keyword_other",
        "gregatim": "keyword_other",
        "sermo": "builtin_type",
    },
    "async-channel-device-en.fab": {
        "async": "keyword_other",
        "generator": "keyword_other",
        "await": "keyword_other",
        "main": "keyword_control",
        "call": "keyword_control",
        "device": "keyword_other",
        "eligible": "keyword_other",
        "batch": "keyword_other",
        "channel": "builtin_type",
    },
    "locale-la.fab": {
        "functio": "keyword_declaration",
        "fixum": "keyword_declaration",
        "varia": "keyword_declaration",
        "redde": "keyword_control",
        "si": "keyword_control",
        "secus": "keyword_control",
        "fac": "keyword_control",
        "cape": "keyword_control",
        "iace": "keyword_control",
        "incipit": "keyword_control",
        "nota": "keyword_other",
        "nulla": "keyword_other",
        "nihil": "keyword_other",
        "verum": "boolean",
        "numerus": "builtin_type",
        "textus": "builtin_type",
        "bivalens": "builtin_type",
        "vacuum": "builtin_type",
    },
    # English geometry: type-first declarations, annotations, record literals,
    # field access and the Unicode operators geometry code leans on.
    "geometry-en.fab": {
        "fn": "keyword_declaration",
        "class": "keyword_declaration",
        "let": "keyword_declaration",
        "mut": "keyword_declaration",
        "const": "keyword_declaration",
        "import": "keyword_declaration",
        "return": "keyword_control",
        "if": "keyword_control",
        "else": "keyword_control",
        "for": "keyword_control",
        "main": "keyword_control",
        "and": "keyword_other",
        "from": "keyword_other",
        "null": "keyword_other",
        "none": "keyword_other",
        "coalesce": "keyword_other",
        "int": "builtin_type",
        "f32": "builtin_type",
        "bool": "builtin_type",
        "string": "builtin_type",
        "void": "builtin_type",
        "list": "builtin_type",
    },
    # Latin representative of the same geometry surface through the la pack.
    "geometry-la.fab": {
        "functio": "keyword_declaration",
        "genus": "keyword_declaration",
        "sit": "keyword_declaration",
        "varia": "keyword_declaration",
        "fixum": "keyword_declaration",
        "redde": "keyword_control",
        "si": "keyword_control",
        "secus": "keyword_control",
        "itera": "keyword_control",
        "incipit": "keyword_control",
        "nota": "keyword_other",
        "et": "keyword_other",
        "vel": "keyword_other",
        "ante": "keyword_other",
        "via": "keyword_other",
        "nulla": "keyword_other",
        "nihil": "keyword_other",
        "numerus": "builtin_type",
        "bivalens": "builtin_type",
        "lista": "builtin_type",
        "f32": "builtin_type",
    },
    # Mid-keystroke states: tokens must stay classified while the parse is
    # still incomplete (torn declarations, dangling operators, open blocks).
    "live-edit-en.fab": {
        "let": "keyword_declaration",
        "fn": "keyword_declaration",
        "main": "keyword_control",
    },
    # Record construction against block bodies (#10 slice): module-level
    # constructors parse structurally; fn bodies keep the same forms in
    # expression position. `from` is the en surface of the upstream `ex`
    # construction-source keyword.
    "records-en.fab": {
        "class": "keyword_declaration",
        "const": "keyword_declaration",
        "fn": "keyword_declaration",
        "import": "keyword_declaration",
        "let": "keyword_declaration",
        "main": "keyword_control",
        "mut": "keyword_declaration",
        "return": "keyword_control",
        "from": "keyword_other",
        "json": "builtin_type",
        "f32": "builtin_type",
    },
    # Torn record states: tokens stay classified while the record/block
    # brace is still open.
    "live-edit-records.fab": {
        "let": "keyword_declaration",
        "fn": "keyword_declaration",
    },
    # Own-line annotation attachment (#23): the annotation keywords above the
    # declarations keep their kinds while the annotation attaches to the
    # declaration node.
    "annotations-own-line-en.fab": {
        "fn": "keyword_declaration",
        "class": "keyword_declaration",
        "const": "keyword_declaration",
        "import": "keyword_declaration",
        "return": "keyword_control",
        "main": "keyword_control",
        "f32": "builtin_type",
    },
    # Torn annotation states (#23 live-edit companion): a same-line annotation
    # before an unfinished declaration, an annotation as the last line of a
    # block, a trailing annotation, and a lone `@`.
    "live-edit-annotations.fab": {
        "let": "keyword_declaration",
        "fn": "keyword_declaration",
        "return": "keyword_control",
        "true": "boolean",
    },
    # Expression grouping and precedence (#11 slice): arithmetic, comparison,
    # equality, logical, bitwise, shift, unary, rounding, and ternary forms.
    "expressions-en.fab": {
        "const": "keyword_declaration",
        "fn": "keyword_declaration",
        "let": "keyword_declaration",
        "return": "keyword_control",
        "when": "keyword_control",
        "then": "keyword_control",
        "else": "keyword_control",
        "and": "keyword_other",
        "or": "keyword_other",
        "via": "keyword_other",
        "true": "boolean",
        "false": "boolean",
        "int": "builtin_type",
        "bool": "builtin_type",
    },
    # Torn expression states (#11 live-edit companion): dangling operators,
    # unclosed groups, incomplete ternaries, and unclosed rounding delimiters.
    "live-edit-expressions.fab": {
        "let": "keyword_declaration",
        "when": "keyword_control",
        "then": "keyword_control",
        "and": "keyword_other",
        "true": "boolean",
        "int": "builtin_type",
        "bool": "builtin_type",
    },
}

# (fixture, member word): the word after `.` must stay a plain identifier even
# when it is a type spelling in that locale. 1.35 reader-localizes method
# names (en `.map` is la `.mappata`, from the pack's [intrinsics] table), so
# the la fixture pins those localized members; `.set`/`.valor` members no
# longer exist upstream.
LOCALE_MEMBER_EXPECTATIONS = {
    "async-channel-device.fab": (),
    "async-channel-device-en.fab": (),
    "locale-en.fab": ("map",),
    "locale-la.fab": ("mappata", "accipe"),
    "geometry-en.fab": ("map",),
    "geometry-la.fab": (),
    "live-edit-en.fab": (),
    "records-en.fab": ("a", "b", "x", "y"),
    "live-edit-records.fab": (),
    "annotations-own-line-en.fab": ("x",),
    "live-edit-annotations.fab": (),
    "expressions-en.fab": (),
    "live-edit-expressions.fab": (),
}

# (fixture, capture, text): each highlight query file must produce this
# capture on this exact token text. The kind pins above guard the parse side
# (word still lexes as the expected node); these guard the query side (the
# node still maps to the capture editors consume).
FIXTURE_CAPTURE_EXPECTATIONS = {
    "geometry-en.fab": [
        ("keyword", "fn"),
        ("keyword", "class"),
        ("keyword", "let"),
        ("keyword", "mut"),
        ("keyword", "const"),
        ("keyword", "return"),
        ("keyword", "if"),
        ("keyword", "else"),
        ("keyword", "for"),
        ("keyword", "main"),
        ("keyword", "and"),
        ("keyword", "import"),
        ("keyword", "null"),
        ("keyword", "coalesce"),
        ("type.builtin", "int"),
        ("type.builtin", "f32"),
        ("type.builtin", "bool"),
        ("type.builtin", "string"),
        ("type.builtin", "void"),
        ("type.builtin", "list"),
        ("operator", "←"),
        ("operator", "→"),
        ("operator", "⇇"),
        ("operator", "↤"),
        ("operator", "≡"),
        ("operator", "≢"),
        ("operator", "≻"),
        ("operator", "≺"),
        ("operator", "∈"),
        ("operator", "‥"),
        ("operator", "÷"),
        ("operator", "⊥"),
        ("operator", "∪"),
        ("operator", "∴"),
        ("attribute", "public"),
        ("attribute", "unstable"),
        ("number", "3.0"),
        ("string", "\"§\\n\""),
        ("variable", "origin"),
    ],
    "geometry-la.fab": [
        ("keyword", "functio"),
        ("keyword", "genus"),
        ("keyword", "sit"),
        ("keyword", "varia"),
        ("keyword", "fixum"),
        ("keyword", "redde"),
        ("keyword", "si"),
        ("keyword", "secus"),
        ("keyword", "itera"),
        ("keyword", "incipit"),
        ("keyword", "nota"),
        ("keyword", "et"),
        ("keyword", "vel"),
        ("type.builtin", "numerus"),
        ("type.builtin", "bivalens"),
        ("type.builtin", "lista"),
        ("operator", "←"),
        ("operator", "↦"),
        ("operator", "≻"),
        ("attribute", "publica"),
        ("attribute", "nondum"),
    ],
    "live-edit-en.fab": [
        ("keyword", "let"),
        ("keyword", "fn"),
        ("keyword", "main"),
        ("operator", "←"),
        ("operator", "*"),
        ("punctuation.bracket", "{"),
    ],
    # #10 record slice: the construction keywords, braces, arrows and the
    # values inside record fields keep their captures wherever a record
    # parses (structurally or flat).
    "records-en.fab": [
        ("keyword", "class"),
        ("keyword", "const"),
        ("keyword", "fn"),
        ("keyword", "let"),
        ("keyword", "return"),
        ("keyword", "main"),
        ("keyword", "from"),
        ("type.builtin", "f32"),
        ("type.builtin", "json"),
        ("operator", "←"),
        ("operator", "="),
        ("operator", "→"),
        ("punctuation.bracket", "{"),
        ("punctuation.bracket", "}"),
        ("number", "0.0"),
        ("number", "1.0"),
        ("string", "\"norma:console\""),
        ("variable", "origin"),
        ("variable", "nested"),
    ],
    "live-edit-records.fab": [
        ("keyword", "let"),
        ("keyword", "fn"),
        ("operator", "←"),
        ("operator", "="),
        ("punctuation.bracket", "{"),
        ("number", "1.0"),
    ],
    # #23 own-line attachment: the annotations capture as attributes on their
    # own lines (single, stacked, and argument-carrying) while the declaration
    # keywords keep their captures.
    "annotations-own-line-en.fab": [
        ("keyword", "import"),
        ("keyword", "const"),
        ("keyword", "class"),
        ("keyword", "fn"),
        ("keyword", "return"),
        ("keyword", "main"),
        ("type.builtin", "f32"),
        ("attribute", "public"),
        ("attribute", "json"),
        ("attribute", "unstable"),
        ("string", "\"outline only\""),
        ("number", "0.5"),
        ("variable", "tol"),
        ("operator", "⇇"),
    ],
    # #23 torn annotation states: the floating and same-line annotations still
    # capture as attributes, and the lone `@` keeps its operator capture.
    "live-edit-annotations.fab": [
        ("keyword", "fn"),
        ("keyword", "let"),
        ("keyword", "return"),
        ("boolean", "true"),
        ("attribute", "public"),
        ("operator", "@"),
    ],
    # #11 expression grouping and precedence: operators, grouping brackets,
    # ternary/logical keywords, and literals keep their captures.
    "expressions-en.fab": [
        ("keyword", "const"),
        ("keyword", "fn"),
        ("keyword", "let"),
        ("keyword", "return"),
        ("keyword", "when"),
        ("keyword", "then"),
        ("keyword", "else"),
        ("keyword", "and"),
        ("keyword", "or"),
        ("keyword", "via"),
        ("type.builtin", "int"),
        ("type.builtin", "bool"),
        ("boolean", "true"),
        ("boolean", "false"),
        ("operator", "+"),
        ("operator", "*"),
        ("operator", "÷"),
        ("operator", "≺"),
        ("operator", "≡"),
        ("operator", "≢"),
        ("operator", "∨"),
        ("operator", "⊻"),
        ("operator", "∧"),
        ("operator", "⇐"),
        ("operator", "¬"),
        ("operator", "✓"),
        ("operator", "✗"),
        ("operator", "⌊"),
        ("operator", "⌋"),
        ("operator", "⌈"),
        ("operator", "⌉"),
        ("operator", "↤"),
        ("operator", "⊥"),
        ("punctuation.bracket", "("),
        ("punctuation.bracket", ")"),
    ],
    "live-edit-expressions.fab": [
        ("keyword", "let"),
        ("keyword", "when"),
        ("keyword", "then"),
        ("keyword", "and"),
        ("type.builtin", "int"),
        ("type.builtin", "bool"),
        ("boolean", "true"),
        ("operator", "+"),
        ("operator", "*"),
        ("operator", "✓"),
        ("operator", "⌊"),
        ("operator", "‥"),
        ("punctuation.bracket", "("),
    ],
}


def check_locale_fixtures() -> list[str]:
    issues: list[str] = []
    for name, expected in LOCALE_FIXTURE_EXPECTATIONS.items():
        path = REPO_ROOT / "fixtures" / name
        if not path.is_file():
            issues.append(f"missing locale fixture {name}")
            continue
        body, _ = peel_frontmatter(path.read_text(encoding="utf-8"))
        leaves = run_tree_sitter_leaves(REPO_ROOT, body)
        seen: dict[str, set[str]] = {}
        for index, leaf in enumerate(leaves):
            text = slice_bytes(body, leaf.start, leaf.end)
            seen.setdefault(text, set()).add(leaf.kind)
            if index and slice_bytes(body, leaves[index - 1].start, leaves[index - 1].end) == ".":
                if text in LOCALE_MEMBER_EXPECTATIONS[name] and leaf.kind != "identifier":
                    issues.append(f"{name}: member name {text!r} after '.' lexed as {leaf.kind}, expected identifier")
        for word, kind in expected.items():
            if kind not in seen.get(word, set()):
                issues.append(f"{name}: {word!r} expected as {kind}, got {sorted(seen.get(word, set())) or 'absent'}")
    return issues


CAPTURE_LINE_PATTERN = re.compile(
    r"capture: (?:\d+ - )?([A-Za-z][\w.]*), start: \(\d+, \d+\), end: \(\d+, \d+\), text: `(.*)`"
)


def check_highlight_captures() -> list[str]:
    """Assert the highlight queries capture discriminating tokens by name.

    check_locale_fixtures pins the parse side (a word must still lex as the
    expected node kind); this pins the query side: the capture names editors
    consume must still fire on the token that needs them, in both copies of
    the highlights query.
    """
    issues: list[str] = []
    for name, expected in FIXTURE_CAPTURE_EXPECTATIONS.items():
        path = REPO_ROOT / "fixtures" / name
        if not path.is_file():
            issues.append(f"missing capture fixture {name}")
            continue
        for query_path in HIGHLIGHT_QUERY_PATHS:
            if not query_path.is_file():
                issues.append(f"missing highlight query file {query_path.relative_to(REPO_ROOT)}")
                continue
            try:
                proc = run_highlight_query(query_path, [path])
            except subprocess.CalledProcessError as err:
                issues.append(
                    f"{name}: {query_path.relative_to(REPO_ROOT)} failed query validation: "
                    f"{summarize_process_output(err.stdout, err.stderr)}"
                )
                continue
            seen: set[tuple[str, str]] = set()
            for line in proc.stdout.splitlines():
                match = CAPTURE_LINE_PATTERN.search(line)
                if match:
                    seen.add((match.group(1), match.group(2)))
            for capture, text in expected:
                if (capture, text) not in seen:
                    issues.append(
                        f"{name}: {query_path.relative_to(REPO_ROOT)} produced no {capture} capture for {text!r}"
                    )
    return issues


def check_tree_sitter_temp_cleanup() -> list[str]:
    source = (REPO_ROOT / "fixtures" / "annotations.fab").read_text(encoding="utf-8")
    issues: list[str] = []

    with tempfile.TemporaryDirectory(prefix="faber-highlight-temp-") as temp_root:
        temp_dir = Path(temp_root)
        run_tree_sitter_leaves(REPO_ROOT, source, temp_dir=temp_dir)
        leaked = sorted(path.name for path in temp_dir.glob("tmp*.fab"))
        if leaked:
            issues.append(f"tree-sitter parse helper leaked temp files on success: {leaked}")

    with tempfile.TemporaryDirectory(prefix="faber-highlight-temp-") as temp_root:
        temp_dir = Path(temp_root)
        try:
            run_tree_sitter_leaves(
                REPO_ROOT,
                source,
                temp_dir=temp_dir,
                tree_sitter_cli=(
                    sys.executable,
                    "-c",
                    "import sys; sys.exit(7)",
                ),
            )
        except subprocess.CalledProcessError:
            pass
        else:
            issues.append("tree-sitter parse helper failure probe unexpectedly passed")
        leaked = sorted(path.name for path in temp_dir.glob("tmp*.fab"))
        if leaked:
            issues.append(f"tree-sitter parse helper leaked temp files on failure: {leaked}")

    return issues


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--radix-root", type=Path, default=None)
    parser.add_argument(
        "--faber-bin",
        type=Path,
        default=None,
        help="explicit oracle binary (default: $FABER_BIN, then a $RADIX_ROOT "
        "checkout build, then the pinned public release binary)",
    )
    parser.add_argument("--corpus-root", type=Path, default=None)
    parser.add_argument("--limit", type=int, default=25, help="max corpus files to check with --corpus")
    parser.add_argument("--corpus", action="store_true", help="check the pinned public corpus sample instead of fixtures/")
    parser.add_argument("--file", type=Path, action="append", default=[], help="specific .fab file")
    parser.add_argument(
        "--self-test-temp-cleanup",
        action="store_true",
        help="verify tree-sitter helper temp .fab files are cleaned on success and failure",
    )
    args = parser.parse_args()

    if args.self_test_temp_cleanup:
        issues = check_tree_sitter_temp_cleanup()
        if issues:
            print("highlight contract temp cleanup failures:")
            for issue in issues:
                print(f"  - {issue}")
            return 1
        print("highlight contract temp cleanup ok")
        return 0

    vocab_path = REPO_ROOT / "scripta" / "vocabulary.json"
    if not vocab_path.is_file():
        print("error: run scripta/generate_grammar.py first", file=sys.stderr)
        return 1

    try:
        radix_bin = resolve_radix_binary(args.faber_bin, args.radix_root)
    except (FileNotFoundError, ReleaseBinaryError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1

    files = [path.resolve() for path in args.file]
    if not files:
        if args.corpus:
            try:
                corpus = corpus_root(args.corpus_root)
            except (FileNotFoundError, ReleaseBinaryError) as err:
                print(f"error: {err}", file=sys.stderr)
                return 1
            files = sorted(corpus.rglob("*.fab"))[: args.limit]
        else:
            files = sorted((REPO_ROOT / "fixtures").glob("*.fab"))

    issues: list[str] = []
    for path in files:
        source = path.read_text(encoding="utf-8")
        body, _ = peel_frontmatter(source)

        # Verify Tree-sitter recognizes frontmatter before peeling.
        # If the source starts with "+++" but Tree-sitter did not produce a
        # frontmatter node, the leaf comparison below would silently pass on
        # the peeled body and miss the parser failure.
        if source.startswith("+++"):
            try:
                ts_full = run_tree_sitter_xml(REPO_ROOT, source)
            except (subprocess.CalledProcessError, RuntimeError, UnicodeDecodeError) as err:
                issues.append(f"{path}: tree-sitter parse of full source failed: {err}")
                continue
            if not any(elem.tag == "frontmatter" for elem in ts_full.iter()):
                issues.append(
                    f"{path}: source starts with '+++' but tree-sitter did not "
                    "produce a frontmatter node (frontmatter regex may reject characters in the body)"
                )

        try:
            radix_leaves = run_radix_lex(radix_bin, body)
            ts_leaves = run_tree_sitter_leaves(REPO_ROOT, body)
            ts_root = run_tree_sitter_xml(REPO_ROOT, body)
        except (subprocess.CalledProcessError, RuntimeError, UnicodeDecodeError) as err:
            issues.append(f"{path}: tree-sitter/radix invocation failed: {err}")
            continue
        issues.extend(compare_leaves(path, body, radix_leaves, ts_leaves))
        issues.extend(check_structural_annotation_contract(path, body, ts_root))
    issues.extend(check_highlight_queries(files))
    issues.extend(check_invalid_highlight_query_probe(files))
    issues.extend(check_query_copies_agree())
    issues.extend(check_textmate_annotation_scopes())
    issues.extend(check_vocabulary_contract())
    issues.extend(check_locale_fixtures())
    issues.extend(check_highlight_captures())

    if issues:
        print("highlight contract failures:")
        for issue in issues:
            print(f"  - {issue}")
        return 1

    print(f"highlight contract ok ({len(files)} file(s); highlight queries and TextMate annotations ok)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
