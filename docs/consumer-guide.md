# Consumer guide

## v2.0.0 breaking migration

Workflows v2.0.0 requires every adopting consumer to migrate to `inari.hiroba.app.v2` and explicitly declare `archetype: stack|non-stack`. A stack must also declare complete install plus same-cluster upgrade lifecycle coverage and pass its immutable lifecycle caller; a non-stack must not acquire that lane. Consumers that are not ready to make those changes must retain their immutable v1.1.0 workflow pin (`b26b53f5ba58a27d1973fec6dfa6469d0b93ba62`) until migration is complete. Do not treat v2.0.0 as a SHA-only or version-comment-only update.

1. Generate the app through the CLI scaffold after the workflow release is approved.
2. Migrate to app config v2 with explicit `archetype: stack|non-stack`. Every stack declares complete `tests/stack` install+upgrade coverage and its immutable caller; non-stack sources never emit them. Follow `docs/stack-testing.md`. Keep `.hiroba.yaml`, extension/package/template manifests, values schemas, canonical observability, generated outputs, and optional `tests/smoke/` synchronized. Chartless observability omits `observability.chart`; runtime smoke declares an explicit `helm` or `manifests` adapter and its allowed `executableProfiles`.
3. Use thin callers from `scaffold/.github/workflows/*.template`. The renderer replaces `__WORKFLOWS_V1_SHA__` with the full approved commit SHA and preserves the version comment. Placeholders, `@v1`, `@main`, and short SHAs fail policy.
4. Use only explicit App credentials for release-please/finalization; never `secrets: inherit`. PR lanes require contents-read only.

Declare `releaseComponents` only for package, template, chart, or standalone-smoke components that need a non-legacy signed Release identity, and remove stale entries when components are removed. Backend/UI identities remain fixed as `extension-vVERSION` and `ui-vVERSION`. Artifact-bound smoke must not have its own entry because it inherits the target. Backend-only repositories require backend compatibility evidence; UI-only repositories require browser evidence; repositories with both retain the combined lanes. The compatibility matrix is valid for any of these selections. Chart repair discovers the configured `releaseComponents` identity, uses legacy `NAME-vVERSION` when no mapping exists, and requires that exact annotated tag.

Generated release-please packages make every identity visible: fixed `extension`/`ui`, an explicit `releaseComponents` value, a standalone-smoke identity, or the discovered legacy Chart.yaml name/package/template directory. The global `include-v-in-tag` remains `true`; each componented package sets it to `false`, so the existing `-v` separator emits exactly one `v` and componentless bare versions are never canonical. Legacy names retain their spelling but must be Git/release-please-safe, must not contain `--components--`, and must be globally unique independent of kind or version before any generated file is written. Resolve collisions deliberately with kind-qualified explicit identities such as `chart-NAME` and `package-NAME`; the generator never silently renames a component.
5. Require the stable `library CI / result` and `scaffold CI / result` checks after verifying the exact names on a completed PR run. Keep matrix summary names stable.
6. Let Renovate propose workflow/action/chart/SDK updates; trusted workflow updates are manually reviewed.

## Backend and UI release versions

`components.extension.version` and `components.ui.version` in `.hiroba.yaml` are the canonical current-version inputs. The release-please manifest is generated from them, and backend and UI versions remain independent: a backend release must not select the UI version, and a UI release must not select the backend version. Never add a shared version, `release-as`, or linked-versions override to force them to match.

Opt runtime source declarations into synchronization by putting `x-release-please-version` on the exact version line, for example `Version = "0.1.0" // x-release-please-version` in Go or `version: '0.1.0', // x-release-please-version` in TS/TSX. The generator discovers marked Go, TypeScript, and TSX files below the configured component roots; legacy unmarked files remain unmanaged. It preserves all source formatting outside the version token and preflights every declaration before writing. Missing, malformed, ambiguous, or previously managed declarations that disappear fail closed without partial writes.

Run `scripts/sync-release-please-config.py --root <consumer>` after changing canonical metadata instead of hand-editing generated declarations. CI runs the same generator with `--check`, which reports drift without writing. The generated `extra-files` let release-please update marked source files, the repository-root `extension.yaml` marker, and the exact `.hiroba.yaml` component nodes on Release PRs while retaining the existing native extension, package, lockfile, chart, and changelog updates. Release-please alone selects next versions. Its targeted YAML updater may normalize `.hiroba.yaml` presentation; unrelated YAML content must remain semantically unchanged. The root generic updater changes only the marked extension version token for LF input; CRLF normalization is not claimed to preserve bytes and must be reviewed explicitly.

