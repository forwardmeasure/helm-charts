#!/usr/bin/env bash
#
# Licensed to the Apache Software Foundation (ASF) under one or more
# contributor license agreements. See the NOTICE file distributed with
# this work for additional information regarding copyright ownership.
# The ASF licenses this file to You under the Apache License, Version 2.0
# (the "License"); you may not use this file except in compliance with
# the License. You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
# Builds and pushes the images a chart owns, then hands their digests to the platform.
#
# A chart owns an image when charts/<chart>/images/images.yaml declares it. publish_charts.sh runs
# this for every chart it releases, before it packages the chart, so a chart is never published
# ahead of an image it needs. A directory that holds images and no chart (charts/superset-image:
# the platform deploys the upstream Superset chart with our image) is published the same way.
#
# For each declared image:
#   1. the version is read from the file the declaration names (never typed twice);
#   2. the upstream base image is resolved to its digest and the build is pinned to it;
#   3. the image's inputs (its declared files, the base digest, the version) are hashed; when the
#      registry already serves the tag with that hash as a label, nothing is built;
#   4. otherwise it is built for linux/amd64 and pushed with docker buildx;
#   5. the platform's image inventory is given the tag and the pushed digest
#      (forwardmeasure-platform/deploy/scripts/sync-image-digests.sh --digests-from), and the digest
#      is recorded (image-release.py adopt), which is the check install-platform.sh trusts.
#
# images.yaml, paths relative to the chart directory:
#   images:
#     - repository: docker.io/forwardmeasure/keycloak
#       dockerfile: Dockerfile
#       context: .
#       inputs: [Dockerfile, policy-provider/pom.xml, policy-provider/src]   # default: the context
#       version: {file: helm-chart-sources/values.yaml, path: .keycloakVersion}
#       tagSuffix: "-authz"                                                  # default: none
#       base: {arg: KEYCLOAK_BASE_IMAGE, image: quay.io/keycloak/keycloak}   # optional; tag: defaults to the version
#       prepare: mvn -f policy-provider/pom.xml -q package                   # optional
#       platformInventory: {file: deploy/helmfile/environments/image-versions.yaml, entry: keycloak}
#
# Usage: build_chart_images.sh <chart-directory-name> [--dry-run] [--no-push] [--no-platform] [--force]
#   --dry-run      say what would be built; build, push and record nothing (the registry is read)
#   --no-push      build without pushing; nothing is recorded
#   --no-platform  push, and leave the platform's inventory and release record alone
#   --force        build even when the registry already serves these inputs
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WORKSPACE_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
PLATFORM_DIR="${FORWARDMEASURE_PLATFORM_DIR:-${WORKSPACE_DIR}/forwardmeasure-platform}"
INPUTS_LABEL="com.forwardmeasure.image.inputs"

chart=""
dry_run=false
push=true
platform=true
force=false
while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run) dry_run=true; shift ;;
    --no-push) push=false; shift ;;
    --no-platform) platform=false; shift ;;
    --force) force=true; shift ;;
    -*) echo "❌ Unknown option: $1" >&2; exit 1 ;;
    *) [[ -z "$chart" ]] || { echo "❌ One chart directory at a time" >&2; exit 1; }; chart="$1"; shift ;;
  esac
done
[[ -n "$chart" ]] || { echo "Usage: $0 <chart-directory-name> [--dry-run] [--no-push] [--no-platform] [--force]" >&2; exit 1; }

chart_dir="${SCRIPT_DIR}/charts/${chart}"
declaration="${chart_dir}/images/images.yaml"
if [[ ! -f "$declaration" ]]; then
  echo "ℹ️  [$chart] Owns no images (no images/images.yaml)."
  exit 0
fi
for command in yq jq docker sha256sum; do
  command -v "$command" >/dev/null || { echo "❌ Required command is unavailable: $command" >&2; exit 1; }
done

# The digest the registry serves for a reference; empty when it serves none.
registry_digest() {
  docker buildx imagetools inspect "$1" --format '{{json .Manifest}}' 2>/dev/null | jq -r '.digest // empty' || true
}

# The inputs label of the image the registry serves for a reference; empty when there is none.
registry_inputs() {
  docker buildx imagetools inspect "$1" --format '{{json .Image}}' 2>/dev/null \
    | jq -r --arg label "$INPUTS_LABEL" '(if has("config") then . else (to_entries[0].value // {}) end) | .config.Labels[$label] // empty' || true
}

