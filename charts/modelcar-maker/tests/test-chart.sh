#!/usr/bin/env bash
set -euo pipefail

chart="$(dirname "$0")/.."
tmpdir="$(mktemp -d)"
trap 'rm -rf "$tmpdir"' EXIT

fail() {
  printf 'chart test failed: %s\n' "$*" >&2
  exit 1
}

require_pattern() {
  local pattern="$1" file="$2"
  if ! grep -Eq "$pattern" "$file"; then
    fail "expected $file to match $pattern"
  fi
}

forbid_pattern() {
  local pattern="$1" file="$2"
  if grep -Eq "$pattern" "$file"; then
    fail "expected $file not to match $pattern"
  fi
}

render() {
  local name="$1"
  shift
  helm template "$name" "$@" > "$tmpdir/$name.yaml"
}

job_name() {
  perl -0ne 'print "$1\n" if /kind: Job\nmetadata:\n  name: ([^\n]+)/' "$1"
}

invalid_schema() {
  local name="$1"
  shift
  if helm template "$name" "$chart" "$@" >/dev/null 2>&1; then
    fail "expected $name values to fail schema validation"
  fi
}

render_fails() {
  local name="$1"
  shift
  if helm template "$name" "$chart" "$@" > "$tmpdir/$name.err" 2>&1; then
    fail "expected $name render to fail"
  fi
}

# Extract the rendered [models] section of config.toml; block content sits at a fixed four-space YAML indent.
models_toml() {
  awk '
    /^  config\.toml: \|/ { flag=1; next }
    flag && /^---/ { flag=0 }
    flag && NF { sub(/^    /, ""); print }
  ' "$1" | sed -n '/^\[models\]/,$p'
}

parse_toml() {
  python3 -c 'import sys, tomllib; tomllib.load(sys.stdin.buffer)'
}

helm lint --strict "$chart"
invalid_schema invalid-workspace --set workspace.type=invalid
invalid_schema invalid-resource-list --set resources.requests.cpu[0]=1
invalid_schema invalid-resource-quantity --set resources.limits.memory=true
invalid_schema invalid-emptydir-medium --set workspace.emptyDir.medium=Disk
invalid_schema invalid-emptydir-size --set workspace.emptyDir.sizeLimit=true
invalid_schema invalid-pvc-size --set workspace.type=pvc --set workspace.pvc.size=true
invalid_schema invalid-pod-security --set podSecurityContext.runAsNonRoot=not-a-boolean
invalid_schema invalid-container-security --set securityContext.readOnlyRootFilesystem=not-a-boolean

# Empty defaults are intentionally inactive, including their Helm notes.
render default "$chart"
forbid_pattern '^kind: Job$' "$tmpdir/default.yaml"
forbid_pattern '^kind: DaemonSet$' "$tmpdir/default.yaml"
helm install default "$chart" --dry-run=client --debug > "$tmpdir/default-notes.yaml" 2>&1
require_pattern 'No models are configured, so this release is inactive' "$tmpdir/default-notes.yaml"

# Generated service-account credentials use an isolated memory volume; the main container gets the flag.
render generated "$chart" --set models[0].repo=TinyLlama/TinyLlama-1.1B-Chat-v1.0
require_pattern 'helm.sh/resource-policy: keep' "$tmpdir/generated.yaml"
require_pattern 'name: registry-credentials' "$tmpdir/generated.yaml"
require_pattern 'medium: Memory' "$tmpdir/generated.yaml"
require_pattern 'mountPath: /modelcar-maker/\.docker$' "$tmpdir/generated.yaml"
require_pattern '^          args:$' "$tmpdir/generated.yaml"
require_pattern '^            - --service-account-auth$' "$tmpdir/generated.yaml"
forbid_pattern 'authfile-builder' "$tmpdir/generated.yaml"
forbid_pattern '/registry-credentials/\.docker' "$tmpdir/generated.yaml"

# Explicit Docker credentials retain their Secret key and direct config.json mount and do not generate credentials.
render explicit "$chart" -f "$chart/example-external-registry.yaml"
require_pattern 'name: push-secret' "$tmpdir/explicit.yaml"
require_pattern 'key: \.dockerconfigjson' "$tmpdir/explicit.yaml"
require_pattern 'path: config.json' "$tmpdir/explicit.yaml"
require_pattern 'mountPath: /modelcar-maker/.docker/config.json' "$tmpdir/explicit.yaml"
require_pattern '^          args: \[\]$' "$tmpdir/explicit.yaml"
forbid_pattern 'name: registry-credentials' "$tmpdir/explicit.yaml"
forbid_pattern 'service-account-auth' "$tmpdir/explicit.yaml"

