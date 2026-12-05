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

"""Render dynamic and static model-cache storage without a cluster."""

from pathlib import Path
import subprocess
import unittest

import yaml


CHART = Path(__file__).resolve().parents[1] / "helm-chart-sources"


def render(*settings):
    command = ["helm", "template", "fixture", str(CHART), "-n", "kserve-serving"]
    for setting in settings:
        command += ["--set", setting]
    result = subprocess.run(command, text=True, capture_output=True)
    if result.returncode:
        raise AssertionError(result.stderr)
    return [document for document in yaml.safe_load_all(result.stdout) if document]


class ModelCacheChartTest(unittest.TestCase):
    def test_storage_class_can_dynamically_provision_filestore_claim(self):
        documents = render(
            "size=100Gi", "storageClass.create=true",
            "storageClass.name=language-model-filestore-rwx",
            "storageClass.provisioner=filestore.csi.storage.gke.io",
            "persistentVolume.create=false", "persistentVolumeClaim.create=true",
            "persistentVolumeClaim.name=language-model-cache-pvc",
            "persistentVolumeClaim.accessMode=ReadWriteMany")
        claim = next(document for document in documents if document["kind"] == "PersistentVolumeClaim")
        self.assertNotIn("volumeName", claim["spec"])
        self.assertEqual("language-model-filestore-rwx", claim["spec"]["storageClassName"])

    def test_static_claim_still_binds_the_explicit_volume(self):
        documents = render(
            "size=100Gi", "storageClass.create=false", "storageClass.name=static-cache",
            "persistentVolume.create=true", "persistentVolume.name=explicit-cache-pv",
            "persistentVolume.csi.driver=example.csi", "persistentVolume.csi.volumeHandle=fixture",
            "persistentVolumeClaim.create=true", "persistentVolumeClaim.name=cache-pvc")
        claim = next(document for document in documents if document["kind"] == "PersistentVolumeClaim")
        self.assertEqual("explicit-cache-pv", claim["spec"]["volumeName"])


if __name__ == "__main__":
    unittest.main()
