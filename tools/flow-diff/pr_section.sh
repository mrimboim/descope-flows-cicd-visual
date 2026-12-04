#!/usr/bin/env bash
# Adds the "What changed" section to a promotion PR description: a Before / After table per flow,
# diagrams of the changed areas and pictures of screens that look different.
#
# usage: pr_section.sh <flows dir, e.g. flows/staging> <PR body file to append to>
# Run it after flows.py stage and before the commit: it compares the working tree with HEAD.
#
# env (all optional):
#   TARGET_PROJECT_ID, DESCOPE_BASE_URL  fetch the target project's theme so screens look like production
#   TARGET_KEY, GITHUB_RUN_ID            name the ref the pictures are stored under
#   GITHUB_SERVER_URL, GITHUB_REPOSITORY build picture links
#   FLOW_DIFF_DRY_RUN=1                  do everything except pushing the pictures (local testing)
#
# Pictures are pushed as one commit to refs/flow-diffs/<target>-<run id>. That ref is not a branch:
# nothing lands on main, normal clones do not download it, and the links keep working after merge.
# This script only ever appends to the body file, and only once everything else has worked.
set -euo pipefail
DIR=${1:?flows dir}; BODY=${2:?body file}
HERE=$(cd "$(dirname "$0")" && pwd); WORK=$(mktemp -d); mkdir -p "$WORK/old" "$WORK/out" "$WORK/img"

FILES=$( { git diff --name-only HEAD -- "$DIR"; git ls-files --others --exclude-standard -- "$DIR"; } | grep -E '\.json$' | sort -u || true)
[ -n "$FILES" ] || { echo "flow-diff: no flow files changed under $DIR"; exit 0; }

THEME=()
if [ -n "${TARGET_PROJECT_ID:-}" ] && curl -fsS --max-time 20 -o "$WORK/theme.json" \
     "${DESCOPE_BASE_URL:-https://api.descope.com}/pages/$TARGET_PROJECT_ID/v2-beta/theme.json" 2>/dev/null; then
  THEME=(--theme "$WORK/theme.json")
else echo "flow-diff: no theme for the target project, screens use the default look"; fi

SCREENS=()
if ! command -v node >/dev/null || [ ! -d "$HERE/node_modules" ]; then
  SCREENS=(--no-screens); echo "flow-diff: node packages not installed, skipping screen pictures"
fi
export CHROME_PATH="${CHROME_PATH:-$(command -v google-chrome || command -v chromium || command -v chromium-browser || true)}"

while IFS= read -r f; do
  id=$(basename "$f" .json); old="$WORK/old/$id.json"; new="$f"
  git show "HEAD:$f" > "$old" 2>/dev/null || { rm -f "$old"; old="-"; }
  [ -f "$f" ] || new="-"
  python3 "$HERE/flow_diff.py" "$old" "$new" -o "$WORK/out/$id" ${THEME[@]+"${THEME[@]}"} ${SCREENS[@]+"${SCREENS[@]}"} \
    || { echo "flow-diff: could not describe $id, left out"; rm -rf "$WORK/out/$id"; }
done <<< "$FILES"
[ -n "$(ls -A "$WORK/out")" ] || { echo "flow-diff: nothing to add"; exit 0; }

BUDGET=$(( 60000 - $(wc -c < "$BODY") )); [ "$BUDGET" -gt 5000 ] || { echo "flow-diff: no room left in the PR description"; exit 0; }
python3 "$HERE/pr_body.py" "$WORK/out" "https://example.invalid" --used "$WORK/used.txt" --budget "$BUDGET" > /dev/null

SHA=none
if [ -s "$WORK/used.txt" ]; then
  while IFS= read -r u; do [ -n "$u" ] && mkdir -p "$WORK/img/$(dirname "$u")" && cp "$WORK/out/$u" "$WORK/img/$u"; done < "$WORK/used.txt"
  GITDIR=$(git rev-parse --absolute-git-dir)
  (cd "$WORK/img" && GIT_DIR="$GITDIR" GIT_WORK_TREE="$WORK/img" GIT_INDEX_FILE="$WORK/index" git add -A .)
  TREE=$(GIT_INDEX_FILE="$WORK/index" git write-tree)
  SHA=$(git -c user.name="github-actions[bot]" -c user.email="41898282+github-actions[bot]@users.noreply.github.com" \
          commit-tree "$TREE" -m "Pictures for a flow promotion PR (run ${GITHUB_RUN_ID:-local})")
  REF="refs/flow-diffs/${TARGET_KEY:-$(basename "$DIR")}-${GITHUB_RUN_ID:-local}"
  if [ -n "${FLOW_DIFF_DRY_RUN:-}" ]; then echo "flow-diff: dry run, would push $SHA to $REF"
  else git push -q origin "$SHA:$REF"; echo "flow-diff: pictures pushed to $REF"; fi
fi
BASE="${GITHUB_SERVER_URL:-https://github.com}/${GITHUB_REPOSITORY:-owner/repo}/raw/$SHA"
python3 "$HERE/pr_body.py" "$WORK/out" "$BASE" --budget "$BUDGET" > "$WORK/section.md"
{ echo ""; cat "$WORK/section.md"; } >> "$BODY"
echo "flow-diff: added $(wc -c < "$WORK/section.md" | tr -d ' ') characters and $(grep -c . "$WORK/used.txt" 2>/dev/null || echo 0) pictures to the PR description"