# An external registry without explicit credentials uses the ephemeral service-account mode.
render unauthenticated "$chart" --set models[0].repo=TinyLlama/TinyLlama-1.1B-Chat-v1.0 --set modelcar.image.registry=registry.example.test --set modelcar.image.repository=models --set modelcar.imageStream.create=false
require_pattern 'name: registry-credentials' "$tmpdir/unauthenticated.yaml"
require_pattern '^            - --service-account-auth$' "$tmpdir/unauthenticated.yaml"

# Legacy values (no name) render a byte-identical [models] section: no repo_id, and hidden stays out of config.toml.
render legacy "$chart" --set models[0].repo=TinyLlama/TinyLlama-1.1B-Chat-v1.0 --set models[0].files[0]=README.md --set models[0].hidden=true --set models[1].repo=other/model --set models[1].tag=custom-tag --set models[2].repo=third/model
models_toml "$tmpdir/legacy.yaml" > "$tmpdir/legacy.toml"
forbid_pattern 'repo_id' "$tmpdir/legacy.toml"
forbid_pattern 'hidden' "$tmpdir/legacy.toml"
cat > "$tmpdir/legacy.golden" <<'EOF'
[models]
cleanup = true
"TinyLlama/TinyLlama-1.1B-Chat-v1.0".files = ["README.md"]
"other/model".tag = "custom-tag"
default = ["TinyLlama/TinyLlama-1.1B-Chat-v1.0", "other/model", "third/model"]
EOF
if ! diff -u "$tmpdir/legacy.golden" "$tmpdir/legacy.toml" > "$tmpdir/legacy.diff"; then
  cat "$tmpdir/legacy.diff" >&2
  fail 'legacy values must render a byte-identical [models] section'
fi

# An aliased entry renders a quoted [models."name"] table carrying repo_id, with default listing rendered keys.
render aliased "$chart" --set models[0].repo=TinyLlama/TinyLlama-1.1B-Chat-v1.0 --set models[0].name=alias --set models[0].files[0]=README.md
models_toml "$tmpdir/aliased.yaml" > "$tmpdir/aliased.toml"
require_pattern '^\[models\."alias"\]$' "$tmpdir/aliased.toml"
require_pattern '^repo_id = "TinyLlama/TinyLlama-1\.1B-Chat-v1\.0"$' "$tmpdir/aliased.toml"
require_pattern '^files = \["README\.md"\]$' "$tmpdir/aliased.toml"
require_pattern '^default = \["alias"\]$' "$tmpdir/aliased.toml"
forbid_pattern '^"TinyLlama/' "$tmpdir/aliased.toml"
parse_toml < "$tmpdir/aliased.toml"

# Mixed legacy and aliased entries keep the legacy dotted shape and render default ahead of the aliased tables.
render mixed "$chart" --set models[0].repo=TinyLlama/TinyLlama-1.1B-Chat-v1.0 --set models[0].files[0]=README.md --set models[0].hidden=true --set models[1].repo=other/model --set models[1].name=aliased --set models[1].files[0]=other.txt --set models[1].tag=other-tag
models_toml "$tmpdir/mixed.yaml" > "$tmpdir/mixed.toml"
[[ "$(grep -c '^repo_id = ' "$tmpdir/mixed.toml")" -eq 1 ]] || fail 'expected exactly one repo_id entry in the mixed render'
cat > "$tmpdir/mixed.golden" <<'EOF'
[models]
cleanup = true
"TinyLlama/TinyLlama-1.1B-Chat-v1.0".files = ["README.md"]
default = ["TinyLlama/TinyLlama-1.1B-Chat-v1.0", "aliased"]
[models."aliased"]
repo_id = "other/model"
files = ["other.txt"]
tag = "other-tag"
EOF
if ! diff -u "$tmpdir/mixed.golden" "$tmpdir/mixed.toml" > "$tmpdir/mixed.diff"; then
  cat "$tmpdir/mixed.diff" >&2
  fail 'mixed values must render the expected [models] section'
fi
parse_toml < "$tmpdir/mixed.toml"

