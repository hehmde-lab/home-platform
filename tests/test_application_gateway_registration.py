import base64
import copy
import re
import json
import http.client
import urllib.parse
import socket
import struct
import time
import hashlib
import pathlib
import shutil
import subprocess
import tempfile
import unittest
import zlib

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
CHART = ROOT / "helm/application"
PLATFORM = ROOT / "helm/home-platform"


def png_icon(width=96, height=96):
    def chunk(kind, payload):
        return (
            struct.pack(">I", len(payload))
            + kind
            + payload
            + struct.pack(">I", zlib.crc32(kind + payload))
        )

    header = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    pixels = zlib.compress((b"\0" + b"\x80" * width) * height)
    return base64.b64encode(
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", pixels)
        + chunk(b"IEND", b"")
    ).decode()


class RegistrationTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.chart = pathlib.Path(self.temp.name) / "application"
        shutil.copytree(CHART, self.chart)
        registration = self.chart / "templates/gateway-registration.yaml"
        registration.write_text(
            registration.read_text(encoding="utf-8").replace(
                '{{- include "application.requireRegistrationPlatform" . }}', ""
            ),
            encoding="utf-8",
        )
        helper = self.chart / "templates/_gateway.tpl"
        helper.write_text(
            helper.read_text().replace(
                'lookup "networking.k8s.io/v1" "Ingress" "platform" "platform-authentik-portal"',
                'dict "spec" (dict "ingressClassName" "traefik" "rules" (list (dict "host" "platform-gateway.tail1234.ts.net")))',
            )
        )
        validation = self.chart / "templates/gateway-validation.yaml"
        validation.write_text(
            '{{- if .Values.gateway.routesEnabled }}\n{{- if not .Values.gateway.registration.enabled }}{{ fail "gateway routes require application registration" }}{{ end }}\n{{- if not .Values.gateway.policyConfigured }}{{ fail "gateway routes require administrator policyConfigured acknowledgment" }}{{ end }}\n{{- end }}\n',
            encoding="utf-8",
        )

    def render(self, *extra, real=False, release="example"):
        chart = CHART if real else self.chart
        if "-f" not in extra and not any(
            arg.startswith("gateway.routes=") for arg in extra
        ):
            extra = (
                *extra,
                "--set",
                "components.web.replicas=1",
                "--set-json",
                'gateway.routes=[{"type":"ui","component":"web"}]',
            )
        return subprocess.run(
            [
                "helm",
                "template",
                release,
                str(chart),
                "--namespace",
                release,
                "--set",
                "gateway.registration.enabled=true",
                "--set",
                "gateway.origin=https://gateway.example.com",
                "--set",
                "infrastructure.useNameConventions=true",
                *extra,
            ],
            capture_output=True,
            text=True,
        )

    def render_paths(self, components, paths, *flags, active=True):
        controls = "gateway.origin=https://platform-gateway.tail1234.ts.net"
        if active:
            controls += ",gateway.policyConfigured=true,gateway.routesEnabled=true"
        result = self.render(
            "--set-json",
            "components=" + json.dumps(components),
            "--set-json",
            "gateway.routes=" + json.dumps(paths),
            "--set",
            controls,
            *flags,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return {
            (d["kind"], d["metadata"]["name"]): d
            for d in yaml.safe_load_all(result.stdout)
            if d
        }

    def test_mobile_route_only_after_registration(self):
        args = (
            {"backend": {"config": {"uses": ["gateway"]}}},
            [{"component": "backend", "type": "api", "path": "/api"}],
            "--set",
            "gateway.mobile.enabled=true,gateway.mobile.component=backend,gateway.mobile.clientId=example-mobile,gateway.mobile.redirectUri=lab.hehmde.mobile:/oauth2redirect/example",
        )
        closed = self.render_paths(*args, active=False)
        self.assertFalse(any(kind in ("Ingress", "IngressRoute") for kind, _ in closed))
        active = self.render_paths(*args)
        for enabled, expected in ((False, closed), (True, active)):
            self.assertEqual(
                self.render_paths(
                    *args[:-1], "gateway.mobile.enabled=true", active=enabled
                ),
                expected,
            )
        key = ("ConfigMap", "platform-application-registration")
        blueprint = active[key]["data"]["application.yaml"]
        self.assertEqual(closed[key]["data"]["application.yaml"], blueprint)
        self.assertIn("client_type: public", blueprint)
        self.assertIn("policy_engine_mode: all", blueprint)
        self.assertIn("policy: !KeyOf mobile-pkce", blueprint)
        self.assertIn("grant_types: [authorization_code, refresh_token]", blueprint)
        self.assertIn("refresh_token_threshold: seconds=0", blueprint)
        self.assertIn("scope-offline_access", blueprint)
        self.assertNotIn("scope-authentik_api", blueprint)
        self.assertIn("access_token_validity: minutes=5", blueprint)
        self.assertIn("refresh_token_validity: days=180", blueprint)
        self.assertIn("sub_mode: hashed_user_id", blueprint)
        self.assertNotIn("request.user", blueprint)
        self.assertIn('"platform_uid": user.uid', blueprint)
        self.assertIn('"platform_name": user.name', blueprint)
        self.assertNotIn("application-mobile", str(active))
        browser, mobile = active["IngressRoute", "application-api"]["spec"]["routes"]
        self.assertIn(
            "Path(`/example/api`) || PathPrefix(`/example/api/`)", browser["match"]
        )
        self.assertIn("!HeaderRegexp(`Authorization`, `.*`)", browser["match"])
        self.assertEqual(
            mobile["match"], browser["match"].replace("!HeaderRegexp", "HeaderRegexp")
        )
        self.assertEqual(mobile["services"], browser["services"])
        self.assertEqual(
            [m["name"] for m in mobile["middlewares"]],
            [
                "platform-clear-identity",
                "platform-mobile-auth",
                "platform-mobile-strip",
                "platform-strip-application",
            ],
        )
        auth = active["Middleware", "platform-mobile-auth"]["spec"]["forwardAuth"]
        self.assertEqual(
            auth["authRequestHeaders"], ["Authorization", "Cookie", "Origin"]
        )
        self.assertIn("X-authentik-name", auth["authResponseHeaders"])
        self.assertFalse(auth.get("forwardBody"))
        clear = active["Middleware", "platform-clear-identity"]["spec"]["headers"]
        self.assertEqual(clear["customRequestHeaders"]["X-Platform-Mobile"], "")
        strip = active["Middleware", "platform-mobile-strip"]["spec"]["headers"]
        self.assertEqual(strip["customRequestHeaders"]["Authorization"], "")
        self.assertEqual(strip["customRequestHeaders"]["Cookie"], "")
        for docs, present in ((closed, False), (active, True)):
            pod = docs["Deployment", "example-backend"]["spec"]["template"]["spec"]
            self.assertEqual(
                {"name": "PLATFORM_MOBILE_CLIENT_ID", "value": "example-mobile"}
                in pod["containers"][0]["env"],
                present,
            )
        for override in (
            "clientId=other-mobile",
            "component=missing",
            "redirectUri=https://other",
        ):
            with self.assertRaises(AssertionError):
                self.render_paths(*args, "--set", "gateway.mobile." + override)

    def test_mobile_defaults_require_unambiguous_unclaimed_client(self):
        args = (
            {name: {"config": {"uses": ["gateway"]}} for name in ("first", "second")},
            [
                {"path": "/api", "component": "first", "type": "api"},
                {"path": "/other", "component": "second", "type": "api"},
            ],
            "--set",
            "gateway.mobile.enabled=true",
        )
        with self.assertRaisesRegex(AssertionError, "exactly one API"):
            self.render_paths(*args)
        selected = (
            *args,
            "--set",
            "gateway.mobile.component=first,gateway.mobile.redirectUri=lab.hehmde.mobile.debug:/oauth2redirect/example",
        )
        active = self.render_paths(*selected)
        blueprint = active["ConfigMap", "platform-application-registration"]["data"][
            "application.yaml"
        ]
        self.assertIn("lab.hehmde.mobile.debug:/oauth2redirect/example", blueprint)
        self.assertEqual(
            len(active["IngressRoute", "application-api"]["spec"]["routes"]), 2
        )
        (other,) = [
            resource
            for (kind, name), resource in active.items()
            if kind == "IngressRoute" and name.startswith("application-path-")
        ]
        self.assertEqual(len(other["spec"]["routes"]), 1)

        helper = self.chart / "templates/_gateway.tpl"
        helper.write_text(
            helper.read_text().replace(
                'lookup "v1" "ConfigMap" "platform" ""', ".Values.testMaps"
            )
        )
        claimed = {
            "metadata": {
                "name": "platform-application-registration",
                "annotations": {"home-platform.hehmde.dev/gateway-path": "/other"},
            },
            "data": {"application.yaml": 'slug: "example-mobile"'},
        }
        with self.assertRaisesRegex(AssertionError, "mobile application slug is owned"):
            self.render_paths(
                *selected, "--set-json", "testMaps=" + json.dumps({"items": [claimed]})
            )

    def test_custom_shared_api_keeps_ui_and_other_apps_out_of_bearer_path(self):
        for app in ("orders", "photos"):
            routes = [
                {"path": "/", "component": "web", "type": "ui"},
                {
                    "path": "/reports",
                    "targetPath": "/api",
                    "component": "backend",
                    "type": "api",
                },
            ]
            args = (
                {"backend": {"config": {"uses": ["gateway"]}}, "web": {}},
                routes,
                "--set",
                f"nameOverride={app},gateway.basePath=/custom-{app}",
            )
            disabled = self.render_paths(*args)
            self.assertNotIn(("Middleware", "platform-mobile-auth"), disabled)
            blueprint = disabled["ConfigMap", "platform-application-registration"][
                "data"
            ]["application.yaml"]
            self.assertIn(f'name: "platform-{app}-mobile"', blueprint)
            self.assertIn(f'scope_name: "{app}.disabled"', blueprint)
            self.assertIn('expression: "return {}"', blueprint)
            self.assertNotIn("oauth2provider", blueprint)
            for (kind, name), resource in disabled.items():
                if kind == "IngressRoute" and name.startswith("application-"):
                    (rule,) = resource["spec"]["routes"]
                    self.assertIn("!HeaderRegexp(`Authorization`, `.*`)", rule["match"])
            (deny,) = disabled["IngressRoute", "platform-deny-unmatched"]["spec"][
                "routes"
            ]
            self.assertEqual(
                deny["services"], [{"name": "platform-api-errors", "port": 8081}]
            )
            options = f"gateway.mobile.enabled=true,gateway.mobile.component=backend,gateway.mobile.clientId={app}-mobile,gateway.mobile.redirectUri=lab.hehmde.mobile:/oauth2redirect/{app}"
            active = self.render_paths(*args, "--set", options)
            auth = active["Middleware", "platform-mobile-auth"]["spec"]["forwardAuth"]
            self.assertTrue(auth["address"].endswith("/authorize/" + app))
            (ui,) = active["IngressRoute", "application-ui"]["spec"]["routes"]
            self.assertIn(f"!PathPrefix(`/custom-{app}/reports/`)", ui["match"])
            (api,) = [
                resource
                for (kind, name), resource in active.items()
                if kind == "IngressRoute" and name.startswith("application-path-")
            ]
            browser, bearer = api["spec"]["routes"]
            self.assertIn(f"Path(`/custom-{app}/reports`)", bearer["match"])
            self.assertEqual(browser["middlewares"][-1], bearer["middlewares"][-1])
            rewrite = active["Middleware", bearer["middlewares"][-1]["name"]]["spec"][
                "replacePathRegex"
            ]
            self.assertEqual(
                rewrite,
                {"regex": f"^/custom-{app}/reports(/|$)", "replacement": "/api$1"},
            )
            routes.append({"path": "/other", "component": "backend", "type": "api"})
            with self.assertRaisesRegex(AssertionError, "exactly one API"):
                self.render_paths(*args, "--set", options)
            with self.assertRaisesRegex(AssertionError, "exactly one API"):
                self.render_paths(*args, "--set", "gateway.mobile.enabled=true")
            routes[-1]["path"] = "/mobile/v1"
            with self.assertRaisesRegex(AssertionError, "retired mobile path"):
                self.render_paths(*args)

    def test_application_icon_is_shared_without_exposing_a_workload(self):
        icon = png_icon()
        path = "/custom/.well-known/app-icon.png"
        args = (
            {"api": {}, "worker": {}},
            [{"component": "api", "type": "api"}],
            "--set",
            "gateway.basePath=/custom",
            "--set-string",
            "gateway.iconPng=" + icon,
        )
        for active in (False, True):
            docs = self.render_paths(*args, active=active)
            slot = docs["ConfigMap", "platform-application-registration"]
            blueprint = slot["data"]["application.yaml"]
            self.assertIn(
                f'icon: "https://platform-gateway.tail1234.ts.net{path}"', blueprint
            )
            self.assertIn("/outpost.goauthentik.io/start?rd=", blueprint)
            self.assertNotIn(icon, blueprint)
            for name in ("example-api", "example-worker"):
                component = docs["Deployment", name]
                metadata = component["metadata"]
                self.assertEqual(
                    metadata.get("annotations", {}).get(
                        "home-platform.hehmde.dev/app-icon-path"
                    ),
                    path if active else None,
                )
                self.assertNotIn(icon, str(component))
            self.assertEqual(("Ingress", "platform-app-icon") in docs, active)
            self.assertEqual(("ConfigMap", "platform-api-errors") in docs, active)
        route = docs["Ingress", "platform-app-icon"]
        self.assertEqual(route["metadata"]["namespace"], "example")
        self.assertEqual(route["spec"]["ingressClassName"], "traefik")
        self.assertEqual(
            route["metadata"]["annotations"][
                "traefik.ingress.kubernetes.io/router.middlewares"
            ],
            "example-platform-clear-identity@kubernetescrd,example-platform-app-icon@kubernetescrd",
        )
        headers = docs["Middleware", "platform-app-icon"]["spec"]["headers"]
        self.assertEqual(
            headers["customRequestHeaders"],
            {"Cookie": "", "Authorization": "", "Proxy-Authorization": ""},
        )
        self.assertEqual(
            route["metadata"]["annotations"][
                "traefik.ingress.kubernetes.io/router.priority"
            ],
            "9000",
        )
        self.assertEqual(
            route["spec"]["rules"],
            [
                {
                    "host": "platform-gateway.tail1234.ts.net",
                    "http": {
                        "paths": [
                            {
                                "path": path,
                                "pathType": "Exact",
                                "backend": {
                                    "service": {
                                        "name": "platform-api-errors",
                                        "port": {"number": 8080},
                                    }
                                },
                            }
                        ]
                    },
                }
            ],
        )
        config = docs["ConfigMap", "platform-api-errors"]
        self.assertEqual(config["binaryData"], {"app-icon.png": icon})
        nginx = config["data"]["nginx.conf"]
        self.assertIn("location = " + path, nginx)
        self.assertIn("default_type image/png;", nginx)
        self.assertIn("X-Content-Type-Options nosniff", nginx)
        self.assertIn("limit_except GET", nginx)
        pod = docs["Deployment", "platform-api-errors"]["spec"]["template"]
        mounts = pod["spec"]["containers"][0]["volumeMounts"]
        self.assertIn(
            {
                "name": "config",
                "subPath": "app-icon.png",
                "mountPath": "/etc/nginx/app-icon.png",
                "readOnly": True,
            },
            mounts,
        )
        updated = self.render_paths(*args[:-1], "gateway.iconPng=" + png_icon(256, 256))
        self.assertNotEqual(
            blueprint,
            updated["ConfigMap", "platform-application-registration"]["data"][
                "application.yaml"
            ],
        )
        self.assertNotEqual(
            pod["metadata"]["annotations"],
            updated["Deployment", "platform-api-errors"]["spec"]["template"][
                "metadata"
            ]["annotations"],
        )

    def test_omitted_icon_and_explicit_dashboard_removal(self):
        for flags in (
            (),
            ("--set-string", "gateway.iconPng="),
            ("--set-string", "gateway.icon="),
        ):
            docs = self.render_paths(
                {"web": {}}, [{"component": "web", "type": "ui"}], *flags
            )
            blueprint = docs["ConfigMap", "platform-application-registration"]["data"][
                "application.yaml"
            ]
            self.assertEqual('meta_icon: ""' in blueprint, bool(flags))
            self.assertNotIn("      icon:", blueprint)
            self.assertNotIn(("Ingress", "platform-app-icon"), docs)
            self.assertNotIn("binaryData", docs["ConfigMap", "platform-api-errors"])
            self.assertNotIn("app-icon", str(docs))

    def test_file_icon_contract_for_direct_helm(self):
        default = yaml.safe_load((CHART / "values.yaml").read_text())["gateway"]["icon"]
        self.assertEqual(default, "./platform-icon.png")
        for path in (default, None):
            result = self.render(
                "--set-json",
                "gateway.icon=" + json.dumps(path),
                "--set-string",
                "gateway.iconPng=" + png_icon(),
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("/example/.well-known/app-icon.png", result.stdout)

        for settings, message in [
            ({"icon": "assets/brand.png"}, "setup-application.sh"),
            ({"icon": False}, "gateway.icon must be"),
            ({"icon": "", "iconPng": png_icon()}, "cannot combine"),
            ({"icon": "brand.png", "iconPng": ""}, "cannot combine"),
        ]:
            with self.subTest(message=message):
                flags = []
                for name, value in settings.items():
                    flags.extend(["--set-json", f"gateway.{name}={json.dumps(value)}"])
                result = self.render(*flags)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)

    def test_offline_app_render_validates_icon_without_publishing_it(self):
        for icon in (png_icon(), "not-png"):
            result = self.render(
                "--set",
                "gateway.registration.enabled=false",
                "--set-string",
                "gateway.iconPng=" + icon,
                real=True,
            )
            if icon == "not-png":
                self.assertIn("gateway.iconPng", result.stderr)
                self.assertNotEqual(result.returncode, 0)
            else:
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn("app-icon", result.stdout)
                self.assertNotIn(icon, result.stdout)

    def test_malformed_or_oversized_icons_fail_before_registration(self):
        for invalid in (
            True,
            [],
            0,
            "https://example.org/icon.png",
            "abc",
            png_icon() + "\n",
            base64.b64encode(b"<svg/>").decode(),
            png_icon(0),
            png_icon(257),
            png_icon(height=257),
            png_icon()[:48],
        ):
            with self.subTest(value=str(invalid)[:24]):
                result = self.render(
                    "--set-json", "gateway.iconPng=" + json.dumps(invalid)
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("gateway.iconPng", result.stderr)
        oversized = pathlib.Path(self.temp.name) / "oversized.txt"
        oversized.write_bytes(base64.b64encode(b"x" * 32769))
        result = self.render("--set-file", f"gateway.iconPng={oversized.as_posix()}")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("32 KiB", result.stderr)

    def test_multiple_paths_limit_ingress_to_selected_ports_and_components(self):
        components = {
            "web": {},
            "worker": {},
            "orders": {"service": {"port": 90, "targetPort": 9100}},
            "staff": {"service": {"port": 91, "targetPort": 9200}},
            "reports": {"service": {"port": 92, "targetPort": 9300}},
        }
        paths = [
            {"path": "/", "type": "ui", "component": "web"},
            {"path": "/api", "type": "api", "component": "orders"},
            {"path": "/staff", "type": "ui", "component": "staff"},
            {"path": "/api/v2", "type": "api", "component": "reports"},
            {"path": "/history", "type": "ui", "component": "reports"},
        ]
        closed = self.render_paths(components, paths, active=False)
        self.assertFalse(
            any(
                kind in ("Ingress", "IngressRoute")
                or name.startswith("platform-gateway-to-")
                for kind, name in closed
            )
        )
        self.assertEqual(
            closed["NetworkPolicy", "platform-gateway-only"]["spec"]["ingress"], []
        )
        docs = self.render_paths(components, paths)
        reversed_docs = self.render_paths(components, list(reversed(paths)))
        ingresses = {
            key: doc
            for key, doc in docs.items()
            if key[0] == "IngressRoute" and key[1].startswith("application-")
        }
        self.assertEqual(len(ingresses), len(paths))
        self.assertIn(("IngressRoute", "application-ui"), ingresses)
        self.assertIn(("IngressRoute", "application-api"), ingresses)
        self.assertEqual(
            docs["NetworkPolicy", "platform-gateway-only"]["spec"]["ingress"], []
        )
        self.assertEqual(
            docs["NetworkPolicy", "platform-application-egress"]["spec"]["egress"], []
        )
        self.assertEqual(
            docs["Middleware", "platform-strip-application"]["spec"]["stripPrefix"][
                "prefixes"
            ],
            ["/example"],
        )
        allowed = {
            name
            for kind, name in docs
            if kind == "NetworkPolicy" and name.startswith("platform-gateway-to-")
        }
        self.assertEqual(
            allowed, {"platform-gateway-to-" + p["component"] for p in paths}
        )
        expected = {"/example" + p["path"].rstrip("/"): p for p in paths}
        for key, ingress in ingresses.items():
            self.assertEqual(ingress, reversed_docs[key])
            (route,) = ingress["spec"]["routes"]
            match = route["match"]
            public = re.search(r"Path\(`([^`]+)`\)", match)[1]
            self.assertIn(f"PathPrefix(`{public}/`)", match)
            self.assertIn("!HeaderRegexp(`Authorization`, `.*`)", match)
            self.assertIn("!PathPrefix(`/example/mobile/v1/`)", match)
            if public == "/example":
                self.assertIn("!Path(`/example/api`)", match)
                self.assertIn("!PathPrefix(`/example/api/`)", match)
            path = expected.pop(public)
            component = path["component"]
            service = components[component].get(
                "service", {"port": 80, "targetPort": 8080}
            )
            self.assertEqual(
                route["services"],
                [{"name": "example-" + component, "port": service["port"]}],
            )
            chain = [m["name"] for m in route["middlewares"]]
            names = [
                "clear-identity",
                "forward-auth",
                "app-access",
                "strip-application",
            ]
            if path["type"] == "api":
                names[:1] = ["api-errors", "clear-identity", "api-request"]
            self.assertEqual(
                chain,
                [f"platform-{name}" for name in names],
            )
            policy = docs["NetworkPolicy", "platform-gateway-to-" + component]["spec"]
            self.assertEqual(
                policy["podSelector"],
                docs["Deployment", "example-" + component]["spec"]["selector"],
            )
            (rule,) = policy["ingress"]
            self.assertEqual(
                rule["ports"], [{"protocol": "TCP", "port": service["targetPort"]}]
            )
            (source,) = rule["from"]
            self.assertEqual(
                source["podSelector"]["matchLabels"],
                {"app.kubernetes.io/name": "traefik"},
            )
            self.assertEqual(
                source["namespaceSelector"]["matchLabels"],
                {"kubernetes.io/metadata.name": "kube-system"},
            )

    def test_base_path_and_internal_route_rewrite(self):
        docs = self.render_paths(
            {"api": {}},
            [{"type": "api", "component": "api", "targetPath": "/api"}],
            "--set",
            "gateway.basePath=/test-api",
        )
        slot = docs["ConfigMap", "platform-application-registration"]
        self.assertEqual(
            slot["metadata"]["annotations"]["home-platform.hehmde.dev/gateway-path"],
            "/test-api",
        )
        body = slot["data"]["application.yaml"]
        self.assertIn('slug: "example"', body)
        self.assertIn('"example-users"', body)
        self.assertIn(
            'rd=https%3A%2F%2Fplatform-gateway.tail1234.ts.net%2Ftest-api"', body
        )
        (ingress,) = (
            d
            for (kind, key), d in docs.items()
            if kind == "IngressRoute" and key.startswith("application-")
        )
        (route,) = ingress["spec"]["routes"]
        self.assertIn("Path(`/test-api`) || PathPrefix(`/test-api/`)", route["match"])
        chain = [m["name"] for m in route["middlewares"]]
        name = "platform-rewrite-" + ingress["metadata"]["name"]
        self.assertEqual(chain[-2:], ["platform-app-access", name])
        rewrite = docs["Middleware", name]["spec"]["replacePathRegex"]
        self.assertEqual(rewrite["replacement"], "/api$1")
        for path, expected in [
            ("/test-api", "/api"),
            ("/test-api/orders", "/api/orders"),
            ("/test-api-other", "/test-api-other"),
        ]:
            self.assertEqual(
                re.sub(
                    rewrite["regex"], rewrite["replacement"].replace("$1", r"\1"), path
                ),
                expected,
            )

    def test_nested_route_can_forward_to_component_root(self):
        docs = self.render_paths(
            {"web": {}},
            [
                {
                    "type": "ui",
                    "component": "web",
                    "path": "/settings",
                    "targetPath": "/",
                }
            ],
            "--set",
            "gateway.basePath=/portal",
        )
        (rewrite,) = (
            d["spec"]["replacePathRegex"]
            for (kind, name), d in docs.items()
            if kind == "Middleware" and name.startswith("platform-rewrite-")
        )
        self.assertEqual(rewrite["replacement"], "/")
        for path, expected in [
            ("/portal/settings", "/"),
            ("/portal/settings/profile", "/profile"),
        ]:
            self.assertEqual(
                re.sub(rewrite["regex"], rewrite["replacement"], path), expected
            )
        self.assertIn(
            'meta_launch_url: "https://platform-gateway.tail1234.ts.net/portal/settings"',
            docs["ConfigMap", "platform-application-registration"]["data"][
                "application.yaml"
            ],
        )

    def test_invalid_base_path_is_rejected_offline(self):
        for base in (
            "api",
            "/",
            "/api",
            "/signed-media",
            "/user",
            "/if",
            "/a/b",
            "/a/",
            "/a%2f",
            "/bad?query",
            "/a--b",
            "/a_1",
            "/a.b",
            "/A",
            "/" + "a" * 49,
        ):
            with self.subTest(base=base):
                result = self.render(
                    "--set",
                    "gateway.registration.enabled=false",
                    "--set-string",
                    "gateway.basePath=" + base,
                    real=True,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("gateway.basePath", result.stderr)

    def test_signed_media_requires_one_component_requesting_both_groups(self):
        paths = [{"path": "/", "type": "ui", "component": "site"}]
        for signer in (False, True):
            components = {
                "site": {"config": {"uses": ["gateway"]}},
                "worker": {
                    "config": {"uses": ["media", "gateway"] if signer else ["media"]}
                },
            }
            docs = self.render_paths(
                components,
                paths,
                "--set",
                "infrastructure.media.enabled=true,infrastructure.media.quota=1GiB",
            )
            self.assertEqual(("Ingress", "platform-signed-media") in docs, signer)
            self.assertNotIn(("NetworkPolicy", "platform-gateway-to-worker"), docs)
            worker = docs["Deployment", "example-worker"]["spec"]["template"]["spec"]
            env = {item["name"] for item in worker["containers"][0]["env"]}
            for key in ("MEDIA_PUBLIC_PATH_PREFIX", "MEDIA_PUBLIC_ENDPOINTS"):
                self.assertEqual(key in env, signer)

    def test_invalid_paths_rejected_offline(self):
        route = {"path": "/api", "type": "api", "component": "orders"}
        flags = [
            "--set",
            "gateway.registration.enabled=false",
            "--set-json",
            'components={"orders":{},"worker":{}}',
        ]
        for invalid in (
            {"paths": [route]},
            {"enabled": True},
            {},
            [None],
            [route, route],
            [{"path": "/", "component": "orders"}],
            [dict(route, type="public")],
            [dict(route, component="missing")],
            [dict(route, port=1234)],
            [dict(route, targetPath="/../b")],
            [dict(route, targetPath="")],
            [dict(route, targetPath="/nested//more")],
            [dict(route, targetPath="/?$1")],
            [dict(route, targetPath=None)],
            [route, {"type": "api", "component": "worker"}],
            *(
                [dict(route, path=path)]
                for path in (
                    "",
                    "api",
                    "//bad",
                    "/a/",
                    "/x//y",
                    "/../x",
                    "/%2f",
                    "/a?x",
                    "/x#y",
                )
            ),
        ):
            with self.subTest(paths=invalid):
                result = self.render(
                    *flags,
                    "--set-json",
                    "gateway.routes=" + json.dumps(invalid),
                    real=True,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("gateway.routes", result.stderr)
        for override in (
            "gateway.media.prefixKey=PREFIX",
            "components.orders.service.targetPort=65536",
            "components.worker.podLabels.app=platform-api-errors",
            "components.worker.service.type=LoadBalancer",
            "componentDefaults.service.type=NodePort",
        ):
            result = self.render(
                *flags,
                "--set-json",
                "gateway.routes=" + json.dumps([route]),
                "--set",
                override,
                real=True,
            )
            self.assertNotEqual(result.returncode, 0, override)

    def test_gateway_checker_name_is_reserved_even_for_internal_components(self):
        for release, name in (("platform-api", "errors"), ("platform", "api-errors")):
            result = self.render(
                "--set",
                "gateway.registration.enabled=false",
                "--set-json",
                "components=" + json.dumps({name: {}, "web": {}}),
                "--set-json",
                'gateway.routes=[{"path":"/","type":"ui","component":"web"}]',
                real=True,
                release=release,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("platform-api-errors is reserved", result.stderr)

    def test_registration_and_scoped_guards(self):
        # The copy replaces live-cluster lookups only; manifests are otherwise the real templates.
        result = self.render()
        self.assertEqual(result.returncode, 0, result.stderr)
        resources = [r for r in yaml.safe_load_all(result.stdout) if r]
        cm = next(
            r
            for r in resources
            if r["kind"] == "ConfigMap"
            and r["metadata"]["name"] == "platform-application-registration"
        )
        self.assertEqual(cm["metadata"]["namespace"], "platform")
        body = cm["data"]["application.yaml"]
        for field in (
            "example-users",
            "example-admins",
            "https://gateway.example.com/example/",
            "!KeyOf",
        ):
            self.assertIn(field, body)
        self.assertNotIn("outpost", body.lower())
        self.assertNotIn("proxyprovider", body)
        self.assertNotIn("provider:", body)
        policies = [r for r in resources if r["kind"] == "ValidatingAdmissionPolicy"]
        self.assertEqual(len(policies), 5)
        for policy in policies:
            self.assertEqual(policy["spec"]["failurePolicy"], "Fail")
            self.assertIn(
                'request.namespace == "example"',
                policy["spec"]["matchConditions"][0]["expression"],
            )
        self.assertFalse(any(r["kind"] == "Ingress" for r in resources))
        closed = next(
            r
            for r in resources
            if r["kind"] == "NetworkPolicy"
            and r["metadata"]["name"] == "platform-gateway-only"
        )
        self.assertEqual(closed["spec"]["ingress"], [])
        self.assertIn(
            "unguarded routes", self.render("--set", "routes[0].enabled=true").stderr
        )

    @unittest.skipUnless(shutil.which("nginx"), "optional local Nginx runtime test")
    def test_access_listener_matches_only_this_app(self):
        # Run the rendered configuration against a temporary Unix socket.
        root = pathlib.Path(self.temp.name)
        chart = root / "listener"
        (chart / "templates").mkdir(parents=True)
        shutil.copy(CHART / "Chart.yaml", chart)
        for name in ("gateway-api-errors.yaml", "_icon.tpl", "_routes.tpl"):
            shutil.copy(CHART / "templates" / name, chart / "templates")
        icon = png_icon()
        image = root / "app-icon.png"
        image.write_bytes(base64.b64decode(icon))
        for app, other in (("example", "second"), ("second", "example")):
            rendered = subprocess.check_output(
                [
                    "helm",
                    "template",
                    app,
                    str(chart),
                    "-n",
                    app,
                    "--set",
                    "gateway.routesEnabled=true,gateway.apiErrorsImage=nginx",
                    "--set-string",
                    f"gateway.basePath=,gateway.iconPng={icon}",
                ],
                text=True,
            )
            config = next(yaml.safe_load_all(rendered))["data"]["nginx.conf"]
            endpoint = root / f"{app}.sock"
            config = (
                config.replace("listen 8081;", f"listen unix:{endpoint};")
                .replace("listen 8080;", f"listen unix:{root}/{app}-errors.sock;")
                .replace("/tmp/nginx.pid", str(root / "test.pid"))
                .replace("/etc/nginx/app-icon.png", str(image))
            )
            (root / "nginx.conf").write_text(config)
            process = subprocess.Popen(
                [
                    "nginx",
                    "-e",
                    "stderr",
                    "-p",
                    str(root),
                    "-c",
                    str(root / "nginx.conf"),
                    "-g",
                    "daemon off; master_process off;",
                ],
                cwd=root,
            )
            try:
                for _ in range(100):
                    if endpoint.exists() or process.poll() is not None:
                        break
                    time.sleep(0.02)
                self.assertIsNone(process.poll())
                path = f"/{app}/.well-known/app-icon.png"
                for method, url, expected in (
                    ("GET", path, 200),
                    ("HEAD", path, 200),
                    ("POST", path, 403),
                    ("GET", path + "/", 200),
                    ("GET", "/error", 200),
                ):
                    with socket.socket(socket.AF_UNIX) as sock:
                        sock.connect(str(root / f"{app}-errors.sock"))
                        sock.sendall(
                            f"{method} {url} HTTP/1.0\r\nHost: localhost\r\n\r\n".encode()
                        )
                        response = http.client.HTTPResponse(sock, method=method)
                        response.begin()
                        self.assertEqual(response.status, expected)
                        if url != path:
                            self.assertEqual(
                                response.read(), b'{"error":"unauthorized"}'
                            )
                        elif expected == 200:
                            self.assertEqual(
                                response.getheader("Content-Type"), "image/png"
                            )
                            self.assertEqual(
                                response.getheader("X-Content-Type-Options"), "nosniff"
                            )
                            self.assertEqual(
                                response.getheader("Cache-Control"), "no-store"
                            )
                            self.assertEqual(
                                response.read(),
                                image.read_bytes() if method == "GET" else b"",
                            )
                        response.close()
                member = f"{app}-users"
                for groups, uid, expected in (
                    (member, "a" * 64, 204),
                    (f"staff|{member}|friends", "b" * 64, 204),
                    (f"{other}-users", "a" * 64, 403),
                    (f"{app}-admins", "a" * 64, 403),
                    (f"x{member}", "a" * 64, 403),
                    (f"{member}-extra", "a" * 64, 403),
                    (member.upper(), "a" * 64, 403),
                    ("", "a" * 64, 403),
                    (member, "", 403),
                    (member, "invalid", 403),
                ):
                    with socket.socket(socket.AF_UNIX) as sock:
                        sock.connect(str(endpoint))
                        sock.sendall(
                            (
                                f"GET /authorize HTTP/1.0\r\nHost: localhost\r\nX-authentik-uid: {uid}\r\nX-authentik-groups: {groups}\r\n\r\n"
                            ).encode()
                        )
                        response = http.client.HTTPResponse(sock)
                        response.begin()
                        self.assertEqual(response.status, expected, (app, groups))
                        response.close()
            finally:
                process.terminate()
                process.wait(timeout=5)

    def test_bad_names_origins_and_missing_guards_fail_closed(self):
        for override in (
            "gateway.origin=http://gateway.example.com",
            "gateway.origin=https://gateway.example.com/path",
            "nameOverride=evil/path",
            "nameOverride=api",
            "nameOverride=signed-media",
            "platform.namespace=other",
        ):
            self.assertNotEqual(self.render("--set", override).returncode, 0, override)
        no_ack = self.render("--set", "gateway.routesEnabled=true")
        self.assertNotEqual(no_ack.returncode, 0)
        self.assertIn("policyConfigured acknowledgment", no_ack.stderr)
        no_guard = self.render(real=True)
        self.assertNotEqual(no_guard.returncode, 0)
        self.assertIn("installed platform registration guard", no_guard.stderr)

    def test_registration_stage_with_mocked_cluster_rejects_tampered_guard_and_worker(
        self,
    ):
        flags = [
            "--set",
            "identity.authentik.enabled=true",
            "--set",
            "identity.authentik.applicationRegistrationGuardEnabled=true",
            "--set",
            "identity.authentik.sharedGatewayProvider=true",
            "--set",
            "identity.authentik.baseUrl=https://platform-gateway.tail1234.ts.net",
        ]
        result = subprocess.run(
            ["helm", "template", "platform", str(PLATFORM), "-n", "platform", *flags],
            capture_output=True,
            text=True,
            check=True,
        )
        resources = [r for r in yaml.safe_load_all(result.stdout) if r]
        policy = next(
            r
            for r in resources
            if r["kind"] == "ValidatingAdmissionPolicy"
            and r["metadata"]["name"] == "platform-protect-application-registration"
        )
        binding = next(
            r
            for r in resources
            if r["kind"] == "ValidatingAdmissionPolicyBinding"
            and r["metadata"]["name"] == "platform-protect-application-registration"
        )
        policy["spec"]["matchConstraints"].update(
            {"matchPolicy": "Equivalent", "namespaceSelector": {}, "objectSelector": {}}
        )
        policy["spec"]["matchConstraints"]["resourceRules"][0]["scope"] = "*"
        worker = next(
            r
            for r in resources
            if r["kind"] == "Deployment"
            and r["metadata"]["name"] == "platform-authentik-worker"
        )
        worker["metadata"]["generation"] = 2
        worker["status"] = {
            "availableReplicas": 1,
            "updatedReplicas": 1,
            "observedGeneration": 2,
        }
        worker["spec"]["template"]["spec"]["volumes"][0]["projected"]["sources"].append(
            {
                "configMap": {
                    "name": "platform-application-registration",
                    "optional": True,
                    "items": [
                        {
                            "key": "application.yaml",
                            "path": "application-registered.yaml",
                        }
                    ],
                }
            }
        )
        guarded = pathlib.Path(self.temp.name) / "guarded"
        shutil.copytree(CHART, guarded)
        helper = guarded / "templates/_gateway.tpl"
        text = helper.read_text(encoding="utf-8")
        substitutions = {
            'lookup "admissionregistration.k8s.io/v1" "ValidatingAdmissionPolicy" "" "platform-protect-application-registration"': 'index .Values "testGuard"',
            'lookup "admissionregistration.k8s.io/v1" "ValidatingAdmissionPolicyBinding" "" "platform-protect-application-registration"': 'index .Values "testBinding"',
            'lookup "apps/v1" "Deployment" "platform" "platform-authentik-worker"': 'index .Values "testWorker"',
        }
        for old, new in substitutions.items():
            self.assertIn(old, text)
            text = text.replace(old, new)
        helper.write_text(text, encoding="utf-8")
        values = pathlib.Path(self.temp.name) / "mock-cluster.yaml"

        def run(guard=policy, guard_binding=binding, deployment=worker):
            values.write_text(
                yaml.safe_dump(
                    {
                        "testGuard": guard,
                        "testBinding": guard_binding,
                        "testWorker": deployment,
                    }
                ),
                encoding="utf-8",
            )
            return subprocess.run(
                [
                    "helm",
                    "template",
                    "example",
                    str(guarded),
                    "-n",
                    "example",
                    "-f",
                    str(values),
                    "--set",
                    "gateway.registration.enabled=true,components.web.replicas=1",
                    "--set-json",
                    'gateway.routes=[{"type":"ui","component":"web"}]',
                    "--set",
                    "gateway.origin=https://platform-gateway.tail1234.ts.net",
                    "--set",
                    "infrastructure.useNameConventions=true",
                ],
                capture_output=True,
                text=True,
            )

        okay = run()
        self.assertEqual(okay.returncode, 0, okay.stderr)
        altered = copy.deepcopy(policy)
        altered["spec"]["validations"][0]["expression"] = "true"
        self.assertNotEqual(run(guard=altered).returncode, 0)
        altered = copy.deepcopy(policy)
        altered["spec"]["matchConstraints"]["resourceRules"][0]["resourceNames"] = [
            "unrelated"
        ]
        self.assertNotEqual(run(guard=altered).returncode, 0)
        altered = copy.deepcopy(binding)
        altered["spec"]["matchResources"] = {
            "namespaceSelector": {"matchLabels": {"skip": "yes"}}
        }
        self.assertNotEqual(run(guard_binding=altered).returncode, 0)
        altered = copy.deepcopy(worker)
        altered["status"]["observedGeneration"] = 1
        self.assertNotEqual(run(deployment=altered).returncode, 0)
        altered = copy.deepcopy(worker)
        altered["spec"]["template"]["spec"]["containers"][0]["volumeMounts"][0][
            "mountPath"
        ] = "/wrong"
        self.assertNotEqual(run(deployment=altered).returncode, 0)

    def test_shared_platform_mode_has_no_application_resources(self):
        flags = [
            "--set",
            "identity.authentik.enabled=true",
            "--set",
            "identity.authentik.applicationRegistrationGuardEnabled=true",
            "--set",
            "identity.authentik.sharedGatewayProvider=true",
            "--set",
            "identity.authentik.baseUrl=https://platform-gateway.tail1234.ts.net",
            "--set",
            "identity.authentik.policyConfigured=true",
            "--set",
            "authorization.enabled=true",
            "--set",
            "authorization.applicationOwnedGateway=true",
            "--set",
            "authorization.applicationOwnedGatewayMigrationAcknowledged=true",
            "--set",
            "authorization.domain=platform-gateway.tail1234.ts.net",
            "--set",
            "authorization.authHost=platform-gateway.tail1234.ts.net",
            "--set",
            "authorization.tailscale.enabled=true",
            "--set",
            "authorization.tailscale.httpsIngress=true",
            "--set",
            "authorization.tailscale.isolationAcknowledged=true",
        ]
        result = subprocess.run(
            [
                "helm",
                "template",
                "platform",
                str(PLATFORM),
                "-n",
                "platform",
                "-f",
                str(ROOT / "tests/gateway-neutral-values.yaml"),
                *flags,
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        resources = [r for r in yaml.safe_load_all(result.stdout) if r]
        names = {
            (r["kind"], r["metadata"].get("namespace"), r["metadata"]["name"])
            for r in resources
        }
        self.assertIn(("Ingress", "platform", "platform-authentik-portal"), names)
        shared = next(
            r
            for r in resources
            if r["metadata"]["name"] == "platform-authentik-blueprint"
        )["data"]["platform-gateway.yaml"]
        self.assertIn("platform-shared-forward-auth", shared)
        self.assertIn("platform-shared-gateway", shared)
        self.assertNotIn("example", shared)
        self.assertIn(
            (
                "ValidatingAdmissionPolicy",
                None,
                "platform-protect-application-registration",
            ),
            names,
        )
        self.assertNotIn(("Ingress", "example", "application-ui"), names)
        self.assertNotIn(("Ingress", "platform", "platform-signed-media"), names)
        self.assertNotIn(("NetworkPolicy", "example", "platform-gateway-only"), names)
        policy = next(
            r
            for r in resources
            if r["kind"] == "ValidatingAdmissionPolicy"
            and r["metadata"]["name"] == "platform-protect-workloads"
        )
        self.assertNotIn("example", policy["spec"]["matchConditions"][0]["expression"])
        self.assertIn("platform", policy["spec"]["matchConditions"][0]["expression"])

    def test_manual_runs_require_opt_in_and_verified_gateway_activation(self):
        job = {"schedule": "0 3 * * *", "timeZone": "Etc/UTC"}
        components = {
            "web": {},
            "summary": {"cronJob": {**job, "allowManualRun": True}},
            "sync": {"cronJob": job},
            "report": {"cronJob": {**job, "allowManualRun": True}},
        }
        routes = [{"component": "web", "type": "ui"}]
        user = "platform-atlas-runner"
        for enabled in [False, True]:
            docs = self.render_paths(components, routes, active=enabled)
            self.assertNotIn("annotations", docs["CronJob", "example-sync"]["metadata"])
            for name in ["example-report", "example-summary"]:
                annotations = docs["CronJob", name]["metadata"].get("annotations", {})
                self.assertEqual(
                    annotations,
                    {"home-platform.hehmde.dev/manual-run": "true"} if enabled else {},
                )
                policy = docs["ValidatingAdmissionPolicy", name + "-manual-run"]["spec"]
                self.assertEqual(policy["failurePolicy"], "Fail")
                self.assertEqual(
                    policy["paramKind"], {"apiVersion": "batch/v1", "kind": "CronJob"}
                )
                self.assertIn(
                    "dyn(object.spec.template.spec) == dyn(params.spec.jobTemplate.spec.template.spec)",
                    policy["validations"][1]["expression"],
                )
                binding = docs[
                    "ValidatingAdmissionPolicyBinding", name + "-manual-run"
                ]["spec"]
                self.assertEqual(binding["validationActions"], ["Deny"])
                self.assertEqual(
                    binding["paramRef"],
                    {
                        "namespace": "example",
                        "name": name,
                        "parameterNotFoundAction": "Deny",
                    },
                )
                self.assertEqual(
                    binding["matchResources"]["objectSelector"]["matchLabels"],
                    {"home-platform.hehmde.dev/manual-cronjob": name},
                )
            self.assertEqual(("Role", user) in docs, enabled)
            self.assertEqual(("RoleBinding", user) in docs, enabled)
        self.assertEqual(
            docs["RoleBinding", user]["subjects"],
            [{"name": user, "kind": "ServiceAccount", "namespace": "platform"}],
        )
        self.assertEqual(
            docs["Role", user]["rules"],
            [
                {
                    "apiGroups": ["batch"],
                    "resources": ["cronjobs"],
                    "verbs": ["get"],
                    "resourceNames": ["example-report", "example-summary"],
                },
                {
                    "apiGroups": ["batch"],
                    "resources": ["jobs"],
                    "verbs": ["list", "create"],
                },
            ],
        )
        guard = docs["ValidatingAdmissionPolicy", "example-protect-pod-creation"][
            "spec"
        ]["validations"][0]["expression"]
        self.assertIn("system:serviceaccount:platform:platform-atlas-runner", guard)
        self.assertIn(
            "request.operation == 'CREATE' && request.resource.resource == 'jobs'",
            guard,
        )
        self.assertNotIn("example-sync", guard)
        docs = self.render_paths({"web": {}, "sync": {"cronJob": job}}, routes)
        self.assertNotIn(("Role", user), docs)
        self.assertNotIn(
            user, str(docs["ValidatingAdmissionPolicy", "example-protect-pod-creation"])
        )

    def test_full_activation_with_mocked_cluster(self):
        origin = "https://platform-gateway.tail1234.ts.net"
        values = {
            "nameOverride": "example",
            "gateway": {
                "registration": {"enabled": True},
                "origin": origin,
                "originConfigKey": "ORIGIN",
                "logoutUrlConfigKey": "LOGOUT",
                "routesEnabled": True,
                "routes": [
                    {"path": "/", "type": "ui", "component": "frontend"},
                    {"path": "/api", "type": "api", "component": "backend"},
                ],
                "policyConfigured": True,
            },
            "infrastructure": {
                "useNameConventions": True,
                "media": {"enabled": True, "quota": "1GiB"},
            },
            "applicationConfig": {"enabled": True, "data": {}},
            "componentDefaults": {
                "replicas": 1,
                "service": {"port": 80, "targetPort": 8080},
                "image": {"tag": "test"},
            },
            "components": {
                "backend": {
                    "image": {"repository": "example/backend"},
                    "config": {"uses": ["media", "gateway"]},
                },
                "frontend": {"image": {"repository": "example/frontend"}},
                "summary": {
                    "image": {"repository": "example/summary"},
                    "cronJob": {
                        "schedule": "0 3 * * *",
                        "timeZone": "Etc/UTC",
                        "allowManualRun": True,
                    },
                },
            },
        }
        path = pathlib.Path(self.temp.name) / "activation-values.yaml"
        path.write_text(yaml.safe_dump(values), encoding="utf-8")
        (self.chart / "templates/test-digest.yaml").write_text(
            'apiVersion: v1\nkind: ConfigMap\nmetadata: {name: debug-blueprint}\ndata:\n  raw: {{ include "application.gatewayBlueprint" . | replace "\\r\\n" "\\n" | toJson }}\n',
            encoding="utf-8",
        )
        result = subprocess.run(
            [
                "helm",
                "template",
                "example",
                str(self.chart),
                "-n",
                "example",
                "-f",
                str(path),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        app_resources = [r for r in yaml.safe_load_all(result.stdout) if r]
        slot = next(
            r
            for r in app_resources
            if r["kind"] == "ConfigMap"
            and r["metadata"]["name"] == "platform-application-registration"
        )
        debug = next(
            r
            for r in app_resources
            if r["kind"] == "ConfigMap" and r["metadata"]["name"] == "debug-blueprint"
        )
        self.assertEqual(slot["data"]["application.yaml"], debug["data"]["raw"])
        owner = {
            "meta.helm.sh/release-name": "example",
            "meta.helm.sh/release-namespace": "example",
        }
        slot["metadata"]["annotations"].update(owner)
        policies, bindings = {}, {}
        for resource in app_resources:
            if resource["kind"] in (
                "ValidatingAdmissionPolicy",
                "ValidatingAdmissionPolicyBinding",
            ):
                resource["metadata"]["annotations"] = owner
                (
                    policies
                    if resource["kind"] == "ValidatingAdmissionPolicy"
                    else bindings
                )[resource["metadata"]["name"]] = resource
        flags = [
            "--set",
            "identity.authentik.enabled=true",
            "--set",
            "identity.authentik.applicationRegistrationGuardEnabled=true",
            "--set",
            "identity.authentik.sharedGatewayProvider=true",
            "--set",
            "identity.authentik.baseUrl=" + origin,
            "--set",
            "identity.authentik.policyConfigured=true",
            "--set",
            "authorization.enabled=true",
            "--set",
            "authorization.domain=" + origin[8:],
            "--set",
            "authorization.authHost=" + origin[8:],
            "--set",
            "authorization.tailscale.enabled=true",
            "--set",
            "authorization.tailscale.httpsIngress=true",
            "--set",
            "authorization.tailscale.isolationAcknowledged=true",
        ]
        result = subprocess.run(
            [
                "helm",
                "template",
                "platform",
                str(PLATFORM),
                "-n",
                "platform",
                "-f",
                str(ROOT / "tests/gateway-neutral-values.yaml"),
                *flags,
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        shared = [r for r in yaml.safe_load_all(result.stdout) if r]

        def resource(kind, name):
            return next(
                r for r in shared if r["kind"] == kind and r["metadata"]["name"] == name
            )

        guard = resource(
            "ValidatingAdmissionPolicy", "platform-protect-application-registration"
        )
        binding = resource(
            "ValidatingAdmissionPolicyBinding",
            "platform-protect-application-registration",
        )
        routing = resource("ValidatingAdmissionPolicy", "platform-protect-routing")
        routing_binding = resource(
            "ValidatingAdmissionPolicyBinding", "platform-protect-routing"
        )
        worker = resource("Deployment", "platform-authentik-worker")
        worker["metadata"]["generation"] = 2
        worker["status"] = {
            "availableReplicas": 1,
            "updatedReplicas": 1,
            "observedGeneration": 2,
        }
        worker["spec"]["template"]["spec"]["volumes"][0]["projected"]["sources"].append(
            {
                "configMap": {
                    "name": "platform-application-registration",
                    "optional": True,
                    "items": [
                        {
                            "key": "application.yaml",
                            "path": "application-registered.yaml",
                        }
                    ],
                }
            }
        )
        portal = {
            "spec": {"ingressClassName": "traefik", "rules": [{"host": origin[8:]}]}
        }
        isolation = {
            "spec": {
                "podSelector": {"matchLabels": {"app.kubernetes.io/name": "traefik"}},
                "policyTypes": ["Ingress"],
                "ingress": [
                    {
                        "from": [
                            {
                                "namespaceSelector": {
                                    "matchLabels": {
                                        "kubernetes.io/metadata.name": "tailscale"
                                    }
                                },
                                "podSelector": {
                                    "matchLabels": {
                                        "home-platform.hehmde.dev/gateway-proxy": "platform-gateway"
                                    }
                                },
                            }
                        ],
                        "ports": [{"protocol": "TCP", "port": "web"}],
                    }
                ],
            }
        }
        values.update(
            {
                "testGuard": guard,
                "testBinding": binding,
                "testWorker": worker,
                "testSlot": slot,
                "testRouting": routing,
                "testRoutingBinding": routing_binding,
                "testPortal": portal,
                "testIsolation": isolation,
                "testPolicies": policies,
                "testBindings": bindings,
            }
        )
        values["gateway"]["acknowledgedBlueprintSha256"] = hashlib.sha256(
            slot["data"]["application.yaml"].encode()
        ).hexdigest()
        chart = pathlib.Path(self.temp.name) / "activation"
        shutil.copytree(CHART, chart)
        substitutions = {
            'lookup "admissionregistration.k8s.io/v1" "ValidatingAdmissionPolicy" "" "platform-protect-application-registration"': 'index .Values "testGuard"',
            'lookup "admissionregistration.k8s.io/v1" "ValidatingAdmissionPolicyBinding" "" "platform-protect-application-registration"': 'index .Values "testBinding"',
            'lookup "apps/v1" "Deployment" "platform" "platform-authentik-worker"': 'index .Values "testWorker"',
            'lookup "v1" "ConfigMap" "platform" (print "platform-application-registration" $suffix)': 'index .Values "testSlot"',
            'lookup "admissionregistration.k8s.io/v1" "ValidatingAdmissionPolicy" "" "platform-protect-routing"': 'index .Values "testRouting"',
            'lookup "admissionregistration.k8s.io/v1" "ValidatingAdmissionPolicyBinding" "" "platform-protect-routing"': 'index .Values "testRoutingBinding"',
            'lookup "networking.k8s.io/v1" "Ingress" "platform" "platform-authentik-portal"': 'index .Values "testPortal"',
            'lookup "networking.k8s.io/v1" "NetworkPolicy" "kube-system" "platform-traefik-gateway-only"': 'index .Values "testIsolation"',
            'lookup "admissionregistration.k8s.io/v1" "ValidatingAdmissionPolicy" "" $name': "index $.Values.testPolicies $name",
            'lookup "admissionregistration.k8s.io/v1" "ValidatingAdmissionPolicyBinding" "" $name': "index $.Values.testBindings $name",
        }
        substitutions['lookup "traefik.io/v1alpha1" "IngressRoute" "" ""'] = (
            'index .Values "testRouters" | default dict'
        )
        substitutions['lookup "networking.k8s.io/v1" "Ingress" "" ""'] = (
            'index .Values "testIngresses" | default dict'
        )
        substitutions['lookup "v1" "ConfigMap" "platform" ""'] = (
            'index .Values "testMaps"'
        )
        for template in (
            "_gateway.tpl",
            "gateway-registration.yaml",
            "gateway-validation.yaml",
            "gateway-routes.yaml",
        ):
            file = chart / "templates" / template
            content = file.read_text(encoding="utf-8")
            for old, new in substitutions.items():
                content = content.replace(old, new)
            file.write_text(content, encoding="utf-8")

        def activate(v):
            path.write_text(yaml.safe_dump(v), encoding="utf-8")
            return subprocess.run(
                [
                    "helm",
                    "template",
                    "example",
                    str(chart),
                    "-n",
                    "example",
                    "-f",
                    str(path),
                ],
                capture_output=True,
                text=True,
            )

        okay = activate(values)
        self.assertEqual(okay.returncode, 0, okay.stderr)
        self.assertIn("name: application-ui", okay.stdout)
        self.assertIn("name: platform-atlas-runner", okay.stdout)
        for mutation in ("missing", "redirect", "allow", "selector", "bypass"):
            with self.subTest(manual_guard=mutation):
                altered = copy.deepcopy(values)
                name = "example-summary-manual-run"
                binding = altered["testBindings"][name]["spec"]
                if mutation == "missing":
                    del altered["testBindings"][name]
                elif mutation == "redirect":
                    binding["paramRef"]["name"] = "example-other"
                elif mutation == "allow":
                    binding["paramRef"]["parameterNotFoundAction"] = "Allow"
                elif mutation == "selector":
                    binding["matchResources"]["objectSelector"]["matchLabels"] = {}
                else:
                    altered["testPolicies"][name]["spec"]["validations"][1][
                        "expression"
                    ] = "true"
                self.assertIn(name, activate(altered).stderr)
        altered = copy.deepcopy(values)
        altered["gateway"]["iconPng"] = png_icon()
        self.assertIn("blueprint has changed", activate(altered).stderr)
        altered = copy.deepcopy(values)
        altered["testPolicies"]["example-protect-network"]["spec"]["validations"][0][
            "expression"
        ] = "true"
        self.assertNotEqual(activate(altered).returncode, 0)
        altered = copy.deepcopy(values)
        altered["testSlot"]["data"]["application.yaml"] += "\n# changed"
        self.assertNotEqual(activate(altered).returncode, 0)

        # Exercise the complete activation path with the installed platform checks
        # separately covered by test_application_reconciler_hook.
        validation = chart / "templates/gateway-validation.yaml"
        text = validation.read_text(encoding="utf-8").replace(
            '{{- if .Values.gateway.automaticReconciliation }}{{ fail "automatic reconciliation activation is pending security verification" }}{{ end }}',
            "",
        )
        text = text.replace(
            'lookup "v1" "ConfigMap" "platform" (print "platform-authentik-reconciler-evidence" $suffix)',
            'index .Values "testEvidence"',
        )
        text = text.replace('"revision" .Release.Revision', '"revision" 2')
        validation.write_text(text, encoding="utf-8")
        job = chart / "templates/gateway-reconcile-job.yaml"
        job.write_text(
            job.read_text(encoding="utf-8").replace(
                '{{- include "application.requireReconcilerPlatform" . }}', ""
            ),
            encoding="utf-8",
        )
        checks = chart / "templates/_gateway-reconciler-checks.tpl"
        checks.write_text(
            checks.read_text(encoding="utf-8").replace(
                'lookup "v1" "ConfigMap" "platform" "platform-authentik-reconciler-code"',
                'index .Values "testCode"',
            ),
            encoding="utf-8",
        )
        code = (
            (PLATFORM / "files/authentik_gateway.py")
            .read_text(encoding="utf-8")
            .rstrip("\n")
        )
        automatic = copy.deepcopy(values)
        automatic["testCode"] = {"data": {"authentik_gateway.py": code}}
        automatic["gateway"]["automaticReconciliation"] = True
        automatic["testSlot"]["metadata"].update(
            {"uid": "slot-uid", "resourceVersion": "10"}
        )
        automatic["testEvidence"] = {
            "data": {
                "state": "verified",
                "sha256": values["gateway"]["acknowledgedBlueprintSha256"],
                "slug": "example",
                "origin": origin,
                "slot-uid": "slot-uid",
                "slot-resource-version": "10",
                "release": "example",
                "namespace": "example",
                "revision": "1",
            }
        }
        automatic["testEvidence"]["data"].update(
            {
                "code-sha256": hashlib.sha256(code.encode()).hexdigest(),
                "provider-id": "42",
                "outpost-id": "01234567-89ab-cdef-0123-456789abcdef",
            }
        )
        okay = activate(automatic)
        self.assertEqual(okay.returncode, 0, okay.stderr)
        self.assertIn("name: application-ui", okay.stdout)
        changed = copy.deepcopy(automatic)
        changed["gateway"]["routes"][1]["targetPath"] = "/different"
        self.assertNotEqual(activate(changed).returncode, 0)
        moved = copy.deepcopy(automatic)
        moved["gateway"]["basePath"] = "/elsewhere"
        self.assertIn("gateway.basePath changed", activate(moved).stderr)
        occupied = copy.deepcopy(automatic)
        occupied["testIngresses"] = {
            "items": [
                {
                    "metadata": {"namespace": "other"},
                    "spec": {
                        "rules": [
                            {
                                "host": origin[8:],
                                "http": {"paths": [{"path": "/example/occupied"}]},
                            }
                        ]
                    },
                }
            ]
        }
        self.assertIn("conflicts with an existing ingress", activate(occupied).stderr)
        ingress = occupied["testIngresses"]["items"][0]
        ingress["metadata"]["annotations"] = {
            "traefik.ingress.kubernetes.io/router.priority": "10000"
        }
        rule = ingress["spec"]["rules"][0]
        rule["http"]["paths"] = [{"path": "/", "pathType": "Prefix"}]
        for domain in (origin[8:], "*." + origin[8:].split(".", 1)[1], ""):
            rule["host"] = domain
            self.assertIn(
                "conflicts with an existing ingress", activate(occupied).stderr
            )
        ingress["spec"]["ingressClassName"] = "tailscale"
        self.assertEqual(activate(occupied).returncode, 0)
        ingress["spec"]["ingressClassName"] = "traefik"
        ingress["metadata"] = {
            "namespace": "platform",
            "name": "platform-authentik-portal",
            "annotations": {
                "meta.helm.sh/release-name": "home-platform",
                "meta.helm.sh/release-namespace": "platform",
            },
        }
        rule["host"] = origin[8:]
        rule["http"]["paths"][0]["backend"] = {
            "service": {"name": "platform-authentik", "port": {"number": 9000}}
        }
        self.assertEqual(activate(occupied).returncode, 0)
        ingress["metadata"]["annotations"][
            "traefik.ingress.kubernetes.io/router.priority"
        ] = "10000"
        self.assertIn("unverified shared portal ingress", activate(occupied).stderr)
        occupied = copy.deepcopy(automatic)
        occupied["testRouters"] = {
            "items": [
                {
                    "metadata": {"namespace": "other"},
                    "spec": {
                        "routes": [
                            {
                                "match": f"Host(`{origin[8:]}`) && (Path(`/example`) || PathPrefix(`/example/`))"
                            }
                        ]
                    },
                }
            ]
        }
        self.assertIn(
            "conflicts with an existing IngressRoute", activate(occupied).stderr
        )
        occupied["testRouters"]["items"][0]["spec"]["routes"][0]["match"] = (
            f"Host(`{origin[8:]}`) && (Path(`/example-two/api`) || PathPrefix(`/example-two/api/`))"
        )
        self.assertEqual(activate(occupied).returncode, 0)
        tampered = copy.deepcopy(automatic)
        tampered["testCode"]["data"]["authentik_gateway.py"] = "unreviewed"
        tampered["testEvidence"]["data"]["code-sha256"] = hashlib.sha256(
            b"unreviewed"
        ).hexdigest()
        self.assertIn("differs from the reviewed version", activate(tampered).stderr)
        self.check_api_only_activation(activate, copy.deepcopy(automatic))
        for field, value in (
            ("state", "pending"),
            ("code-sha256", "0" * 64),
            ("revision", "0"),
            ("slot-resource-version", "9"),
            ("origin", "https://wrong.ts.net"),
        ):
            altered = copy.deepcopy(automatic)
            altered["testEvidence"]["data"][field] = value
            self.assertNotEqual(activate(altered).returncode, 0, field)

        # A second release shares the host, with its own blueprint, hook and evidence.
        second = copy.deepcopy(automatic)
        first = copy.deepcopy(slot)
        first["metadata"]["annotations"] = {
            "meta.helm.sh/release-name": "first",
            "meta.helm.sh/release-namespace": "first",
        }
        first["data"]["application.yaml"] = first["data"]["application.yaml"].replace(
            "example", "first"
        )
        second["testMaps"] = {"items": [first]}
        first["metadata"]["annotations"]["home-platform.hehmde.dev/gateway-path"] = (
            "/example"
        )
        self.assertIn("gateway.basePath is owned", activate(second).stderr)
        first["metadata"]["annotations"]["home-platform.hehmde.dev/gateway-path"] = (
            "/first"
        )
        self.assertIn("registrationCapacity", activate(second).stderr)
        second["testWorker"]["spec"]["template"]["spec"]["volumes"][0]["projected"][
            "sources"
        ].append(
            {
                "configMap": {
                    "name": "platform-application-registration-1",
                    "optional": True,
                    "items": [
                        {
                            "key": "application.yaml",
                            "path": "application-registered-1.yaml",
                        }
                    ],
                }
            }
        )
        second["testSlot"]["metadata"]["name"] += "-1"
        second["testPortal"]["spec"]["rules"][0]["host"] = "portal.tail1234.ts.net"
        self.assertIn("shared portal host", activate(second).stderr)
        second["testPortal"]["spec"]["rules"][0]["host"] = origin[8:]
        rendered = activate(second)
        self.assertEqual(rendered.returncode, 0, rendered.stderr)
        resources = {
            r["metadata"]["name"]: r for r in yaml.safe_load_all(rendered.stdout) if r
        }
        self.assertIn("platform-application-registration-1", resources)
        self.assertIn("platform-strip-media-1", resources)
        self.assertIn("platform-signed-media-1", resources)
        self.assertIn(
            "platform-media-sandbox-1",
            resources["platform-signed-media-1"]["metadata"]["annotations"][
                "traefik.ingress.kubernetes.io/router.middlewares"
            ],
        )
        self.assertTrue(
            resources["platform-media-sandbox-1"]["spec"]["headers"][
                "contentTypeNosniff"
            ]
        )
        for route, route_path in (
            ("application-ui", "/example"),
            ("application-api", "/example/api"),
            ("platform-signed-media-1", "/signed-media/example"),
        ):
            spec = resources[route]["spec"]
            if "routes" in spec:
                self.assertEqual(spec["entryPoints"], ["web"])
                self.assertIn(
                    f"Host(`{origin[8:]}`) && (Path(`{route_path}`)",
                    spec["routes"][0]["match"],
                )
                continue
            self.assertEqual(spec["ingressClassName"], "traefik")
            self.assertEqual(spec["rules"][0]["host"], origin[8:])
            self.assertEqual(spec["rules"][0]["http"]["paths"][0]["path"], route_path)
        self.assertNotIn("platform-app-gateway-example", resources)
        self.assertNotIn("platform-app-outpost-example", resources)
        config = resources["example-platform-contract"]["data"]
        self.assertEqual(config["ORIGIN"], origin)
        self.assertEqual(config["LOGOUT"], origin + "/outpost.goauthentik.io/sign_out")

        def digest(manifest):
            deployment = next(
                obj
                for obj in yaml.safe_load_all(manifest)
                if obj
                and obj["kind"] == "Deployment"
                and obj["metadata"]["name"] == "example-backend"
            )
            return deployment["spec"]["template"]["metadata"]["annotations"][
                "home-platform.hehmde.dev/config-sha256"
            ]

        updated = copy.deepcopy(second)
        updated["applicationConfig"]["data"]["NEW_SETTING"] = "new value"
        self.assertNotEqual(digest(rendered.stdout), digest(activate(updated).stdout))
        self.assertEqual(digest(rendered.stdout), digest(activate(second).stdout))
        pod = resources["platform-authentik-reconcile-1"]["spec"]["template"]["spec"]
        self.assertEqual(
            pod["volumes"][0]["configMap"]["name"], "platform-authentik-reconciler-code"
        )
        args = resources["platform-authentik-reconcile-1"]["spec"]["template"]["spec"][
            "containers"
        ][0]["args"]
        self.assertEqual(args[args.index("--slot-index") + 1], "1")
        self.assertNotIn("--api-only", args)
        second["testMaps"]["items"] = [second["testSlot"]]
        self.assertIn("platform-application-registration-1", activate(second).stdout)
        second["testMaps"]["items"] = [first]
        first["data"]["application.yaml"] = first["data"]["application.yaml"].replace(
            "first", "example"
        )
        self.assertIn("owned by another release", activate(second).stderr)

    def check_api_only_activation(self, activate, values):
        gateway = values["gateway"]
        for key in ("originConfigKey", "logoutUrlConfigKey"):
            del gateway[key]
        del values["applicationConfig"]
        del values["infrastructure"]["media"]
        values["components"] = {"api": {"image": {"repository": "example/api"}}}
        values["componentDefaults"]["service"] = {"port": 81, "targetPort": 8181}
        gateway["routesEnabled"] = False
        gateway["routes"] = [{"type": "api", "path": "/api", "component": "api"}]

        def render():
            result = activate(values)
            self.assertEqual(result.returncode, 0, result.stderr)
            objects = [r for r in yaml.safe_load_all(result.stdout) if r]
            policies = {
                r["metadata"]["name"]: r["spec"]
                for r in objects
                if r["kind"] == "NetworkPolicy"
            }
            self.assertEqual(policies["platform-application-egress"]["egress"], [])
            hook = next(
                r
                for r in objects
                if r["kind"] == "Job"
                and r["metadata"]["name"] == "platform-authentik-reconcile"
            )
            self.assertIn(
                "--api-only", hook["spec"]["template"]["spec"]["containers"][0]["args"]
            )
            return objects, policies.get(
                "platform-gateway-to-api", policies["platform-gateway-only"]
            )["ingress"]

        closed, ingress = render()
        # Re-registration without the worker replaces the namespace guard.
        pod_guard = "example-protect-pod-creation"
        values["testPolicies"][pod_guard]["spec"] = next(
            obj["spec"]
            for obj in closed
            if obj["kind"] == "ValidatingAdmissionPolicy"
            and obj["metadata"]["name"] == pod_guard
        )
        self.assertFalse(ingress)
        self.assertFalse(any(r["kind"] in ("Ingress", "IngressRoute") for r in closed))
        registration = next(
            r
            for r in closed
            if r["metadata"]["name"] == "platform-application-registration"
        )
        blueprint = registration["data"]["application.yaml"]
        destination = urllib.parse.quote(gateway["origin"] + "/example/api", safe="")
        self.assertIn(
            f'meta_launch_url: "{gateway["origin"]}/outpost.goauthentik.io/start?rd={destination}"',
            blueprint,
        )
        values["testSlot"]["data"] = registration["data"]
        gateway["routesEnabled"] = True
        # Evidence for a UI registration cannot activate the new API blueprint.
        self.assertNotEqual(activate(values).returncode, 0)
        values["testEvidence"]["data"]["sha256"] = hashlib.sha256(
            blueprint.encode()
        ).hexdigest()
        opened, ingress = render()
        self.assertEqual(ingress[0]["ports"], [{"protocol": "TCP", "port": 8181}])
        self.assertEqual(
            ingress[0]["from"][0]["podSelector"]["matchLabels"],
            {"app.kubernetes.io/name": "traefik"},
        )
        route = next(
            r
            for r in opened
            if r["kind"] == "IngressRoute"
            and r["metadata"]["name"] == "application-api"
        )
        (rule,) = route["spec"]["routes"]
        self.assertIn(
            f"Host(`{gateway['origin'][8:]}`) && (Path(`/example/api`)", rule["match"]
        )
        self.assertEqual(rule["services"], [{"name": "example-api", "port": 81}])
        chain = [m["name"] for m in rule["middlewares"]]
        steps = (
            "api-errors",
            "clear-identity",
            "api-request",
            "forward-auth",
            "app-access",
            "strip-application",
        )
        self.assertEqual(
            chain,
            [f"platform-{step}" for step in steps],
        )
        middleware = {
            r["metadata"]["name"]: r["spec"]
            for r in opened
            if r["kind"] == "Middleware"
        }
        self.assertEqual(
            middleware["platform-strip-application"]["stripPrefix"]["prefixes"],
            ["/example"],
        )
        self.assertFalse(any("media" in name for name in middleware))

    def test_policy_verifier_rejects_tampering(self):
        rendered = self.render()
        self.assertEqual(rendered.returncode, 0, rendered.stderr)
        policy = next(
            r
            for r in yaml.safe_load_all(rendered.stdout)
            if r
            and r["kind"] == "ValidatingAdmissionPolicy"
            and r["metadata"]["name"] == "example-protect-network"
        )
        actual = copy.deepcopy(policy)
        actual["spec"]["matchConstraints"].update(
            {"matchPolicy": "Equivalent", "namespaceSelector": {}, "objectSelector": {}}
        )
        for rule in actual["spec"]["matchConstraints"]["resourceRules"]:
            rule["scope"] = "*"
        binding = {
            "spec": {
                "policyName": "example-protect-network",
                "validationActions": ["Deny"],
            }
        }
        testfile = self.chart / "templates/test-verifier.yaml"
        testfile.write_text(
            '{{ include "application.verifyGatewayPolicy" (dict "actual" .Values.testActual "expected" .Values.testExpected "binding" .Values.testBinding) }}\n',
            encoding="utf-8",
        )
        path = pathlib.Path(self.temp.name) / "verify.yaml"

        def verify(actual_value, binding_value=binding):
            path.write_text(
                yaml.safe_dump(
                    {
                        "testActual": actual_value,
                        "testExpected": policy,
                        "testBinding": binding_value,
                    }
                ),
                encoding="utf-8",
            )
            return subprocess.run(
                [
                    "helm",
                    "template",
                    "example",
                    str(self.chart),
                    "-n",
                    "example",
                    "-f",
                    str(path),
                ],
                capture_output=True,
                text=True,
            )

        self.assertEqual(verify(actual).returncode, 0)
        changes = []
        x = copy.deepcopy(actual)
        x["spec"]["validations"][0]["expression"] = "true"
        changes.append(x)
        x = copy.deepcopy(actual)
        x["spec"]["matchConditions"][0]["expression"] = "false"
        changes.append(x)
        x = copy.deepcopy(actual)
        x["spec"]["matchConstraints"]["resourceRules"][0]["resources"] = ["pods"]
        changes.append(x)
        x = copy.deepcopy(actual)
        x["spec"]["matchConstraints"]["resourceRules"][0]["resourceNames"] = [
            "unrelated"
        ]
        changes.append(x)
        x = copy.deepcopy(actual)
        x["spec"]["matchConstraints"]["namespaceSelector"] = {
            "matchLabels": {"bypass": "yes"}
        }
        changes.append(x)
        for changed in changes:
            self.assertNotEqual(verify(changed).returncode, 0)
        narrow = {
            "spec": {
                "policyName": "example-protect-network",
                "validationActions": ["Deny"],
                "matchResources": {
                    "namespaceSelector": {"matchLabels": {"skip": "true"}}
                },
            }
        }
        self.assertNotEqual(verify(actual, narrow).returncode, 0)

    def test_platform_routing_guard_verifier_rejects_tampering(self):
        flags = [
            "--set",
            "identity.authentik.enabled=true",
            "--set",
            "identity.authentik.baseUrl=https://platform-gateway.tail1234.ts.net",
            "--set",
            "identity.authentik.policyConfigured=true",
            "--set",
            "authorization.enabled=true",
            "--set",
            "authorization.domain=platform-gateway.tail1234.ts.net",
            "--set",
            "authorization.authHost=platform-gateway.tail1234.ts.net",
            "--set",
            "authorization.tailscale.enabled=true",
            "--set",
            "authorization.tailscale.httpsIngress=true",
            "--set",
            "authorization.tailscale.isolationAcknowledged=true",
        ]
        result = subprocess.run(
            [
                "helm",
                "template",
                "platform",
                str(PLATFORM),
                "-n",
                "platform",
                "-f",
                str(ROOT / "tests/gateway-neutral-values.yaml"),
                *flags,
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        policy = next(
            x
            for x in yaml.safe_load_all(result.stdout)
            if x
            and x["kind"] == "ValidatingAdmissionPolicy"
            and x["metadata"]["name"] == "platform-protect-routing"
        )
        actual = copy.deepcopy(policy)
        actual["spec"]["matchConstraints"].update(
            {"matchPolicy": "Equivalent", "namespaceSelector": {}, "objectSelector": {}}
        )
        for rule in actual["spec"]["matchConstraints"]["resourceRules"]:
            rule["scope"] = "*"
        binding = {
            "spec": {
                "policyName": "platform-protect-routing",
                "validationActions": ["Deny"],
            }
        }
        testfile = self.chart / "templates/test-routing-verifier.yaml"
        testfile.write_text(
            '{{ $expected := include "application.expectedRoutingPolicy" . | fromYaml }}{{ include "application.verifyGatewayPolicy" (dict "actual" .Values.testActual "expected" $expected "binding" .Values.testBinding) }}\n',
            encoding="utf-8",
        )
        path = pathlib.Path(self.temp.name) / "routing-verify.yaml"

        def verify(actual_value):
            path.write_text(
                yaml.safe_dump({"testActual": actual_value, "testBinding": binding}),
                encoding="utf-8",
            )
            return subprocess.run(
                [
                    "helm",
                    "template",
                    "example",
                    str(self.chart),
                    "-n",
                    "example",
                    "-f",
                    str(path),
                ],
                capture_output=True,
                text=True,
            )

        okay = verify(actual)
        self.assertEqual(okay.returncode, 0, okay.stderr)
        changed = copy.deepcopy(actual)
        changed["spec"]["validations"][0]["expression"] = "true"
        self.assertNotEqual(verify(changed).returncode, 0)
        changed = copy.deepcopy(actual)
        changed["spec"]["matchConstraints"]["resourceRules"][0]["operations"] = [
            "CREATE"
        ]
        self.assertNotEqual(verify(changed).returncode, 0)

    def test_mount_and_blueprint_acknowledgment_guards(self):
        harness = self.chart / "templates/test-slot.yaml"
        harness.write_text(
            '{{ if .Values.testWorker }}\n{{ if ne (include "application.registrationMounted" (dict "worker" .Values.testWorker "suffix" "")) "true" }}{{ fail "bad mount" }}{{ end }}\n{{ include "application.verifyBlueprintAcknowledgment" (dict "ack" .Values.testAck "live" .Values.testLive "desired" .Values.testDesired) }}\n{{ end }}\n',
            encoding="utf-8",
        )
        worker = {
            "spec": {
                "template": {
                    "spec": {
                        "volumes": [
                            {
                                "name": "blueprint",
                                "projected": {
                                    "sources": [
                                        {
                                            "configMap": {
                                                "name": "platform-application-registration",
                                                "optional": True,
                                                "items": [
                                                    {
                                                        "key": "application.yaml",
                                                        "path": "application-registered.yaml",
                                                    }
                                                ],
                                            }
                                        }
                                    ]
                                },
                            }
                        ],
                        "containers": [
                            {
                                "name": "authentik",
                                "volumeMounts": [
                                    {
                                        "name": "blueprint",
                                        "mountPath": "/blueprints/custom",
                                    }
                                ],
                            }
                        ],
                    }
                }
            }
        }
        payload = "version: 1\nentries: []"
        ack = hashlib.sha256(payload.encode()).hexdigest()
        path = pathlib.Path(self.temp.name) / "slot-test.yaml"

        def verify(worker_value, live=payload, desired=payload, digest=ack):
            path.write_text(
                yaml.safe_dump(
                    {
                        "testWorker": worker_value,
                        "testAck": digest,
                        "testLive": live,
                        "testDesired": desired,
                    }
                ),
                encoding="utf-8",
            )
            return subprocess.run(
                [
                    "helm",
                    "template",
                    "example",
                    str(self.chart),
                    "-n",
                    "example",
                    "-f",
                    str(path),
                ],
                capture_output=True,
                text=True,
            )

        okay = verify(worker)
        self.assertEqual(okay.returncode, 0, okay.stderr)
        wrong = copy.deepcopy(worker)
        wrong["spec"]["template"]["spec"]["containers"][0]["volumeMounts"][0][
            "mountPath"
        ] = "/tmp/other"
        self.assertNotEqual(verify(wrong).returncode, 0)
        wrong = copy.deepcopy(worker)
        wrong["spec"]["template"]["spec"]["volumes"][0]["projected"]["sources"][0][
            "configMap"
        ]["optional"] = False
        self.assertNotEqual(verify(wrong).returncode, 0)
        self.assertNotEqual(verify(worker, live="changed").returncode, 0)
        self.assertNotEqual(verify(worker, desired="changed").returncode, 0)
        self.assertNotEqual(verify(worker, digest="bad").returncode, 0)

    def test_component_config_matches_signed_media_route(self):
        flags = (
            "-f",
            str(ROOT / "tests/fixtures/application-publish-values.yaml"),
            "--set",
            "gateway.origin=https://platform-gateway.tail1234.ts.net",
            "--set",
            "gateway.routesEnabled=true,gateway.policyConfigured=true",
        )
        result = self.render(*flags)
        self.assertEqual(result.returncode, 0, result.stderr)
        resources = {
            (r["kind"], r["metadata"]["name"]): r
            for r in yaml.safe_load_all(result.stdout)
            if r
        }
        media = resources["Ingress", "platform-signed-media"]
        path = media["spec"]["rules"][0]["http"]["paths"][0]
        self.assertEqual(path["path"], "/signed-media/example")
        self.assertEqual(path["backend"]["service"]["name"], "silo")
        spec = resources["Deployment", "example-api"]["spec"]["template"]["spec"]
        env = {item["name"]: item.get("value") for item in spec["containers"][0]["env"]}
        self.assertEqual(env["MEDIA_PUBLIC_PATH_PREFIX"], path["path"])
        result = self.render(
            *flags, "--set", "components.api.config.uses={database,media}"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("name: platform-signed-media", result.stdout)

    def test_access_middleware_and_network(self):
        new = self.render_paths({"web": {}}, [{"component": "web", "type": "ui"}])
        check = new["Middleware", "platform-app-access"]["spec"]["forwardAuth"]
        self.assertEqual(
            check["address"],
            "http://platform-api-errors.example.svc.cluster.local:8081/authorize",
        )
        self.assertEqual(
            check["authRequestHeaders"], ["X-authentik-uid", "X-authentik-groups"]
        )
        policy = new[("NetworkPolicy", "platform-api-errors-ingress")]["spec"][
            "ingress"
        ][0]
        self.assertEqual([p["port"] for p in policy["ports"]], [8080, 8081])
        self.assertEqual(
            policy["from"][0]["podSelector"]["matchLabels"],
            {"app.kubernetes.io/name": "traefik"},
        )


if __name__ == "__main__":
    unittest.main()
