"""Run python tests/manual/mobile_gateway.py with Helm, PyYAML and Docker.

Traefik's Kubernetes CRD provider and the real Gunicorn listener share an
isolated loopback network. Kubernetes list/watch, Outpost, JWKS and downstream
services are fixtures. No credentials, host ports or live cluster are needed.
"""

import http.client
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[2]
AUTHENTIK = "ghcr.io/goauthentik/server:2026.8.5@sha256:602227a86455d6772e3d16b7d852713c4f864f40df5df894abd1285bb53979a5"
TRAEFIK = "traefik:v3.6.13@sha256:34d5089d0b414945342848518b383f11f5b3a645504ed87b77ffeb9d683d0e48"


def render():
    sys.path.insert(0, str(ROOT / "tests"))
    from test_application_gateway_registration import RegistrationTest

    test = RegistrationTest()
    test.setUp()
    try:
        components = {"backend": {"config": {"uses": ["gateway"]}}, "web": {}}
        routes = [
            {"component": "backend", "type": "api", "path": "/api"},
            {"component": "web", "type": "ui", "path": "/"},
        ]
        resources = test.render_paths(
            components,
            routes,
            "--set",
            "gateway.mobile.enabled=true,gateway.mobile.component=backend,"
            "gateway.mobile.clientId=example-mobile,gateway.mobile.redirectUri=lab.hehmde.mobile:/oauth2redirect/example,"
            "gateway.basePath=/custom",
        )
        active = [
            r
            for (kind, _), r in resources.items()
            if kind in ("IngressRoute", "Middleware", "Service")
        ]
        # Exercise a browser-only base on the same services and browser middlewares.
        disabled = test.render_paths(
            components, routes, "--set", "gateway.basePath=/closed"
        )
        strip = "platform-strip-application"
        for (kind, name), resource in disabled.items():
            if kind == "IngressRoute" or (kind == "Middleware" and name == strip):
                resource["metadata"]["name"] = "closed-" + name
                for route in resource["spec"].get("routes", []):
                    for middleware in route["middlewares"]:
                        if middleware["name"] == strip:
                            middleware["name"] = "closed-" + strip
                active.append(resource)
        return active
    finally:
        test.doCleanups()


@contextmanager
def container(*args):
    identifier = subprocess.check_output(
        ["docker", "run", "-d", *args], text=True
    ).strip()
    try:
        yield identifier
    finally:
        subprocess.run(
            ["docker", "rm", "-f", identifier], check=True, stdout=subprocess.DEVNULL
        )


def run():
    with tempfile.TemporaryDirectory() as directory:
        Path(directory, "routes.json").write_text(
            json.dumps(render()), encoding="utf-8"
        )
        with (
            container(
                "--network",
                "none",
                "--platform",
                "linux/amd64",
                "-v",
                f"{directory}:/fixtures:ro",
                "-v",
                f"{ROOT / 'tests'}:/repo/tests:ro",
                "-v",
                f"{ROOT / 'helm/home-platform/files'}:/repo/helm/home-platform/files:ro",
                "--entrypoint",
                "python",
                AUTHENTIK,
                "-Bu",
                "/repo/tests/manual/mobile_gateway.py",
                "probe",
            ) as gateway,
            container(
                "--network",
                "container:" + gateway,
                TRAEFIK,
                "--entrypoints.web.address=:8090",
                "--providers.kubernetescrd.endpoint=http://127.0.0.1:8099",
                "--providers.kubernetescrd.namespaces=example",
            ) as proxy,
        ):
            try:
                status = subprocess.check_output(
                    ["docker", "wait", gateway], text=True, timeout=60
                )
                if status.strip() != "0":
                    raise RuntimeError("gateway probe failed")
            except Exception:
                subprocess.run(["docker", "logs", proxy])
                raise
            finally:
                subprocess.run(["docker", "logs", gateway])


def endpoint_fixtures():
    resources = json.loads(Path("/fixtures/routes.json").read_text())
    for resource in resources.copy():
        md = resource["metadata"]
        name = md["name"]
        md.update(resourceVersion="100", uid="fixture-" + name)
        spec = resource["spec"]
        if resource["kind"] == "Middleware" and "forwardAuth" in spec:
            forward = spec["forwardAuth"]
            port = {
                "platform-forward-auth": 8100,
                "platform-app-access": 8101,
                "platform-mobile-auth": 8080,
            }[name]
            forward["address"] = (
                f"http://127.0.0.1:{port}" + urlsplit(forward["address"]).path
            )
        if resource["kind"] == "Service":
            port = {
                "example-backend": 8088,
                "example-web": 8089,
                "platform-api-errors": 8102,
            }[name]
            spec.update(type="ClusterIP", clusterIP="10.1.1.10")
            ports = [
                dict(name=p["name"], protocol="TCP", port=port) for p in spec["ports"]
            ]
            resources.append(
                dict(
                    apiVersion="discovery.k8s.io/v1",
                    kind="EndpointSlice",
                    metadata=dict(
                        md,
                        name=name + "-ep",
                        labels={"kubernetes.io/service-name": name},
                    ),
                    addressType="IPv4",
                    endpoints=[
                        dict(addresses=["127.0.0.1"], conditions=dict(ready=True))
                    ],
                    ports=ports,
                )
            )
    return resources


