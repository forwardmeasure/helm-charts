#!/usr/bin/env python3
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

"""Prepare model snapshots with the existing downloader; verify serving artifacts offline."""

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tarfile
import tempfile
import uuid


MANIFEST = ".forwardmeasure-model-manifest.json"
COMPLETE = ".forwardmeasure-model-complete.json"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def identity(repo, revision):
    require(re.fullmatch(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+", repo), "Invalid repository: " + repo)
    require(re.fullmatch(r"[a-f0-9]{40}", revision), "Revision must be a full lowercase commit SHA")
    return repo.replace("/", "--") + "--" + revision


def sha256(path):
    result = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


def safe_path(root, name):
    relative = PurePosixPath(name)
    require(name and not relative.is_absolute() and ".." not in relative.parts
            and "\\" not in name and relative != PurePosixPath("."), "Unsafe artifact path: " + name)
    target = root.joinpath(*relative.parts)
    for part in (root, *[root.joinpath(*relative.parts[:n]) for n in range(1, len(relative.parts) + 1)]):
        require(not part.is_symlink(), "Artifact contains a symbolic link: " + name)
    return target


def inventory(root):
    require(root.is_dir() and not root.is_symlink(), "Missing artifact directory: " + str(root))
    result = {}
    for path in sorted(root.rglob("*")):
        name = path.relative_to(root).as_posix()
        safe_path(root, name)
        if name in (MANIFEST, COMPLETE, ".huggingface-revision", ".download.lock") or re.fullmatch(r"\.[A-Za-z0-9_.-]+\.manifest", name):
            continue
        require(path.is_file() or path.is_dir(), "Unsupported artifact entry: " + name)
        if path.is_file():
            result[name] = {"size": path.stat().st_size, "sha256": sha256(path)}
    return result


def validate_snapshot(root):
    """Check files needed by these text-generation models, including every indexed shard."""
    for name in ("config.json", "tokenizer_config.json"):
        path = safe_path(root, name)
        require(path.is_file() and path.stat().st_size, "Missing model asset: " + name)
        json.loads(path.read_text())
    require(any(safe_path(root, name).is_file() for name in ("tokenizer.json", "tokenizer.model")),
            "Missing tokenizer.json or tokenizer.model")
    tokenizer = json.loads((root / "tokenizer_config.json").read_text())
    require(tokenizer.get("chat_template") or (root / "chat_template.jinja").is_file(),
            "Missing chat template")
    weights = [p for p in root.rglob("*") if p.is_file()
               and (p.suffix == ".safetensors" or (p.name.startswith("pytorch_model") and p.suffix == ".bin"))]
    require(weights and all(p.stat().st_size for p in weights), "Missing or empty model weights")
    for index in root.glob("*.index.json"):
        shards = json.loads(index.read_text()).get("weight_map", {})
        require(shards, "Empty shard index: " + index.name)
        for name in set(shards.values()):
            path = safe_path(root, name)
            require(path.is_file() and path.stat().st_size, "Missing weight shard: " + name)


def verify(root, repo, revision, expected):
    identity(repo, revision)
    require(re.fullmatch(r"[a-f0-9]{64}", expected), "Expected manifest SHA-256 is required")
    manifest_path = safe_path(root, MANIFEST)
    completion_path = safe_path(root, COMPLETE)
    require(manifest_path.is_file() and completion_path.is_file(), "Artifact is not complete: " + str(root))
    require(sha256(manifest_path) == expected, "Manifest checksum mismatch: " + str(root))
    completion = json.loads(completion_path.read_text())
    require(completion.get("manifestSha256") == expected, "Completion record does not match manifest")
    require("@sha256:" in completion.get("preparationImage", ""),
            "Completion record has no pinned preparation image provenance")
    manifest = json.loads(manifest_path.read_text())
    require(manifest.get("formatVersion") == 2, "Unsupported artifact format")
    require((manifest.get("repository"), manifest.get("revision")) == (repo, revision),
            "Artifact repository/revision mismatch")
    actual = inventory(root)
    require(manifest.get("files"), "Artifact manifest has no files")
    for name in sorted(set(actual) | set(manifest["files"])):
        require(actual.get(name) == manifest["files"].get(name), "Artifact file differs from the pinned manifest: " + name)
    validate_snapshot(root)
    return manifest


def run(command, input_text=None):
    # Never include token values in command arguments or failure messages.
    result = subprocess.run(command, input=input_text, capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(f"{command[0]} failed ({result.returncode}): {result.stderr.strip() or result.stdout.strip()}")
    return result.stdout.strip()


def verify_cached_snapshot(root, repo, revision, fetch_metadata=None):
    """Reuse existing weights only after checking against the immutable Hub file inventory.

    The legacy directory/manifest is not a trust signal. LFS files are compared
    with their Hub SHA-256; regular Git files with their Git blob SHA-1.
    """
    if fetch_metadata is None:
        from huggingface_hub import HfApi
        token = os.environ.get("HF_TOKEN") or os.environ.get("HUGGING_FACE_HUB_TOKEN")
        fetch_metadata = lambda: HfApi(token=token).model_info(repo, revision=revision, files_metadata=True)
    metadata = fetch_metadata()
    require(metadata.sha == revision, "Hub metadata does not match the pinned revision")
    expected = {entry.rfilename: entry for entry in metadata.siblings}
    present = inventory(root)
    require(set(present) <= set(expected), "Cached directory has files outside the immutable repository snapshot")
    if set(present) != set(expected):
        print("Cached snapshot is incomplete; preparing the pinned snapshot into private staging.", flush=True)
        return False
    for name, entry in expected.items():
        path = safe_path(root, name)
        require(entry.size == path.stat().st_size, "Cached file size differs from Hub: " + name)
        if entry.lfs:
            lfs_sha = entry.lfs.sha256 if hasattr(entry.lfs, "sha256") else entry.lfs["sha256"]
            require(present[name]["sha256"] == lfs_sha, "Cached weight checksum differs from Hub: " + name)
        else:
            blob = hashlib.sha1(("blob " + str(path.stat().st_size) + "\0").encode())
            with path.open("rb") as stream:
                for block in iter(lambda: stream.read(4 * 1024 * 1024), b""):
                    blob.update(block)
            require(blob.hexdigest() == entry.blob_id, "Cached Git file checksum differs from Hub: " + name)
    validate_snapshot(root)
    return True


@contextmanager
def publication_lock(namespace, scope, key):
    """API-server create is exclusive across Jobs/nodes; never steal an abandoned lock."""
    name = "model-artifact-lock-" + hashlib.sha256((scope + "/" + key).encode()).hexdigest()[:32]
    holder = uuid.uuid4().hex
    base = ["kubectl", "--namespace", namespace]
    metadata = {"name": name}
    pod = os.environ.get("PREPARATION_POD_NAME")
    if pod:
        metadata["ownerReferences"] = [{"apiVersion": "v1", "kind": "Pod", "name": pod,
                                        "uid": os.environ["PREPARATION_POD_UID"]}]
    run(base + ["create", "-f", "-"], json.dumps({"apiVersion": "coordination.k8s.io/v1", "kind": "Lease",
                                                  "metadata": metadata, "spec": {"holderIdentity": holder}}))
    try:
        yield
    finally:
        current = run(base + ["get", "lease", name, "-o", "jsonpath={.spec.holderIdentity}"])
        require(current == holder, "Publication lock ownership changed; refusing release: " + name)
        run(base + ["delete", "lease", name, "--wait=true"])


def manifest_document(source, repo, revision):
    identity(repo, revision)
    validate_snapshot(source)
    files = inventory(source)
    return {"formatVersion": 2, "repository": repo, "revision": revision, "files": files}


def manifest_bytes(document):
    """The canonical bytes hashed both by pin authoring and artifact publication."""
    return (json.dumps(document, sort_keys=True, separators=(",", ":")) + "\n").encode()


def publish(source, cache, repo, revision, tool_image, expected_pin=""):
    key = identity(repo, revision)
    require("@sha256:" in tool_image, "Preparation image must be pinned by digest")
    manifest = manifest_document(source, repo, revision)
    files = manifest["files"]
    data = manifest_bytes(manifest)
    expected = hashlib.sha256(data).hexdigest()
    require(not expected_pin or expected == expected_pin, "Artifact differs from the independently configured manifest pin")
    target = safe_path(cache, key)
    if (target / COMPLETE).exists():
        verify(target, repo, revision, expected)
        return expected
    target.mkdir(parents=True, exist_ok=True)
    # Resume missing copies only. Never overwrite different bytes in a shared cache.
    present = inventory(target)
    require(set(present) <= set(files), "Unmanaged files in cache; explicitly adopt or quarantine: " + str(target))
    # The lock serializes publication for this key. Stage on the same filesystem outside the
    # snapshot. A killed publisher can leave a partial write only in this reusable scratch file.
    pending = safe_path(cache, "." + key + ".partial")
    for name, entry in files.items():
        destination = safe_path(target, name)
        if destination.exists():
            require(present[name] == entry, "Existing cache file differs; refusing overwrite: " + name)
        else:
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(safe_path(source, name), pending)
            pending.replace(destination)
    require(inventory(target) == files, "Destination verification failed: " + key)
    manifest_path = target / MANIFEST
    if manifest_path.exists():
        require(manifest_path.read_bytes() == data, "Existing manifest differs: " + key)
    else:
        pending.write_bytes(data)
        pending.replace(manifest_path)
    # All file writes are closed and hashes verified before this last record.
    pending.write_text(json.dumps(
        {"manifestSha256": expected, "preparationImage": tool_image}, sort_keys=True) + "\n")
    pending.replace(target / COMPLETE)
    verify(target, repo, revision, expected)
    return expected


def copy_verified_cache(source_cache, cache, repo, revision, tool_image, expected_pin,
                        fetch_metadata=None):
    """Copy a complete authoritative legacy snapshot into serving storage, never repair it."""
    source = safe_path(source_cache, identity(repo, revision))
    if not source.is_dir() or not verify_cached_snapshot(
            source, repo, revision, fetch_metadata):
        return ""
    print("Copying weights verified from the existing cache into serving storage.", flush=True)
    return publish(source, cache, repo, revision, tool_image, expected_pin)


def prepare(args):
    require(re.fullmatch(r"[a-f0-9]{64}", args.expected), "Independent expected manifest SHA-256 is required before preparation")
    key = identity(args.repo, args.revision)
    cache = args.cache
    target = safe_path(cache, key)
    with publication_lock(args.namespace, args.lock_scope, key):
        if (target / COMPLETE).is_file():
            verify(target, args.repo, args.revision, args.expected)
            return args.expected
        source_cache = getattr(args, "source_cache", None)
        if source_cache:
            reused = copy_verified_cache(source_cache, cache, args.repo, args.revision,
                                         args.tool_image, args.expected)
            if reused:
                return reused
        if target.is_dir() and verify_cached_snapshot(target, args.repo, args.revision):
            print("Reusing existing weights verified against the pinned Hub snapshot.", flush=True)
            return publish(target, cache, args.repo, args.revision, args.tool_image, args.expected)
        args.staging.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="model-preparation-", dir=args.staging) as temporary:
            local = Path(temporary)
            # Run the existing image's downloader against PRIVATE LOCAL storage.
            # Its legacy cache/lock behaviour never controls the shared serving cache.
            environment = dict(os.environ, HF_STAGING_ROOT=str(local / "download"))
            command = [args.downloader, args.repo, str(local / "models"), "artifact-preparation", "false", args.revision]
            result = subprocess.run(command, env=environment)
            if result.returncode:
                raise RuntimeError(f"Existing downloader failed for {args.repo}@{args.revision} (exit {result.returncode})")
            source = local / "models" / key
            # Downloader bookkeeping is not part of the immutable model payload.
            for path in source.glob(".*"):
                if path.name in (".huggingface-revision", ".artifact-preparation.manifest", ".download.lock"):
                    path.unlink()
            return publish(source, cache, args.repo, args.revision, args.tool_image, args.expected)


def export_bundle(args):
    root = safe_path(args.cache, identity(args.repo, args.revision))
    manifest = verify(root, args.repo, args.revision, args.expected)
    require(not args.bundle.exists(), "Export bundle already exists: " + str(args.bundle))
    with tarfile.open(args.bundle, "x") as archive:
        for name in sorted([*manifest["files"], MANIFEST, COMPLETE]):
            archive.add(safe_path(root, name), arcname=name, recursive=False)
    return sha256(args.bundle)


def import_bundle(args):
    key = identity(args.repo, args.revision)
    args.staging.mkdir(parents=True, exist_ok=True)
    with publication_lock(args.namespace, args.lock_scope, key):
        with tempfile.TemporaryDirectory(prefix="model-import-", dir=args.staging) as temporary:
            source = Path(temporary)
            with tarfile.open(args.bundle, "r:*") as archive:
                names = set()
                for entry in archive:
                    require(entry.isfile() and entry.name not in names, "Unsafe or duplicate bundle entry: " + entry.name)
                    names.add(entry.name)
                    destination = safe_path(source, entry.name)
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    with archive.extractfile(entry) as input_file, destination.open("xb") as output:
                        shutil.copyfileobj(input_file, output)
            manifest = verify(source, args.repo, args.revision, args.expected)
            completion = json.loads((source / COMPLETE).read_text())
            # Publication preserves both the content identity and the exporting producer's provenance.
            return publish(source, args.cache, args.repo, args.revision,
                           completion["preparationImage"], args.expected)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["manifest", "prepare", "verify", "export", "import"])
    parser.add_argument("--repo", required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--cache", required=True, type=Path)
    parser.add_argument("--source-cache", type=Path)
    parser.add_argument("--expected", default="")
    parser.add_argument("--expected-file", type=Path)
    parser.add_argument("--staging", type=Path, default=Path("/tmp/artifact-staging"))
    parser.add_argument("--downloader", default="/usr/local/lib/model-download-lib.sh")
    parser.add_argument("--tool-image", default="")
    parser.add_argument("--namespace")
    parser.add_argument("--lock-scope")
    parser.add_argument("--bundle", type=Path)
    args = parser.parse_args()
    identity(args.repo, args.revision)
    if args.action in ("prepare", "import"):
        require(args.namespace and args.lock_scope, "Preparation/import require --namespace and --lock-scope (PVC name)")
    if args.action in ("export", "import"):
        require(args.bundle is not None, "--bundle is required")
    if args.expected_file and not args.expected:
        args.expected = json.loads(args.expected_file.read_text()).get(identity(args.repo, args.revision), "")
    if args.action != "manifest":
        require(re.fullmatch(r"[a-f0-9]{64}", args.expected), "Independent expected manifest SHA-256 is required")
    configured_pin = args.expected
    if args.action == "manifest":
        # Export-bundle aid only. Trusted catalogue pins come from sync-model-manifests.py.
        document = manifest_document(
            safe_path(args.cache, identity(args.repo, args.revision)), args.repo, args.revision)
        expected = hashlib.sha256(manifest_bytes(document)).hexdigest()
    elif args.action == "prepare":
        expected = prepare(args)
    elif args.action == "verify":
        verify(safe_path(args.cache, identity(args.repo, args.revision)), args.repo, args.revision, args.expected)
        expected = args.expected
    elif args.action == "export":
        expected = export_bundle(args)
    else:
        expected = import_bundle(args)
    if configured_pin:
        require(expected == configured_pin, "Published artifact differs from the configured manifest pin")
    print(json.dumps({"repository": args.repo, "revision": args.revision,
                      "bundleSha256" if args.action == "export" else "manifestSha256": expected}, sort_keys=True))


if __name__ == "__main__":
    main()
