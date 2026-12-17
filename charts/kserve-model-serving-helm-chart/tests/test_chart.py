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

"""Render real chart resources and exercise artifact integrity without containers or a cluster."""

import copy
from contextlib import contextmanager
import importlib.util
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

import yaml

CHART = Path(__file__).resolve().parents[1] / "helm-chart-sources"
spec = importlib.util.spec_from_file_location("model_artifacts", CHART / "files/model-artifacts.py")
artifacts = importlib.util.module_from_spec(spec)
spec.loader.exec_module(artifacts)
REPO, REVISION = "example/model", "a" * 40
IMAGE = "docker.io/forwardmeasure/ml-model-utilities@sha256:" + "b" * 64


def values():
    return {
        "externalModelCache": True, "modelArtifacts": {"source": "prepared"},
        "modelDownload": {"image": {"repository": "forwardmeasure/ml-model-utilities", "digest": "sha256:" + "b" * 64}},
        "models": [{"name": "fixture-model", "enabled": True, "runtime": "vllm",
                    "huggingFaceRepo": REPO, "huggingFaceRevision": REVISION,
                    "artifactManifestSha256": "c" * 64,
                    "apiKey": {"secretName": "fixture-key", "secretKey": "key"}, "gpu": 1,
                    "resources": {"requests": {"cpu": "4", "memory": "16Gi"},
                                  "limits": {"cpu": "8", "memory": "24Gi"}},
                    "scaling": {"minReplicas": 1, "maxReplicas": 1, "containerConcurrency": 1}}]}


def render(configuration, success=True):
    with tempfile.TemporaryDirectory() as temporary:
        path = Path(temporary) / "values.yaml"
        path.write_text(yaml.safe_dump(configuration))
        result = subprocess.run(["helm", "template", "fixture", str(CHART), "-n", "kserve-serving", "-f", str(path)],
                                text=True, capture_output=True)
    if not success:
        if result.returncode == 0:
            raise AssertionError("Invalid model configuration rendered successfully")
        return result.stderr
    if result.returncode:
        raise AssertionError(result.stderr)
    return [doc for doc in yaml.safe_load_all(result.stdout) if doc]


class QualificationControlTest(unittest.TestCase):
    def test_only_a_verified_external_connection_supplies_the_control_address(self):
        import runpy
        import ssl
        probe = runpy.run_path(str(CHART / "files/model-probe.py"))
        with mock.patch("socket.create_connection") as connect, mock.patch("ssl.create_default_context") as tls:
            verified_socket = tls.return_value.wrap_socket.return_value.__enter__.return_value
            verified_socket.getpeername.return_value = ("1.1.1.1", 443)
            self.assertEqual({"host": "huggingface.co", "address": "1.1.1.1"}, probe["external_tls_peer"]())
            connect.assert_called_once_with(("huggingface.co", 443), timeout=5)
            tls.return_value.wrap_socket.assert_called_once_with(
                connect.return_value.__enter__.return_value, server_hostname="huggingface.co")
            tls.return_value.wrap_socket.side_effect = ssl.SSLCertVerificationError("untrusted certificate")
            with self.assertRaises(ssl.SSLCertVerificationError):
                probe["external_tls_peer"]()