# Two modelcars from one repo render two tables, both keys in default, and hidden stays out of config.toml.
render shared "$chart" --set models[0].repo=same/repo --set models[0].name=first --set models[0].files[0]=a.txt --set models[0].hidden=true --set models[1].repo=same/repo --set models[1].name=second --set models[1].tag=second-tag --set imagePuller.create=true
models_toml "$tmpdir/shared.yaml" > "$tmpdir/shared.toml"
require_pattern '^\[models\."first"\]$' "$tmpdir/shared.toml"
require_pattern '^\[models\."second"\]$' "$tmpdir/shared.toml"
require_pattern '^default = \["first", "second"\]$' "$tmpdir/shared.toml"
[[ "$(grep -c '^repo_id = ' "$tmpdir/shared.toml")" -eq 2 ]] || fail 'expected two repo_id entries for the shared repo'
forbid_pattern 'hidden' "$tmpdir/shared.toml"
parse_toml < "$tmpdir/shared.toml"

# Per-model identity (DSC Secret names, URIs, puller containers) derives from the model key, not the repo.
render aliased-identity "$chart" --set models[0].repo=same/repo --set models[0].name=first --set models[1].repo=same/repo --set models[1].name=second --set imagePuller.create=true
for name in first second; do
  require_pattern "^  name: connection-${name}-modelcar$" "$tmpdir/aliased-identity.yaml"
  require_pattern "^        - name: ${name}-modelcar$" "$tmpdir/aliased-identity.yaml"
done
forbid_pattern 'same--repo-modelcar' "$tmpdir/aliased-identity.yaml"
grep '  URI: ' "$tmpdir/aliased-identity.yaml" | awk '{print $2}' | while read -r encoded; do
  printf '%s' "$encoded" | base64 -d
  echo
done > "$tmpdir/aliased-identity-uris.txt"
require_pattern ':first-modelcar$' "$tmpdir/aliased-identity-uris.txt"
require_pattern ':second-modelcar$' "$tmpdir/aliased-identity-uris.txt"
helm install aliased-identity "$chart" --dry-run=client --debug --set models[0].repo=same/repo --set models[0].name=first --set models[1].repo=same/repo --set models[1].name=second > "$tmpdir/aliased-identity-notes.txt" 2>&1
require_pattern 'same/repo --> [^ ]*:first-modelcar$' "$tmpdir/aliased-identity-notes.txt"
require_pattern 'same/repo --> [^ ]*:second-modelcar$' "$tmpdir/aliased-identity-notes.txt"
forbid_pattern 'same/repo --> [^ ]*:same--repo-modelcar' "$tmpdir/aliased-identity-notes.txt"

# An explicit per-entry tag wins over the key-derived default everywhere.
require_pattern '^  name: connection-second-tag$' "$tmpdir/shared.yaml"
require_pattern '^        - name: second-tag$' "$tmpdir/shared.yaml"
grep '  URI: ' "$tmpdir/shared.yaml" | awk '{print $2}' | while read -r encoded; do
  printf '%s' "$encoded" | base64 -d
  echo
done > "$tmpdir/shared-uris.txt"
require_pattern ':first-modelcar$' "$tmpdir/shared-uris.txt"
require_pattern ':second-tag$' "$tmpdir/shared-uris.txt"
helm install shared "$chart" --dry-run=client --debug --set models[0].repo=same/repo --set models[0].name=first --set models[0].files[0]=a.txt --set models[0].hidden=true --set models[1].repo=same/repo --set models[1].name=second --set models[1].tag=second-tag --set imagePuller.create=true > "$tmpdir/shared-notes.txt" 2>&1
require_pattern 'same/repo --> [^ ]*:first-modelcar$' "$tmpdir/shared-notes.txt"
require_pattern 'same/repo --> [^ ]*:second-tag$' "$tmpdir/shared-notes.txt"

# Legacy values render a byte-identical manifest and notes against the last committed chart.
head_chart="$tmpdir/head/charts/modelcar-maker"
mkdir -p "$tmpdir/head"
git -C "$(git -C "$chart" rev-parse --show-toplevel)" archive HEAD charts/modelcar-maker | tar -x -C "$tmpdir/head"
legacy_flags=(
  --set models[0].repo=TinyLlama/TinyLlama-1.1B-Chat-v1.0
  --set models[0].files[0]=README.md
  --set models[0].hidden=true
  --set models[1].repo=other/model
  --set models[1].tag=custom-tag
  --set models[2].repo=third/model
)
helm template legacy-compat "$head_chart" "${legacy_flags[@]}" > "$tmpdir/head-legacy.yaml"
helm template legacy-compat "$chart" "${legacy_flags[@]}" > "$tmpdir/working-legacy.yaml"
if ! cmp -s "$tmpdir/head-legacy.yaml" "$tmpdir/working-legacy.yaml"; then
  diff -u "$tmpdir/head-legacy.yaml" "$tmpdir/working-legacy.yaml" > "$tmpdir/legacy-manifest.diff" || true
  cat "$tmpdir/legacy-manifest.diff" >&2
  fail 'legacy values must render a byte-identical manifest against the committed chart'
