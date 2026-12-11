"""Load Faber highlight vocabulary and grammar rows from pinned public sources.

Default input is the public `faberlang/faber` repository at one explicit pinned
commit (no compiler checkout, no credentials). Maintainers can point
`--radix-root` or `$RADIX_ROOT` at a local checkout to experiment before the
pin advances.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

# One explicit public commit supplies every upstream input. It must move
# together with the release pin in faber_release.py and name a commit
# contemporaneous with that release (for 1.35.0: the export commit from the
# release minute). Advance it only by regenerating and committing the
# artifacts together with the new SHA (see the README maintainer section).
FABER_REPO = "faberlang/faber"
PINNED_FABER_SHA = "9d71181be98b8bc0e29684611c9721f9c429c18e"

# Files the generator pipeline reads from the pinned export. Paths are relative
# to the repository root of the Faber export.
PIN_PATHS = (
    "crates/radix-lexer/src/keywords.rs",
    "crates/radix-lexer/src/scan.rs",
    # The builtin conversion-type table moved from radix-parser/src/expr.rs to
    # radix-types (BuiltinTypeHead + numeric_width) after 1.24; the loader
    # follows the upstream move.
    "crates/radix-types/src/types.rs",
    "crates/radix-types/src/numeric_width.rs",
    "locale/en/pack.toml",
    "locale/la/pack.toml",
    "grammar/sources/grammar.jsonl",
)
RAW_BASE_URL = f"https://raw.githubusercontent.com/{FABER_REPO}"
# Derived data only; safe to delete. Override with $FABER_PIN_CACHE (CI or
# tests) to keep the cache out of the working tree.
DEFAULT_PIN_CACHE_ROOT = REPO_ROOT / ".faber-pin"

# The corpus sample the optional `--corpus` audit lexes (`audit:corpus` /
# `check_highlight_contract.py --corpus`): exactly
# `sorted(corpus.rglob("*.fab"))[:25]` at the pinned commit, fetched from the
# same pinned commit through the same raw-URL cache as every other upstream
# input, so no compiler checkout is needed. Advancing the pin means re-deriving
# this list from the new commit in the same commit as the regenerated
# artifacts.
CORPUS_AUDIT_PATHS = (
    "corpus/format/blocks.fab",
    "corpus/format/calls.fab",
    "corpus/format/comments.fab",
    "corpus/format/compact-ergo.fab",
    "corpus/format/elige-comma-arms.fab",
    "corpus/format/empty-annotation-braces.fab",
    "corpus/format/en-blank-lines.fab",
    "corpus/format/en-class.fab",
    "corpus/format/en-comments.fab",
    "corpus/format/en-math-prefix-word.fab",
    "corpus/format/en-member-blanks.fab",
    "corpus/format/en-types.fab",
    "corpus/format/fac-cape.fab",
    "corpus/format/frontmatter.fab",
    "corpus/format/imaginary.fab",
    "corpus/format/item-annotations.fab",
    "corpus/format/keyword-ex-objectum.fab",
    "corpus/format/legacy-header-sections.fab",
    "corpus/format/locale.fab",
    "corpus/format/long-lines.fab",
    "corpus/format/modifier-captura.fab",
    "corpus/format/modifier-capture-pure.fab",
    "corpus/format/modifier-purus.fab",
    "corpus/format/norma-single-file.fab",
    "corpus/format/numeric-twins.fab",
)

JSONL_PATH = "grammar/sources/grammar.jsonl"
JSONL_SCHEMA = "faber-grammar/v1"
SUPPORTED_GRAMMAR_GENERATION = 2
JSONL_REGIONS = {"lexicon", "rewrite"}
# `planned` (new in the 1.35 export) marks a rewrite-region row whose
# production is scheduled but not live yet; it shares `live`'s shape.
JSONL_STATUSES = {"live", "capture-pending", "planned"}
_SHA256_REF_RE = re.compile(r"^sha256:[0-9a-f]{64}$")


class UpstreamInputError(RuntimeError):
    """A pinned (or local) upstream input is missing, malformed, or drifted."""


def pin_cache_root() -> Path:
    env = os.environ.get("FABER_PIN_CACHE")
    root = Path(env) if env else DEFAULT_PIN_CACHE_ROOT
    return root.resolve()


def _fetch_url(url: str) -> bytes:
    last: Exception | None = None
    for attempt in range(3):
        try:
            request = urllib.request.Request(
                url, headers={"User-Agent": "tree-sitter-faber-generate"}
            )
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.read()
        except (urllib.error.URLError, TimeoutError, OSError) as err:
            last = err
            if attempt < 2:
                time.sleep(2 * (attempt + 1))
    raise UpstreamInputError(f"could not fetch {url}: {last}") from last


def fetch_pinned_sources(sha: str = PINNED_FABER_SHA) -> Path:
    """Materialize the pinned export files into the cache and return its root.

    Unauthenticated raw.githubusercontent.com fetches: no credentials are read
    or sent, and a commit SHA makes the content immutable, so the same pin
    always regenerates byte-identical inputs. Cached files are reused across
    runs.
    """
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise UpstreamInputError(
            f"pinned Faber SHA {sha!r} is not a full 40-character commit SHA"
        )
    cache = pin_cache_root() / sha
    missing = [path for path in PIN_PATHS if not (cache / path).is_file()]
    if not missing:
        return cache
    for path in missing:
        content = _fetch_url(f"{RAW_BASE_URL}/{sha}/{path}")
        dest = cache / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        staging = dest.with_suffix(dest.suffix + ".part")
        staging.write_bytes(content)
        staging.replace(dest)
    return cache


def fetch_pinned_corpus(sha: str = PINNED_FABER_SHA) -> Path:
    """Materialize the audited corpus sample under the pin cache; return its dir.

    Same raw-URL fetch path and `<sha>/` cache layout as `fetch_pinned_sources`,
    so the optional corpus audit needs no compiler checkout either.
    """
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise UpstreamInputError(
            f"pinned Faber SHA {sha!r} is not a full 40-character commit SHA"
        )
    cache = pin_cache_root() / sha / "corpus"
    missing = [
        path
        for path in CORPUS_AUDIT_PATHS
        if not (pin_cache_root() / sha / path).is_file()
    ]
    for path in missing:
        content = _fetch_url(f"{RAW_BASE_URL}/{sha}/{path}")
        dest = pin_cache_root() / sha / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        staging = dest.with_suffix(dest.suffix + ".part")
        staging.write_bytes(content)
        staging.replace(dest)
    return cache


def resolve_source_root(explicit: Path | None = None) -> Path:
    """Local checkout when explicitly requested; otherwise the pinned export.

    An explicit `--radix-root` path or `$RADIX_ROOT` always wins so maintainers
    can generate against a compiler checkout; there is no silent fallback — a
    missing checkout fails loudly instead of quietly using the pin (or vice
    versa).
    """
    if explicit is not None:
        return explicit.resolve()
    env = os.environ.get("RADIX_ROOT")
    if env:
        return Path(env).resolve()
    return fetch_pinned_sources()


def is_pinned_root(root: Path) -> bool:
    try:
        root.relative_to(pin_cache_root().resolve())
    except (ValueError, OSError):
        return False
    return True


def describe_source(root: Path) -> str:
    if is_pinned_root(root):
        return f"pinned {FABER_REPO}@{root.name}"
    return f"local checkout {root}"


@dataclass(frozen=True)
class GrammarRow:
    """One row of `grammar/sources/grammar.jsonl` (schema faber-grammar/v1).

    `id` is the rule key (unique across the file): snake_case for grammar
    rules, ALL-CAPS for lexical terminals. `status` "capture-pending" rows are
    lexicon placeholders with an empty `rhs`; "live" rows carry production
    metadata in `rhs`; "planned" rows (1.35 export) share live's shape but
    mark a scheduled, not-yet-live production.
    """

    anchor: str
    grammar: int
    id: str
    keywords: tuple[str, ...]
    line: int
    prose: str
    region: str
    rhs: str
    sidecar: str
    status: str

    @property
    def capture_pending(self) -> bool:
        return self.status == "capture-pending"


def parse_grammar_jsonl(text: str, origin: str = JSONL_PATH) -> list[GrammarRow]:
    """Parse and validate every row of a faber-grammar/v1 JSONL document."""
    rows: list[GrammarRow] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as err:
            raise UpstreamInputError(
                f"{origin}:{lineno}: not valid JSON: {err.msg}"
            ) from err
        rows.append(_parse_grammar_row(row, f"{origin}:{lineno}"))
    if not rows:
        raise UpstreamInputError(f"{origin}: no rows")
    validate_grammar_rows(rows, origin=origin)
    return rows


_JSONL_FIELDS = {
    "anchor": str,
    "grammar": int,
    "id": str,
    "keywords": list,
    "line": int,
    "prose": str,
    "region": str,
    "rhs": str,
    "sidecar": str,
    "schema": str,
    "status": str,
}


def _parse_grammar_row(row: object, origin: str) -> GrammarRow:
    if not isinstance(row, dict):
        raise UpstreamInputError(f"{origin}: row is not a JSON object")
    unexpected = sorted(set(row) - set(_JSONL_FIELDS))
    if unexpected:
        raise UpstreamInputError(
            f"{origin}: unexpected field(s) {', '.join(unexpected)}; "
            f"the loader supports {JSONL_SCHEMA} rows only"
        )
    missing = sorted(set(_JSONL_FIELDS) - set(row))
    if missing:
        raise UpstreamInputError(f"{origin}: missing field(s) {', '.join(missing)}")
    for field in ("anchor", "id"):
        value = row.get(field)
        if not isinstance(value, str) or not value:
            raise UpstreamInputError(f"{origin}: {field} must be a non-empty string")
    if row.get("schema") != JSONL_SCHEMA:
        raise UpstreamInputError(
            f"{origin}: unsupported schema {row.get('schema')!r}; expected {JSONL_SCHEMA!r}"
        )
    generation = row.get("grammar")
    if isinstance(generation, bool) or not isinstance(generation, int):
        raise UpstreamInputError(f"{origin}: grammar must be an integer")
    if generation != SUPPORTED_GRAMMAR_GENERATION:
        raise UpstreamInputError(
            f"{origin}: unsupported grammar generation {generation}; "
            f"expected {SUPPORTED_GRAMMAR_GENERATION}"
        )
    line_no = row.get("line")
    if isinstance(line_no, bool) or not isinstance(line_no, int) or line_no < 0:
        raise UpstreamInputError(f"{origin}: line must be a non-negative integer")
    if row.get("region") not in JSONL_REGIONS:
        raise UpstreamInputError(
            f"{origin}: region must be one of {sorted(JSONL_REGIONS)}"
        )
    if row.get("status") not in JSONL_STATUSES:
        raise UpstreamInputError(
            f"{origin}: status must be one of {sorted(JSONL_STATUSES)}"
        )
    keywords = row.get("keywords")
    if not isinstance(keywords, list) or not all(
        isinstance(word, str) and word for word in keywords
    ):
        raise UpstreamInputError(f"{origin}: keywords must be a list of non-empty strings")
    for digest_field in ("prose", "sidecar"):
        digest = row.get(digest_field)
        if not isinstance(digest, str) or not _SHA256_REF_RE.match(digest):
            raise UpstreamInputError(
                f"{origin}: {digest_field} must be a sha256:<64 hex> reference"
            )
    rhs = row["rhs"]
    if not isinstance(rhs, str):
        raise UpstreamInputError(f"{origin}: rhs must be a string")
    return GrammarRow(
        anchor=row["anchor"],
        grammar=generation,
        id=row["id"],
        keywords=tuple(keywords),
        line=line_no,
        prose=row["prose"],
        region=row["region"],
        rhs=rhs,
        sidecar=row["sidecar"],
        status=row["status"],
    )


def validate_grammar_rows(rows: list[GrammarRow], origin: str = JSONL_PATH) -> None:
    """Cross-row validation: unique rule IDs, coherent status/region/rhs."""
    problems: list[str] = []
    seen: dict[str, int] = {}
    for index, row in enumerate(rows, start=1):
        first = seen.get(row.id)
        if first is not None:
            problems.append(f"row {index}: duplicate rule id {row.id!r} (first seen on row {first})")
        else:
            seen[row.id] = index
        if row.capture_pending:
            if row.rhs:
                problems.append(
                    f"row {index} ({row.id}): capture-pending row must have an empty rhs"
                )
            if row.region != "lexicon":
                problems.append(
                    f"row {index} ({row.id}): capture-pending row must live in the lexicon region"
                )
        else:
            if not row.rhs:
                problems.append(
                    f"row {index} ({row.id}): live row has an empty rhs; "
                    "empty rhs is reserved for capture-pending lexicon rows"
                )
            if row.region != "rewrite":
                problems.append(
                    f"row {index} ({row.id}): live row must live in the rewrite region"
                )
    if problems:
        raise UpstreamInputError(f"{origin}: grammar rows failed validation:\n  " + "\n  ".join(problems))


def load_grammar_rows(radix_root_path: Path | None = None) -> list[GrammarRow]:
    """Load and validate grammar.jsonl from the pinned export (or a local root)."""
    root = resolve_source_root(radix_root_path)
    path = root / JSONL_PATH
    if not path.is_file():
        raise FileNotFoundError(f"missing Faber grammar source: {path}")
    return parse_grammar_jsonl(path.read_text(encoding="utf-8"), origin=str(path))

SCAN_GLYPH_LITERALS = [
    "¬",
    "‥",
    "…",
    "←",
    "→",
    "↦",
    "↤",
    "⇐",
    "⇒",
    "↢",
    "⇥",
    "↞",
    "↠",
    "∴",
    "∪",
    "∩",
    "∈",
    "∉",
    "≡",
    "≈",
    "≉",
    "≅",
    "≇",
    "≢",
    "≼",
    "≽",
    "⊂",
    "⊃",
    "⊆",
    "⊇",
    "⊏",
    "⊐",
    "⊑",
    "⊒",
    "⊓",
    "⊔",
    "⊨",
    "⊭",
    "∀",
    "∃",
    "∑",
    "∏",
    "⋅",
    "∼",
    "⁇",
    "<",
    ">",
    "!.",
    "![",
    "!(",
    "∧",
    "∨",
    "⊻",
    "∷",
    "↑",
    "↓",
    "?.",
    "?[",
    "?(",
    "?",
    "!",
    "+",
    "-",
    "*",
    "/",
    "%",
    "÷",
    "⊘",
    "×",
    "⊗",
    "⊙",
    "⇇",
    "≺",
    "≻",
    "⊥",
    "✓",
    "✗",
    "¶",
    "∇",
    "⇜",
    "√",
    "∛",
    "∜",
    "⌈",
    "⌉",
    "⌊",
    "⌋",
    "=",
    ".",
    "@",
]

# Glyphs the Radix lexer scans as literals (a float token), not operators.
NUMBER_GLYPH_LITERALS = ["∞"]
# Glyphs the 1.35.0 Radix lexer still scans only to report a retirement or
# error diagnostic (probe: RetiredGlyph { canonical: ... } kinds for
# `≤ ≥ ⤒ ⤓ ᵀ ·`, an Error kind + E0080 for `⊜`, and PAR030 neq_glyph_retired
# for `≠`). They are not accepted operators and must never appear in the
# highlight vocabulary.
RETIRED_GLYPH_LITERALS = ["≠", "≤", "≥", "⤒", "⤓", "ᵀ", "·", "⊜"]

CONTROL_CATEGORIES = {
    "ControlFlow",
    "Transfer",
    "ErrorHandling",
    "EntryPoint",
    "Resource",
    "Endpoint",
}

DECL_CATEGORIES = {"Declaration", "Modifier"}

BOOLEAN_KEYWORDS = {"verum", "falsum"}

# EBNF annotationName visibility spellings and CLI/metadata names Radix accepts
# after `@` but does not register as global lexer keywords.
ANNOTATION_VISIBILITY_NAMES = ("publica", "privata", "protecta")

EXTRA_ANNOTATION_NAMES = (
    "versio",
    "imperia",
    "json",
    "vertex",
)

EXTRA_ANNOTATION_MODIFIERS = ("nomen",)

BUILTIN_TYPE_EXCLUSIONS = {"nihil"}

# Reader-locale packs whose keyword/type spellings feed the highlight vocabulary.
# Radix packs live in <radix>/locale/<id>/pack.toml. Locale surfaces are sealed
# (en and la spellings never mix in one file), but tree-sitter grammars are
# context-free, so the generated grammar recognizes the UNION of these packs:
# a word is a keyword token regardless of the file's locale. To add a pack,
# append its id here; its spellings must be ASCII identifiers (the grammar's
# `identifier` token is ASCII-only), which the generator verifies.
HIGHLIGHT_LOCALES = ("la", "en")

# Registry keyword specs that are aliases of another canonical (the pack row
# lives on the canonical name, not the alias), so a missing pack row is expected.
PACK_ROW_EXEMPT_KEYWORDS = {"conversion", "nihil"}

# Keywords a locale deliberately has no spelling for. Empty at the 1.35 pin:
# the retired glued-async canonicals (fient, figendum, incipiet, reddet,
# variandum) no longer exist in the registry at all, so there is nothing to
# exempt. Keep the mechanism: add a canonical here when a registry keyword
# deliberately lacks a pack row in one locale.
PACK_LOCALE_ABSENT_KEYWORDS: dict[str, set[str]] = {}

# Builtin-type spellings that are the same in every locale (no [types] row):
# the numeric/bits width sugar surface of radix_types::numeric_width (bare and
# prefixed markers, raw-bits shorthands, complex sugar). Locale packs carry no
# rows for these; the loader recognizes the exact 1.35 surface below.
LOCALE_INVARIANT_TYPES: set[str] = set()
LOCALE_INVARIANT_TYPE_RE = re.compile(
    r"^(?:[tvmsl]?(?:i|u|f|bf|d)(?:8|16|32|64|128|256|512)"
    r"|b(?:8|16|32|64|128|256|512)"
    r"|lb(?:8|16|32|64|128|256|512)"
    r"|cf(?:32|64))$"
)

# When one surface spelling lands in several keyword-position buckets (possible
# only across locales), the earliest bucket here wins; tree-sitter cannot lex
# one string as two token kinds in the same parser state.
BUCKET_PRIORITY = (
    "boolean",
    "keyword_declaration",
    "keyword_control",
    "keyword_other",
    "builtin_type",
)

# Pack type spellings that are far more often ordinary identifiers than types
# (`int value`, `r.value`): tree-sitter cannot tell type position from binding
# name, so highlighting them would repaint real names as types. `value` is the
# en spelling of `valor`; corpus measure: 52 of 218 occurrences are bindings.
AMBIGUOUS_TYPE_SURFACES = {"value"}

IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_PACK_HEADER_RE = re.compile(r"^\[([A-Za-z0-9_.\-]+)\]\s*(?:#.*)?$")
_PACK_ROW_RE = re.compile(r'^(?:"([^"\-][^"]*)"|([A-Za-z0-9_]+))\s*=\s*"((?:[^"\\]|\\.)*)"\s*(?:#.*)?$')


@dataclass(frozen=True)
class KeywordSpec:
    text: str
    active: bool
    category: str
    scope: str
    contextual: str | None


def radix_root(explicit: Path | None = None) -> Path:
    """Back-compat alias for resolve_source_root()."""
    return resolve_source_root(explicit)


def parse_keyword_specs(keywords_rs: Path) -> list[KeywordSpec]:
    text = keywords_rs.read_text(encoding="utf-8")
    specs: list[KeywordSpec] = []
    marker = "KeywordSpec {"
    start = 0
    while True:
        begin = text.find(marker, start)
        if begin < 0:
            break
        depth = 0
        end = begin + len(marker) - 1
        while end < len(text):
            ch = text[end]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    break
            end += 1
        body = text[begin : end + 1]
        text_match = re.search(r'text: "([^"]+)"', body)
        token_match = re.search(r"token_kind: (Some\(TokenKind::\w+\)|None)", body)
        category_match = re.search(r"category: Keyword(?:Category|Kind)::(\w+)", body)
        scope_match = re.search(
            r"scope: KeywordScope::(Annotation|Global|Contextual)(?:\(([^)]+)\))?",
            body,
        )
        if text_match and token_match and category_match:
            specs.append(
                KeywordSpec(
                    text=text_match.group(1),
                    active=token_match.group(1).startswith("Some"),
                    category=category_match.group(1),
                    scope=scope_match.group(1) if scope_match else "Global",
                    contextual=scope_match.group(2) if scope_match and scope_match.lastindex == 2 else None,
                )
            )
        start = end + 1
    return specs


def parse_builtin_types(types_rs: Path, numeric_width_rs: Path) -> list[str]:
    """Canonical builtin conversion-type names from the pinned radix-types sources.

    Port of the parser's `is_conversion_type_keyword`, which after 1.24
    delegates to `radix_types::BuiltinTypeHead::from_canonical_name` and
    `radix_types::numeric_width`: the spec tables of types.rs filtered by that
    function's `matches!` set, plus the locale-neutral width sugar surface of
    numeric_width.rs (`radix_types::numeric_width::is_numeric_width_type_sugar`).
    """
    text = types_rs.read_text(encoding="utf-8")

    def table_texts(table: str, excluded_variants: tuple[str, ...] = ()) -> list[str]:
        anchor = text.find(f"pub static {table}")
        if anchor < 0:
            raise RuntimeError(f"could not find {table} in {types_rs}")
        end = text.find("\n];", anchor)
        if end < 0:
            raise RuntimeError(f"could not parse {table} in {types_rs}")
        names: list[str] = []
        for row in re.finditer(r'\{\s*text: "([^"]+)",(.*?)\}', text[anchor:end], re.DOTALL):
            if any(f"::{variant}" in row.group(2) for variant in excluded_variants):
                continue
            names.append(row.group(1))
        if not names:
            raise RuntimeError(f"could not parse {table} in {types_rs}")
        return names

    def latin_arms(impl: str, function: str) -> list[tuple[str, str]]:
        begin = text.find(f"impl {impl}")
        if begin < 0:
            raise RuntimeError(f"could not find impl {impl} in {types_rs}")
        end = text.find("\n}", begin)
        window = text[begin:end]
        fn_at = window.find(f"fn {function}")
        if fn_at < 0:
            raise RuntimeError(f"could not find {impl}::{function} in {types_rs}")
        window = window[fn_at:]
        close = window.find("\n    }")
        window = window[:close] if close > 0 else window
        arms = re.findall(r'"([^"]+)"\s*=>\s*Some\(Self::(\w+)\)', window)
        if not arms:
            raise RuntimeError(f"could not parse {impl}::{function} arms in {types_rs}")
        return arms

    # The conversion `matches!` accepts Primitive(_), Collection(_),
    # TensorFamily{Tensor,Vector,Matrix,Range,Sparse} (not Atomic),
    # IntPolicy{Saturating,Trapping} (not Wrapping), and the Words, Pages,
    # Complex, Record, Series, Signed, Unsigned, Decimal heads.
    names = list(
        dict.fromkeys(
            [
                *table_texts("PRIMITIVE_TYPE_SPECS"),
                *table_texts("COLLECTION_TYPE_SPECS"),
                *table_texts("TENSOR_FAMILY_TYPE_SPECS", excluded_variants=("Atomic",)),
                *(
                    word
                    for word, variant in latin_arms("IntPolicy", "from_latin")
                    if variant in {"Trapping", "Saturating"}
                ),
                *(
                    word
                    for word, variant in latin_arms("BuiltinTypeHead", "from_canonical_name")
                    if variant in {"Words", "Pages", "Complex", "Record", "Series", "Signed", "Unsigned", "Decimal"}
                ),
            ]
        )
    )
    sugars = parse_width_sugar_names(numeric_width_rs)
    # `sermo` (en `channel`) maps to BuiltinTypeHead::Channel, which is not in
    # is_conversion_type_keyword's match set, but both reader packs carry a
    # [types] row for it (`sermo` = `channel`) and it is accepted in every
    # type slot (verified against 1.35.0: `let channel c ← …` checks; the en
    # surface rejects `sermo` with E0438 pointing at `channel`).
    extras = ["sermo"]
    merged = [name for name in dict.fromkeys([*names, *sugars, *extras]) if name not in BUILTIN_TYPE_EXCLUSIONS]
    if not merged:
        raise RuntimeError(f"could not parse builtin type list from {types_rs}")
    return sorted(merged, key=lambda s: (-len(s), s))


def parse_width_sugar_names(numeric_width_rs: Path) -> list[str]:
    """The locale-neutral width sugar surface of radix_types::numeric_width.

    Live numeric markers from `NumericWidth::from_marker` (integer, decimal and
    float families; `inf` excluded and the removed `d32` never appears in an
    `Ok` arm, so both stay out), raw-bits shorthands (`b8`..`b512`), and
    complex sugar (`cf32`/`cf64`), composed exactly like
    `is_numeric_width_type_sugar`: bare markers, the `t`/`v`/`m`/`s` prefixed
    sugars, `l` + numeric marker, `l` + raw-bits marker, and complex sugar.
    """
    text = numeric_width_rs.read_text(encoding="utf-8")
    int_markers = re.findall(r'\("([a-z0-9]+)",\s*Primitive::Int\)\s*=>\s*Ok', text)
    float_markers = re.findall(r'\("([a-z0-9]+)",\s*Primitive::Float\)\s*=>\s*Ok', text)
    markers = [marker for marker in dict.fromkeys([*int_markers, *float_markers]) if marker != "inf"]
    bits = sorted(set(re.findall(r'"(b\d+)"\s*=>\s*Some\(Self::', text)))
    complex_sugar = sorted(set(re.findall(r'"(cf\d+)"\s*=>\s*Some\("', text)))
    prefixes = re.findall(r"width_prefixed_sugar_marker\(name, '(\w)'\)", text)
    if "lista_sugar_width_marker(name)" in text:
        prefixes.append("l")
    if not (markers and bits and complex_sugar and prefixes):
        raise RuntimeError(f"could not parse width sugar surface from {numeric_width_rs}")
    names = set(markers) | set(bits) | set(complex_sugar)
    for prefix in prefixes:
        names.update(prefix + marker for marker in markers)
        if prefix == "l":
            names.update("l" + bits_marker for bits_marker in bits)
    return sorted(names)


def classify_keyword(spec: KeywordSpec) -> str:
    if spec.text in BOOLEAN_KEYWORDS:
        return "boolean"
    if spec.category in DECL_CATEGORIES:
        return "keyword_declaration"
    if spec.category in CONTROL_CATEGORIES:
        return "keyword_control"
    return "keyword_other"


def collect_annotation_vocab(specs: list[KeywordSpec]) -> tuple[list[str], list[str]]:
    names: list[str] = []
    modifiers: list[str] = []

    for spec in specs:
        if spec.category != "Annotation":
            continue
        if not spec.active:
            # Inactive specs (token_kind: None) are not tokens — e.g. 1.35's
            # contextual `hir-direct` annotation modifier, whose hyphenated
            # spelling the ASCII-identifier grammar does not tokenize.
            continue
        if spec.contextual == "ANNOTATION_MODIFIER":
            modifiers.append(spec.text)
        elif spec.scope == "Annotation":
            names.append(spec.text)

    names.extend(ANNOTATION_VISIBILITY_NAMES)
    names.extend(EXTRA_ANNOTATION_NAMES)
    modifiers.extend(EXTRA_ANNOTATION_MODIFIERS)
    return (
        sorted(set(names), key=lambda s: (-len(s), s)),
        sorted(set(modifiers), key=lambda s: (-len(s), s)),
    )


def check_glyph_coverage(scan_rs: Path) -> None:
    """Fail generation when Radix's lexer scans a glyph missing from SCAN_GLYPH_LITERALS."""
    text = scan_rs.read_text(encoding="utf-8")
    begin = text.find("fn scan_operator")
    if begin < 0:
        raise RuntimeError(f"could not find scan_operator in {scan_rs}")
    end = text.find("\n    fn ", begin + 1)
    body = text[begin : end if end > 0 else len(text)]
    scanned = {
        ch
        for lit in re.findall(r"'(.)'(?:\s*\|\s*'(.)')?\s*=>", body)
        for ch in lit
        if ch and ord(ch) > 127
    }
    missing = sorted(
        scanned
        - set(SCAN_GLYPH_LITERALS)
        - set(NUMBER_GLYPH_LITERALS)
        - set(RETIRED_GLYPH_LITERALS)
    )
    if missing:
        raise RuntimeError(
            f"Radix scan_operator glyphs missing from SCAN_GLYPH_LITERALS: {' '.join(missing)}"
        )