A non-stack-covered chart may independently opt into the strict same-release install→upgrade declaration in `docs/chart-testing.md`. This does not require or permit stack reclassification, runtime-smoke substitution, an extra kind cluster, or an install-only consumer migration. Existing charts remain install-only until they deliberately add reviewed previous/current packages and targeted assertions.

## Release PR generation and producer adoption

Do not hand-edit `catalog.yaml`, `templates.yaml`, generated observability files, lifecycle archives, or their provenance on a Release PR. Release-please first selects every independent version; the producer then regenerates all declared outputs on that exact PR and ordinary required CI tests the final merge. Never supply `release-as`, a manual next version, linked versions, or a precomputed future output on main.

Normal pushes and library mode remain unfiltered. A separately authorized consumer `workflow_dispatch` may provide only `component-path`, which must be one exact discovered release-please config/manifest package path such as `charts/example`; release component names, normalized aliases, unknown paths, and paths outside the repository fail closed. This route uses the lockfile/integrity-pinned official release-please 17.6.0 CLI with install scripts disabled, never `release-as`, a manual version, a release-type override, or component-only filtering. The producer independently proves exactly one canonical App-authored PR at the exact base and records the CLI, path, base config/manifest digests, run identity, PR number, selection SHA/proof, and selected delta in `release-selection-evidence-*`. Filtered selection must reconcile canonically with no generated delta: an unexpected generated output fails without a commit, push, restoration, or manual edit.

Adoption of the reconciling producer is a reviewed, unchanged-version migration. Update every producer workflow pin to the same newly signed full commit SHA, add `upgrade.generation` to each opted chart, and run the canonical tools at the existing current versions. This may change only recognized generated outputs and external provenance from the old producer SHA to the exact new SHA; it must not change native versions, changelogs, or future selected output. Fresh complete validation and the real chart kind lifecycle must pass, and post-merge main must be zero-diff before a fresh Release PR is selected.

The existing App is fixed to app ID `5765894`, slug `7k-hiroba-release-automation`, and installation ID `182107532`. Its token must name only the adopting repository and only `contents:write` plus `pull-requests:write`. Before enablement, re-read the consumer's active main ruleset and prove strict up-to-date checks with every relevant result context. ArgoCD ruleset `28104680` is the reviewed precondition evidence for ArgoCD only; no other consumer inherits it. No settings change, new App, secret inheritance, or test-lane publish permission is part of adoption.

### Exact relevant required checks

Release reconciliation derives required contexts internally from canonical app-config-v2 discovery, recognized consumer callers pinned to the exact producer SHA, and the actual jobs in that resolved producer. Callers cannot supply a required-check list. Every declared capability must have its real caller; undeclared or no-op callers, mutable/mixed pins, unknown workflows, removed work/result jobs, and ambiguous contexts fail closed. Package tests require their real `plan` and `result` contexts. Observability requires its real work and result contexts; its existing `test / result` name is deduplicated with package tests without dropping either evidence source. Substantive consumer-owned terminal PR jobs, such as monitoring's `components`, remain required when no aggregate covers them.

The standalone preflight uses the same policy and emits an `inari.required-checks.v1` receipt:

```sh
python3 scripts/derive-required-checks.py \
  --root CONSUMER_CHECKOUT \
  --producer-root PRODUCER_CHECKOUT \
  --expected-workflow-sha PRODUCER_FULL_SHA \
  --output required-checks.json
```

An applicable active main ruleset must enforce strict up-to-date freshness and its required contexts must equal the receipt exactly, not merely contain a subset. Missing, extra, duplicate, disabled/evaluate, non-strict, wrong-ref, and ambiguous multiple policies fail. The producer records the matched ruleset identity but never changes settings. In particular, current ArgoCD retains its real nine contexts (`validate / result`, `go / result`, `ui / result`, `chart / result`, `compat / result`, `smoke / result`, `test / plan`, `test / result`, `test / test`). The reviewed monitoring caller shape derives exactly eight: `validate / result`, `chart / result`, `smoke / result`, `test / plan`, `test / result`, `test / test`, `integration / result`, and `components`; it must not invent go/UI/compat lanes or omit package/observability work.

The scaffold is a contract fixture, not a trusted app. Do not register its CI artifacts as a source. Real deployment and environment verification are separate tasks.
