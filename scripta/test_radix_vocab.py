#!/usr/bin/env python3
"""Unit tests for scripta/radix_vocab.py.

Covers the grammar.jsonl (faber-grammar/v1) row validation — schema/version
errors, duplicate rule IDs, capture-pending (empty-RHS) rows — and the
pinned-public-source resolution rules. Purely offline: the pinned-fetch cache
is pointed at a temp directory and pre-seeded, so no network is used and no
local compiler checkout is consulted.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import radix_vocab as rv  # noqa: E402


def make_row(**overrides: object) -> dict:
    """A minimal valid faber-grammar/v1 row; every row in the real file has these fields."""
    row = {
        "anchor": "regio-decl",
        "grammar": 2,
        "id": "regio_decl",
        "keywords": ["regio"],
        "line": 925,
        "prose": "sha256:" + "a" * 64,
        "region": "rewrite",
        "rhs": "REGIO IDENTIFIER",
        "schema": "faber-grammar/v1",
        "sidecar": "sha256:" + "b" * 64,
        "status": "live",
    }
    row.update(overrides)
    return row


def to_jsonl(rows: list[dict]) -> str:
    return "".join(json.dumps(row) + "\n" for row in rows)


class GrammarJsonlValidationTests(unittest.TestCase):
    def parse(self, rows: list[dict], origin: str = "test.jsonl") -> list[rv.GrammarRow]:
        return rv.parse_grammar_jsonl(to_jsonl(rows), origin=origin)

    def test_valid_rows_parse(self) -> None:
        rows = self.parse([make_row(), make_row(id="NUMBER", region="lexicon", rhs="", status="capture-pending", keywords=[])])
        self.assertEqual(len(rows), 2)
        self.assertTrue(rows[1].capture_pending)
        self.assertEqual(rows[1].id, "NUMBER")
        self.assertEqual(rows[0].keywords, ("regio",))

    def test_blank_lines_are_skipped(self) -> None:
        text = to_jsonl([make_row()]) + "\n\n" + to_jsonl([make_row(id="other_rule")])
        rows = rv.parse_grammar_jsonl(text, origin="test.jsonl")
        self.assertEqual([row.id for row in rows], ["regio_decl", "other_rule"])

    def test_empty_file_is_rejected(self) -> None:
        with self.assertRaises(rv.UpstreamInputError):
            rv.parse_grammar_jsonl("", origin="test.jsonl")

    def test_schema_mismatch_is_rejected(self) -> None:
        with self.assertRaises(rv.UpstreamInputError) as ctx:
            self.parse([make_row(schema="faber-grammar/v2")])
        self.assertIn("schema", str(ctx.exception))

    def test_missing_schema_is_rejected(self) -> None:
        row = make_row()
        del row["schema"]
        with self.assertRaises(rv.UpstreamInputError) as ctx:
            self.parse([row])
        self.assertIn("schema", str(ctx.exception))

    def test_unknown_grammar_generation_is_rejected(self) -> None:
        for generation in (1, 3):
            with self.assertRaises(rv.UpstreamInputError) as ctx:
                self.parse([make_row(grammar=generation)])
            self.assertIn("grammar generation", str(ctx.exception))

    def test_non_integer_generation_is_rejected(self) -> None:
        for bad in ("two", None, 2.0):
            with self.assertRaises(rv.UpstreamInputError) as ctx:
                self.parse([make_row(grammar=bad)])
            self.assertIn("grammar must be an integer", str(ctx.exception))

    def test_duplicate_rule_ids_are_rejected(self) -> None:
        with self.assertRaises(rv.UpstreamInputError) as ctx:
            self.parse([make_row(id="regio_decl"), make_row(anchor="other", keywords=[], rhs="X", id="regio_decl")])
        message = str(ctx.exception)
        self.assertIn("duplicate rule id", message)
        self.assertIn("regio_decl", message)

    def test_duplicate_ids_across_statuses_are_rejected(self) -> None:
        with self.assertRaises(rv.UpstreamInputError):
            self.parse(
                [
                    make_row(id="NEWLINE", region="lexicon", rhs="", status="capture-pending", keywords=[]),
                    make_row(id="NEWLINE", region="lexicon", rhs="", status="capture-pending", keywords=[]),
                ]
            )

    def test_capture_pending_row_requires_empty_rhs(self) -> None:
        with self.assertRaises(rv.UpstreamInputError) as ctx:
            self.parse(
                [make_row(id="NUMBER", region="lexicon", rhs="NUMBER_LITERAL", status="capture-pending", keywords=[])]
            )
        self.assertIn("empty rhs", str(ctx.exception))

    def test_capture_pending_row_requires_lexicon_region(self) -> None:
        with self.assertRaises(rv.UpstreamInputError) as ctx:
            self.parse([make_row(id="NUMBER", region="rewrite", rhs="", status="capture-pending", keywords=[])])
        self.assertIn("lexicon", str(ctx.exception))

    def test_live_row_requires_nonempty_rhs(self) -> None:
        with self.assertRaises(rv.UpstreamInputError) as ctx:
            self.parse([make_row(id="regio_decl", rhs="")])
        self.assertIn("empty rhs", str(ctx.exception))

    def test_live_row_requires_rewrite_region(self) -> None:
        with self.assertRaises(rv.UpstreamInputError) as ctx:
            self.parse([make_row(id="regio_decl", region="lexicon")])
        self.assertIn("rewrite", str(ctx.exception))

    def test_unknown_region_and_status_are_rejected(self) -> None:
        with self.assertRaises(rv.UpstreamInputError):
            self.parse([make_row(region="legacy")])
        with self.assertRaises(rv.UpstreamInputError):
            self.parse([make_row(status="retired")])

    def test_unknown_field_is_rejected(self) -> None:
        with self.assertRaises(rv.UpstreamInputError) as ctx:
            self.parse([make_row(notes="future addition")])
        self.assertIn("unexpected field", str(ctx.exception))

    def test_missing_field_is_rejected(self) -> None:
        row = make_row()
        del row["rhs"]
        with self.assertRaises(rv.UpstreamInputError):
            self.parse([row])

    def test_malformed_json_line_is_rejected_with_line_number(self) -> None:
        good = json.dumps(make_row())
        with self.assertRaises(rv.UpstreamInputError) as ctx:
            rv.parse_grammar_jsonl(good + "\n{not json}\n", origin="test.jsonl")
        self.assertIn("test.jsonl:2", str(ctx.exception))

    def test_non_object_row_is_rejected(self) -> None:
        with self.assertRaises(rv.UpstreamInputError):
            rv.parse_grammar_jsonl(json.dumps([make_row()]), origin="test.jsonl")

    def test_digest_fields_are_shape_checked(self) -> None:
        with self.assertRaises(rv.UpstreamInputError) as ctx:
            self.parse([make_row(prose="deadbeef")])
        self.assertIn("prose", str(ctx.exception))
        with self.assertRaises(rv.UpstreamInputError):
            self.parse([make_row(sidecar="sha256:zz" + "a" * 60)])

    def test_keywords_must_be_nonempty_strings(self) -> None:
        with self.assertRaises(rv.UpstreamInputError):
            self.parse([make_row(keywords=["regio", ""])])

    def test_invalid_line_field_is_rejected(self) -> None:
        for bad in (-1, "925", None, 1.5):
            with self.assertRaises(rv.UpstreamInputError):
                self.parse([make_row(line=bad)])


class PinnedSourceResolutionTests(unittest.TestCase):
    """resolve_source_root rules, exercised against temp caches and roots."""

    def setUp(self) -> None:
        self._old_env = {
            key: os.environ.get(key)
            for key in ("RADIX_ROOT", "FABER_PIN_CACHE")
        }
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.environ.pop("RADIX_ROOT", None)
        os.environ["FABER_PIN_CACHE"] = str(Path(self.tmp.name) / "pin-cache")

    def tearDown(self) -> None:
        for key, value in self._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def seed_pin_cache(self, sha: str, marker: str = "x") -> Path:
        cache = rv.pin_cache_root() / sha
        for rel in rv.PIN_PATHS:
            path = cache / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(marker, encoding="utf-8")
        return cache

    def test_explicit_root_wins_without_network_or_env(self) -> None:
        local = Path(self.tmp.name) / "checkout"
        local.mkdir()
        self.assertEqual(rv.resolve_source_root(local), local.resolve())

    def test_radix_root_env_override_is_honored(self) -> None:
        local = Path(self.tmp.name) / "checkout"
        local.mkdir()
        os.environ["RADIX_ROOT"] = str(local)
        self.assertEqual(rv.resolve_source_root(None), local.resolve())

    def test_missing_radix_root_fails_loudly_instead_of_using_the_pin(self) -> None:
        os.environ["RADIX_ROOT"] = str(Path(self.tmp.name) / "does-not-exist")
        resolved = rv.resolve_source_root(None)
        self.assertEqual(resolved, (Path(self.tmp.name) / "does-not-exist").resolve())
        with self.assertRaises(FileNotFoundError):
            rv.load_vocabulary(resolved)

    def test_pinned_default_uses_seeded_cache_without_network(self) -> None:
        # Seeding the exact pinned SHA proves the cache-first rule: resolution
        # and describe_source run without any fetch. The dummy bytes are never
        # read here — this test exercises resolution only.
        cache = self.seed_pin_cache(rv.PINNED_FABER_SHA)
        resolved = rv.resolve_source_root(None)
        self.assertEqual(resolved, cache)
        self.assertTrue(rv.is_pinned_root(resolved))
        self.assertIn(rv.PINNED_FABER_SHA, rv.describe_source(resolved))
        self.assertIn("pinned", rv.describe_source(resolved))

    def test_malformed_pin_sha_is_rejected(self) -> None:
        # Needs no cache or network: the SHA shape gate fires first.
        for bad in ("deadbeef", "0" * 39, "Z" * 40):
            with self.assertRaises(rv.UpstreamInputError):
                rv.fetch_pinned_sources(bad)

    def test_local_root_is_not_reported_as_pinned(self) -> None:
        local = Path(self.tmp.name) / "checkout"
        local.mkdir()
        self.assertFalse(rv.is_pinned_root(local.resolve()))
        self.assertIn("local checkout", rv.describe_source(local.resolve()))

    def test_vocabulary_load_reads_through_resolve_from_local_root(self) -> None:
        # A local root missing the lexer registry must fail with FileNotFoundError,
        # proving the loader reads whatever resolve_source_root picked (here: the
        # env override) instead of any built-in default path.
        os.environ["RADIX_ROOT"] = str(Path(self.tmp.name) / "empty")
        (Path(self.tmp.name) / "empty").mkdir()
        with self.assertRaises(FileNotFoundError):
            rv.load_vocabulary(None)


if __name__ == "__main__":
    unittest.main()
