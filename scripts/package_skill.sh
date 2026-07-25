#!/usr/bin/env bash
# Package the companion skill for upload to Claude (Settings > Capabilities > Skills).
#
# Claude Desktop and claude.ai read skills from the signed-in *account*, not from a
# folder on this machine, so the skill has to be uploaded as a zip. Claude Code is
# different: it reads ~/.claude/skills, where this repo's skill is symlinked.
#
# The zip must contain exactly one top-level folder holding SKILL.md.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SKILL="${1:-qlik-model-archaeology}"
OUT="$REPO/dist/$SKILL.zip"

if [[ ! -f "$REPO/skills/$SKILL/SKILL.md" ]]; then
    echo "no SKILL.md at skills/$SKILL/" >&2
    exit 1
fi

mkdir -p "$REPO/dist"
rm -f "$OUT"

# -x keeps macOS metadata out: Finder droppings and resource forks are not part of
# the skill and an uploader that reads them as skill files would be confused.
cd "$REPO/skills"
zip -r -q "$OUT" "$SKILL" -x '*.DS_Store' -x '__MACOSX/*' -x '*/.*'

echo "$OUT"
unzip -l "$OUT"
