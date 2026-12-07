#!/usr/bin/env bash
set -euo pipefail

ROOT=""
MODE=local
PROFILE=ci
while [[ $# -gt 0 ]]; do
  case "$1" in
    --root) ROOT=$2; shift 2 ;;
    --mode) MODE=$2; shift 2 ;;
    --profile) PROFILE=$2; shift 2 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done
[[ "$PROFILE" == ci ]] || { echo "runtime smoke driver permits only profile=ci; stage/prod belong to the gated environment verifier" >&2; exit 2; }
[[ "$MODE" == local ]] || { echo "runtime smoke executes only local ephemeral CI; admission and deployment verification are independent" >&2; exit 2; }
[[ -d "$ROOT" ]] || { echo "--root must be a consumer directory" >&2; exit 2; }
ROOT=$(cd "$ROOT" && pwd)
LIBRARY=$(cd "$(dirname "$0")/.." && pwd)
# shellcheck disable=SC1091
source "$LIBRARY/scripts/lib/stack-cluster.sh"
SOURCE_SHA=$(git -C "$ROOT" rev-parse HEAD)
python3 "$LIBRARY/scripts/validate-repository.py" --root "$ROOT"
python3 "$LIBRARY/scripts/discover-components.py" --root "$ROOT" --all > "$ROOT/evidence-runtime-plan.json"
APP=$(jq -r '.app' "$ROOT/evidence-runtime-plan.json")
RELEASE_NAME=$(python3 -c 'import sys; sys.path.insert(0,sys.argv[2]); from lib.names import bounded_resource_name; print(bounded_resource_name(sys.argv[1], 53))' "$APP" "$LIBRARY/scripts")
TARGET=$(jq -r 'first(.components[] | select(.kind == "smoke") | .targetComponent) // empty' "$ROOT/evidence-runtime-plan.json")
SMOKE_PATH=$(jq -r 'first(.components[] | select(.kind == "smoke") | .path) // empty' "$ROOT/evidence-runtime-plan.json")
ADAPTER=$(jq -r 'first(.components[] | select(.kind == "smoke") | .targetAdapter) // "helm"' "$ROOT/evidence-runtime-plan.json")
FIXTURE_ONLY=$(jq -r 'first(.components[] | select(.kind == "smoke") | .fixtureOnly) // false' "$ROOT/evidence-runtime-plan.json")
EXECUTABLE_PROFILES=$(jq -c 'first(.components[] | select(.kind == "smoke") | .executableProfiles) // ["ci", "stage", "prod"]' "$ROOT/evidence-runtime-plan.json")
EVIDENCE_SCOPE=$(jq -r 'first(.components[] | select(.kind == "smoke") | .evidenceScope) // "application"' "$ROOT/evidence-runtime-plan.json")
APP_EVIDENCE_ELIGIBLE=$(jq -r 'first(.components[] | select(.kind == "smoke") | .appEvidenceEligible) // false' "$ROOT/evidence-runtime-plan.json")
SUITE_DIR="$ROOT/$SMOKE_PATH"
TARGET_ID=$(python3 -c 'import sys,yaml; print(yaml.safe_load(open(sys.argv[1]))["target"]["id"])' "$SUITE_DIR/suite.yaml")
TARGET_VERSION=$(python3 -c 'import sys,yaml; print(yaml.safe_load(open(sys.argv[1]))["target"]["version"])' "$SUITE_DIR/suite.yaml")
MANIFEST_PATH=$(python3 -c 'import sys,yaml; target=yaml.safe_load(open(sys.argv[1]))["target"]; print(target.get("adapter", {}).get("path", ""))' "$SUITE_DIR/suite.yaml")
ARTIFACT_PATH=$(python3 -c 'import sys,yaml; target=yaml.safe_load(open(sys.argv[1]))["target"]; print(target.get("adapter", {}).get("artifactPath", ""))' "$SUITE_DIR/suite.yaml")
HAS_ADAPTER=$(python3 -c 'import sys,yaml; print(str("adapter" in yaml.safe_load(open(sys.argv[1]))["target"]).lower())' "$SUITE_DIR/suite.yaml")
[[ -n "$APP" && -n "$SMOKE_PATH" && -n "$TARGET_ID" && -n "$TARGET_VERSION" ]] || { echo "runtime smoke requires a smoke component and target identity" >&2; exit 2; }
jq -e --arg profile "$PROFILE" 'first(.components[] | select(.kind == "smoke") | .executableProfiles) // ["ci", "stage", "prod"] | index($profile) != null' "$ROOT/evidence-runtime-plan.json" >/dev/null || {
  echo "profile $PROFILE is not executable for this smoke suite" >&2
  exit 2
}
CHART=$(jq -r --arg target "$TARGET" 'first(.components[] | select(.kind == "chart" and .path == $target) | .path) // empty' "$ROOT/evidence-runtime-plan.json")
case "$ADAPTER" in
  helm)
    [[ -n "$TARGET" && -n "$CHART" ]] || { echo "helm smoke requires an existing target chart" >&2; exit 2; }
    ;;
  manifests)
    if [[ "$FIXTURE_ONLY" == true ]]; then
      [[ -n "$MANIFEST_PATH" ]] || { echo "fixtureOnly manifests smoke requires adapter.path" >&2; exit 2; }
    else
      [[ -n "$TARGET" && -n "$ARTIFACT_PATH" ]] || { echo "artifact-bound manifests smoke requires target.component and adapter.artifactPath" >&2; exit 2; }
    fi
    ;;
  *) echo "unsupported smoke target adapter: $ADAPTER" >&2; exit 2 ;;
