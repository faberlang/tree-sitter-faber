# tree-sitter-faber

Tree-sitter grammar and Zed extension packaging for [Faber](https://github.com/faberlang).

> **Experimental.** Like Faber itself, this grammar is experimental until
> Faber 2. It follows Faber 1.x and changes with it; highlighting may be wrong
> or change without notice.

This repository is a **clean-break** editor surface. It provides syntax highlighting
only — not structural parsing, diagnostics, an LSP, rendering, WebGPU, or runtime
support.

Highlight vocabulary is generated from the Radix compiler (`keywords.rs`, builtin
types, annotation spellings) and its reader-locale packs (`locale/<id>/pack.toml`).
Radix is the compiler component of the public
[faberlang/faber](https://github.com/faberlang/faber) repository, which also holds
the grammar (`grammar/EBNF.md`) and the example corpus (`corpus/`). Faber defines
what the language *is*; this repo defines how editors *display* it.

Generation reads every upstream input from **one pinned, public `faberlang/faber`
commit** — no compiler checkout and no credentials are needed (see
[Pinned upstream inputs](#pinned-upstream-inputs)).

## What you get

| Artifact | Used by |
|---|---|
| `grammar.js` + generated parser | Zed, Tree-sitter editors |
| `languages/faber/highlights.scm` | Zed |
| `queries/highlights.scm` | `tree-sitter highlight` CLI |
| `grammars/fab.tmLanguage.json` | Shiki, Glow, markdown fences (` ```fab `) |

Zed uses **Tree-sitter + `highlights.scm`**, not the TextMate JSON.

---

## Installing in Zed

Faber highlighting is not in the Zed extension registry yet. Use a **dev extension**
from a local clone.

### 1. Clone the repository

```bash
git clone https://github.com/faberlang/tree-sitter-faber.git
cd tree-sitter-faber
```

### 2. Install the dev extension

In Zed:

1. Command Palette (`Cmd+Shift+P`) → **`zed: install dev extension`**
2. Select the **`tree-sitter-faber` repository root** (the directory that contains
   `extension.toml` — not a parent folder, not a subdirectory)

First install compiles the grammar to WASM and usually takes **20–40 seconds**.

### 3. Verify

1. Open any `.fab` file.
2. Confirm the language indicator (bottom-right) says **Faber**, not Plain Text.
3. Keywords, types, strings, and `@` annotations should be colored.

### Updating after `git pull`

Grammar or highlight changes require a refresh:

```bash
git pull
npm run check:pin-drift     # should pass if pin matches pushed rev
./scripta/prepare_zed_dev   # clear Zed's cached clone/WASM
```

Then reinstall the dev extension (same steps as above). The log should show
**compiling faber parser**, not “skipping compilation … up to date”.

If `check:pin-drift` fails after pull, the pin in `extension.toml` needs to
be advanced (see [Pin-drift check](#pin-drift-check)).

---

## Locale-aware vocabulary

Faber has sealed reader locales: `en` is the default code surface (`fn`, `const`,
`if`, `print`, `main`, `int`, ...) and `la` is the explicit Latin surface
(`functio`, `fixum`, `si`, `nota`, `incipit`, `numerus`, ...). A file declares its
locale in `+++ locale = "..." +++` frontmatter; when absent, Radix falls back to
the package/CLI locale, which defaults to `en`.

A tree-sitter grammar is context-free, so it cannot seal locales per file.
Instead the generated grammar recognizes the **union** of the `en` and `la`
spellings: a word is a keyword token whichever locale the file uses. Mixing never
occurs in valid code, so the union only matters for the few words that are
keywords in one locale and ordinary identifiers in another (measured below).

How the vocabulary is built (`scripta/radix_vocab.py`):

- The active keyword registry in Radix (`keywords.rs`) supplies the Latin
  canonical names and their category (control, declaration, other, boolean).
- For each supported locale (`HIGHLIGHT_LOCALES`), `pack.toml` `[keywords]` maps a
  canonical name to its surface spelling; the surface inherits the canonical's
  category. `[types]` maps builtin type names the same way (`numerus` -> `int`).
  Annotation names and modifiers map through the same tables.
- Generation **fails** if a supported pack has no row for an active registry
  keyword or builtin type, or if a pack spelling is not an ASCII identifier, so a
  keyword added to Radix without its pack rows cannot drift silently.
- Contextual keywords (words Radix claims by grammar position rather than as a
  global token, such as `free`, `sum`, `max`, `name`, `empty`) are deliberately
  not keyword tokens: as ordinary identifiers they are too common to repaint.

Two mechanisms keep the union from repainting real code:

- **Member names.** The word after `.`, `?.`, or `!.` is always an identifier
  (`grid.set(...)`, `r.value`, `xs.map(...)`, `n.valor`), through the
  `member_access` rule.
- **Ambiguous type spellings.** `value` (the `en` spelling of `valor`) is not
  highlighted as a builtin type: it is overwhelmingly a binding name.

Known limits (not handled; tree-sitter here is token highlighting, not a parser):

- A keyword spelling used as a binding or parameter name (`fn print(string print)`,
  `int valor`, `const f64 negative`) is highlighted as the keyword. Radix accepts
  these; telling them apart needs type-first declaration parsing.
- Latin type spellings used as identifiers in `en` files (`valor`, `numerus`,
  `ratio`, `lista`) highlight as types.
- The six translated packs (`ar`, `hi`, `th-TH`, `vi`, `zh-Hans`, `zh-Hant`) are not
  included: their spellings are non-ASCII and need a Unicode `identifier` token
  and word-boundary handling. Adding one is a `HIGHLIGHT_LOCALES` change plus that
  grammar work.
- Builtin types that only exist as `[types]` rows without a Radix conversion-type
  entry (`any`, `object`, `filter`, `send`, `recv`, `frame`, ...) are
  not highlighted.

---

## Maintainer workflow

This section is maintainer tooling, not needed to use the grammar. Regenerate
after the pinned Faber commit is advanced (or to try a candidate pin). No
compiler checkout is needed: the scripts fetch every upstream input from the
pinned public commit over unauthenticated GitHub raw URLs, cached under
`.faber-pin/` (gitignored).

```bash
./scripta/regenerate          # regenerate everything from the pinned commit
npm run check:regen-noop      # prove regenerate is a no-op on a clean tree
npm run test:vocab            # loader + grammar.jsonl validation unit tests
npm run fetch:oracle          # fetch + sha256-verify the pinned release binary
npm test                      # highlight contract against the pinned release oracle
npm run check:queries         # the two highlight query copies must be identical
npm run test:parse            # fixtures parse with 0 ERROR / 0 MISSING nodes
npm run check:structure       # statements match the compiler reference tree
```

To generate against a **local compiler checkout** instead (experimental lexer
work, or building the contract-test binary), point `--radix-root` or
`$RADIX_ROOT` at it. An explicit root always wins; a missing one fails loudly —
there is no silent fallback to or from the pin. The contract check honors the
same override for its oracle binary (`<root>/target/debug/radix`); without it,
the oracle is the pinned public release binary (see
[Pinned release oracle](#pinned-release-oracle)). `$FABER_PIN_CACHE` moves the
pin cache and `$FABER_BIN_CACHE` the oracle cache (useful for CI hermeticity).

Publishing to the Zed extension registry (optional, for other users) requires a PR
to [zed-industries/extensions](https://github.com/zed-industries/extensions) and
keeping `extension.toml` `[grammars.faber] rev` pinned to a real commit SHA on
`main`.

### Pinned upstream inputs

`scripta/radix_vocab.py` resolves **every** upstream input — the lexer keyword
registry (`keywords.rs`), the lexer glyph scan (`scan.rs`), the parser's
conversion-type list (`expr.rs`), the `en`/`la` locale packs, and
`grammar/sources/grammar.jsonl` — from `FABER_REPO` at `PINNED_FABER_SHA` (one
explicit 40-character public commit SHA, constant in the script). A commit SHA
makes the content immutable, so the same pin always regenerates
byte-identical artifacts.

Advancing the pin:

1. Change `PINNED_FABER_SHA` in `scripta/radix_vocab.py` to the new full SHA.
2. `./scripta/regenerate` — the vocabulary, grammar.js, TextMate grammar,
   queries, and parser artifacts all regenerate from the new commit.
3. `npm run check:regen-noop` and `npm run test:vocab`, then commit the
   regenerated artifacts **together with** the new SHA.

`grammar/sources/grammar.jsonl` (`faber-grammar/v1`) is parsed and validated on
every generation, and the row classification (live vs capture-pending) is
printed by the generator. Validation rejects: rows with a `schema` other than
`faber-grammar/v1`, an unknown `grammar` generation number, unknown or missing
fields, malformed sha256 `prose`/`sidecar` references, **duplicate rule IDs**
(`id` is the unique rule key across the file), and incoherent
**capture-pending** rows (a `capture-pending` row must have an empty `rhs` and
live in the `lexicon` region; a `live` row must have a non-empty `rhs` in the
`rewrite` region). A lower-level consumer (issue #8's lowering work) will
classify every row further; this slice only pins and validates the input.

The audited corpus sample (`CORPUS_AUDIT_PATHS`, exactly
`sorted(corpus.rglob("*.fab"))[:25]` at the pin) is pinned in the same script
and fetched from the same commit through the same raw-URL cache, so the
optional corpus audit needs no compiler checkout either. Advancing the pin
means re-deriving that list from the new commit in the same commit as the
regenerated artifacts.

### Pinned release oracle

The highlight contract's oracle — the binary that lexes the same fixtures with
the real compiler's lexer — is a **public release build**, not a local cargo
build. `scripta/faber_release.py`:

- pins the release tag once (`PINNED_RELEASE_TAG`, currently `faber-v1.35.0`);
- downloads the right tarball for the host platform at run time from the
  public release archive (unauthenticated; `aarch64-apple-darwin` and
  `x86_64-unknown-linux-gnu` are published);
- verifies the download against the published `.sha256` sidecar and **refuses
  to execute an unverified download**;
- caches the extracted `bin/faber` under `.faber-bin/<tag>/<triple>/`
  (gitignored; `$FABER_BIN_CACHE` relocates it), reusing a verified cache.

**The two pins move together.** `PINNED_RELEASE_TAG` and `PINNED_FABER_SHA`
must always name contemporaneous states of the language — ideally the export
commit from the release's own minute (the current pair:
`faber-v1.35.0` + `faberlang/faber@9d71181be98b8bc0e29684611c9721f9c429c18e`).
The contract compares the pinned binary's lexer against the grammar generated
from the pinned export, so advancing one pin alone proves the grammar against
a language that no longer exists. Advancing either pin means regenerating,
re-verifying every fixture, and committing the new pin together with the
regenerated artifacts.

The oracle command is **`faber debug lex`** (plus `debug parse`, `debug hir`,
…): the top-level `lex` command was removed after 1.24 and lives on only under
`faber debug`, emitting the same JSON token document the contract parses.
Note that token kind spellings drift between releases (1.35 reports `√` as
`RadicalSqrt`, not an operator); `normalize_radix_kind` in
`check_highlight_contract.py` is where the oracle's kinds are reconciled with
the generated grammar's leaves, and it must be re-verified on every pin move.

Every contract invocation of the oracle runs in its own process group with a
hard timeout (`FABER_LEX_TIMEOUT`, 15s by default): a hung `debug lex` — some
compiler checks hang on pathological inputs — is killed with its whole process
group and the check fails with a clear message instead of hanging CI.

The binary resolution order is `--faber-bin` / `$FABER_BIN` (explicit binary),
then a `$RADIX_ROOT`/`--radix-root` checkout build, then the pinned release.
None of the overrides are required on a clean clone.

Advancing the release pin (always together with the grammar pin, per the rule
above):

1. Change `PINNED_RELEASE_TAG` in `scripta/faber_release.py` and
   `PINNED_FABER_SHA` in `scripta/radix_vocab.py` to the new contemporaneous
   pair (the caches are per-tag/per-SHA, so no cache clearing is needed).
2. `env -u RADIX_ROOT ./scripta/regenerate` — re-derive the corpus sample list
   if the pinned corpus changed, and re-verify `normalize_radix_kind` against
   the new release's token kinds.
3. `npm run fetch:oracle && npm test && npm run test:parse` — every fixture
   must pass the contract and parse cleanly against the new binary; then
   commit the new pins together with the regenerated artifacts.

### Upstream grammar coverage inventory

`scripta/grammar_inventory.json` gives every rule id in the pinned
`grammar/sources/grammar.jsonl` exactly one disposition, and
`npm run check:inventory` verifies the inventory against the pinned rows and
the generator:

- **`generated`** — the generator consumes that row's production when emitting
  `grammar.js`. A `generated` claim is proven by membership in
  `LOWERED_RULE_IDS` in `scripta/generate_grammar.py`; the check fails on
  either side of that match (marked generated but not lowered, or lowered but
  not marked). Today the set holds the **declaration slice** (issue #9),
  **record construction slice** (issue #10), and **expression slice** (issue
  #11, 88 rows total). See
  [Lowered declaration rules](#lowered-declaration-rules),
  [Lowered record construction](#lowered-record-construction), and
  [Lowered expressions](#lowered-expressions).
- **`editor-owned`** — deliberately not lowered from upstream: recovery
  behaviour, lexical gaps, ambiguity resolution, or highlighting-only
  structure the editor grammar owns by hand (the frontmatter/sidecar metadata
  token, the flat `program` token stream, the annotation family, member names
  after `.` `?.` `!.`, and the lexical terminals). Every entry carries a
  non-empty `reason`; where a fixture exercises the behaviour, the entry
  references it and the check verifies the file exists.
- **`pending`** — not yet classified into a lowering slice; pending entries
  carry no obligation beyond being counted. Rows already claimed by a
  scheduled slice carry an `assigned` issue reference (`#9` declarations,
  `#10` record construction/field assignment, `#11` arithmetic/comparison
  expressions) so they read as "pending, assigned to #N" rather than unowned.

The check fails when an upstream id has no inventory entry (a new upstream row
must be reviewed before it passes), an inventory entry names an id that no
longer exists upstream, an editor-owned row lacks its reason or references a
missing fixture, or a `generated` claim does not match the generator's
lowering set. `npm run check:inventory` prints per-disposition counts and the
rows assigned to each scheduled slice.

### Lowered declaration rules

Issue #9 wires the covered declaration families into the grammar: every
`generated` rule's body is **derived by code** from the pinned production
(`parse_rhs` + the emitter in `scripta/generate_grammar.py`); no production
text is hand-copied. The design, reused by the #10/#11 slices:

- **Token parity by construction.** Every quoted keyword emits as
  `alias(<spelling>, $.<bucket>)` for the canonical plus its locale-pack
  surfaces, so `let`/`sit`/`mut`/`varia` open the same structure and every
  token node keeps exactly the kind the flat stream produces — highlight
  captures cannot move, whichever parse wins.
- **Declared mappings, never inlined.** Editor-owned upstream rows resolve
  through `EDITOR_ROW_SYMBOLS` (lexical terminals to the editor's own token
  rules; the annotation family to the abstract annotation rule). Pending
  upstream rows resolve through `PENDING_ROW_STANDINS` to token-level stand-in
  rules (`_expr_soup`, `_statement_body`, `_pattern_soup`, `_word`) that are
  capture-compatible with the flat recovery stream; the owning slice replaces
  the mapping entry when it lowers the row.
- **Deterministic layering over the flat stream.** Declaration roots carry
  `prec.dynamic` (containers above leaf bindings), so an error-free
  structural reading always outranks leftover flat fragments, while torn
  states keep parsing through the editor-owned flat stream without new
  `ERROR` nodes. GLR conflict sets are declared per unresolved state.
- **Three documented adjustments.** (1) *Newline separation*: the compiler
  treats newlines as trivia, the editor stream carries real newline tokens,
  so repetitions of line-local items lower newline-tolerantly. (2)
  *Annotation attachment* (issue #23): a leading `annotation*` lowers as the
  annotation prefix — a non-empty, newline-tolerant run with a positive
  `prec.dynamic` edge — so one or more own-line annotations attach across
  the newlines to the declaration they modify, exactly as the compiler
  attaches them. Roots whose own production lacks the prefix receive the
  `statement` row's derived prefix; the hand-owned `annotation` rule itself
  is untouched. The program-level sibling annotation lowers behind a
  negative edge (`_floating_annotation`) as the recovery reading for a torn
  annotation with no declaration after it — a declaration reading that
  carries the annotation always outranks it. (3) *Nullability*: tree-sitter
  forbids empty-matching rules, so nullable productions (`param_list`,
  `entry_header`) are inlined at their reference sites.
- **Tests.** `npm run test:vocab` also runs `scripta/test_lowering.py`: the
  rhs parser, the declared mappings, the byte-exact reproduction of the
  committed `grammar.js` from the pinned rows, and the mutation demo —
  editing one production in a copy of the pinned JSONL changes the generated
  rule, while the unmutated input reproduces the committed output
  byte-for-byte.

Known structural limits (highlighting is unaffected — the flat recovery
stream keeps every token kind): union/generic type spellings after a binding
name (`f32 ∪ none`, `list<Point>`) fall back to the flat stream because the
type family is still pending. `npm test` proves the contract against the
pinned 1.35.0 lexer for all fixtures; own-line annotation attachment is no
longer a limit — see [The compiler reference tree](#the-compiler-reference-tree).

### Lowered record construction

Issue #10 lowers the geometry slice's construction families the same way:
`typed_constructor`, `field_list`, `field_init`, `field_key`,
`construction_source`, `json_literal`, `json_member`, and `finge_expr` are
generated from the pinned productions; `hole_type`, `call_expr`,
`json_value`, `array_element_list`, and `qualified_ident` stay pending and
resolve through the declared stand-ins.

- **How records enter the parse.** The pending `expression` row resolves to
  `_expr_construction` — the flat soup plus the three lowered construction
  primaries (`typed_constructor`, `json_literal`, `finge_expr`), which is
  exactly how upstream reaches them (`primary`/`unary_expr`). So record
  construction materializes in every expression position the lowered
  declarations already own (initializers, field values, default parameters,
  `exitus`), without claiming the expression row itself.
- **Record versus block.** Both open with `{`; the decision is the same
  dynamic layering as the declaration roots, one level down: the
  construction roots carry `prec.dynamic(1)` (below leaf bindings' 2), so a
  *complete* record reading deterministically outranks the flat soup covering
  the same tokens — including the brace-only constructor arm — while a torn
  record (open brace, trailing comma, half-typed field) cannot complete and
  the soup reading keeps the state error-free. Statement-level braces are
  never in record positions: `fn … → f32 {`, `class … {`, and `main {` bodies
  are owned by the container declarations and `block_stmt` (which itself
  carries `prec.dynamic(1)` so a complete fn/genus/entry body outranks the
  head-only flat reading). Fixtures: `fixtures/records-en.fab` (compiler-
  accepted forms, structural module-level constructors, in-body expression
  records) and `fixtures/live-edit-records.fab` (torn states).
- **The flat soup is a loser, not an equal.** `_expr_soup` now carries the
  same negative edge as its statement sibling `_stmt_soup`
  (`prec.dynamic(-1)`): a flat leftover must never outrank a structural
  reading that covers the same tokens. This is what makes the type-anchored
  record (`Point { … }`) beat "soup eats the type word, then a brace-only
  record", and it let several GLR conflict sets become unnecessary — the
  declared list is exactly what `tree-sitter generate` demands.
- **Known fallbacks** (capture-identical; the flat stream keeps every token
  kind): records inside fn/entry bodies stay flat until #11 lowers the
  expression/statement fabric (record literals after a fn body likewise —
  the parser keeps them error-free and capture-identical); multi-line record
  bodies fall back when the newline falls outside a field-list repetition;
  `json_value` member values and the `construction_source` call expression
  resolve inside the `_expr_soup` stand-in; dotted `qualified_ident`
  spellings under `finge` fall back like union type spellings.

### Lowered expressions

Issue #11 lowers the arithmetic/comparison expression fabric (26 upstream rows:
`expression` through `assignment`, `transfer`, `ternary`, `aut_expr`,
`et_expr`, `equality`, `equality_tail`, `comparison`, `format_expr`,
`bitwise_or_expr`, `bitwise_xor_expr`, `bitwise_and_expr`, `shift_expr`,
`range_expr`, `range_tail`, `additive_expr`, `multiplicative_expr`,
`vel_expr`, `vel_rhs`, `vel_range_tail`, `unary_expr`, `rounding_expr`, plus
`await_rhs`, `via_clause`, and `inline_default`).

- **Mechanical `prec.left` / `prec.right` lowering.** Rather than emitting a
  17-level stratified nonterminal ladder (which explodes LR states and wraps
  every literal in 18 nested nodes), `discover_expression_ladder()` in
  `scripta/generate_grammar.py` walks the pinned `expression` chain in
  `grammar.jsonl`, assigns precedence integers `1..17` from the upstream tier
  order, infers left- vs right-associativity from tier self-recursion
  (`assignment`, `ternary`, `unary_expr` right-associative; binary tiers
  left-associative), and emits each tier over a single hidden recursive
  `$._expr` union. Helper tail rows (`equality_tail`, `range_tail`, `vel_rhs`,
  `vel_range_tail`) are mechanically inlined into their parent tier's
  `prec.left` body so Tree-sitter resolves operator precedence statically.
- **Documented overrides and stand-ins.**
  1. *Grouping and primary/postfix stand-in*: while `cast_expr` / `call_expr` /
     `primary` remain pending, `cast_expr` resolves to `_expr_construction` —
     literals, keyword primaries (`ego`/`self`, `null`/`nulla`, `none`/`nihil`),
     `grouped_expr` (`'(' $._expr ')'`), `_expr_array`, and `json_literal`,
     followed by left-associative postfix chains (`.member`, `(args)`, `[idx]`
     at precedence 18).
  2. *Recovery soup only at top-level `expression`*: `expression` is
     `choice($.typed_constructor, $._expr, $._expr_soup)` with static `prec(-1)`
     and `prec.dynamic(-1)` on `_expr_soup`, so `_expr_soup` never sits inside
     the recursive operator tiers. Torn expressions and pending forms (such as
     lambdas) fall back cleanly without GLR conflict explosions.
  3. *Line-local expressions and block soup*: expression tiers stay line-local
     (multi-line expressions remain a documented divergence, capture-identical
     and error-free via recovery); `_stmt_soup` inside `block_stmt` is
     likewise line-local (`_stmt_token` excludes `faber_newline`), preventing a
     pending statement line from crossing a newline and swallowing the next
     line's `binding_decl`.
  4. *Purely-lexical token collapsing*: keyword and builtin-type spellings not
     referenced individually by any lowered/structural rule (and not shared
     across multiple buckets) collapse into a single `token(choice(...))` per
     bucket (sharing `_builtin_type_lexeme` between `builtin_type` and
     `annotation_value_type`), keeping `TOKEN_COUNT`, `LARGE_STATE_COUNT`, and
     `src/parser.c` compact without changing lexing or highlight captures.
  5. *External scanner unchanged*: `src/scanner.c` is untouched; no exercised
     expression case required scanner changes.
- **Fixtures and tests.** `fixtures/expressions-en.fab` (compiler-accepted)
  and `fixtures/live-edit-expressions.fab` (torn mid-keystroke states) cover
  arithmetic/comparison grouping, precedence, and recovery; `scripta/test_lowering.py`
  asserts mechanical ladder derivation, operator/tail/tier-swap mutations, and
  end-to-end parsed AST shapes for grouping, precedence, and associativity. Nine
  previously allowlisted entries in `scripta/parse_structure_allowlist.json`
  were retired by this slice.

---

## The compiler reference tree

Ruling (operator decision, 2026-12-11): **the compiler's parse tree is the
reference tree.** `faber debug parse <file>` (the pinned release binary; `-`
for stdin) emits one entry per top-level statement — `kind` (`Func`,
`Class`, `Var`, `Import`, `Entry`, `Block`), `span` (body-relative byte
offsets), `annotations` (each with its own `kind` and `span`), and
`leading_trivia`. It is shallow: it does not descend into bodies. The
generated grammar must reproduce that structure wherever the code is
well-formed — each compiler statement corresponds to one tree-sitter node of
a kind that maps to the compiler's kind, and every annotation the compiler
attaches to that statement lies inside that node. The only licensed
exceptions are **recovery** (torn or incomplete code), **lexical gaps**
(constructs not yet tokenized), and **genuine ambiguity**. Anything else is a
bug, not a "known fallback".

`npm run check:structure` (`scripta/check_parse_structure.py`) enforces this
for every fixture the pinned compiler parses successfully:

- **Extent** — one named tree-sitter node ends exactly where the compiler
  statement ends and starts at or before the statement and its annotations
  (it may extend back over the statement's own leading trivia, and may not
  overlap the previous statement).
- **Kind** — the node's type maps to the compiler's statement kind through
  `COMPILER_KIND_TO_TS_NODES` in the script (the one declared mapping; an
  unmapped compiler kind fails loudly).
- **Annotations** — every compiler annotation span is covered exactly by a
  descendant of that node.

Fixtures the compiler rejects (torn live-edit states) are skipped — that is
the recovery exception, and `npm run test:parse` still requires them to parse
with 0 `ERROR` / 0 `MISSING` nodes. Own-line, stacked, and argument-carrying
annotations are covered by `fixtures/annotations-own-line-en.fab`
(compiler-accepted; every statement matches the reference tree); torn
annotation states — same-line annotation + declaration (E0353 when complete
in 1.35.0), an annotation as the last line of a block, a trailing annotation,
and a lone `@` — are covered by `fixtures/live-edit-annotations.fab`.

Statements that still fail on **extent** for reasons owned by pending
lowering are allowlisted in `scripta/parse_structure_allowlist.json`, each
entry anchored by (fixture, kind, span) and naming its owning issue (#25
declaration bodies behind the #11 statement/expression slices, #26 the import
value-binding arm). The check fails on any mismatch not in the allowlist and
on any allowlist entry that no longer matches a real failure; annotation-
attachment and kind failures are never allowlistable.

---

## Repository layout

```text
tree-sitter-faber/
  extension.toml             # Zed manifest (must be at repo root)
  grammar.js                 # generated Tree-sitter grammar
  languages/faber/
    config.toml              # language name, .fab suffix, brackets
    highlights.scm           # Zed reads this path (not queries/ alone)
  queries/highlights.scm     # duplicate for tree-sitter CLI (must stay identical)
  grammars/
    fab.tmLanguage.json      # generated TextMate grammar
  src/scanner.c              # line-start `#` comment policy
  scripta/
    regenerate               # generate grammar + parser + TextMate from the pinned commit
    radix_vocab.py           # pinned public inputs -> vocabulary + grammar.jsonl rows
    faber_release.py         # pinned public release binary -> contract oracle
    grammar_inventory.json   # per-row upstream coverage inventory (see below)
    check_grammar_inventory.py  # inventory vs pinned rows vs generator lowering set
    prepare_zed_dev          # clear Zed's cached grammar clone before reinstall
    check_highlight_contract.py
    check_parse_fixtures.py  # fixtures parse with 0 ERROR / 0 MISSING nodes
    check_query_copies.py    # queries/ and languages/ highlight copies agree
    check_regen_noop.sh      # prove regenerate is a no-op on a clean tree
    check_pin_drift.sh       # extension.toml rev vs HEAD split-brain guard
    test_radix_vocab.py      # loader + grammar.jsonl validation unit tests
  fixtures/                  # contract inputs (locale-en.fab, locale-la.fab, ...)
  .github/workflows/ci.yml   # the CI gate (pull_request + push to main)
```

`grammars/faber/` (Zed's git clone of the grammar at `extension.toml` `rev`) and
`grammars/faber.wasm` are created locally by Zed and are **gitignored**.
`.faber-pin/` is the pinned-input cache and `.faber-bin/` the pinned release
oracle cache (both derived data, gitignored).

---

## Troubleshooting (Zed)

Symptoms are often “no highlighting” with little or no UI error. Check
**Command Palette → `zed: open log`** and search for `faber` or `highlights query`.

### No highlighting at all / language not Faber

| Log or symptom | Cause | Fix |
|---|---|---|
| `no such grammar faber` | `[grammars.faber]` missing or WASM not built | Ensure `extension.toml` has `[grammars.faber]`; reinstall dev extension |
| `no extension manifest found` | Wrong directory selected | Point dev extension at **repo root** (`extension.toml` must be there) |
| Language shows Plain Text | `.fab` not associated | Reinstall extension; confirm `languages/faber/config.toml` has `path_suffixes = ["fab"]` |

### Highlighting worked, then broke after `git pull`

| Log or symptom | Cause | Fix |
|---|---|---|
| `Invalid node type "annotation"` (or other node) | **Stale WASM**: Zed kept an old compiled grammar but loaded new `highlights.scm` | `./scripta/prepare_zed_dev`, then reinstall dev extension |
| `skipping compilation … up to date` but queries fail | Same stale-cache issue | `prepare_zed_dev` forces reclone/recompile |
| `Query error at 1:1` with `//` comment | Tree-sitter queries use **`;` comments**, not `//` | Regenerate from current `scripta/` (should not happen on release commits) |
| `Error loading highlights query` / `Impossible pattern` | Invalid `highlights.scm` for current grammar | Fix queries, regenerate; validate with `tree-sitter query queries/highlights.scm fixtures/*.fab` |

### The split-brain dev-extension model (read this once)

Even when you install from a **local directory**, Zed does two different things:

1. **Highlights + language config** — read from your local tree (`languages/faber/`).
2. **Parser WASM** — built from a **git clone** of `extension.toml` →
   `[grammars.faber] repository` at pin `rev`, stored under `grammars/faber/`.

So local edits to `grammar.js` do not affect Zed until that commit is **pushed** and
`rev` points at it (or you wipe the clone and reinstall after the pin moves).
`highlights.scm` can move ahead of WASM and break loading — that is the failure mode
we hit most often.

**Reliable recovery:**

```bash
npm run check:pin-drift    # diagnose whether pin is stale
./scripta/prepare_zed_dev  # clear Zed's cached clone/WASM
# Command Palette → zed: install dev extension → this repo root
# Confirm log: "compiling faber parser" (not skip)
```

When the pin-drift check fails, advance the pin per the
[Pin-drift check](#pin-drift-check) section before reinstalling.

### `failed to compile grammar` / directory already exists

| Log or symptom | Cause | Fix |
|---|---|---|
| `directory already exists, but is not a git clone` | `grammars/faber/` exists but is not Zed's clone | `./scripta/prepare_zed_dev` |
| `failed to compile grammar` | Corrupt clone, conflict with local files in `grammars/faber/` | `prepare_zed_dev`, reinstall |

Do not commit `grammars/faber/`; it is Zed's working copy.

### Annotation colors look wrong (not a hard failure)

The grammar uses a thin `annotation` subtree (`@ cli`, `@ json`, `@ optio`, …).
Annotation **names** and **modifiers** (`descriptio`, `longum`, `nomen`) come from
Radix annotation vocabulary (and the `en`/`la` pack spellings of it, e.g. `option`,
`long`, `description`), separate from global keywords and builtin types. If a new
CLI annotation spelling is missing, add it in Radix / `scripta/radix_vocab.py`
and regenerate.

### Pin-drift check

`npm run check:pin-drift` (or `bash scripta/check_pin_drift.sh`) validates that
`extension.toml` `[grammars.faber].rev` is not behind HEAD while parser/query
artifacts have changed. This prevents the **split-brain** failure mode where
Zed builds parser WASM from the pinned rev but reads highlights from the local
tree — producing `Invalid node type` or `Impossible pattern` query errors.

The check passes when:
- The pinned rev matches HEAD, **or**
- Parser/query artifacts (`src/parser.c`, `src/scanner.c`, `src/grammar.json`,
  `src/node-types.json`, `queries/highlights.scm`, `languages/faber/highlights.scm`)
  are unchanged between the pin and HEAD.

The check fails when the pin is behind HEAD **and** artifacts differ.

### Registry publishing (not dev install)

Published extensions need `extension.toml` `rev` = a commit SHA on GitHub:

1. Push grammar changes.
2. `npm run check:pin-drift` — should pass once `rev` matches the pushed SHA.
3. Copy the new SHA into `extension.toml`.
4. Commit and push again (chicken-and-egg by design).
5. PR to `zed-industries/extensions`.

For day-to-day work on your machine, dev extension + `prepare_zed_dev` is enough.
The pin-drift check is advisory between pushes: it will warn when local HEAD
has un-pushed parser/query changes, but this is expected mid-iteration.

---

## Contract test

The contract test compares live lex tokens from a real compiler binary (the
[oracle](#pinned-release-oracle)) with Tree-sitter leaves on fixtures. On a
clean clone the oracle is the pinned public release binary, fetched and
sha256-verified automatically into `.faber-bin/` — no compiler checkout and no
cargo build are needed. A `$RADIX_ROOT`/`--radix-root` checkout build
(`<root>/target/debug/radix`) still wins for maintainer work, and `--faber-bin`
/ `$FABER_BIN` selects a specific binary. Each oracle invocation runs in its
own process group under a hard timeout (`FABER_LEX_TIMEOUT`, default 15s) so a
hung `lex` cannot hang the check.

```bash
npm test
npm run test:corpus-derived
npm run audit:corpus   # optional, see below
```

`npm test` compares normalized `lex` token-kind sequences with Tree-sitter
leaves on all fixtures, validates both highlight query surfaces
(`queries/highlights.scm` and `languages/faber/highlights.scm`) against the
same files, requires the two highlight query copies to be byte-identical
(`npm run check:queries` runs just that part), and runs an invalid-node query
probe that must fail. The default `npm test` path includes
`fixtures/corpus-derived.fab`, a stable in-repo regression fixture distilled from
snippets of the compiler repository's `corpus/` that should block releases when parser/highlight drift
returns.

`fixtures/locale-en.fab` and `fixtures/locale-la.fab` cover one file per reader
locale; the contract also pins real keyword, type, null, and boolean spellings in
each (and member names after `.`) to their expected node kinds, because the Radix
side of the comparison is classified from the same vocabulary the grammar is
generated from and cannot detect a spelling that silently stopped being a keyword.

`fixtures/geometry-en.fab` and `fixtures/geometry-la.fab` cover the same
geometry surface in both reader locales: type-first declarations, an `@`
annotation, record literals, field access, and the Unicode operators geometry
code leans on. `fixtures/live-edit-en.fab` holds mid-keystroke states (torn
declarations, dangling operators, unterminated blocks, partial identifiers,
blank lines) that must keep token highlighting alive without erroring the
parser. For these fixtures the contract additionally asserts highlight-query
captures: each expected `(capture, token)` pair (for example `keyword` on `fn`,
`operator` on `←`) must be produced by both `queries/highlights.scm` and
`languages/faber/highlights.scm`, so a regressing query or keyword table loses
highlighting here visibly.

`npm run test:corpus-derived` isolates that fixture when narrowing a regression.
`npm run test:parse` parses every fixture with the pinned tree-sitter CLI and
fails on any `ERROR`/`MISSING` node, so a construct the generated grammar
cannot tokenize fails visibly even when the contract fixtures avoid it.

`fixtures/annotations-own-line-en.fab` (compiler-accepted) and
`fixtures/live-edit-annotations.fab` (torn states the compiler rejects) cover
the own-line/stacked/same-line/argument-carrying annotation attachment that
issue #23 fixed; the structural contract for them lives in
[The compiler reference tree](#the-compiler-reference-tree).

`npm run audit:corpus` runs the pinned corpus sample (`CORPUS_AUDIT_PATHS`, the
first 25 sorted `corpus/*.fab` files of the pinned public export, fetched
through the same pin cache; `FABER_CORPUS_ROOT`/`$RADIX_ROOT` still override).
It is broader optional validation before expanding the default gate, and it is
**not green today** (19 of 25 files pass at the 1.35 pin). The failures are
upstream-sync findings, not local bugs: `format/imaginary.fab` (the imaginary
literal suffix is a new 1.35 lexical surface the grammar does not tokenize
yet), `format/en-blank-lines.fab` (a numeric-literal tokenization difference),
`format/keyword-ex-objectum.fab` and the three `format/modifier-*.fab` files
and `format/legacy-header-sections.fab` (operator/section structures the
grammar splits differently than the 1.35 lexer). Those need the upstream
vocabulary/grammar sync slices (#9–#11 and successors), not a local fix; they
are exactly the kind of finding the audit exists to surface.

---

## CI

`.github/workflows/ci.yml` runs on every pull request and push to `main` (no
schedule — a scheduled upstream updater is issue #13) on `ubuntu-latest` and
`macos-14`, with pinned tooling: Node 22, Python 3.11,
`tree-sitter-cli@0.24.7` (exact, via `package-lock.json`; the same version
`npm run generate` uses, which also proves a clean Linux runner regenerates the
committed `src/` byte-identically), the pinned grammar-input commit
(`PINNED_FABER_SHA`), and the pinned release oracle (`PINNED_RELEASE_TAG`).
Upstream caches (`.faber-pin/`, `.faber-bin/`) are keyed on the pin scripts so
a pin advance refetches.

Gates, in order:

1. `npm run fetch:oracle` — download + sha256-verify the pinned release binary.
2. `npm run test:vocab` — loader + `grammar.jsonl` validation unit tests.
3. `npm run check:inventory` — the upstream grammar coverage inventory matches
   the pinned rows and the generator's lowering set (see
   [Upstream grammar coverage inventory](#upstream-grammar-coverage-inventory)).
4. `npm run check:regen-noop` — regenerate from the pinned inputs and require a
   clean tree (fails on stale generated artifacts).
5. A self-test of that gate: a mutated generated artifact must turn
   `check:regen-noop` red, or the job fails.
6. `npm test` — the highlight contract against the pinned release oracle
   (includes the highlight-query copy identity check).
7. `npm run check:queries` — the two highlight query copies agree (standalone).
8. `npm run test:parse` — fixtures parse with 0 `ERROR` / 0 `MISSING` nodes.
9. `npm run check:structure` — every compiler statement matches the generated
   tree (see [The compiler reference tree](#the-compiler-reference-tree));
   known-remaining extent failures are allowlisted with their owning issue.

Deliberately **not** gated: `npm run check:pin-drift` (`extension.toml` `rev`
== HEAD is unsatisfiable on a pre-merge branch, so it could never pass a PR;
advancing the pin is release work, issue #6) and `npm run audit:corpus`
(broader optional validation with known, intentionally unfixed gaps — see
[Contract test](#contract-test)).

---

## Notes

- `+++` frontmatter is highlighted as metadata, not Faber tokens.
- `#` comments are line-start only, matching Radix `scan.rs`.
- Mid-line `#` is a bare `hash` token (Radix reports a lex error).

## License

Licensed under either of [Apache License, Version 2.0](LICENSE-APACHE) or
[MIT license](LICENSE-MIT) at your option.