fi
helm install legacy-compat "$head_chart" "${legacy_flags[@]}" --dry-run=client --debug > "$tmpdir/head-legacy-dryrun.txt" 2>&1
helm install legacy-compat "$chart" "${legacy_flags[@]}" --dry-run=client --debug > "$tmpdir/working-legacy-dryrun.txt" 2>&1
sed -n '/^NOTES:/,$p' "$tmpdir/head-legacy-dryrun.txt" > "$tmpdir/head-legacy-notes.txt"
sed -n '/^NOTES:/,$p' "$tmpdir/working-legacy-dryrun.txt" > "$tmpdir/working-legacy-notes.txt"
if ! cmp -s "$tmpdir/head-legacy-notes.txt" "$tmpdir/working-legacy-notes.txt"; then
  fail 'legacy values must render byte-identical notes against the committed chart'
fi

# Duplicate rendered keys fail the render instead of emitting colliding TOML tables.
render_fails duplicate-unnamed --set models[0].repo=same/repo --set models[1].repo=same/repo
require_pattern 'duplicate model key' "$tmpdir/duplicate-unnamed.err"
render_fails duplicate-alias --set models[0].repo=model --set models[1].repo=other --set models[1].name=model
require_pattern 'duplicate model key' "$tmpdir/duplicate-alias.err"
render_fails control-key-name --set models[0].repo=same/repo --set models[0].name=default
require_pattern 'control keys' "$tmpdir/control-key-name.err"

# Model names are constrained to a charset that is both TOML-key and OCI-tag safe.
invalid_schema invalid-model-name --set models[0].repo=some/model --set models[0].name=bad/name

# Job identities are deterministic, respond to each execution-input category, and remain RFC 1123 labels.
helm template identity "$chart" --set models[0].repo=TinyLlama/TinyLlama-1.1B-Chat-v1.0 > "$tmpdir/identity.yaml"
helm template identity "$chart" --set models[0].repo=TinyLlama/TinyLlama-1.1B-Chat-v1.0 > "$tmpdir/identity-repeat.yaml"
if ! cmp -s "$tmpdir/identity.yaml" "$tmpdir/identity-repeat.yaml"; then
  fail 'identical execution inputs must render identically'
fi
baseline_name="$(job_name "$tmpdir/identity.yaml")"
[[ -n "$baseline_name" ]] || fail 'expected a Job name'

mutations=(
  'models[0].repo=other/model'
  'image.tag=changed'
  'modelcar.dockerConfigJson=explicit'
  'certificateAuthorities.openshiftClusterCa=true'
  'workspace.modelCleanup=false'
  'resources.requests.cpu=1'
  'podSecurityContext.runAsUser=1000'
  'securityContext.readOnlyRootFilesystem=true'
  'modelcar.env.LOG_LEVEL=debug'
  'podAnnotations.example=test'
  'nodeSelector.node=worker'
  'serviceAccount.name=builder'
  'image.pullPolicy=Always'
  'backoffLimit=5'
)
for mutation in "${mutations[@]}"; do
  helm template identity "$chart" --set models[0].repo=TinyLlama/TinyLlama-1.1B-Chat-v1.0 --set "$mutation" > "$tmpdir/mutation.yaml"
  if [[ "$baseline_name" == "$(job_name "$tmpdir/mutation.yaml")" ]]; then
    fail "Job name did not change for $mutation"
  fi
done

render long.name "$chart" --set models[0].repo=TinyLlama/TinyLlama-1.1B-Chat-v1.0 --set fullnameOverride=abcdefghijklmnopqrstuvwxyzabcdefghijklmnopqrs.
long_name="$(job_name "$tmpdir/long.name.yaml")"
[[ ${#long_name} -le 63 ]] || fail 'Job name exceeds 63 characters'
[[ "$long_name" =~ ^[a-z0-9]([-a-z0-9]*[a-z0-9])?$ ]] || fail "Job name is not an RFC 1123 label: $long_name"