class ReasoningProbeTest(unittest.TestCase):
    def requests(self, target):
        """The parameters of the probe's chat requests that carry a system message: plain, json, length."""
        import runpy
        from types import ModuleType
        import urllib.error

        class Refused(Exception):
            pass
        sent = []
        context = 32768

        def reply(parameters):
            sent.append(parameters)
            choice = SimpleNamespace(finish_reason="length", message=SimpleNamespace(content='{"colours": []}'))
            words = parameters["messages"][-1]["content"].count(" blue")
            if words >= context:
                raise Refused
            return SimpleNamespace(choices=[choice], usage=SimpleNamespace(prompt_tokens=words))

        def create(**parameters):
            answer = reply(parameters)
            return [answer] if parameters.get("stream") else answer

        def raw_create(**parameters):
            answer = reply(parameters)
            return SimpleNamespace(parse=lambda: answer)

        class Client:
            def __init__(self, api_key=None, **_):
                self.key = api_key
                completions = SimpleNamespace(create=create, with_raw_response=SimpleNamespace(create=raw_create))
                self.chat = SimpleNamespace(completions=completions)
                self.models = SimpleNamespace(list=self.list)

            def list(self):
                if self.key != "key":
                    raise Refused
                return SimpleNamespace(data=[SimpleNamespace(id="model")])

            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False
        module = ModuleType("openai")
        module.OpenAI = Client
        module.AuthenticationError = module.BadRequestError = Refused
        main = runpy.run_path(str(CHART / "files/model-probe.py"))["main"]
        unauthorized = urllib.error.HTTPError("http://model/v1/models", 401, "Unauthorized", {}, None)
        environment = {"MODEL_KEY_0": "key", "MODEL_PROBE_TARGETS": json.dumps(
            [{"name": "model", "baseUrl": "http://model/v1", "contextLimit": context, **target}])}
        with mock.patch.dict("sys.modules", {"openai": module}), mock.patch.dict("os.environ", environment), \
                mock.patch("builtins.print"), mock.patch("urllib.request.urlopen", side_effect=unauthorized), \
                mock.patch.dict(main.__globals__, {"raw_record": lambda _: {}, "external_tls_peer": lambda: {}}):
            main()
        return [request for request in sent if request["messages"][0]["role"] == "system"]

    def test_a_reasoning_model_gets_room_to_reason_before_its_json(self):
        plain, structured, length = self.requests({"reasoning": True})
        self.assertEqual([32, 4096, 1], [request["max_tokens"] for request in (plain, structured, length)])

    def test_other_models_are_asked_exactly_as_before(self):
        plain, structured, length = self.requests({})
        self.assertEqual([32, 128, 1], [request["max_tokens"] for request in (plain, structured, length)])


def resource(docs, kind):
    return next(doc for doc in docs if doc["kind"] == kind)


@contextmanager
def lease_api(root):
    """Filesystem-backed local API process; production code still invokes kubectl normally."""
    binaries, state = root / "bin", root / "leases"
    binaries.mkdir(exist_ok=True)
    state.mkdir(exist_ok=True)
    executable = binaries / "kubectl"
    executable.write_text('''#!/usr/bin/env python3
import json, os, pathlib, sys
state = pathlib.Path(os.environ["ARTIFACT_LOCK_TEST_STATE"])
action = sys.argv[3]
if action == "create":
    record = json.load(sys.stdin)
    with (state / record["metadata"]["name"]).open("x") as output:
        json.dump(record, output)
elif action == "get":
    print(json.loads((state / sys.argv[5]).read_text())["spec"]["holderIdentity"], end="")
elif action == "delete":
    (state / sys.argv[5]).unlink()
else:
    raise SystemExit(2)
''')
    executable.chmod(0o755)
    previous = {name: os.environ.get(name) for name in ("PATH", "ARTIFACT_LOCK_TEST_STATE")}
    os.environ["PATH"] = str(binaries) + os.pathsep + os.environ["PATH"]
    os.environ["ARTIFACT_LOCK_TEST_STATE"] = str(state)
    try:
        yield state
    finally:
        for name, value in previous.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


