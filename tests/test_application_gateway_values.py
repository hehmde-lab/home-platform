import copy
import importlib.util
import pathlib
import subprocess
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("gateway_values", ROOT / "scripts/application-gateway-values.py")
gateway = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gateway)


class GatewayValuesTest(unittest.TestCase):
    def setUp(self):
        self.values = {
            "nameOverride": "example",
            "infrastructure": {"namespace": "example", "credentialsSecretName": "example-secret", "provisionerServiceAccountName": "example-provisioner"},
            "components": {"frontend": {"service": {"port": 80, "targetPort": 8080}}, "backend": {"service": {"port": 81, "targetPort": 8080}}},
            "configMaps": {"contract": {"mediaPath": "/media", "endpoint": "http://silo.platform.svc.cluster.local:9000"}},
            "gateway": {"routes": {"ui": {"component": "frontend", "path": "/example"}, "api": {"component": "backend", "path": "/example/api"}}, "media": {"configMap": "contract", "prefixKey": "mediaPath", "endpointKey": "endpoint"}},
            "imagePullSecrets": [{"name": "application-only"}],
            "registryPullSecret": {"enabled": True},
        }

    def test_scoped_values_and_blueprint(self):
        result = gateway.transform(self.values, "https://gateway.example.com", "release")
        self.assertEqual(set(result), {"identity", "authorization"})
        auth = result["authorization"]
        self.assertEqual((auth["frontendService"], auth["backendService"]), ("release-frontend", "release-backend"))
        self.assertEqual((auth["frontendPort"], auth["backendPort"]), (80, 81))
        self.assertEqual(auth["signedMedia"], {"enabled": True, "path": "/media", "serviceName": "silo", "servicePort": 9000})
        self.assertNotIn("enabled", auth)
        identity = result["identity"]["authentik"]
        self.assertNotIn("enabled", identity)
        self.assertEqual(identity["baseUrl"], identity["applicationBlueprintOrigin"])
        blueprint = identity["applicationBlueprint"]
        for text in ("example-users", "example-admins", "example-forward-auth", 'slug: "example"', 'external_host: "https://gateway.example.com"'):
            self.assertIn(text, blueprint)
        self.assertNotIn("outpost", blueprint)

    def test_distinct_auth_origin_and_yaml_boolean_names(self):
        self.values["nameOverride"] = "no"
        result = gateway.transform(self.values, "https://lab.example.com", "release", auth_origin="https://auth.lab.example.com")
        identity = result["identity"]["authentik"]
        self.assertEqual(identity["baseUrl"], "https://auth.lab.example.com")
        self.assertEqual(identity["applicationBlueprintOrigin"], "https://lab.example.com")
        self.assertIn('slug: "no"', identity["applicationBlueprint"])
        args = ["helm", "template", "platform", str(ROOT / "helm/home-platform"), "-n", "platform", "-f", "-", "--set", "identity.authentik.enabled=true", "--set", "identity.authentik.policyConfigured=true", "--set", "authorization.enabled=true", "--set", "authorization.domain=lab.example.com", "--set", "authorization.authHost=auth.lab.example.com", "--set", "authorization.tlsSecretName=platform-tls"]
        rendered = subprocess.run(args, input=yaml.safe_dump(result), text=True, capture_output=True)
        self.assertEqual(rendered.returncode, 0, rendered.stderr)

    def test_conventions_and_merged_component_defaults(self):
        infra = self.values["infrastructure"]
        infra.clear(); infra["useNameConventions"] = True
        self.values["componentDefaults"] = {"service": {"port": 80, "targetPort": 8080}}
        self.values["components"]["backend"]["service"] = {"port": 81}
        self.values["components"]["frontend"].pop("service")
        result = gateway.transform(self.values, "https://gateway.example.com", "release", namespace="example")
        auth = result["authorization"]
        self.assertEqual(auth["applicationNamespace"], "example")
        self.assertEqual(auth["applicationCredentialsSecret"], "example-platform-secret")
        self.assertEqual(auth["credentialProvisionerUsers"], ["system:serviceaccount:platform:example-provisioner"])
        self.assertEqual((auth["frontendPort"], auth["backendPort"]), (80, 81))
        infra.update({"namespace": "example", "credentialsSecretName": "old-secret", "provisionerServiceAccountName": "old-provisioner"})
        auth = gateway.transform(self.values, "https://gateway.example.com", "release", namespace="example")["authorization"]
        self.assertEqual(auth["applicationCredentialsSecret"], "old-secret")
        self.assertEqual(auth["credentialProvisionerUsers"], ["system:serviceaccount:platform:old-provisioner"])
        with self.assertRaisesRegex(ValueError, "must match application namespace"):
            gateway.transform(self.values, "https://gateway.example.com", "release", namespace="other")

    def test_invalid_values_fail_closed(self):
        cases = []
        for field in ("nameOverride",):
            bad = copy.deepcopy(self.values); bad[field] = "../bad"; cases.append(bad)
        bad = copy.deepcopy(self.values); bad["gateway"]["routes"]["ui"]["component"] = "missing"; cases.append(bad)
        bad = copy.deepcopy(self.values); bad["gateway"]["routes"]["api"]["component"] = "frontend"; cases.append(bad)
        bad = copy.deepcopy(self.values); bad["components"]["backend"]["service"]["targetPort"] = 9000; cases.append(bad)
        bad = copy.deepcopy(self.values); bad["gateway"]["routes"]["api"]["path"] = "/other"; cases.append(bad)
        bad = copy.deepcopy(self.values); bad["configMaps"]["contract"]["mediaPath"] = "/example/private"; cases.append(bad)
        bad = copy.deepcopy(self.values); bad["configMaps"]["contract"]["endpoint"] = "http://evil.example:9000"; cases.append(bad)
        bad = copy.deepcopy(self.values); bad["gateway"]["imagePullSecrets"] = []; cases.append(bad)
        for bad in cases:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                gateway.transform(bad, "https://gateway.example.com", "release")
        for origin in ("http://gateway.example.com", "https://gateway.example.com/path", "https://user@gateway.example.com", "https://gateway.example.com:444", "https://Gateway.example.com"):
            with self.subTest(origin=origin), self.assertRaises(ValueError):
                gateway.transform(self.values, origin, "release")

    def test_conventional_routes_and_application_config(self):
        self.values["applicationConfig"] = {"enabled": True, "data": self.values.pop("configMaps")["contract"]}
        self.values["gateway"]["media"].pop("configMap")
        self.values["gateway"]["routes"]["ui"].pop("path")
        self.values["gateway"]["routes"]["api"].pop("path")
        auth = gateway.transform(self.values, "https://gateway.example.com", "release")["authorization"]
        self.assertEqual((auth["protectedPrefix"], auth["apiPrefix"]), ("/example", "/example/api"))
        self.assertEqual(auth["signedMedia"]["path"], "/media")
        self.values["gateway"]["routes"]["ui"]["path"] = "/custom"
        self.values["gateway"]["routes"]["api"]["path"] = "/custom/v2"
        auth = gateway.transform(self.values, "https://gateway.example.com", "release")["authorization"]
        self.assertEqual((auth["protectedPrefix"], auth["apiPrefix"]), ("/custom", "/custom/v2"))
        self.values["applicationConfig"]["enabled"] = False
        with self.assertRaisesRegex(ValueError, "applicationConfig.enabled"):
            gateway.transform(self.values, "https://gateway.example.com", "release")

    def test_duplicate_yaml_keys_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "duplicate YAML key"):
            yaml.load("gateway:\n  routes: {}\n  routes: {}\n", Loader=gateway.UniqueKeysLoader)

    def test_origin_mismatch_rejected_by_chart(self):
        result = gateway.transform(self.values, "https://gateway.example.com", "release")
        args = ["helm", "template", "platform", str(ROOT / "helm/home-platform"), "-n", "platform", "-f", "-", "--set", "identity.authentik.enabled=true", "--set", "authorization.enabled=true", "--set", "authorization.domain=other.example.com", "--set", "identity.authentik.policyConfigured=true"]
        rendered = subprocess.run(args, input=yaml.safe_dump(result), text=True, capture_output=True)
        self.assertNotEqual(rendered.returncode, 0)
        self.assertIn("applicationBlueprintOrigin must match authorization.domain", rendered.stderr)


if __name__ == "__main__":
    unittest.main()
