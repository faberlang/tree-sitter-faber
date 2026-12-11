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
    the constructor's coverage guard passes; tests then overlay real rows."""
    vocab = base_vocab()
    stubs = {rid: make_row(rid, "'x'") for rid in gg.LOWERED_RULE_IDS}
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
        self.assertEqual(ctx.ref_expr("expression", "x"), "$._expr_soup")
        self.assertEqual(ctx.ref_expr("type_annotation", "x"), "$._word")
        self.assertEqual(ctx.ref_expr("statement_body", "x"), "$._statement_body")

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

    def test_leading_annotation_star_stays_line_local(self) -> None:
        row = make_row("nondum_functio_decl", "annotation* nondum_annotation annotation* 'functio'")
        ctx = base_context()
        node = gg._newline_tolerant(gg.parse_rhs(row.rhs, row.id))
        flat = json.dumps(node)
        # No newline alternatives may appear inside the leading annotation
        # repetitions; the hand-owned annotation family keeps its boundaries.
        self.assertNotIn('"edref"', flat.split("'functio'")[0])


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
            if row.id in self.ctx.nullable_rows:
                self.assertNotIn(f"        {row.id}: ($)", self.committed)
                continue
            block = gg.lower_rule_block(row, self.ctx)
            self.assertIn(
                block,
                self.committed,
                f"committed grammar.js drifted for {row.id}",
            )
            checked += 1
        self.assertEqual(checked, len(gg.LOWERED_RULE_IDS) - len(self.ctx.nullable_rows))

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


if __name__ == "__main__":
    unittest.main()