# One hash over the declared input files (names and contents), the base digest, the version and the
# preparation command.
inputs_hash() {
  local base_digest="$1" version="$2" prepare="$3"; shift 3
  {
    printf 'base %s\nversion %s\nprepare %s\n' "$base_digest" "$version" "$prepare"
    local input
    for input in "$@"; do
      [[ -e "${chart_dir}/${input}" ]] || { echo "❌ [$chart] Declared input does not exist: ${input}" >&2; exit 1; }
      (cd "$chart_dir" && find "$input" -type f -not -path '*/target/*' -print0 | LC_ALL=C sort -z | xargs -0 sha256sum)
    done
  } | sha256sum | cut -d' ' -f1
}

# Sets imageVersions.<entry>.tag in a platform inventory, touching that one line only.
set_inventory_tag() {
  python3 - "$1" "$2" "$3" <<'PYTHON'
import re, sys
path, entry, tag = sys.argv[1:4]
lines = open(path, encoding="utf-8").read().split("\n")
keys = entry.split(".")
depth, index = 0, 0
for key in keys:
    indent = "  " * (depth + 1)
    while index < len(lines) and lines[index] != f"{indent}{key}:":
        index += 1
    if index == len(lines):
        sys.exit(f"{path}: imageVersions.{entry} not found")
    depth += 1
    index += 1
indent = "  " * (depth + 1)
while index < len(lines) and (lines[index].startswith(indent) or not lines[index].strip()):
    match = re.match(rf'^{indent}tag:\s*(.*)$', lines[index])
    if match:
        if match.group(1).strip().strip('"') != tag:
            lines[index] = f'{indent}tag: "{tag}"'
            open(path, "w", encoding="utf-8").write("\n".join(lines))
            print(f"   inventory tag set to {tag}")
        sys.exit(0)
    index += 1
sys.exit(f"{path}: imageVersions.{entry} has no tag")
PYTHON
}

published=()   # "familiar-reference<TAB>digest<TAB>inventory-file"
count="$(yq '.images | length' "$declaration")"
[[ "$count" -gt 0 ]] || { echo "❌ [$chart] images.yaml declares no image" >&2; exit 1; }