class ChartTest(unittest.TestCase):
    def test_prepared_model_combines_runtime_arguments_and_verifies_without_credentials(self):
        docs = render(values())
        runtime = resource(docs, "ClusterServingRuntime")["spec"]["containers"][0]
        predictor = resource(docs, "InferenceService")["spec"]["predictor"]
        model = predictor["model"]
        args = runtime["args"] + model["args"]
        self.assertEqual(["--model=/mnt/models/cache/example--model--" + REVISION],
                         [arg for arg in args if arg.startswith("--model=")])
        self.assertEqual(["--served-model-name=fixture-model"], [a for a in args if a.startswith("--served-model-name=")])
        self.assertFalse(any(a.startswith("--model_id") for a in args))
        self.assertNotIn("storageUri", model)
        verifier = predictor["initContainers"][0]
        self.assertEqual("verify-model-artifact", verifier["name"])
        self.assertIn("verify", verifier["args"])
        self.assertTrue(verifier["volumeMounts"][0]["readOnly"])
        self.assertFalse(any("TOKEN" in env["name"] for env in verifier["env"] + model["env"]))
        self.assertTrue(model["volumeMounts"][0]["readOnly"])
        self.assertEqual("fixture-key", next(e for e in model["env"] if e["name"] == "VLLM_API_KEY")["valueFrom"]["secretKeyRef"]["name"])
        self.assertEqual(180, runtime["startupProbe"]["failureThreshold"])
        self.assertIn("limits", runtime["resources"])
        self.assertNotIn("limits", runtime["startupProbe"])

    def test_invalid_artifact_configuration_fails_before_install(self):
        for field, value, expected in [("huggingFaceRevision", "main", "commit SHA"),
                                       ("artifactManifestSha256", "latest", "artifactManifestSha256"),
                                       ("apiKey", {}, "apiKey.secretName"),
                                       ("args", ["--model=remote/repo"], "cannot override"),
                                       ("env", {"HF_HUB_OFFLINE": "0"}, "cannot disable offline"),
                                       ("env", {"HF_TOKEN": "fixture"}, "credential environment")]:
            with self.subTest(field=field, value=value):
                configuration = values()
                configuration["models"][0][field] = value
                self.assertIn(expected, render(configuration, success=False))

    def test_gpu_defaults_per_model_override_and_shared_memory(self):
        configuration = values()
        configuration["gpuScheduling"] = {"nodeSelector": {"gpu-pool": "default"},
                                           "tolerations": [{"key": "nvidia.com/gpu", "operator": "Exists"}]}
        configuration["models"][0].update(gpu=2, nodeSelector={"gpu-pool": "large"}, sharedMemorySize="4Gi")
        predictor = resource(render(configuration), "InferenceService")["spec"]["predictor"]
        self.assertEqual("large", predictor["nodeSelector"]["gpu-pool"])
        self.assertEqual("2", predictor["model"]["resources"]["limits"]["nvidia.com/gpu"])
        self.assertEqual("4Gi", next(v for v in predictor["volumes"] if v["name"] == "shared-memory")["emptyDir"]["sizeLimit"])

    def test_publisher_generated_receipt_is_refused(self):
        configuration = values()
        model = configuration["models"][0]
        model.pop("artifactManifestSha256")
        model["artifactManifestConfigMap"] = "writer-generated"
        self.assertIn("independently supplied", render(configuration, success=False))

    def test_managed_image_probe_override_and_egress(self):
        configuration = values()
        configuration["vllmRuntime"] = {"enabled": False}
        configuration["models"][0].update(gpu=0, vllmImage={"repository": "example/cpu", "digest": "sha256:" + "d" * 64},
                                             startupProbe={"httpGet": {"path": "/health", "port": 8080}, "failureThreshold": 99})
        configuration["networkPolicy"] = {"enabled": True, "ingress": [], "egressEnabled": True, "egress": []}
        docs = render(configuration)
        self.assertFalse(any(doc["kind"] == "ClusterServingRuntime" for doc in docs))
        model = resource(docs, "InferenceService")["spec"]["predictor"]["model"]
        self.assertIn("example/cpu@sha256:", model["image"])
        self.assertEqual(99, model["startupProbe"]["failureThreshold"])
        self.assertEqual(["Ingress", "Egress"], resource(docs, "NetworkPolicy")["spec"]["policyTypes"])

    def test_legacy_huggingface_and_custom_consumers_keep_downloading(self):
        for runtime in ("huggingface", "kserve-custom"):
            configuration = values()
            configuration["modelArtifacts"]["source"] = "download"
            model = configuration["models"][0]
            model["runtime"] = runtime
            model["customImage"] = {"repository": "example/ner", "digest": "sha256:" + "d" * 64}
            predictor = resource(render(configuration), "InferenceService")["spec"]["predictor"]
            self.assertEqual("download-models", predictor["initContainers"][0]["name"])
            if runtime == "huggingface":
                self.assertEqual("--model_id=/mnt/models/cache/example--model--" + REVISION, predictor["model"]["args"][0])
            else:
                self.assertIn("example/ner@sha256:", predictor["containers"][0]["image"])

    def test_preparation_is_independent_and_uses_existing_image_with_scoped_lock_permissions(self):
        configuration = values()
        model = configuration.pop("models")[0]
        configuration["modelArtifacts"]["source"] = "download"
        configuration["modelPreparation"] = {"models": [model], "serviceAccountName": "preparer",
                                             "sourceCachePvcName": "legacy-gcs-cache",
                                             "sourceCacheMountPath": "/mnt/source"}
        configuration["modelDownload"]["image"]["repository"] = "docker.io/forwardmeasure/ml-model-utilities"
        docs = render(configuration)
        self.assertFalse(any(doc["kind"] == "InferenceService" for doc in docs))
        job = resource(docs, "Job")
        self.assertNotIn("helm.sh/hook", job["metadata"].get("annotations", {}))
        # No clock on a download (owner: no limits on valid work); a failed run is retried from
        # the immutable snapshot, as often as the value says.
        self.assertNotIn("activeDeadlineSeconds", job["spec"])
        self.assertEqual(10, job["spec"]["backoffLimit"])
        container = job["spec"]["template"]["spec"]["containers"][0]
        self.assertEqual(IMAGE, container["image"])
        self.assertIn("prepare", container["args"])
        self.assertIn("--source-cache", container["args"])
        mounts = {mount["name"]: mount for mount in container["volumeMounts"]}
        self.assertEqual("/mnt/source", mounts["source-cache"]["mountPath"])
        self.assertTrue(mounts["source-cache"]["readOnly"])
        self.assertEqual(["leases"], resource(docs, "Role")["rules"][0]["resources"])
        self.assertFalse(any("configmaps" in rule["resources"] for rule in resource(docs, "Role")["rules"]))

    def test_preparation_has_no_deadline_and_retries_ten_times_unless_overridden(self):
        # A download of valid weights takes as long as it takes: no clock on valid work. A pod that
        # fails (a dependency down) is retried, ten times unless the operator says otherwise (Codex
        # review, 7 December 2026, row 13).
        configuration = values()
        model = configuration.pop("models")[0]
        configuration["modelArtifacts"]["source"] = "download"
        configuration["modelPreparation"] = {"models": [model], "serviceAccountName": "preparer"}
        job = resource(render(configuration), "Job")
        self.assertNotIn("activeDeadlineSeconds", job["spec"])
        self.assertEqual(10, job["spec"]["backoffLimit"])
        configuration["modelPreparation"]["backoffLimit"] = 3
        self.assertEqual(3, resource(render(configuration), "Job")["spec"]["backoffLimit"])
        # An intentional zero is kept (Codex re-review, 7 December 2026, row 9).
        configuration["modelPreparation"]["backoffLimit"] = 0
        self.assertEqual(0, resource(render(configuration), "Job")["spec"]["backoffLimit"])

    def test_a_retry_count_that_is_not_a_whole_number_fails_the_render(self):
        # A typo became 0 and 1.5 became 1: retries silently changed (Codex re-review, 7 December
        # 2026, row 9). Each is refused, naming the setting.
        configuration = values()
        model = configuration.pop("models")[0]
        configuration["modelArtifacts"]["source"] = "download"
        for limit in ("invalid", 1.5, -1, "", "10"):
            with self.subTest(limit=limit):
                configuration["modelPreparation"] = {"models": [model], "serviceAccountName": "preparer",
                                                     "backoffLimit": limit}
                self.assertIn("modelPreparation.backoffLimit", render(configuration, success=False))