def read_pack_tables(pack_toml: Path) -> dict[str, dict[str, str]]:
    """Read the `[keywords]` and `[types]` tables of a Radix locale pack.

    Minimal line reader (python 3.9 has no tomllib): both tables are flat
    `canonical = "surface"` rows; keys may be bare identifiers or quoted
    strings (1.35 packs quote non-identifier keys such as `"hir-direct"`).
    Other tables (diagnostics, intrinsics, ...) are skipped.
    """
    wanted = {"keywords", "types"}
    tables: dict[str, dict[str, str]] = {name: {} for name in wanted}
    current: str | None = None
    for line in pack_toml.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        header = _PACK_HEADER_RE.match(stripped)
        if header:
            current = header.group(1) if header.group(1) in wanted else None
            continue
        if current is None or not stripped or stripped.startswith("#"):
            continue
        row = _PACK_ROW_RE.match(stripped)
        if row is None:
            raise RuntimeError(f"{pack_toml}: unparseable [{current}] row: {line!r}")
        key = row.group(1) if row.group(1) is not None else row.group(2)
        tables[current][key] = row.group(3)
    for name, rows in tables.items():
        if not rows:
            raise RuntimeError(f"{pack_toml}: empty or missing [{name}] table")
    return tables


def add_locale_vocabulary(
    root: Path,
    specs: list[KeywordSpec],
    grouped: dict[str, list[str]],
    registry_types: list[str],
) -> None:
    """Add every supported pack's spellings for the registry's active keywords.

    Bucket comes from the Latin canonical (the same classification the Latin
    registry uses); the surface comes from `pack[keywords][canonical]`. Fails
    generation when a pack lacks a row for an active registry keyword, so a
    Radix keyword added without its pack rows cannot drift silently.
    """
    active = [
        spec
        for spec in specs
        if spec.active and spec.text not in PACK_ROW_EXEMPT_KEYWORDS
    ]
    annotation_modifier_names = set(grouped["annotation_modifier"])
    problems: list[str] = []
    added: dict[str, dict[str, str]] = {}  # surface -> {bucket: locale}

    def note(surface: str, bucket: str, locale: str) -> None:
        added.setdefault(surface, {}).setdefault(bucket, locale)

    for locale in HIGHLIGHT_LOCALES:
        pack_path = root / "locale" / locale / "pack.toml"
        if not pack_path.is_file():
            raise FileNotFoundError(f"missing Radix locale pack: {pack_path}")
        tables = read_pack_tables(pack_path)
        keywords, types = tables["keywords"], tables["types"]

        for spec in active:
            if spec.text in annotation_modifier_names or spec.text in registry_types:
                continue
            surface = keywords.get(spec.text)
            if surface is None and spec.text in PACK_LOCALE_ABSENT_KEYWORDS.get(locale, ()):
                continue
            if surface is None:
                problems.append(f"{locale}: no [keywords] row for registry keyword {spec.text!r}")
                continue
            if spec.scope == "Annotation" or spec.category == "Annotation":
                # Annotation-position words are handled below (names/modifiers).
                continue
            note(surface, classify_keyword(spec), locale)

        for canonical in registry_types:
            surface = types.get(canonical)
            if surface is None:
                if canonical not in LOCALE_INVARIANT_TYPES and not LOCALE_INVARIANT_TYPE_RE.match(
                    canonical
                ):
                    problems.append(f"{locale}: no [types] row for builtin type {canonical!r}")
                continue
            if surface in AMBIGUOUS_TYPE_SURFACES:
                continue
            note(surface, "builtin_type", locale)

        # The null type keeps the Latin registry's classification (`nihil` is
        # keyword_other, not a builtin type): en spells it `none`.
        for canonical in sorted(BUILTIN_TYPE_EXCLUSIONS):
            surface = types.get(canonical)
            if surface is None:
                problems.append(f"{locale}: no [types] row for {canonical!r}")
            else:
                note(surface, "keyword_other", locale)

        # Annotation names and modifiers: same canonical -> surface mapping,
        # covering the extra names Radix accepts after `@` without registering.
        for bucket in ("annotation_name", "annotation_modifier"):
            for canonical in list(grouped[bucket]):
                surface = keywords.get(canonical)
                if surface is not None:
                    note(surface, bucket, locale)

    bad = sorted(word for word in added if not IDENT_RE.match(word))
    if bad:
        problems.append(
            "non-ASCII or non-identifier pack spellings need a grammar identifier change: "
            + " ".join(bad)
        )
    if problems:
        raise RuntimeError("locale pack coverage failed:\n  " + "\n  ".join(problems))

    keyword_buckets = [b for b in BUCKET_PRIORITY]
    # Existing (registry) words keep their bucket; pack surfaces only add words.
    owner: dict[str, str] = {}
    for bucket in keyword_buckets:
        for word in grouped[bucket]:
            owner.setdefault(word, bucket)
    for surface, buckets in sorted(added.items()):
        kw = [b for b in keyword_buckets if b in buckets]
        if kw:
            winner = owner.get(surface) or kw[0]
            if len(kw) > 1 or (surface in owner and owner[surface] != kw[0]):
                LOCALE_COLLISIONS.append(
                    f"{surface}: wanted {sorted(buckets)} -> {winner}"
                )
            owner.setdefault(surface, winner)
            if surface not in grouped[winner]:
                grouped[winner].append(surface)
        for bucket in ("annotation_name", "annotation_modifier"):
            if bucket in buckets and surface not in grouped[bucket]:
                grouped[bucket].append(surface)


