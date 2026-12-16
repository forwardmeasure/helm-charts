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

"""Exercise release dry-run status and file preservation with the real chart and Helm."""

import hashlib
import os
from pathlib import Path
import shutil
import tempfile
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]


class PublishChartsTest(unittest.TestCase):
    def snapshot(self):
        index = Path(subprocess.check_output(
            ["git", "rev-parse", "--git-path", "index"], cwd=ROOT, text=True).strip())
        if not index.is_absolute():
            index = ROOT / index
        paths = [index, ROOT / ".git/config", ROOT / "index.yaml",
                 ROOT / "charts/docling-serve-helm-chart/helm-chart-sources/Chart.yaml",
                 ROOT / "charts/docling-serve-helm-chart/helm-chart-sources/values.yaml"]
        return {str(path): path.read_bytes() if path.is_file() else None for path in paths}

    def test_successful_dry_run_returns_zero_without_editing_or_staging(self):
        before = self.snapshot()
        result = subprocess.run(
            [str(ROOT / "publish_charts.sh"), "--chart-name",
             "docling-serve-helm-chart", "--dry-run"],
            cwd=ROOT, capture_output=True, text=True, timeout=60)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("Dry run complete", result.stdout)
        self.assertIn("Would bump Chart.yaml", result.stdout)
        self.assertIn("Would package chart", result.stdout)
        self.assertEqual(before, self.snapshot())

    def test_failed_dry_run_keeps_its_failure_status_and_files(self):
        before = self.snapshot()
        result = subprocess.run(
            [str(ROOT / "publish_charts.sh"), "--chart-name",
             "nonexistent-chart-regression-fixture", "--dry-run"],
            cwd=ROOT, capture_output=True, text=True, timeout=60)
        self.assertNotEqual(0, result.returncode)
        self.assertIn("Chart source directory not found", result.stdout)
        self.assertEqual(before, self.snapshot())

    def staged_in_dry_run(self, chart):
        result = subprocess.run([str(ROOT / "publish_charts.sh"), "--chart-name", chart, "--dry-run"],
                                cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        listed = result.stdout.split("Only files pertaining to the named charts would be staged:", 1)[1]
        return [line.strip()[2:] for line in listed.splitlines() if line.strip().startswith("- ")]

    def test_a_release_carries_the_charts_own_tests_and_images(self):
        before = self.snapshot()
        staged = self.staged_in_dry_run("geocoding-helm-chart")
        self.assertIn("charts/geocoding-helm-chart/tests", staged)
        self.assertIn("charts/geocoding-helm-chart/images", staged)
        self.assertFalse([path for path in staged if path.startswith("tests/") and "moved into" not in path], staged)
        self.assertEqual(before, self.snapshot())

class PublisherRecoveryTest(unittest.TestCase):
    def setUp(self):
        self.outside = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = self.outside / "charts-repo"
        self.remote = self.outside / "remote.git"
        self.repo.mkdir()
        self.run_at(self.outside, "git", "init", "--bare", str(self.remote))
        self.git("init", "-b", "develop")
        self.git("config", "user.name", "Publisher test")
        self.git("config", "user.email", "pn@forwardmeasure.com")
        self.git("config", "commit.gpgsign", "false")
        shutil.copy2(ROOT / "publish_charts.sh", self.repo / "publish_charts.sh")
        shutil.copy2(ROOT / "build_chart_images.sh", self.repo / "build_chart_images.sh")
        for name, version in [("cache", "0.1.8"), ("serving", "0.1.26")]:
            source = self.repo / "charts" / name / "helm-chart-sources"
            (source / "templates").mkdir(parents=True)
            (source / "templates/configmap.yaml").write_text("apiVersion: v1\nkind: ConfigMap\nmetadata: {name: fixture}\n")
            (source / "Chart.yaml").write_text(
                f'apiVersion: v2\nname: {name}\nversion: "{version}"\nappVersion: "1.0.0"\n')
            (source / "values.yaml").write_text("{}\n")
        (self.repo / "index.yaml").write_text("apiVersion: v1\nentries: {}\n")
        self.git("add", ".")
        self.git("commit", "-m", "Fixture")
        self.git("remote", "add", "origin", str(self.remote))
        self.git("push", "origin", "develop")

    def run_at(self, directory, *command, check=True):
        result = subprocess.run(command, cwd=directory, capture_output=True, text=True, timeout=60)
        if check:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def git(self, *arguments):
        return self.run_at(self.repo, "git", *arguments)

    def publish(self, check=True):
        return self.run_at(self.outside, str(self.repo / "publish_charts.sh"), "--no-branch",
                           "--no-push", "--no-tag", "--chart-name", "cache", "--chart-name",
                           "serving", check=check)

    def declare_image(self, declaration):
        images = self.repo / "charts" / "cache" / "images"
        images.mkdir()
        (images / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
        (images / "images.yaml").write_text(declaration, encoding="utf-8")

    def test_cached_image_with_no_push_leaves_the_platform_alone(self):
        self.declare_image("images:\n  - repository: docker.io/forwardmeasure/fixture\n"
                           "    dockerfile: images/Dockerfile\n    context: images\n"
                           "    inputs: [images/Dockerfile]\n    version: {value: next}\n"
                           "    platformInventory: {file: pins.yaml, entry: fixture}\n")
        pins = self.outside / "pins.yaml"
        original = "imageVersions:\n  fixture:\n    tag: previous\n"
        pins.write_text(original)
        dockerfile_hash = hashlib.sha256(b"FROM scratch\n").hexdigest()
        inputs = f"base \nversion next\nprepare \n{dockerfile_hash}  images/Dockerfile\n"
        fingerprint = hashlib.sha256(inputs.encode()).hexdigest()
        docker = self.outside / "docker"
        docker.write_text(
            "#!/bin/sh\n"
            'case "$*" in\n'
            '  *inspect*Image*) echo \'{"config":{"Labels":{"com.forwardmeasure.image.inputs":"'
            + fingerprint + '"}}}\' ;;\n'
            '  *inspect*Manifest*) echo \'{"digest":"sha256:' + "a" * 64 + '"}\' ;;\n'
            '  *) exit 1 ;;\nesac\n')
        docker.chmod(0o755)
        result = self.run_at(self.outside, "env", f"PATH={self.outside}:{os.environ['PATH']}",
                             f"FORWARDMEASURE_PLATFORM_DIR={self.outside}",
                             str(self.repo / "build_chart_images.sh"), "cache", "--no-push", check=False)
        self.assertIn("unchanged:", result.stdout)
        self.assertEqual(original, pins.read_text())
        self.assertEqual(0, result.returncode, result.stderr)

    def test_a_chart_without_an_image_declaration_builds_nothing(self):
        result = self.run_at(self.outside, str(self.repo / "build_chart_images.sh"), "cache")
        self.assertIn("Owns no images", result.stdout)

    def test_an_image_whose_version_is_missing_stops_the_release_before_the_chart_changes(self):
        self.declare_image("images:\n  - repository: docker.io/forwardmeasure/fixture\n"
                           "    dockerfile: images/Dockerfile\n    context: images\n"
                           "    version: {file: helm-chart-sources/values.yaml, path: .absentVersion}\n")
        result = self.run_at(self.outside, str(self.repo / "publish_charts.sh"), "--no-branch", "--no-push",
                             "--no-tag", "--chart-name", "cache", check=False)
        self.assertNotEqual(0, result.returncode)
        self.assertIn("No version at .absentVersion", result.stdout + result.stderr)
        self.assertIn('version: "0.1.8"', (self.repo / "charts/cache/helm-chart-sources/Chart.yaml").read_text())

    def test_a_checkout_behind_the_base_branch_is_refused_before_any_chart_changes(self):
        other = self.outside / "other"
        self.run_at(self.outside, "git", "clone", "--quiet", "--branch", "develop", str(self.remote), str(other))
        for setting in (("user.name", "Fixture"), ("user.email", "fixture@example.invalid"), ("commit.gpgsign", "false")):
            self.run_at(other, "git", "config", *setting)
        (other / "released-elsewhere").write_text("x\n")
        self.run_at(other, "git", "add", ".")
        self.run_at(other, "git", "commit", "--quiet", "-m", "Released elsewhere")
        self.run_at(other, "git", "push", "--quiet", "origin", "develop")
        result = self.publish(check=False)
        self.assertNotEqual(0, result.returncode)
        self.assertIn("missing 1 commit(s)", result.stdout + result.stderr)
        self.assertEqual("", self.git("status", "--porcelain").stdout)

    def test_a_version_whose_tag_exists_is_refused_before_the_chart_changes(self):
        self.git("tag", "cache-v0.1.9")
        result = self.publish(check=False)
        self.assertNotEqual(0, result.returncode)
        self.assertIn("Version 0.1.9 is already released", result.stdout + result.stderr)
        self.assertEqual("", self.git("status", "--porcelain").stdout)

    def test_a_chart_without_tests_stages_none(self):
        result = self.run_at(self.outside, str(self.repo / "publish_charts.sh"),
                             "--chart-name", "cache", "--dry-run")
        self.assertIn("charts/cache/helm-chart-sources", result.stdout)
        self.assertNotIn("charts/cache/tests", result.stdout)

    def test_absolute_invocation_resumes_partial_package_and_indexes_both_charts(self):
        cache = self.repo / "charts/cache"
        chart = cache / "helm-chart-sources/Chart.yaml"
        chart.write_text(chart.read_text().replace("0.1.8", "0.1.9"))
        self.run_at(self.repo, "helm", "package", str(chart.parent), "--destination", str(cache))
        self.publish()
        index = (self.repo / "index.yaml").read_text()
        for name, version in [("cache", "0.1.9"), ("serving", "0.1.27")]:
            self.assertIn(f"{name}-{version}.tgz", index)
            self.assertTrue((self.repo / f"charts/{name}/{name}-{version}.tgz").is_file())
        self.assertFalse((cache / "cache-0.1.10.tgz").exists())

    def test_failed_index_fetch_leaves_versions_and_packages_untouched(self):
        self.git("remote", "set-url", "origin", str(self.outside / "missing.git"))
        self.assertNotEqual(0, self.publish(check=False).returncode)
        self.assertEqual("", self.git("status", "--porcelain").stdout)


if __name__ == "__main__":
    unittest.main()
