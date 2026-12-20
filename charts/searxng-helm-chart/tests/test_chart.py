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

"""Deployment invariants for the private SearXNG adapter. No external searches."""

from pathlib import Path
import subprocess
import unittest

import yaml

CHART = Path(__file__).resolve().parents[1] / "helm-chart-sources"
ENABLED = {
    "enabled": True,
    "existingSecret": "search-keys",
    "engine": "brave",
    "proxy": {"namespace": "gateways", "service": "research", "podName": "research-egress"},
}


def render(*, upgrade=False, **values):
    return subprocess.run(
        ["helm", "template", "research-search-test", str(CHART), "-f", "-", *(["--is-upgrade"] if upgrade else [])],
        input=yaml.safe_dump(values),
        text=True,
        capture_output=True,
        timeout=20,
    )


class ResearchChartTest(unittest.TestCase):
    def test_no_recipient_by_default(self):
        result = render()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "")

    def test_invalid_egress_or_missing_secret_refused(self):
        for changes in (
            {"engine": ""},
            {"engine": "unknown"},
            {"enabled": "false"},
            {"replicas": 0},
            {"image": {"digest": "latest"}},
            {"image": {"digest": ""}},
            {"proxy": {**ENABLED["proxy"], "port": 3.14}},
            {"engine": "wikipedia"},
            {"engine": "brave,duckduckgo"},
            {"proxy": {"namespace": "bad.namespace"}},
            {"proxy": {**ENABLED["proxy"], "port": 0}},
            {"existingSecret": ""},
        ):
            with self.subTest(changes=changes):
                self.assertNotEqual(render(**(ENABLED | changes)).returncode, 0)

    def test_one_upstream_one_private_service(self):
        for engine in ["brave", "duckduckgo", "bing news", "google news", "wikipedia"]:
            with self.subTest(engine=engine):
                result = render(**(ENABLED | {"engine": engine, "contactUrl": "mailto:operator@example.org"}))
                self.assertEqual(result.returncode, 0, result.stderr)
                resources = list(yaml.safe_load_all(result.stdout))
                items = {item["kind"]: item for item in resources}
                self.assertEqual(len(resources), 4)
                for resource in resources:
                    labels = resource["metadata"]["labels"]
                    self.assertEqual(labels["app.kubernetes.io/name"], "searxng")
                    self.assertEqual(labels["app.kubernetes.io/instance"], "research-search-test")
                self.assertEqual(items["Service"]["spec"]["type"], "ClusterIP")
                pod = items["Deployment"]["spec"]["template"]
                spec = pod["spec"]
                self.assertFalse(spec["automountServiceAccountToken"])
                self.assertTrue(spec["securityContext"]["runAsNonRoot"])
                container = spec["containers"][0]
                self.assertEqual(container["readinessProbe"]["exec"]["command"][-1], engine)
                self.assertRegex(container["image"], r"@sha256:[a-f0-9]{64}$")
                env = {item["name"]: item for item in container["env"]}
                self.assertEqual(env["SEARXNG_SECRET"]["valueFrom"]["secretKeyRef"],
                                 {"name": "search-keys", "key": "secret-key"})
                config = yaml.safe_load(items["ConfigMap"]["data"]["settings.yml"])
                self.assertEqual(config["use_default_settings"]["engines"]["keep_only"], [engine])
                self.assertEqual("contact_url" in config["general"], engine == "wikipedia")
                self.assertEqual(config["engines"], [{"name": engine, "disabled": False}])
                self.assertEqual(config["outgoing"]["proxies"], {"all://": ["http://research.gateways.svc:3128"]})
                self.assertEqual(config["search"]["formats"], ["json"])
                policy = items["NetworkPolicy"]["spec"]
                self.assertEqual(policy["podSelector"]["matchLabels"], pod["metadata"]["labels"])
                self.assertEqual(items["Service"]["spec"]["selector"], pod["metadata"]["labels"])
                self.assertEqual(policy["ingress"], [{
                    "from": [{"podSelector": {"matchLabels": {"app.kubernetes.io/name": "entity-research"}}}],
                    "ports": [{"port": 8080, "protocol": "TCP"}],
                }])
                gateway, dns = policy["egress"]
                self.assertEqual(gateway["ports"], [{"port": 3128, "protocol": "TCP"}])
                self.assertEqual(gateway["to"], [{
                    "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "gateways"}},
                    "podSelector": {"matchLabels": {"app.kubernetes.io/name": "research-egress"}},
                }])
                self.assertEqual({port["port"] for port in dns["ports"]}, {53})
                self.assertEqual(dns["to"][0]["podSelector"]["matchLabels"]["k8s-app"], "kube-dns")


    def test_config_change_rolls_pods_without_changing_selectors(self):
        def deployment(settings):
            rendered = render(**settings)
            self.assertEqual(rendered.returncode, 0, rendered.stderr)
            return next(obj["spec"] for obj in yaml.safe_load_all(rendered.stdout)
                        if obj["kind"] == "Deployment")

        first = deployment(ENABLED)
        second = deployment(ENABLED | {"engine": "duckduckgo"})
        self.assertEqual(first["selector"], second["selector"])
        self.assertEqual(first["selector"]["matchLabels"], first["template"]["metadata"]["labels"])
        self.assertNotEqual(first["template"]["metadata"]["annotations"]["checksum/config"],
                            second["template"]["metadata"]["annotations"]["checksum/config"])


    def test_managed_provider_and_eso_use_only_this_release(self):
        for engine, domain in (("brave", "search.brave.com"), ("duckduckgo", "html.duckduckgo.com")):
            with self.subTest(engine=engine):
                response = render(enabled=True, engine=engine, generateSecret=True,
                                  dnsIPv4=["169.254.20.10"], proxy={"managed": True})
                self.assertEqual(0, response.returncode, response.stderr)
                resources = {(r["kind"], r["metadata"]["name"]): r for r in yaml.safe_load_all(response.stdout)}
                self.assertEqual(10, len(resources))
                name = "research-search-test"
                proxy = name + "-proxy"
                eso = resources["ExternalSecret", name]["spec"]
                self.assertEqual("CreatedOnce", eso["refreshPolicy"])
                self.assertEqual(name, eso["dataFrom"][0]["sourceRef"]["generatorRef"]["name"])
                self.assertEqual({"secret-key": "{{ .password }}"}, eso["target"]["template"]["data"])
                self.assertEqual(64, resources["Password", name]["spec"]["length"])
                app = resources["Deployment", name]["spec"]["template"]
                relay = resources["Deployment", proxy]["spec"]["template"]
                self.assertEqual(name, app["spec"]["containers"][0]["env"][0]["valueFrom"]["secretKeyRef"]["name"])
                self.assertEqual("ClusterIP", resources["Service", proxy]["spec"]["type"])
                self.assertEqual(13, relay["spec"]["securityContext"]["runAsUser"])
                self.assertRegex(relay["spec"]["containers"][0]["image"], r"@sha256:[a-f0-9]{64}$")
                app_policy = resources["NetworkPolicy", name]["spec"]
                proxy_policy = resources["NetworkPolicy", proxy]["spec"]
                self.assertEqual([{"podSelector": {"matchLabels": relay["metadata"]["labels"]}}],
                                 app_policy["egress"][0]["to"])
                self.assertEqual([{"podSelector": {"matchLabels": app["metadata"]["labels"]}}],
                                 proxy_policy["ingress"][0]["from"])
                self.assertEqual([{"port": 443, "protocol": "TCP"}], proxy_policy["egress"][0]["ports"])
                for policy in (app_policy, proxy_policy):
                    self.assertIn({"ipBlock": {"cidr": "169.254.20.10/32"}}, policy["egress"][1]["to"])
                config = yaml.safe_load(resources["ConfigMap", name]["data"]["settings.yml"])
                self.assertEqual({"all://": [f"http://{proxy}:3128"]}, config["outgoing"]["proxies"])
                squid = resources["ConfigMap", proxy]["data"]["squid.conf"]
                self.assertIn(f"acl approved dstdomain -n {domain}\n", squid)
                self.assertIn("http_access allow CONNECT tls_port approved\nhttp_access deny all", squid)

    def bundle(self, *, brave=True, duckduckgo=True, upgrade=False):
        rendered = render(upgrade=upgrade, enabled=True, generateSecret=True, proxy={"managed": True},
                          providers={"brave": {"enabled": brave}, "duckduckgo": {"enabled": duckduckgo}})
        self.assertEqual(0, rendered.returncode, rendered.stderr)
        docs = [doc for doc in yaml.safe_load_all(rendered.stdout) if doc]
        items = {(obj["kind"], obj["metadata"]["name"]): obj for obj in docs}
        self.assertEqual(len(docs), len(items), "duplicate Kubernetes object")
        return items

    def test_search_endpoint_accepts_both_providers(self):
        items = self.bundle()
        self.assertEqual(10, len(items))
        name = "research-search-test"
        proxy = name + "-proxy"
        self.assertEqual([name], [n for (k, n) in items if k == "Service" and
                                  items[k, n]["spec"]["ports"][0]["port"] == 8080])
        for resource in (name, proxy):
            selector = items["Service", resource]["spec"]["selector"]
            self.assertEqual(selector, items["NetworkPolicy", resource]["spec"]["podSelector"]["matchLabels"])
            self.assertEqual(selector, items["Deployment", resource]["spec"]["selector"]["matchLabels"])
            matches = [n for (k, n), obj in items.items() if k == "Deployment"
                       and selector.items() <= obj["spec"]["template"]["metadata"]["labels"].items()]
            self.assertEqual([resource], matches)
            # A rolling upgrade must never send traffic to the old single-engine pods.
            self.assertEqual("metasearch", selector["app.kubernetes.io/component"])
        allowed = items["NetworkPolicy", name]["spec"]["egress"][0]["to"]
        self.assertEqual([{"podSelector": {"matchLabels": items["Service", proxy]["spec"]["selector"]}}], allowed)
        callers = items["NetworkPolicy", proxy]["spec"]["ingress"][0]["from"]
        self.assertEqual([{"podSelector": {"matchLabels": items["Service", name]["spec"]["selector"]}}], callers)
        config = yaml.safe_load(items["ConfigMap", name]["data"]["settings.yml"])
        engines = ["brave", "duckduckgo"]
        self.assertEqual(engines, config["use_default_settings"]["engines"]["keep_only"])
        self.assertEqual([{"name": e, "disabled": True} for e in engines], config["engines"])
        self.assertEqual({"all://": [f"http://{proxy}:3128"]}, config["outgoing"]["proxies"])
        squid = items["ConfigMap", proxy]["data"]["squid.conf"]
        self.assertIn("acl approved dstdomain -n search.brave.com html.duckduckgo.com\n", squid)
        app = items["Deployment", name]["spec"]["template"]["spec"]
        self.assertEqual(engines, app["containers"][0]["readinessProbe"]["exec"]["command"][-2:])
        self.assertEqual(name, app["containers"][0]["env"][0]["valueFrom"]["secretKeyRef"]["name"])
        self.assertEqual(name, app["volumes"][0]["configMap"]["name"])
        self.assertEqual(name, items["ExternalSecret", name]["spec"]["target"]["name"])

    def test_withdrawal_preserves_endpoint_and_revokes_outbound_destination(self):
        original = self.bundle()
        name = "research-search-test"
        for disabled, domain in (("brave", "search.brave.com"), ("duckduckgo", "html.duckduckgo.com")):
            remaining = self.bundle(upgrade=True, **{disabled: False})
            self.assertEqual(original.keys(), remaining.keys())
            for resource in (name, name + "-proxy"):
                self.assertEqual(original["Service", resource], remaining["Service", resource])
                self.assertNotEqual(original["Deployment", resource]["spec"]["template"]["metadata"]["annotations"],
                                    remaining["Deployment", resource]["spec"]["template"]["metadata"]["annotations"])
            self.assertNotIn(domain, remaining["ConfigMap", name + "-proxy"]["data"]["squid.conf"])
            self.assertNotIn(disabled, remaining["ConfigMap", name]["data"]["settings.yml"])
        self.assertEqual({}, self.bundle(upgrade=True, brave=False, duckduckgo=False))

    def test_invalid_provider_keys_and_ambiguous_inputs_are_rejected(self):
        one = {"brave": {"enabled": True}}
        for changes in ({"providers": {"other": {"enabled": True}}},
                        {"providers": {"brave": {"enabled": "false"}}},
                        {"providers": {"brave": {"enabled": True, "engine": "duckduckgo"}}},
                        {"engine": "brave"}, {"providers": {"brave": {"enabled": True, "existingSecret": "individual"}}}):
            values = {"enabled": True, "generateSecret": True, "providers": one, "proxy": {"managed": True}}
            with self.subTest(changes=changes):
                self.assertNotEqual(0, render(**(values | changes)).returncode)

    def test_refuse_ambiguous_managed_routes(self):
        for changes in ({"engine": "bing news"}, {"existingSecret": "another"},
                        {"proxy": {"managed": True, "service": "other"}},
                        {"proxy": {"managed": True, "port": 80}}):
            values = {"enabled": True, "engine": "brave", "generateSecret": True, "proxy": {"managed": True}}
            with self.subTest(changes=changes):
                self.assertNotEqual(0, render(**(values | changes)).returncode)


if __name__ == "__main__":
    unittest.main()