esac
mkdir -p "$ROOT/diagnostics" "$ROOT/evidence"
WORK=$(mktemp -d)
CLUSTER="hiroba-smoke-${GITHUB_RUN_ID:-local}-$$"
export HIROBA_STACK_WORK="$WORK"
export HIROBA_STACK_CLUSTER="$CLUSTER"
WORKFLOW_NAME=""
TARGET_DIGEST=""
finish() {
  rc=$?
  if [[ $rc -ne 0 ]]; then
    {
      kubectl get all,workflows,events -A -o wide || true
      kubectl get events -A --sort-by=.lastTimestamp || true
      kubectl get pods -n default -o name | while read -r pod; do
        kubectl logs -n default "$pod" --all-containers=true --tail=200 || true
      done
      if [[ -n "$WORKFLOW_NAME" ]]; then argo get "$WORKFLOW_NAME" -n default || true; argo logs "$WORKFLOW_NAME" -n default || true; fi
      kind export logs "$WORK/kind-logs" --name "$CLUSTER" || true
    } > "$ROOT/diagnostics/runtime-smoke.txt" 2>&1
  fi
  if [[ -n "$WORKFLOW_NAME" ]]; then
    argo get "$WORKFLOW_NAME" -n default -o json > "$ROOT/evidence/argo-workflow.json" 2>/dev/null || true
  fi
  jq -n --arg lane runtime-smoke --arg status "$([[ $rc -eq 0 ]] && echo passed || echo failed)" \
    --arg app "$APP" --arg mode "$MODE" --arg profile "$PROFILE" --arg sourceSha "$SOURCE_SHA" \
    --arg targetAdapter "$ADAPTER" --arg targetComponent "$TARGET" --arg targetVersion "$TARGET_VERSION" --arg targetDigest "$TARGET_DIGEST" \
    --arg evidenceScope "$EVIDENCE_SCOPE" --argjson fixtureOnly "$FIXTURE_ONLY" \
    --argjson executableProfiles "$EXECUTABLE_PROFILES" --argjson appEvidenceEligible "$APP_EVIDENCE_ELIGIBLE" \
    '{schema:"inari.lane-result.v1",lane:$lane,status:$status,app:$app,mode:$mode,profile:$profile,sourceSha:$sourceSha,targetAdapter:$targetAdapter,targetComponent:$targetComponent,targetVersion:$targetVersion,targetDigest:$targetDigest,fixtureOnly:$fixtureOnly,executableProfiles:$executableProfiles,evidenceScope:$evidenceScope,appEvidenceEligible:$appEvidenceEligible}' > "$ROOT/evidence/runtime-smoke.json"
  # The unique cluster may exist even when creation or readiness fails partway through.
  kind delete cluster --name "$CLUSTER" || true
  rm -rf "$WORK"
  rm -f "$ROOT/evidence-runtime-plan.json"
  exit "$rc"
}
trap finish EXIT

