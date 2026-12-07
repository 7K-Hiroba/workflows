#!/usr/bin/env bash
set -euo pipefail
ROOT=""
PLAN=""
SOURCE_SHA=""
EVIDENCE=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --root) ROOT=$2; shift 2 ;;
    --plan) PLAN=$2; shift 2 ;;
    --source-sha) SOURCE_SHA=$2; shift 2 ;;
    --evidence) EVIDENCE=$2; shift 2 ;;
    *) echo "unknown argument $1" >&2; exit 2 ;;
  esac
done
[[ -d "$ROOT" && -f "$PLAN" && -d "$EVIDENCE" && "$SOURCE_SHA" =~ ^[0-9a-f]{40}$ ]] || {
  echo "invalid finalization arguments" >&2
  exit 2
}
[[ "$(git -C "$ROOT" rev-parse HEAD)" == "$SOURCE_SHA" ]] || { echo "checkout is not the selected source" >&2; exit 1; }
mapfile -t COMPONENTS < <(jq -c '.components[]' "$PLAN")
[[ ${#COMPONENTS[@]} -gt 0 ]] || { echo "no components to finalize" >&2; exit 2; }
for component in "${COMPONENTS[@]}"; do
  key=$(jq -r .key <<< "$component")
  tag=$(jq -r .releaseTag <<< "$component")
  repository=$(jq -r .repository <<< "$component")
  version=$(jq -r .version <<< "$component")
  artifact="$EVIDENCE/artifact-$key.json"
  [[ -f "$artifact" ]] || { echo "missing published digest: $artifact" >&2; exit 1; }
  jq -e --arg repository "$repository" --arg version "$version" --arg source "$SOURCE_SHA" \
    '.repository == $repository and .tag == $version and .sourceSha == $source and (.digest | test("^sha256:[0-9a-f]{64}$"))' \
    "$artifact" >/dev/null
  digest=$(jq -r .digest "$artifact")
  existing=$(git -C "$ROOT" ls-remote origin "refs/tags/$tag" "refs/tags/$tag^{}" | awk 'END {print $1}')
  if [[ -n "$existing" && "$existing" != "$SOURCE_SHA" ]]; then
    echo "tag $tag points at $existing, not $SOURCE_SHA" >&2
    exit 1
  fi
  if ! gh release view "$tag" >/dev/null 2>&1; then
    gh release create "$tag" --target "$SOURCE_SHA" --title "$tag" \
      --notes "Source: $SOURCE_SHA"$'\n'"OCI digest: $repository@$digest"
  fi
done
echo "finalized ${#COMPONENTS[@]} immutable Release(s)"