class Fixture(BaseHTTPRequestHandler):
    backends = []
    resources = []

    def log_message(self, *args):
        pass

    def do_GET(self):
        port = self.server.server_port
        if port == 8099:
            kind = urlsplit(self.path).path.split("/")[-1]
            items = [r for r in self.resources if r["kind"].lower() + "s" == kind]
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            if "watch=true" in self.path:
                time.sleep(60)
                return
            self.wfile.write(
                json.dumps(
                    dict(metadata={"resourceVersion": "100"}, items=items)
                ).encode()
            )
        elif port == 8100:
            self.send_response(204)
            self.send_header("X-authentik-uid", "b" * 64)
            self.send_header("X-authentik-groups", "example-users")
            self.end_headers()
        elif port in (8101, 8102):
            self.send_response(204 if port == 8101 else 403)
            self.end_headers()
        else:
            self.backends.append(port)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(
                json.dumps(
                    [
                        self.path,
                        self.headers.get("X-Platform-Mobile"),
                        "Authorization" in self.headers,
                        "Cookie" in self.headers,
                        self.headers.get("X-authentik-uid"),
                        self.headers.get("X-authentik-name", "")
                        .encode("latin1")
                        .decode(),
                    ]
                ).encode()
            )


def request(headers, path="/custom/api/auth/me"):
    con = http.client.HTTPConnection("127.0.0.1", 8090, timeout=5)
    try:
        con.putrequest("GET", path, skip_host=True)
        con.putheader("Host", "platform-gateway.tail1234.ts.net")
        for k, v in headers:
            con.putheader(k, v)
        con.endheaders()
        response = con.getresponse()
        return response.status, response.read()
    finally:
        con.close()


def exercise(auth):
    for _ in range(160):
        try:
            if request([])[0] == 200:
                break
        except OSError:
            pass
        time.sleep(0.2)
    else:
        raise TimeoutError("Traefik routes unavailable")
    Fixture.backends.clear()
    a = ("Authorization", auth)
    spoof = [("X-Platform-Mobile", "evil-mobile"), ("X-authentik-uid", "c" * 64)]
    api = "/custom/api/auth/me"
    for label, headers, path, expected in [
        ("valid", [a, *spoof], api, 200),
        ("exact", [a], "/custom/api", 200),
        ("browser", [("Cookie", "abc=def"), *spoof], api, 200),
        ("empty", [("Authorization", "")], api, 401),
        ("malformed", [("Authorization", "Basic y")], api, 401),
        ("duplicate", [a, a], api, 401),
        ("empty second", [a, ("authorization", "")], api, 401),
        ("empty first", [("authorization", ""), a], api, 401),
        ("cookie", [a, ("Cookie", "x=y")], api, 401),
        ("empty cookie", [a, ("Cookie", "")], api, 401),
        ("origin", [a, ("Origin", "https://test.example")], api, 401),
        ("empty origin", [a, ("Origin", "")], api, 401),
        ("retired", [a], "/custom/mobile/v1/auth/me", 403),
        ("retired browser", [], "/custom/mobile/v1", 403),
        ("ui auth", [a], "/custom/", 403),
        ("ui", [], "/custom/", 200),
        ("disabled", [a], "/closed/api", 403),
        ("disabled mixed", [a, ("Cookie", "abc=def")], "/closed/api/auth/me", 403),
        ("disabled empty", [("Authorization", "")], "/closed/api/auth/me", 403),
        ("disabled browser", [("Cookie", "abc=def")], "/closed/api/auth/me", 200),
    ]:
        status, body = request(headers, path)
        print(label, status)
        assert status == expected, label
        if status == 200 and label != "ui":
            browser = label.endswith("browser")
            assert json.loads(body) == [
                path.removeprefix("/custom").removeprefix("/closed"),
                None if browser else "example-mobile",
                False,
                browser,
                ("b" if browser else "a") * 64,
                "" if browser else "Данило",
            ], label
    assert Fixture.backends == [8088, 8088, 8088, 8089, 8088]


def probe():
    sys.path.insert(0, "/repo/tests")
    from test_mobile_auth import MobileAuthTest

    MobileAuthTest.setUpClass()
    test = MobileAuthTest()
    test.setUp()
    try:
        auth = test.sign(dict(test.claims, platform_name="Данило"))
    finally:
        test.doCleanups()
    Path("/tmp/fixture.py").write_text(
        "import mobile_auth, jwt\n"
        f"mobile_auth.fetch_keys = lambda client: {{'signer':jwt.PyJWK({test.public!r},algorithm='RS256').key}}\n"
        "application=mobile_auth.application"
    )
    Fixture.resources = endpoint_fixtures()
    for port in (8099, 8100, 8101, 8102, 8088, 8089):
        server = ThreadingHTTPServer(("127.0.0.1", port), Fixture)
        threading.Thread(target=server.serve_forever, daemon=True).start()
    with subprocess.Popen(
        [
            sys.executable,
            "-m",
            "gunicorn",
            "--chdir",
            "/tmp",
            "--bind",
            "127.0.0.1:8080",
            "--preload",
            "--no-control-socket",
            "--graceful-timeout",
            "1",
            "--workers",
            "1",
            "--threads",
            "4",
            "fixture:application",
        ],
        env=dict(
            os.environ,
            PLATFORM_ORIGIN="https://test.example",
            PYTHONPATH="/repo/helm/home-platform/files",
        ),
    ) as gunicorn:
        try:
            exercise(auth)
        finally:
            gunicorn.terminate()
    before = Fixture.backends.copy()
    status, _ = request([("Authorization", auth)])
    print("validator unavailable", status)
    assert status >= 500 and before == Fixture.backends


if __name__ == "__main__":
    if sys.argv[1:] == ["probe"]:
        probe()
    else:
        run()
