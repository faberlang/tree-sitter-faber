#!/usr/bin/env python3
"""Unit tests for the production lowering in scripta/generate_grammar.py.

Covers the rhs mini-language parser, the declared editor mappings, the
newline-tolerance and nullability adjustments, the byte-exact reproduction of
the committed grammar.js from the pinned rows, and the mutation demo required
by issue #9: editing one production in a temporary copy of the pinned JSONL
changes the generated rule, while the unmutated input reproduces the committed
output byte-for-byte. Purely offline: every test builds its own rows and
vocabulary dictionaries; only the byte-parity test reads the pin cache (warm
after any `scripta/regenerate`) and is skipped with an explicit message when
the cache is unavailable.
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import generate_grammar as gg  # noqa: E402
from radix_vocab import GrammarRow, parse_grammar_jsonl  # noqa: E402


def make_row(rid: str, rhs: str, keywords: list[str] | None = None) -> GrammarRow:
    return GrammarRow(
        anchor=rid.replace("_", "-"),
        grammar=2,
        id=rid,
        keywords=tuple(keywords or []),
        line=0,
        prose="sha256:" + "0" * 64,
        region="rewrite",
        rhs=rhs,
        sidecar="sha256:" + "1" * 64,
        status="live",
    )


def base_vocab() -> dict[str, list[str]]:
    return {
        "boolean": ["falsum", "true", "verum"],
        "keyword_declaration": [
            "fixum",
            "functio",
            "genus",
            "import",
            "importa",
            "let",
            "magnitudo",
            "mut",
            "sit",
            "size",
            "varia",
        ],
        "keyword_control": ["main"],
        "keyword_other": ["as", "copy", "ex", "from", "own", "ut"],
        "builtin_type": ["f32", "numerus"],
        "operator": [
            "!",
            "(",
            ")",
            "*",
            "+",
            ",",
            "-",
            "/",
            ":",
            ";",
            "<",
            "=",
            ">",
            "?",
            "@",
            "⊥",
            "←",
            "↞",
            "↤",
            "↢",
            "∪",
            "∩",
        ],
        "annotation_name": [],
        "annotation_modifier": [],
    }


def base_context(rows: list[GrammarRow] | None = None, pack_keywords: dict | None = None) -> gg.LoweringContext:
    """A synthetic lowering context. Every lowered id gets a placeholder row so
    the constructor's coverage guard passes; tests then overlay real rows. The
    program-level `statement` row carries its real shape because the
    declaration annotation prefix is derived from it (issue #23)."""
    vocab = base_vocab()
    stubs = {rid: make_row(rid, "'x'") for rid in gg.LOWERED_RULE_IDS}
    stubs[gg.STATEMENT_ITEM_ROW_ID] = make_row(
        gg.STATEMENT_ITEM_ROW_ID,
        "annotation* statement_core | kernel_decl | ad_handler_decl | nondum_functio_decl",
    )
    for row in rows or []:
        stubs[row.id] = row
    return gg.LoweringContext(list(stubs.values()), vocab, pack_keywords or {})


class RhsParserTests(unittest.TestCase):
    def test_alternation_and_postfix(self) -> None:
        node = gg.parse_rhs("('a' 'b')? | 'c' 'd'*", "t")
        self.assertEqual(node[0], "choice")
        arms = node[1]
        self.assertEqual(arms[0], ("opt", ("seq", [("lit", "a"), ("lit", "b")])))
        self.assertEqual(arms[1], ("seq", [("lit", "c"), ("rep", ("lit", "d"))]))

    def test_nested_alternation_and_refs(self) -> None:
        node = gg.parse_rhs("('x' ref_a | other_ref)+ 'y'?", "t")
        self.assertEqual(node[0], "seq")
        plus, opt = node[1]
        self.assertEqual(plus[0], "rep1")
        inner = plus[1]
        self.assertEqual(inner[0], "choice")
        self.assertEqual(inner[1][0], ("seq", [("lit", "x"), ("ref", "ref_a")]))
        self.assertEqual(inner[1][1], ("ref", "other_ref"))
        self.assertEqual(opt, ("opt", ("lit", "y")))

    def test_garbage_fails_loudly(self) -> None:
        for rhs in ("'unterminated", "a $ b", "(a", "a))", ""):
            with self.assertRaises(gg.LoweringError):
                gg.parse_rhs(rhs, "t")


class LiteralResolutionTests(unittest.TestCase):
    def test_canonical_plus_locale_surfaces(self) -> None:
        ctx = base_context(pack_keywords={"en": {"varia": "mut"}, "la": {"varia": "varia"}})
        expr = ctx.literal_expr("varia", "t")
        self.assertIn('alias("varia", $.keyword_declaration)', expr)
        self.assertIn('alias("mut", $.keyword_declaration)', expr)
        self.assertTrue(expr.startswith("choice("))

    def test_glyph_aliases_to_operator(self) -> None:
        ctx = base_context()
        # Non-ASCII glyphs are emitted with ensure_ascii escapes.
        self.assertEqual(ctx.literal_expr("\u2190", "t"), 'alias("\\u2190", $.operator)')

    def test_punctuation_glyph_aliases_to_punctuation(self) -> None:
        ctx = base_context()
        self.assertEqual(ctx.literal_expr("{", "t"), 'alias("{", $.punctuation)')

    def test_unknown_literal_fails_loudly(self) -> None:
        ctx = base_context()
        with self.assertRaises(gg.LoweringError):
            ctx.literal_expr("|||", "t")

    def test_word_fallback_is_identifier(self) -> None:
        ctx = base_context()
        self.assertEqual(ctx.flat_symbol("kernel"), "$.identifier")


class RefResolutionTests(unittest.TestCase):
    def test_lowered_row_is_reference(self) -> None:
        rows = [make_row("varia_decl", "'varia'")]
        ctx = base_context(rows)
        self.assertEqual(ctx.ref_expr("varia_decl", "x"), "$.varia_decl")

    def test_editor_row_uses_declared_symbol(self) -> None:
        ctx = base_context()
        self.assertEqual(ctx.ref_expr("IDENTIFIER", "x"), "$._word")
        self.assertEqual(ctx.ref_expr("STRING", "x"), "$.string")
        self.assertEqual(ctx.ref_expr("nondum_annotation", "x"), "$.annotation")

    def test_pending_row_uses_declared_stand_in(self) -> None:
        ctx = base_context()
        self.assertEqual(ctx.ref_expr("cast_expr", "x"), "$._expr_construction")
        self.assertEqual(ctx.ref_expr("type_annotation", "x"), "$._word")
        self.assertEqual(ctx.ref_expr("statement_body", "x"), "$._statement_body")
        self.assertEqual(ctx.ref_expr("value_marker", "x"), "$._value_marker")
        # Non-expression rules referencing `assignment` resolve to `$.expression`
        # because upstream `expression : assignment`.
        self.assertEqual(ctx.ref_expr("assignment", "sit_decl"), "$.expression")

    def test_record_slice_stand_ins(self) -> None:
        """The #10 construction rows' pending references resolve through the
        declared mappings: `cast_expr` to the primary/postfix stand-in, and the
        constructor surface rows to the editor's own symbols."""
        ctx = base_context()
        self.assertEqual(ctx.ref_expr("type_annotation", "typed_constructor"), "$._word")
        self.assertEqual(ctx.ref_expr("hole_type", "typed_constructor"), "$._word")
        self.assertEqual(ctx.ref_expr("call_expr", "construction_source"), "$._expr_soup")
        self.assertEqual(ctx.ref_expr("json_value", "json_member"), "$._expr_soup")
        self.assertEqual(ctx.ref_expr("array_element_list", "typed_constructor"), "$._expr_soup")
        self.assertEqual(ctx.ref_expr("qualified_ident", "finge_expr"), "$._word")
        self.assertEqual(ctx.ref_expr("IDENTIFIER", "field_key"), "$._word")
        self.assertEqual(ctx.ref_expr("STRING", "field_key"), "$.string")

    def test_construction_stand_in_rule_lists_lowered_rows(self) -> None:
        """The stand-in rules keep the expression grouping/primary primitives
        and the top-level recovery soup cleanly separated (no `_expr_soup`
        inside `_expr_construction` or `_expr_primary`)."""
        self.assertIn("grouped_expr: ($)", gg.STANDIN_RULES_TEXT)
        self.assertIn("$.json_literal", gg.STANDIN_RULES_TEXT)
        self.assertIn("$._expr_primary", gg.STANDIN_RULES_TEXT)
        self.assertIn("_expr_soup: ($)", gg.STANDIN_RULES_TEXT)
        # `_expr_soup` must stay out of `_expr_construction` to prevent GLR
        # soup explosions inside the recursive expression tiers.
        after_primary = gg.STANDIN_RULES_TEXT.split("_expr_primary: ($)", 1)[1]
        self.assertNotIn("$._expr_soup", after_primary)

    def test_construction_rows_carry_dynamic_edge(self) -> None:
        """typed_constructor/json_literal/finge_expr emit prec.dynamic(1, …)
        and block_stmt carries the same edge, so complete structural readings
        outrank the flat soup while torn ones fall back error-free."""
        self.assertEqual(gg.CONSTRUCTION_DYNAMIC_ROOTS, {"finge_expr", "json_literal", "typed_constructor"})
        self.assertEqual(gg.BLOCK_BODY_RULES, {"block_stmt"})
        self.assertEqual(gg.CONSTRUCTION_DYNAMIC_PRECEDENCE, 1)
        rows = [
            make_row("typed_constructor", "(type_annotation | hole_type) '{' field_list? '}' | '{' field_list '}'"),
            make_row("block_stmt", "'{' statement* '}'"),
        ]
        ctx = base_context(rows)
        lines = gg.lower_rule_lines(rows[0], ctx)
        self.assertTrue(lines[0].lstrip().startswith("prec.dynamic(1, "))
        lines = gg.lower_rule_lines(rows[1], ctx)
        self.assertTrue(lines[0].lstrip().startswith("prec.dynamic(1, "))

    def test_unknown_reference_fails_loudly(self) -> None:
        ctx = base_context()
        with self.assertRaises(gg.LoweringError):
            ctx.ref_expr("no_such_row", "x")

    def test_missing_lowered_id_fails_at_construction(self) -> None:
        rows = [make_row("other", "'x'")]
        with self.assertRaises(gg.LoweringError):
            gg.LoweringContext(rows, base_vocab(), {})


class NewlineToleranceTests(unittest.TestCase):
    def test_member_repeats_grow_newline_alternative(self) -> None:
        row = make_row("genus_member", "genus_field_decl*")
        ctx = base_context()
        node = gg._newline_tolerant(gg.parse_rhs(row.rhs, row.id))
        self.assertEqual(node[0], "rep")
        inner = node[1]
        self.assertEqual(inner[0], "choice")
        self.assertEqual(inner[1][0], ("edref", "faber_newline"))
        self.assertEqual(inner[1][1], ("ref", "genus_field_decl"))

    def test_annotation_star_lowers_to_newline_tolerant_prefix(self) -> None:
        """Issue #23: a leading `annotation*` repetition lowers as the
        annotation prefix — optional, edge-carrying, newline-tolerant — so
        one or more own-line annotations attach across the newlines to the
        declaration they modify, exactly as the compiler attaches them."""
        row = make_row("kernel_decl", "annotation* 'nucleum'")
        ctx = base_context()
        node = gg._newline_tolerant(gg.parse_rhs(row.rhs, row.id))
        self.assertEqual(node[0], "seq")
        prefix = node[1][0]
        self.assertEqual(prefix, ("opt", ("annprefix", ("ref", "annotation"))))
        text = gg._inline_text(prefix, ctx, row.id)
        self.assertTrue(text.startswith("optional(prec.dynamic(1, "))
        self.assertIn("repeat(choice($.faber_newline, $.annotation))", text)
        # The non-empty run keeps one mandatory annotation between the runs.
        self.assertIn(", $.annotation, repeat(", text)

    def test_annotation_attach_precedence_is_declared(self) -> None:
        """The attach edge and the floating sibling edge are declared
        constants: the attach reading must outrank the floating recovery
        sibling by construction, so a positive attach edge and a negative
        floating edge are required."""
        self.assertGreater(gg.ANNOTATION_ATTACH_DYNAMIC_PRECEDENCE, 0)
        self.assertLess(gg.FLOATING_ANNOTATION_DYNAMIC_PRECEDENCE, 0)

    def test_emitted_grammar_carries_floating_annotation_alternative(self) -> None:
        """`program` reads annotations through the declared floating sibling
        (the recovery reading) rather than the bare annotation rule, and the
        flat stream consumes a stray at_sign."""
        committed = self.grammar_js().read_text(encoding="utf-8")
        self.assertIn("repeat(choice($._floating_annotation, $._declaration, $._token))", committed)
        self.assertIn("prec.dynamic(-2, $.annotation)", committed)
        self.assertIn("                $.at_sign,\n", committed)

    @staticmethod
    def grammar_js() -> Path:
        return Path(__file__).resolve().parent.parent / "grammar.js"


class AnnotationPrefixDerivationTests(unittest.TestCase):
    """Issue #23: the program-level annotation prefix is derived from the
    `statement` row's own production, and only the declaration roots without
    a production-native prefix receive it."""

    def test_prefix_roots_exclude_production_native_rows(self) -> None:
        rows = [
            make_row("statement", "annotation* statement_core | kernel_decl | nondum_functio_decl"),
            make_row("kernel_decl", "annotation* 'nucleum' IDENTIFIER"),
            make_row("nondum_functio_decl", "annotation* nondum_annotation annotation* 'functio' IDENTIFIER"),
            make_row("functio_decl", "'functio' IDENTIFIER"),
            make_row("binding_decl", "fixum_decl | varia_decl"),
            make_row("importa_decl", "importa_record | importa_sugar"),
            make_row("incipit_stmt", "'incipit' entry_header block_stmt"),
            make_row("genus_decl", "'genus' IDENTIFIER '{' genus_member* '}'"),
        ]
        ctx = base_context(rows)
        self.assertEqual(
            ctx.prefix_root_ids,
            {"binding_decl", "functio_decl", "genus_decl", "importa_decl", "incipit_stmt"},
        )

    def test_lowered_root_carries_derived_prefix(self) -> None:
        rows = [
            make_row("statement", "annotation* statement_core | kernel_decl | nondum_functio_decl"),
            make_row("functio_decl", "'functio' IDENTIFIER"),
        ]
        ctx = base_context(rows)
        lines = gg.lower_rule_lines(rows[1], ctx)
        body = "\n".join(lines)
        self.assertIn("optional(", body)
        self.assertIn("prec.dynamic(1, seq(", body)
        self.assertIn("repeat(choice($.faber_newline, $.annotation))", body)
        # The production's own body is still generated below the prefix.
        self.assertIn('seq(alias("functio", $.keyword_declaration)', body)

    def test_native_prefix_row_is_not_duplicated(self) -> None:
        rows = [
            make_row("statement", "annotation* statement_core | kernel_decl | nondum_functio_decl"),
            make_row("kernel_decl", "annotation* 'nucleum' IDENTIFIER"),
        ]
        ctx = base_context(rows)
        lines = gg.lower_rule_lines(rows[1], ctx)
        body = "\n".join(lines)
        # Exactly one prefix (the production-native one), not two.
        self.assertEqual(body.count("repeat(choice($.faber_newline, $.annotation))"), 2)
        self.assertNotIn("seq(", body.split("prec.dynamic")[0])

    def test_changed_statement_shape_fails_generation_loudly(self) -> None:
        """The prefix is derived from the pinned `statement` row: if the
        upstream row's first arm loses its leading `annotation*`, generation
        must fail instead of silently dropping the attachment."""
        rows = [
            make_row("statement", "statement_core | kernel_decl"),
            make_row("functio_decl", "'functio' IDENTIFIER"),
        ]
        ctx = base_context(rows)
        with self.assertRaises(gg.LoweringError):
            ctx.annotation_prefix()

    def test_missing_statement_row_fails_generation_loudly(self) -> None:
        ctx = base_context([])
        ctx.rows = {k: v for k, v in ctx.rows.items() if k != gg.STATEMENT_ITEM_ROW_ID}
        with self.assertRaises(gg.LoweringError):
            ctx.annotation_prefix()

    def test_mutated_production_moves_the_prefix_mechanism(self) -> None:
        """The #23 mutation demo: dropping `annotation*` from a root's own
        production makes the generator inject the statement-derived prefix
        instead, changing the generated rule deterministically; the unmutated
        production keeps its native prefix."""
        rows = [
            make_row("statement", "annotation* statement_core | kernel_decl | nondum_functio_decl"),
            make_row("kernel_decl", "annotation* 'nucleum' IDENTIFIER"),
        ]
        ctx = base_context(rows)
        original = gg.lower_rule_lines(rows[1], ctx)
        self.assertIn("kernel_decl", ctx.rows)
        self.assertNotIn("kernel_decl", ctx.prefix_root_ids)
        self.assertIn("alias('nucleum'", "\n".join(original).replace('"', "'"))

        mutated = make_row("kernel_decl", "'nucleum' IDENTIFIER")
        mutated_ctx = base_context([rows[0], mutated])
        self.assertIn("kernel_decl", mutated_ctx.prefix_root_ids)
        changed = gg.lower_rule_lines(mutated, mutated_ctx)
        self.assertNotEqual(original, changed)
        body = "\n".join(changed)
        self.assertIn("optional(", body)
        self.assertIn("prec.dynamic(1, seq(", body)


class NullableInliningTests(unittest.TestCase):
    def test_param_list_is_nullable_and_inlined(self) -> None:
        rows = [
            make_row("param_list", "(parameter (',' parameter)*)?"),
            make_row("parameter", "type_annotation name_slot"),
            make_row("type_annotation", "concrete_type"),
            make_row("name_slot", "IDENTIFIER | '?'"),
            make_row("concrete_type", "IDENTIFIER"),
            make_row("functio_decl", "'functio' IDENTIFIER '(' param_list ')'"),
            make_row("IDENTIFIER", ""),
        ]
        # IDENTIFIER here is a stand-in spelling for the test only; the real
        # row is editor-owned and resolves through EDITOR_ROW_SYMBOLS.
        ctx = base_context(rows)
        self.assertIn("param_list", ctx.nullable_rows)
        self.assertNotIn("functio_decl", ctx.nullable_rows)
        # The nullable row is inlined, not emitted as a rule.
        section = gg.build_lowered_rules_section(rows, ctx)
        self.assertNotIn("param_list: ($)", section)
        self.assertIn("functio_decl: ($)", section)
        # The use site carries the inlined production with its optionality.
        self.assertIn("optional(seq(", section)


class CommittedOutputParityTests(unittest.TestCase):
    """Byte-parity against the committed grammar.js from the pinned rows."""

    GRAMMAR_JS = Path(__file__).resolve().parent.parent / "grammar.js"

    def setUp(self) -> None:
        pin = Path(__file__).resolve().parent.parent / ".faber-pin"
        jsonl = None
        for sha_dir in sorted(pin.glob("*")):
            candidate = sha_dir / "grammar" / "sources" / "grammar.jsonl"
            if candidate.is_file():
                jsonl = candidate
        if jsonl is None:
            self.skipTest(
                "pin cache unavailable (.faber-pin): run scripta/regenerate once"
            )
        self.rows = parse_grammar_jsonl(jsonl.read_text(encoding="utf-8"))
        from radix_vocab import load_vocabulary, resolve_source_root

        source = resolve_source_root(None)
        self.vocab = load_vocabulary(source)
        self.ctx = gg.build_lowering_context(source, self.rows, self.vocab)
        self.committed = self.GRAMMAR_JS.read_text(encoding="utf-8")

    def test_every_lowered_row_block_is_byte_exact(self) -> None:
        checked = 0
        for row in self.rows:
            if row.id not in gg.LOWERED_RULE_IDS:
                continue
            if row.id in self.ctx.inlined_rows:
                self.assertNotIn(f"        {row.id}: ($)", self.committed)
                continue
            block = gg.lower_rule_block(row, self.ctx)
            self.assertIn(
                block,
                self.committed,
                f"committed grammar.js drifted for {row.id}",
            )
            checked += 1
        self.assertEqual(checked, len(gg.LOWERED_RULE_IDS) - len(self.ctx.inlined_rows))

    def test_regenerating_the_whole_file_is_byte_identical(self) -> None:
        from radix_vocab import load_grammar_rows, resolve_source_root

        source = resolve_source_root(None)
        rows = load_grammar_rows(source)
        rebuilt = gg.build_grammar_js(self.vocab, rows, self.ctx)
        self.assertEqual(rebuilt, self.committed)


class MutationDemoTests(unittest.TestCase):
    """The issue #9 done-when: changing a test production changes the
    generated output, deterministically."""

    GRAMMAR_JS = Path(__file__).resolve().parent.parent / "grammar.js"

    def setUp(self) -> None:
        pin = Path(__file__).resolve().parent.parent / ".faber-pin"
        jsonl = None
        for sha_dir in sorted(pin.glob("*")):
            candidate = sha_dir / "grammar" / "sources" / "grammar.jsonl"
            if candidate.is_file():
                jsonl = candidate
        if jsonl is None:
            self.skipTest("pin cache unavailable (.faber-pin)")
        self.pinned = jsonl
        self.rows = parse_grammar_jsonl(jsonl.read_text(encoding="utf-8"))
        from radix_vocab import load_vocabulary, resolve_source_root

        source = resolve_source_root(None)
        vocab = load_vocabulary(source)
        self.ctx = gg.LoweringContext(self.rows, vocab, {
            locale: gg.read_pack_tables(source / "locale" / locale / "pack.toml")["keywords"]
            for locale in gg.HIGHLIGHT_LOCALES
        })

    def test_mutated_production_changes_the_generated_rule(self) -> None:
        varia = next(r for r in self.rows if r.id == "varia_decl")
        original = gg.lower_rule_block(varia, self.ctx)

        # Mutation 1: the plain-initializer arrow becomes '=' (a scanned
        # glyph, so the mutation stays lexically valid).
        mutated_text = varia.rhs.replace("('←' (value_marker? expression | await_rhs))", "('=' (value_marker? expression | await_rhs))")
        self.assertNotEqual(mutated_text, varia.rhs)
        mutated = make_row("varia_decl", mutated_text, list(varia.keywords))
        changed = gg.lower_rule_block(mutated, self.ctx)
        self.assertNotEqual(original, changed)
        self.assertNotIn('alias("=", $.operator)', original)
        self.assertIn('alias("=", $.operator)', changed)

        # Mutation 2: drop the conversion-directed initializer arm entirely.
        dropped_text = varia.rhs.replace("(('↤' | '↞') (assignment | await_rhs) via_clause? inline_default?) | ", "")
        self.assertNotEqual(dropped_text, varia.rhs)
        dropped = make_row("varia_decl", dropped_text, list(varia.keywords))
        removed_arm = gg.lower_rule_block(dropped, self.ctx)
        self.assertNotEqual(original, removed_arm)
        self.assertNotIn('\\u21a4', removed_arm)
        self.assertIn('\\u21a4', original)

        # Determinism: lowering the same production twice is byte-stable.
        self.assertEqual(original, gg.lower_rule_block(varia, self.ctx))
        self.assertEqual(changed, gg.lower_rule_block(mutated, self.ctx))

    def test_unmutated_input_reproduces_the_committed_rule(self) -> None:
        varia = next(r for r in self.rows if r.id == "varia_decl")
        original = gg.lower_rule_block(varia, self.ctx)
        committed = self.GRAMMAR_JS.read_text(encoding="utf-8")
        self.assertIn(original, committed)


class RecordSliceMutationTests(unittest.TestCase):
    """The issue #10 done-when: changing a record-construction production in
    a temporary copy of the pinned rows changes the generated rule, while
    the unmutated rows reproduce the committed rules byte-for-byte."""

    GRAMMAR_JS = Path(__file__).resolve().parent.parent / "grammar.js"

    RECORD_SLICE_ROWS = (
        "typed_constructor",
        "field_list",
        "field_init",
        "field_key",
        "construction_source",
        "json_literal",
        "json_member",
        "finge_expr",
    )

    def setUp(self) -> None:
        pin = Path(__file__).resolve().parent.parent / ".faber-pin"
        jsonl = None
        for sha_dir in sorted(pin.glob("*")):
            candidate = sha_dir / "grammar" / "sources" / "grammar.jsonl"
            if candidate.is_file():
                jsonl = candidate
        if jsonl is None:
            self.skipTest("pin cache unavailable (.faber-pin)")
        self.rows = {row.id: row for row in parse_grammar_jsonl(jsonl.read_text(encoding="utf-8"))}
        from radix_vocab import load_vocabulary, resolve_source_root

        source = resolve_source_root(None)
        vocab = load_vocabulary(source)
        self.ctx = gg.LoweringContext(list(self.rows.values()), vocab, {
            locale: gg.read_pack_tables(source / "locale" / locale / "pack.toml")["keywords"]
            for locale in gg.HIGHLIGHT_LOCALES
        })

    def test_every_record_slice_row_is_lowered_and_committed(self) -> None:
        """The assigned rows are in LOWERED_RULE_IDS and their lowered blocks
        appear byte-exact in the committed grammar.js (no hand-copied bodies:
        re-deriving them from the pinned rows must reproduce the file)."""
        for rid in self.RECORD_SLICE_ROWS:
            self.assertIn(rid, gg.LOWERED_RULE_IDS, rid)
            row = self.rows[rid]
            if row.id in self.ctx.nullable_rows:
                self.fail(f"{rid} unexpectedly nullable")
            self.assertIn(gg.lower_rule_block(row, self.ctx), self.GRAMMAR_JS.read_text(encoding="utf-8"))

    def test_mutated_typed_constructor_changes_the_generated_rule(self) -> None:
        typed = self.rows["typed_constructor"]
        original = gg.lower_rule_block(typed, self.ctx)

        # Mutation 1: the typed-constructor arm loses its construction source
        # (the optional `ex call_expr` suffix), so the generated rule must
        # stop referencing $.construction_source on that arm while the bare
        # braced arm keeps it.
        mutated_text = typed.rhs.replace("construction_source? | json_literal", "| json_literal")
        self.assertNotEqual(mutated_text, typed.rhs)
        changed = gg.lower_rule_block(make_row("typed_constructor", mutated_text, list(typed.keywords)), self.ctx)
        self.assertNotEqual(original, changed)
        self.assertIn("$.construction_source", original)
        self.assertIn("$.construction_source", changed)  # bare-brace arm keeps it
        self.assertLess(changed.count("$.construction_source"), original.count("$.construction_source"))

        # Mutation 2: the JSON-member alternative is dropped entirely.
        dropped_text = typed.rhs.replace(" | json_literal)", ")")
        self.assertNotEqual(dropped_text, typed.rhs)
        dropped = gg.lower_rule_block(make_row("typed_constructor", dropped_text, list(typed.keywords)), self.ctx)
        self.assertNotIn("$.json_literal", dropped)
        self.assertIn("$.json_literal", original)

        # Determinism: lowering the same production twice is byte-stable.
        self.assertEqual(original, gg.lower_rule_block(typed, self.ctx))

    def test_mutated_field_init_changes_the_generated_rule(self) -> None:
        field_init = self.rows["field_init"]
        original = gg.lower_rule_block(field_init, self.ctx)

        # The plain-field arrows collapse to `=` only: the generated rule
        # must lose its ← alias while keeping the = alias.
        mutated_text = field_init.rhs.replace("('←' | '=')", "'='")
        self.assertNotEqual(mutated_text, field_init.rhs)
        changed = gg.lower_rule_block(make_row("field_init", mutated_text, list(field_init.keywords)), self.ctx)
        self.assertNotEqual(original, changed)
        self.assertIn('\\u2190', original)
        self.assertNotIn('\\u2190', changed)
        self.assertIn('alias("=", $.operator)', changed)

        # The conversion-directed arm is dropped: the ↤ alias disappears.
        dropped_text = field_init.rhs.replace(" | (field_key '↤' expression via_clause? inline_default?)", "")
        self.assertNotEqual(dropped_text, field_init.rhs)
        dropped = gg.lower_rule_block(make_row("field_init", dropped_text, list(field_init.keywords)), self.ctx)
        self.assertNotIn('\\u21a4', dropped)
        self.assertIn('\\u21a4', original)


class ExpressionSliceMutationTests(unittest.TestCase):
    """The issue #11 done-when: mechanical precedence-ladder lowering from the
    pinned `grammar.jsonl` expression chain, mutation sensitivity for operators
    and tier ordering, and token-collapsing invariants."""

    GRAMMAR_JS = Path(__file__).resolve().parent.parent / "grammar.js"

    def setUp(self) -> None:
        pin = Path(__file__).resolve().parent.parent / ".faber-pin"
        jsonl = None
        for sha_dir in sorted(pin.glob("*")):
            candidate = sha_dir / "grammar" / "sources" / "grammar.jsonl"
            if candidate.is_file():
                jsonl = candidate
        if jsonl is None:
            self.skipTest("pin cache unavailable (.faber-pin)")
        self.rows = {row.id: row for row in parse_grammar_jsonl(jsonl.read_text(encoding="utf-8"))}
        from radix_vocab import load_vocabulary, resolve_source_root

        source = resolve_source_root(None)
        self.vocab = load_vocabulary(source)
        self.pack_keywords = {
            locale: gg.read_pack_tables(source / "locale" / locale / "pack.toml")["keywords"]
            for locale in gg.HIGHLIGHT_LOCALES
        }
        self.ctx = gg.LoweringContext(list(self.rows.values()), self.vocab, self.pack_keywords)

    def test_ladder_precedence_and_associativity_derived_from_pinned_rows(self) -> None:
        ladder = self.ctx.expression_ladder()
        self.assertEqual(ladder.tiers[0], "assignment")
        self.assertEqual(ladder.tiers[-1], "unary_expr")
        self.assertEqual(len(ladder.tiers), 17)
        # Precedence strictly increases from assignment through unary_expr.
        self.assertLess(ladder.precedence["assignment"], ladder.precedence["ternary"])
        self.assertLess(ladder.precedence["aut_expr"], ladder.precedence["et_expr"])
        self.assertLess(ladder.precedence["et_expr"], ladder.precedence["equality"])
        self.assertLess(ladder.precedence["equality"], ladder.precedence["comparison"])
        self.assertLess(ladder.precedence["bitwise_or_expr"], ladder.precedence["bitwise_xor_expr"])
        self.assertLess(ladder.precedence["bitwise_xor_expr"], ladder.precedence["bitwise_and_expr"])
        self.assertLess(ladder.precedence["comparison"], ladder.precedence["additive_expr"])
        self.assertLess(ladder.precedence["additive_expr"], ladder.precedence["multiplicative_expr"])
        self.assertLess(ladder.precedence["multiplicative_expr"], ladder.precedence["unary_expr"])
        # Associativity is derived from right-recursion on the tier's own id.
        self.assertEqual(ladder.associativity["assignment"], "right")
        self.assertEqual(ladder.associativity["ternary"], "right")
        self.assertEqual(ladder.associativity["unary_expr"], "right")
        self.assertEqual(ladder.associativity["additive_expr"], "left")
        self.assertEqual(ladder.associativity["multiplicative_expr"], "left")
        self.assertEqual(ladder.associativity["comparison"], "left")

    def test_emitted_rules_use_prec_left_and_prec_right(self) -> None:
        committed = self.GRAMMAR_JS.read_text(encoding="utf-8")
        self.assertIn("prec.left(", committed)
        self.assertIn("prec.right(", committed)
        add_block = gg.lower_rule_block(self.rows["additive_expr"], self.ctx)
        mul_block = gg.lower_rule_block(self.rows["multiplicative_expr"], self.ctx)
        assign_block = gg.lower_rule_block(self.rows["assignment"], self.ctx)
        unary_block = gg.lower_rule_block(self.rows["unary_expr"], self.ctx)
        self.assertIn("prec.left(", add_block)
        self.assertIn("prec.left(", mul_block)
        self.assertIn("prec.right(", assign_block)
        self.assertIn("prec.right(", unary_block)
        for block in (add_block, mul_block, assign_block, unary_block):
            self.assertIn(block, committed)

    def test_mutated_operator_and_tail_change_generated_rules(self) -> None:
        # Mutation 1: drop `⊔` from additive_expr -> emitted additive_expr loses \u2294.
        add_row = self.rows["additive_expr"]
        orig_add = gg.lower_rule_block(add_row, self.ctx)
        self.assertIn("\\u2294", orig_add)
        mut_rows = dict(self.rows)
        mut_rows["additive_expr"] = make_row(
            "additive_expr",
            add_row.rhs.replace(" | '⊔'", ""),
            list(add_row.keywords),
        )
        mut_ctx = gg.LoweringContext(list(mut_rows.values()), self.vocab, self.pack_keywords)
        changed_add = gg.lower_rule_block(mut_rows["additive_expr"], mut_ctx)
        self.assertNotIn("\\u2294", changed_add)
        self.assertNotEqual(orig_add, changed_add)

        # Mutation 2: drop `≉` from inlined `equality_tail` -> emitted `equality` loses \u2249.
        eq_orig = gg.lower_rule_block(self.rows["equality"], self.ctx)
        self.assertIn("\\u2249", eq_orig)
        tail_row = self.rows["equality_tail"]
        mut_rows2 = dict(self.rows)
        mut_rows2["equality_tail"] = make_row(
            "equality_tail",
            tail_row.rhs.replace(" | '≉'", ""),
            list(tail_row.keywords),
        )
        mut_ctx2 = gg.LoweringContext(list(mut_rows2.values()), self.vocab, self.pack_keywords)
        eq_changed = gg.lower_rule_block(mut_rows2["equality"], mut_ctx2)
        self.assertNotIn("\\u2249", eq_changed)
        self.assertNotEqual(eq_orig, eq_changed)

    def test_swapping_upstream_tiers_swaps_emitted_precedence(self) -> None:
        """Precedence integers are derived mechanically from the upstream chain:
        swapping `additive_expr` and `multiplicative_expr` in a copy of the rows
        swaps their emitted `prec.left(...)` numbers."""
        mut_rows = dict(self.rows)
        mut_rows["range_expr"] = make_row("range_expr", "multiplicative_expr range_tail?")
        mut_rows["multiplicative_expr"] = make_row(
            "multiplicative_expr",
            "additive_expr (('*' | '/' | '÷') additive_expr)*",
        )
        mut_rows["additive_expr"] = make_row(
            "additive_expr",
            "vel_expr (('+' | '-') vel_expr)*",
        )
        mut_ctx = gg.LoweringContext(list(mut_rows.values()), self.vocab, self.pack_keywords)
        orig_ladder = self.ctx.expression_ladder()
        mut_ladder = mut_ctx.expression_ladder()
        self.assertLess(
            orig_ladder.precedence["additive_expr"],
            orig_ladder.precedence["multiplicative_expr"],
        )
        self.assertGreater(
            mut_ladder.precedence["additive_expr"],
            mut_ladder.precedence["multiplicative_expr"],
        )


class ExpressionGroupingAndPrecedenceTests(unittest.TestCase):
    """End-to-end parse-tree assertions for #11 grouping, precedence, and
    associativity using the compiled tree-sitter parser."""

    REPO_ROOT = Path(__file__).resolve().parent.parent

    @classmethod
    def _parse_expr_shape(cls, expr_source: str) -> str:
        """Parse `const int v = <expr_source>` and return the compact S-expr
        tree of named expression/operator structure under `(expression ...)`."""
        from check_highlight_contract import run_tree_sitter_xml

        source = f"const int v = {expr_source}\n"
        root = run_tree_sitter_xml(cls.REPO_ROOT, source)
        expr = next((el for el in root.iter("expression")), None)
        if expr is None:
            raise AssertionError(f"no expression node parsed for {expr_source!r}")

        def fmt(el) -> str:
            kids = [fmt(c) for c in el]
            if not kids:
                return el.tag
            return f"({el.tag} {' '.join(kids)})"

        return fmt(expr)

    def test_multiplicative_binds_tighter_than_additive(self) -> None:
        shape = self._parse_expr_shape("1 + 2 * 3")
        self.assertEqual(
            shape,
            "(expression (additive_expr number operator (multiplicative_expr number operator number)))",
        )

    def test_grouping_overrides_precedence(self) -> None:
        shape = self._parse_expr_shape("(1 + 2) * 3")
        self.assertEqual(
            shape,
            "(expression (multiplicative_expr (grouped_expr punctuation (additive_expr number operator number) punctuation) operator number))",
        )

    def test_additive_is_left_associative(self) -> None:
        shape = self._parse_expr_shape("10 - 3 - 2")
        self.assertEqual(
            shape,
            "(expression (additive_expr (additive_expr number operator number) operator number))",
        )

    def test_unary_binds_tighter_than_multiplicative(self) -> None:
        shape = self._parse_expr_shape("-2 * 3")
        self.assertEqual(
            shape,
            "(expression (multiplicative_expr (unary_expr operator number) operator number))",
        )

    def test_comparison_and_logical_precedence(self) -> None:
        shape = self._parse_expr_shape("a + 1 ≺ b * 2 and c ≡ 0 or d ≢ 1")
        self.assertEqual(
            shape,
            "(expression (aut_expr "
            "(et_expr "
            "(comparison (additive_expr identifier operator number) operator (multiplicative_expr identifier operator number)) "
            "keyword_other "
            "(equality identifier operator number)) "
            "keyword_other "
            "(equality identifier operator number)))",
        )

    def test_bitwise_precedence_and_over_xor_over_or(self) -> None:
        shape = self._parse_expr_shape("1 ∨ 2 ⊻ 3 ∧ 4")
        self.assertEqual(
            shape,
            "(expression (bitwise_or_expr number operator "
            "(bitwise_xor_expr number operator "
            "(bitwise_and_expr number operator number))))",
        )

    def test_assignment_and_ternary_are_right_associative(self) -> None:
        assign_shape = self._parse_expr_shape("a ← b ← c")
        self.assertEqual(
            assign_shape,
            "(expression (assignment identifier operator (assignment identifier operator identifier)))",
        )
        tern_shape = self._parse_expr_shape("a ✓ b ✗ c ✓ d ✗ e")
        self.assertEqual(
            tern_shape,
            "(expression (ternary identifier operator identifier operator (ternary identifier operator identifier operator identifier)))",
        )

    def test_rounding_and_nested_grouping(self) -> None:
        shape = self._parse_expr_shape("⌊(a + b) * 2⌋")
        self.assertEqual(
            shape,
            "(expression (rounding_expr operator "
            "(multiplicative_expr (grouped_expr punctuation (additive_expr identifier operator identifier) punctuation) operator number) "
            "operator))",
        )


if __name__ == "__main__":
    unittest.main()
