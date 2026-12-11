#!/usr/bin/env bash
# Regenerate every generated artifact from the pinned public inputs and require
# the tree to be unchanged afterwards — "regenerate is a no-op on a clean tree".
#
# Fails when the committed artifacts drifted from what the pinned
# faberlang/faber commit produces (e.g. someone edited grammar.js by hand, or
# the pin was advanced without regenerating).
#
# Requires a clean tree for the generated paths (pre-existing edits would be
# indistinguishable from regeneration drift).
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
cd "$root"

generated=(
    grammar.js
    grammars/fab.tmLanguage.json
    queries/highlights.scm
    languages/faber/highlights.scm
    scripta/vocabulary.json
    src/parser.c
    src/grammar.json
    src/node-types.json
    src/tree_sitter/parser.h
)

dirty=$(git status --porcelain -- "${generated[@]}" || true)
if [ -n "$dirty" ]; then
    echo "error: generated paths already have uncommitted edits:" >&2
    echo "$dirty" >&2
    echo "Commit or revert them first; this check cannot tell them from regen drift." >&2
    exit 1
fi

./scripta/regenerate

if git diff --exit-code -- "${generated[@]}"; then
    echo "ok: regenerate is a no-op — committed artifacts match the pinned inputs"
else
    echo "" >&2
    echo "error: regeneration changed the tree; the committed artifacts drifted" >&2
    echo "from the pinned upstream inputs. If the pin was advanced on purpose," >&2
    echo "commit the regenerated artifacts together with the new pin SHA." >&2
    exit 1
fi
