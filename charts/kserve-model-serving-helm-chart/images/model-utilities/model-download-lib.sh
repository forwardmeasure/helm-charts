#!/bin/sh
# ---------------------------------------------------------------------------
# model-download-lib.sh
# Executable script for downloading HuggingFace model weights to a shared
# GCS-backed PVC.
#
# Usage:
#   model-download-lib.sh <repo_id> <cache_dir> <workload> [skip_verification] [revision]
#
# Arguments:
#   repo_id            — HuggingFace repo ID (e.g. ibm-granite/granite-4.0-350m)
#   cache_dir          — Local path to the model cache directory
#   workload           — Unique workload identifier (e.g. granite-serving-granite-4-nano-350m)
#   skip_verification  — true | false (default: false)
#   revision           — Immutable HuggingFace commit SHA (optional)
#
# Environment:
#   HUGGING_FACE_HUB_TOKEN — HuggingFace API token for gated models (optional)
#   LOCK_TIMEOUT_SECS      — Lock timeout in seconds (default: 600)
#   LOCK_POLL_SECS         — Lock poll interval in seconds (default: 10)
#   HF_STAGING_ROOT        — Local staging directory for downloads before copy
#                            to GCS FUSE (default: /tmp/hf-staging).
#                            Must be on local disk, not GCS FUSE.
#                            Mount an emptyDir at this path in the init container.
#
# GCS FUSE staging strategy:
#   hf download writes .incomplete files and calls chmod during download.
#   GCS FUSE does not support chmod and returns EPERM, causing the downloader
#   to stall. This script stages all downloads to HF_STAGING_ROOT (local disk)
#   and copies completed model files to the GCS FUSE mount only after the
#   download succeeds.
#
#   HuggingFace internal bookkeeping (.cache/huggingface/, lock files,
#   .incomplete files) remains in the local staging area. Current hf CLI
#   versions reject --cache-dir when it is combined with --local-dir, so
#   the download command uses only --local-dir. The staging directory is
#   isolated from the GCS FUSE destination and its .cache directory is
#   excluded when completed files are copied.
#
#   _copy_to_gcs_fuse uses a custom Python copytree that never calls
#   chmod or chown — GCS FUSE returns EPERM on all metadata operations
#   regardless of whether the copy itself succeeds.
#
# Manifest scope:
#   Each model owns its manifest at <model_dir>/.<workload>.manifest.
#   Only that model's files are checksummed — no cross-model I/O races.
#
# skip_verification semantics:
#   false (default) — verify manifest on entry; write manifest on exit.
#                     Fast-exit if manifest passes: nothing downloaded, nothing written.
#   true            — skip manifest check and skip manifest write.
#                     Still requires a complete model and matching revision marker
#                     before avoiding a redundant download.
#                     Use for fast pod scaling when cache is known-warm.
# ---------------------------------------------------------------------------

set -eu

REPO_ID="${1:?repo_id is required}"
CACHE_DIR="${2:?cache_dir is required}"
WORKLOAD="${3:?workload is required}"
SKIP_VERIFICATION="${4:-false}"
REVISION="${5:-}"

LOCK_TIMEOUT_SECS="${LOCK_TIMEOUT_SECS:-600}"
LOCK_POLL_SECS="${LOCK_POLL_SECS:-10}"

# Local staging root — must be on local disk, not GCS FUSE.
# Mount an emptyDir volume at this path in the init container spec.
HF_STAGING_ROOT="${HF_STAGING_ROOT:-/tmp/hf-staging}"

# Redirect HuggingFace library cache to HF_HOME so internal bookkeeping
# files (.incomplete, lock files, cache index) never touch GCS FUSE and
# never conflict with the download target directory.
export HF_HOME="${HF_STAGING_ROOT}/hf-home"
export HF_HUB_CACHE="${HF_STAGING_ROOT}/hf-home"

# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