LOCALE_COLLISIONS: list[str] = []


def load_vocabulary(radix_root_path: Path | None = None) -> dict[str, list[str]]:
    root = resolve_source_root(radix_root_path)
    keywords_rs = root / "crates/radix-lexer/src/keywords.rs"
    # The builtin conversion-type table lives in the `radix-types` crate (it
    # moved out of radix-parser/src/expr.rs after 1.24).
    types_rs = root / "crates/radix-types/src/types.rs"
    numeric_width_rs = root / "crates/radix-types/src/numeric_width.rs"
    for path in (keywords_rs, types_rs, numeric_width_rs):
        if not path.is_file():
            raise FileNotFoundError(f"missing Radix source input: {path}")

    check_glyph_coverage(root / "crates/radix-lexer/src/scan.rs")

    specs = parse_keyword_specs(keywords_rs)
    annotation_names, annotation_modifiers = collect_annotation_vocab(specs)

    grouped: dict[str, list[str]] = {
        "keyword_control": [],
        "keyword_declaration": [],
        "keyword_other": [],
        "boolean": [],
        "builtin_type": parse_builtin_types(types_rs, numeric_width_rs),
        "operator": list(SCAN_GLYPH_LITERALS),
        "annotation_name": annotation_names,
        "annotation_modifier": annotation_modifiers,
    }

    for spec in specs:
        if not spec.active:
            continue
        if spec.text in grouped["annotation_modifier"]:
            continue
        if spec.text in grouped["builtin_type"]:
            continue
        bucket = classify_keyword(spec)
        grouped[bucket].append(spec.text)

    add_locale_vocabulary(root, specs, grouped, list(grouped["builtin_type"]))

    for bucket in grouped:
        if bucket == "operator":
            continue
        grouped[bucket] = sorted(set(grouped[bucket]))

    return grouped