class ArtifactTest(unittest.TestCase):
    def test_manifest_command_reports_content_identity_without_cluster_writes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            trusted = root / "trusted"
            trusted.mkdir()
            source = self.snapshot(trusted / artifacts.identity(REPO, REVISION))
            result = subprocess.run([sys.executable, str(CHART / "files/model-artifacts.py"), "manifest",
                                     "--repo", REPO, "--revision", REVISION, "--cache", str(trusted),
                                     "--tool-image", IMAGE], text=True, capture_output=True)
            self.assertEqual(0, result.returncode, result.stderr)
            pin = json.loads(result.stdout)["manifestSha256"]
            self.assertFalse((source / artifacts.MANIFEST).exists())
            self.assertEqual(pin, artifacts.publish(source, root / "published", REPO, REVISION, IMAGE, pin))

    def test_publication_lock_excludes_a_second_process_and_releases_after_exit(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            worker = root / "worker.py"
            worker.write_text(f'''import importlib.util,sys
spec=importlib.util.spec_from_file_location("artifacts", {str(CHART / 'files/model-artifacts.py')!r})
module=importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
with module.publication_lock("models", "cache", "revision"):
    print("acquired", flush=True)
    sys.stdin.readline()
''')
            with lease_api(root):
                first = subprocess.Popen([sys.executable, str(worker)], stdin=subprocess.PIPE,
                                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                try:
                    self.assertEqual("acquired", first.stdout.readline().strip())
                    second = subprocess.run([sys.executable, str(worker)], input="", text=True,
                                            capture_output=True, timeout=10)
                    self.assertNotEqual(0, second.returncode)
                    self.assertNotIn("acquired", second.stdout)
                    first.communicate("release\n", timeout=10)
                    self.assertEqual(0, first.returncode)
                    retry = subprocess.run([sys.executable, str(worker)], input="", text=True,
                                           capture_output=True, timeout=10)
                    self.assertEqual(0, retry.returncode, retry.stderr)
                    self.assertIn("acquired", retry.stdout)
                finally:
                    if first.poll() is None:
                        first.kill()
                        first.communicate()

    def snapshot(self, root):
        root.mkdir()
        (root / "config.json").write_text(json.dumps({"architectures": ["Fixture"]}))
        (root / "tokenizer_config.json").write_text(json.dumps({"chat_template": "fixture"}))
        (root / "tokenizer.json").write_text(json.dumps({"fixture": True}))
        (root / "model.safetensors").write_bytes(b"fixture weights")
        (root / "README.md").write_text("fixture model\n")
        (root / ".gitattributes").write_text("*.safetensors filter=lfs diff=lfs merge=lfs -text\n")
        return root

    def test_manifest_identity_is_content_only_and_completion_records_the_image(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = self.snapshot(root / "source")
            first_cache, second_cache = root / "first", root / "second"
            first_cache.mkdir()
            second_cache.mkdir()
            other_image = "docker.io/forwardmeasure/ml-model-utilities@sha256:" + "d" * 64
            first = artifacts.publish(source, first_cache, REPO, REVISION, IMAGE)
            second = artifacts.publish(source, second_cache, REPO, REVISION, other_image)
            self.assertEqual(first, second)
            first_target = first_cache / artifacts.identity(REPO, REVISION)
            second_target = second_cache / artifacts.identity(REPO, REVISION)
            self.assertEqual((first_target / artifacts.MANIFEST).read_bytes(),
                             (second_target / artifacts.MANIFEST).read_bytes())
            self.assertNotIn("preparationImage", json.loads((first_target / artifacts.MANIFEST).read_text()))
            self.assertEqual(IMAGE, json.loads((first_target / artifacts.COMPLETE).read_text())["preparationImage"])
            self.assertEqual(other_image, json.loads((second_target / artifacts.COMPLETE).read_text())["preparationImage"])

    def test_version_one_manifest_is_refused(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = self.snapshot(root / "source")
            cache = root / "cache"
            cache.mkdir()
            expected = artifacts.publish(source, cache, REPO, REVISION, IMAGE)
            target = cache / artifacts.identity(REPO, REVISION)
            manifest = json.loads((target / artifacts.MANIFEST).read_text())
            manifest["formatVersion"] = 1
            data = artifacts.manifest_bytes(manifest)
            (target / artifacts.MANIFEST).write_bytes(data)
            legacy_pin = hashlib.sha256(data).hexdigest()
            completion = json.loads((target / artifacts.COMPLETE).read_text())
            completion["manifestSha256"] = legacy_pin
            (target / artifacts.COMPLETE).write_text(json.dumps(completion, sort_keys=True) + "\n")
            with self.assertRaisesRegex(ValueError, "Unsupported artifact format"):
                artifacts.verify(target, REPO, REVISION, legacy_pin)

    def test_interrupted_copy_is_replaced_before_a_revision_can_serve(self):
        import shutil
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = self.snapshot(root / "source")
            cache = root / "cache"
            pin = hashlib.sha256(artifacts.manifest_bytes(artifacts.manifest_document(source, REPO, REVISION))).hexdigest()
            copy = shutil.copyfile
            def interrupted(source_file, destination):
                if source_file.name == "model.safetensors":
                    destination.write_bytes(b"partial")
                    raise OSError("publisher stopped")
                return copy(source_file, destination)
            with patch.object(shutil, "copyfile", side_effect=interrupted), self.assertRaisesRegex(OSError, "publisher stopped"):
                artifacts.publish(source, cache, REPO, REVISION, IMAGE, pin)
            target = cache / artifacts.identity(REPO, REVISION)
            self.assertFalse((target / artifacts.COMPLETE).exists())
            self.assertFalse((target / "model.safetensors").exists())
            self.assertEqual(pin, artifacts.publish(source, cache, REPO, REVISION, IMAGE, pin))
            self.assertEqual(b"fixture weights", (target / "model.safetensors").read_bytes())

    def test_completed_publication_is_immutable_and_pinned(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = self.snapshot(root / "source")
            cache = root / "cache"
            cache.mkdir()
            expected = artifacts.publish(source, cache, REPO, REVISION, IMAGE)
            target = cache / artifacts.identity(REPO, REVISION)
            artifacts.verify(target, REPO, REVISION, expected)
            self.assertEqual(expected, artifacts.publish(source, cache, REPO, REVISION, IMAGE))
            (source / "model.safetensors").write_bytes(b"different weights")
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                artifacts.publish(source, cache, REPO, REVISION, IMAGE)

    def test_missing_independent_pin_is_rejected_before_publication(self):
        with tempfile.TemporaryDirectory() as temporary:
            cache = Path(temporary) / "cache"
            args = SimpleNamespace(expected="", cache=cache)
            with self.assertRaisesRegex(ValueError, "Independent expected manifest"):
                artifacts.prepare(args)
            self.assertFalse(cache.exists())

    def test_completed_snapshot_rerun_uses_the_independent_pin(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = self.snapshot(root / "source")
            cache = root / "cache"
            cache.mkdir()
            expected = artifacts.publish(source, cache, REPO, REVISION, IMAGE)
            args = SimpleNamespace(repo=REPO, revision=REVISION, cache=cache, namespace="models", lock_scope="cache", expected=expected)
            with lease_api(root):
                self.assertEqual(expected, artifacts.prepare(args))

    def test_corruption_missing_files_and_unfinished_publication_cannot_serve(self):
        for damage in ("change", "remove", "unfinished", "extra"):
            with self.subTest(damage=damage), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                source = self.snapshot(root / "source")
                cache = root / "cache"
                cache.mkdir()
                expected = artifacts.publish(source, cache, REPO, REVISION, IMAGE)
                target = cache / artifacts.identity(REPO, REVISION)
                if damage == "change": (target / "model.safetensors").write_bytes(b"bad")
                elif damage == "remove": (target / "tokenizer.json").unlink()
                elif damage == "unfinished": (target / artifacts.COMPLETE).unlink()
                else: (target / "unexpected.py").write_text("unexpected")
                with self.assertRaises(ValueError):
                    artifacts.verify(target, REPO, REVISION, expected)

    def test_shard_inventory_and_unsafe_paths(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = self.snapshot(Path(temporary) / "source")
            (root / "model.safetensors.index.json").write_text(json.dumps({"weight_map": {"layer": "missing.safetensors"}}))
            with self.assertRaisesRegex(ValueError, "Missing weight shard"):
                artifacts.validate_snapshot(root)
            for name in ("../escape", "/absolute", "x/../../escape", "x\\escape"):
                with self.assertRaises(ValueError): artifacts.safe_path(root, name)
            (root / "link").symlink_to(root.parent)
            with self.assertRaisesRegex(ValueError, "symbolic link"):
                artifacts.inventory(root)

    def test_existing_downloader_is_called_on_private_storage_before_publication(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = self.snapshot(root / "fixture")
            downloader = root / "existing-downloader"
            downloader.write_text("#!/usr/bin/env python3\nimport pathlib,shutil,sys\n"
                                  "target=pathlib.Path(sys.argv[2])/(sys.argv[1].replace('/', '--')+'--'+sys.argv[5])\n"
                                  f"shutil.copytree({str(source)!r},target)\n")
            downloader.chmod(0o700)
            args = SimpleNamespace(repo=REPO, revision=REVISION, cache=root / "cache", namespace="fixtures",
                                   lock_scope="fixture-pvc", staging=root / "staging", downloader=str(downloader),
                                   tool_image=IMAGE, expected=artifacts.publish(source, root / "trusted", REPO, REVISION, IMAGE), expected_file=None)
            with lease_api(root):
                expected = artifacts.prepare(args)
                args.expected = expected
                self.assertEqual(expected, artifacts.prepare(args))
            artifacts.verify(args.cache / artifacts.identity(REPO, REVISION), REPO, REVISION, expected)
            self.assertEqual([], list(args.staging.iterdir()), "Private staging should be removed after preparation")

    def test_export_import_preserves_the_manifest_pin(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = self.snapshot(root / "fixture")
            cache = root / "cache"
            cache.mkdir()
            expected = artifacts.publish(source, cache, REPO, REVISION, IMAGE)
            args = SimpleNamespace(repo=REPO, revision=REVISION, cache=cache, expected=expected, bundle=root / "model.tar")
            self.assertEqual(64, len(artifacts.export_bundle(args)))
            args.cache = root / "imported"
            args.staging = root / "staging"
            args.namespace, args.lock_scope = "fixtures", "another-pvc"
            with lease_api(root):
                self.assertEqual(expected, artifacts.import_bundle(args))
            artifacts.verify(args.cache / artifacts.identity(REPO, REVISION), REPO, REVISION, expected)

    def test_existing_lock_failure_is_not_ignored(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with lease_api(root):
                with artifacts.publication_lock("fixtures", "pvc", "model"):
                    with self.assertRaises(RuntimeError):
                        with artifacts.publication_lock("fixtures", "pvc", "model"):
                            self.fail("A contending publisher entered the critical section")

    def test_existing_weights_are_reused_only_against_authoritative_revision_hashes(self):
        with tempfile.TemporaryDirectory() as temporary:
            source = self.snapshot(Path(temporary) / "source")
            entries = []
            for name, description in artifacts.inventory(source).items():
                data = (source / name).read_bytes()
                entries.append(SimpleNamespace(rfilename=name, size=len(data),
                    lfs=SimpleNamespace(sha256=description["sha256"]) if name.endswith(".safetensors") else None,
                    blob_id=hashlib.sha1(("blob " + str(len(data)) + "\0").encode() + data).hexdigest()))
            metadata = SimpleNamespace(sha=REVISION, siblings=entries)
            (source / ".huggingface-revision").write_text(REVISION)
            (source / ".legacy-model.manifest").write_text("legacy bookkeeping")
            self.assertTrue(artifacts.verify_cached_snapshot(source, REPO, REVISION, lambda: metadata))
            document = artifacts.manifest_document(source, REPO, REVISION)
            expected = hashlib.sha256(artifacts.manifest_bytes(document)).hexdigest()
            source_cache = source.parent
            source.rename(source_cache / artifacts.identity(REPO, REVISION))
            serving_cache = source_cache / "serving"
            serving_cache.mkdir()
            self.assertEqual(expected, artifacts.copy_verified_cache(
                source_cache, serving_cache, REPO, REVISION, IMAGE, expected, lambda: metadata))
            artifacts.verify(serving_cache / artifacts.identity(REPO, REVISION),
                             REPO, REVISION, expected)
            source = source_cache / artifacts.identity(REPO, REVISION)
            (source / "model.safetensors").write_bytes(b"damaged weights")
            with self.assertRaisesRegex(ValueError, "differs from Hub"):
                artifacts.verify_cached_snapshot(source, REPO, REVISION, lambda: metadata)


if __name__ == "__main__":
    unittest.main()