for ((i = 0; i < count; i++)); do
  field() { yq -r ".images[$i].$1 // \"\"" "$declaration"; }
  repository="$(field repository)"
  dockerfile="$(field dockerfile)"
  context="$(field context)"; context="${context:-.}"
  version_file="$(field version.file)"
  version_path="$(field version.path)"
  version_value="$(field version.value)"
  suffix="$(field tagSuffix)"
  base_arg="$(field base.arg)"
  base_image="$(field base.image)"
  base_tag="$(field base.tag)"
  prepare="$(field prepare)"
  inventory_file="$(field platformInventory.file)"
  inventory_entry="$(field platformInventory.entry)"
  mapfile -t inputs < <(yq -r ".images[$i].inputs // [] | .[]" "$declaration")
  [[ ${#inputs[@]} -gt 0 ]] || inputs=("$context")
  [[ -n "$repository" && -n "$dockerfile" ]] || { echo "❌ [$chart] images[$i] needs repository and dockerfile" >&2; exit 1; }
  [[ -f "${chart_dir}/${dockerfile}" ]] || { echo "❌ [$chart] Dockerfile not found: ${dockerfile}" >&2; exit 1; }

  if [[ -n "$version_value" ]]; then
    version="$version_value"
  else
    [[ -n "$version_file" && -n "$version_path" ]] || { echo "❌ [$chart] images[$i] needs version.file and version.path, or version.value" >&2; exit 1; }
    version="$(yq -r "${version_path} // \"\"" "${chart_dir}/${version_file}")"
  fi
  [[ -n "$version" ]] || { echo "❌ [$chart] No version at ${version_path} in ${version_file}" >&2; exit 1; }
  [[ "$version" != latest ]] || { echo "❌ [$chart] ${repository} would be tagged \"latest\" (${version_path} in ${version_file}); name a version" >&2; exit 1; }
  reference="${repository}:${version}${suffix}"
  familiar="${reference#docker.io/}"

  base_reference=""
  base_digest=""
  if [[ -n "$base_image" ]]; then
    [[ -n "$base_arg" ]] || { echo "❌ [$chart] images[$i].base needs arg" >&2; exit 1; }
    base_tag="${base_tag:-$version}"
    base_digest="$(registry_digest "${base_image}:${base_tag}")"
    [[ "$base_digest" == sha256:* ]] || { echo "❌ [$chart] The registry does not serve the base image ${base_image}:${base_tag}" >&2; exit 1; }
    base_reference="${base_image}:${base_tag}@${base_digest}"
    # The Dockerfile's own default for the base (what a bare docker build would use) must be the
    # tag this build pins, so the two cannot drift apart.
    default_base="$(sed -n "s/^ARG ${base_arg}=//p" "${chart_dir}/${dockerfile}" | head -1)"
    [[ -n "$default_base" ]] || { echo "❌ [$chart] ${dockerfile} must give ARG ${base_arg} a default (…:${base_tag})" >&2; exit 1; }
    [[ "$default_base" == *":${base_tag}" ]] || { echo "❌ [$chart] ${dockerfile} defaults ${base_arg} to ${default_base}, and the build pins ${base_image}:${base_tag}; make them agree" >&2; exit 1; }
  fi

  hash="$(inputs_hash "$base_digest" "$version" "$prepare" "${inputs[@]}")"
  echo "🧱 [$chart] ${reference}"
  [[ -z "$base_reference" ]] || echo "   base ${base_reference}"

  digest=""
  if ! $force && [[ "$(registry_inputs "$reference")" == "$hash" ]]; then
    digest="$(registry_digest "$reference")"
    echo "   unchanged: the registry already serves these inputs (${digest})"
  elif $dry_run; then
    echo "   would build and push (inputs ${hash:0:12})"
    continue
  else
    if [[ -n "$prepare" ]]; then
      echo "   preparing: ${prepare}"
      (cd "$chart_dir" && bash -euo pipefail -c "$prepare")
    fi
    metadata="$(mktemp)"
    arguments=(--platform linux/amd64 --provenance=false -f "${chart_dir}/${dockerfile}" -t "$reference"
      --label "${INPUTS_LABEL}=${hash}"
      --label "org.opencontainers.image.revision=$(git -C "$SCRIPT_DIR" rev-parse HEAD)"
      --label "org.opencontainers.image.source=https://github.com/forwardmeasure/helm-charts"
      --metadata-file "$metadata")
    if [[ -n "$base_reference" ]]; then
      arguments+=(--build-arg "${base_arg}=${base_reference}"
        --label "org.opencontainers.image.base.name=${base_image}:${base_tag}"
        --label "org.opencontainers.image.base.digest=${base_digest}")
    fi
    if $push; then arguments+=(--push); else arguments+=(--load); fi
    docker buildx build "${arguments[@]}" "${chart_dir}/${context}"
    if ! $push; then
      rm -f "$metadata"
      echo "   built, not pushed (--no-push); nothing is recorded"
      continue
    fi
    digest="$(jq -r '."containerimage.digest" // empty' "$metadata")"
    rm -f "$metadata"
    [[ "$digest" == sha256:* ]] || { echo "❌ [$chart] The build reported no digest for ${reference}" >&2; exit 1; }
    served="$(registry_digest "$reference")"
    [[ "$served" == "$digest" ]] || { echo "❌ [$chart] Pushed ${digest}, and the registry serves ${served:-nothing} for ${reference}" >&2; exit 1; }
    echo "   pushed ${digest}"
  fi

  # Cached images also reach this point. A local build must leave every pin untouched.
  if $dry_run || ! $push || ! $platform || [[ -z "$inventory_file" ]]; then continue; fi
  [[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]] || { echo "No verified digest for ${reference}" >&2; exit 1; }
  [[ -n "$inventory_entry" ]] || { echo "❌ [$chart] images[$i].platformInventory needs entry" >&2; exit 1; }
  inventory="${PLATFORM_DIR}/${inventory_file}"
  [[ -f "$inventory" ]] || { echo "❌ [$chart] Platform inventory not found: ${inventory}" >&2; exit 1; }
  set_inventory_tag "$inventory" "$inventory_entry" "${version}${suffix}"
  published+=("${familiar}"$'\t'"${digest}"$'\t'"${inventory}")
done

if [[ ${#published[@]} -eq 0 ]]; then exit 0; fi

# The platform learns digests from a list, never by asking the registry for a tag: write ours into
# the inventories that pin them, then record them as pins the registry holds.
listing="$(mktemp)"
trap 'rm -f "$listing"' EXIT
declare -A inventories=()
for entry in "${published[@]}"; do
  IFS=$'\t' read -r familiar digest inventory <<<"$entry"
  printf '%s\t%s\n' "$familiar" "$digest" >>"$listing"
  inventories["$inventory"]=1
done
for inventory in "${!inventories[@]}"; do
  "${PLATFORM_DIR}/deploy/scripts/sync-image-digests.sh" --digests-from "$listing" "$inventory"
done
mapfile -t all_inventories < <("${PLATFORM_DIR}/deploy/scripts/image-inventories.sh" "$WORKSPACE_DIR")
python3 "${PLATFORM_DIR}/deploy/scripts/image-release.py" adopt --workspace "$WORKSPACE_DIR" "${all_inventories[@]}"
echo "✅ [$chart] Images are pushed, pinned in the platform inventory and recorded."