create_kind_cluster "$CLUSTER"
  case "$ADAPTER" in
    helm)
      python3 "$LIBRARY/scripts/prepare-chart.py" --chart "$ROOT/$CHART"
      python3 "$LIBRARY/scripts/chart-test-config.py" --root "$ROOT" --chart "$CHART" > "$WORK/chart-test.json"
      if [[ $(jq -r '.image != null' "$WORK/chart-test.json") == true ]]; then
        repository=$(jq -r .image.repository "$WORK/chart-test.json")
        tag=$(jq -r .image.tag "$WORK/chart-test.json")
        context=$(jq -r .image.context "$WORK/chart-test.json")
        docker build -t "$repository:$tag" "$ROOT/$context"
        kind load docker-image "$repository:$tag" --name "$CLUSTER"
      fi
      while read -r dependency; do
        [[ -n "$dependency" ]] || continue
        kubectl apply -f "$ROOT/$dependency"
      done < <(jq -r '.dependencies[]' "$WORK/chart-test.json")
      helm upgrade --install "$RELEASE_NAME" "$ROOT/$CHART" --namespace default \
        --values "$SUITE_DIR/values.yaml" --wait --timeout 5m
      ;;
    manifests)
      if [[ "$FIXTURE_ONLY" == true ]]; then
        kubectl apply -R -f "$SUITE_DIR/$MANIFEST_PATH"
      else
        ARTIFACT_ROOT=$(python3 -c 'import sys; from pathlib import Path; sys.path.insert(0,sys.argv[2]); from lib.paths import confined_path; print(confined_path(Path(sys.argv[1]), sys.argv[3], "adapter.artifactPath"))' "$ROOT/$TARGET" "$LIBRARY/scripts" "$ARTIFACT_PATH")
        if [[ -d "$ARTIFACT_ROOT" ]]; then
          kubectl apply -R -f "$ARTIFACT_ROOT"
        else
          kubectl apply -f "$ARTIFACT_ROOT"
        fi
      fi
      ;;
  esac
if [[ "$HAS_ADAPTER" == true ]]; then
  while IFS=$'\t' read -r kind name namespace condition; do
    [[ -n "$kind" ]] || continue
    kubectl wait --for=condition="$condition" "$kind/$name" --namespace "$namespace" --timeout 120s
  done < <(python3 -c 'import sys,yaml; target=yaml.safe_load(open(sys.argv[1]))["target"]; [print("{}\t{}\t{}\t{}".format(item["kind"], item["name"], item["namespace"], item["condition"])) for item in target["adapter"]["readiness"]]' "$SUITE_DIR/suite.yaml")
else
  kubectl wait --for=condition=Available deployment -l "app.kubernetes.io/name=$APP" --namespace default --timeout 120s
fi
setup_argo_workflows
WORKFLOW_FILE=$(python3 -c 'import sys,yaml; print(yaml.safe_load(open(sys.argv[1]))["workflowTemplate"])' "$SUITE_DIR/suite.yaml")
TEMPLATE_NAME=$(python3 -c 'import sys,yaml; print(yaml.safe_load(open(sys.argv[1]))["metadata"]["name"])' "$SUITE_DIR/$WORKFLOW_FILE")
kubectl apply -f "$SUITE_DIR/$WORKFLOW_FILE"
argo lint "$SUITE_DIR/$WORKFLOW_FILE"
CI_CONTEXT=$(python3 -c 'import sys,yaml; target=yaml.safe_load(open(sys.argv[1]))["target"]; print(target.get("adapter", {}).get("ciContext", ""))' "$SUITE_DIR/suite.yaml")
submit_args=(--from "workflowtemplate/$TEMPLATE_NAME" --namespace default -o name)
if [[ -n "$CI_CONTEXT" ]]; then
  CONTEXT_PATH=$(python3 -c 'import sys; from pathlib import Path; sys.path.insert(0,sys.argv[2]); from lib.paths import confined_path; print(confined_path(Path(sys.argv[1]), sys.argv[3], "adapter.ciContext"))' "$SUITE_DIR" "$LIBRARY/scripts" "$CI_CONTEXT")
  submit_args+=(--parameter "context=$(cat "$CONTEXT_PATH")")
fi
WORKFLOW_NAME=$(argo submit "${submit_args[@]}")
TIMEOUT=$(python3 -c 'import sys,yaml; print(yaml.safe_load(open(sys.argv[1]))["timeout"])' "$SUITE_DIR/suite.yaml")
timeout "$TIMEOUT" argo wait "$WORKFLOW_NAME" --namespace default
argo get "$WORKFLOW_NAME" --namespace default -o json | jq -e '.status.phase == "Succeeded"' >/dev/null