_acquire_lock() {
  local model_dir="$1"
  local lock_file="${model_dir}/.download.lock"
  local elapsed=0
  while [ -f "${lock_file}" ]; do
    if [ "${elapsed}" -ge "${LOCK_TIMEOUT_SECS}" ]; then
      echo "⚠️  Lock timeout after ${LOCK_TIMEOUT_SECS}s on ${model_dir}. Stale lock? Proceeding anyway."
      break
    fi
    echo "⏳ Waiting for lock on ${model_dir} (${elapsed}s / ${LOCK_TIMEOUT_SECS}s)..."
    sleep "${LOCK_POLL_SECS}"
    elapsed=$((elapsed + LOCK_POLL_SECS))
  done
  mkdir -p "${model_dir}"
  echo "locked by ${HOSTNAME} pid $$ at $(date -u +%Y-%m-%dT%H:%M:%SZ)" > "${lock_file}"
  echo "🔒 Lock acquired on ${model_dir}"
}

_release_lock() {
  local model_dir="$1"
  rm -f "${model_dir}/.download.lock"
  echo "🔓 Lock released on ${model_dir}"
}

_model_exists() {
  local model_dir="$1"
  local revision="$2"
  local revision_file="${model_dir}/.huggingface-revision"

  [ -d "${model_dir}" ] || return 1
  [ -n "$(find "${model_dir}" -maxdepth 2 -type f ! -name '.download.lock' ! -name '.huggingface-revision' | head -1)" ] || return 1
  [ -z "${revision}" ] || { [ -f "${revision_file}" ] && [ "$(cat "${revision_file}")" = "${revision}" ]; }
}

# Write a sha256 manifest scoped to this model's directory only.
_write_manifest() {
  local model_dir="$1"
  local workload="$2"
  local manifest="${model_dir}/.${workload}.manifest"
  echo "📝 [${workload}] Writing manifest to ${manifest}..."
  find "${model_dir}" -type f ! -name '.download.lock' ! -name ".${workload}.manifest" \
    | sort \
    | xargs sha256sum \
    | sed "s|${model_dir}/||g" \
    > "${manifest}"
  echo "✅ [${workload}] Manifest written with $(wc -l < "${manifest}") entries."
}

# Verify the manifest for this model's directory only.
_verify_manifest() {
  local model_dir="$1"
  local workload="$2"
  local manifest="${model_dir}/.${workload}.manifest"
  if [ ! -f "${manifest}" ]; then
    echo "ℹ️  [${workload}] No manifest found at ${manifest}."
    return 1
  fi
  echo "🔍 [${workload}] Verifying manifest..."
  if (cd "${model_dir}" && sha256sum -c "${manifest}" --quiet 2>/dev/null); then
    echo "✅ [${workload}] Manifest verification passed."
    return 0
  else
    echo "❌ [${workload}] Manifest verification FAILED."
    return 1
  fi
}

# Copy completed model files from local staging to the GCS FUSE mount.
#
# Uses a custom Python copytree that never calls chmod or chown.
# GCS FUSE returns EPERM on ALL metadata operations (chmod, chown, utime)
# even when the file copy itself succeeds. The standard shutil.copytree
# calls copystat() after copying each file and directory, which triggers
# these EPERM errors and causes the copy to fail.
#
# This implementation copies only file content (shutil.copyfile) and
# creates directories with os.makedirs — no metadata operations at all.
# The .cache directory created by HuggingFace inside the staging dir is
# excluded entirely as it is internal bookkeeping not needed by the server.
_copy_to_gcs_fuse() {
  local staging_dir="$1"
  local dest_dir="$2"
  local workload="$3"
  echo "📦 [${workload}] Copying from local staging ${staging_dir} to GCS FUSE ${dest_dir}..."
  mkdir -p "${dest_dir}"
  python3 -c "
import os, shutil, sys

def copytree_no_perms(src, dst, ignore=None):
    '''
    Recursively copy src to dst without any chmod/chown/utime calls.
    GCS FUSE returns EPERM on all metadata operations — this function
    never calls them. Only file content and directory structure are copied.
    '''
    os.makedirs(dst, exist_ok=True)
    entries = list(os.scandir(src))
    if ignore:
        ignored = ignore(src, [e.name for e in entries])
    else:
        ignored = set()
    errors = []
    for entry in entries:
        if entry.name in ignored:
            continue
        s = entry.path
        d = os.path.join(dst, entry.name)
        try:
            if entry.is_dir(follow_symlinks=False):
                copytree_no_perms(s, d, ignore=ignore)
            else:
                shutil.copyfile(s, d)
        except Exception as e:
            errors.append((s, d, str(e)))
    if errors:
        raise shutil.Error(errors)

copytree_no_perms(
    sys.argv[1],
    sys.argv[2],
    ignore=shutil.ignore_patterns('.download.lock', '.cache'),
)
" "${staging_dir}" "${dest_dir}"
  echo "✅ [${workload}] Copy to GCS FUSE complete."
}

# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

MODEL_KEY="$(echo "${REPO_ID}" | sed 's|/|--|g')"
if [ -n "${REVISION}" ]; then
  MODEL_KEY="${MODEL_KEY}--${REVISION}"
fi
MODEL_DIR="${CACHE_DIR}/${MODEL_KEY}"
STAGING_DIR="${HF_STAGING_ROOT}/models/${MODEL_KEY}"

mkdir -p "${HF_STAGING_ROOT}"
mkdir -p "${HF_HOME}"

echo "[INFO] [${WORKLOAD}] GCS FUSE model dir:  ${MODEL_DIR}"
echo "[INFO] [${WORKLOAD}] Local staging dir:   ${STAGING_DIR}"
echo "[INFO] [${WORKLOAD}] HF_HOME:             ${HF_HOME}"
echo "[INFO] [${WORKLOAD}] HuggingFace revision: ${REVISION:-unversioned}"

# Fast path — manifest check (skipped when skip_verification=true).
if [ "${SKIP_VERIFICATION}" = "true" ]; then
  echo "[INFO] [${WORKLOAD}] Manifest verification skipped (skip_verification=true)."
else
  if _model_exists "${MODEL_DIR}" "${REVISION}" && _verify_manifest "${MODEL_DIR}" "${WORKLOAD}"; then
    echo "[INFO] [${WORKLOAD}] Model cache valid. Nothing to do."
    exit 0
  fi
fi

# Check whether weights are already present in GCS FUSE.
if _model_exists "${MODEL_DIR}" "${REVISION}"; then
  echo "✅ [${WORKLOAD}] ${REPO_ID} already present at ${MODEL_DIR}, skipping download."
else
  _acquire_lock "${MODEL_DIR}"

  if _model_exists "${MODEL_DIR}" "${REVISION}"; then
    echo "✅ [${WORKLOAD}] ${REPO_ID} downloaded by another pod while waiting, skipping."
    _release_lock "${MODEL_DIR}"
  else
    echo "⬇️  [${WORKLOAD}] Downloading ${REPO_ID} to local staging ${STAGING_DIR}..."
    mkdir -p "${STAGING_DIR}"

    set -- hf download "${REPO_ID}"
    if [ -n "${REVISION}" ]; then
      set -- "$@" --revision "${REVISION}"
    fi
    set -- "$@" --local-dir "${STAGING_DIR}"

    if "$@"; then
      echo "✅ [${WORKLOAD}] ${REPO_ID} downloaded to local staging successfully."
      _copy_to_gcs_fuse "${STAGING_DIR}" "${MODEL_DIR}" "${WORKLOAD}"
      if [ -n "${REVISION}" ]; then
        printf '%s' "${REVISION}" > "${MODEL_DIR}/.huggingface-revision"
      fi
    else
      echo "❌ [${WORKLOAD}] Failed to download ${REPO_ID}."
      _release_lock "${MODEL_DIR}"
      exit 1
    fi

    _release_lock "${MODEL_DIR}"
  fi
fi

if [ "${SKIP_VERIFICATION}" != "true" ]; then
  _write_manifest "${MODEL_DIR}" "${WORKLOAD}"
fi

echo "[INFO] [${WORKLOAD}] Done."
