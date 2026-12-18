import contextlib
import io
import json
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch


SCRIPT = (Path(__file__).parents[1] / "scripts/setup-home-platform.sh").read_text(
    encoding="utf-8"
)
CREDENTIALS = (
    Path(__file__).parents[1] / "scripts/lib/platform-credentials.sh"
).read_text(encoding="utf-8")
PYTHON = (
    Path(__file__).parents[1] / "scripts/tailscale/tailscale-bootstrap.py"
).read_text(encoding="utf-8")


class Response:
    def __init__(self, body, etag="same"):
        self.body = body
        self.headers = {"ETag": etag}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self):
        return self.body.encode()


class BootstrapTests(unittest.TestCase):
    def test_setup_invokes_external_bootstrap(self):
        self.assertIn(
            'python3 "$SCRIPT_DIR/tailscale/tailscale-bootstrap.py"', CREDENTIALS
        )
        self.assertLess(
            SCRIPT.index("Tailscale bootstrap script missing"),
            SCRIPT.index("kubectl create namespace"),
        )

    def test_preserves_policy_comments_and_stores_scoped_client(self):
        requests = []
        processes = []

        def urlopen(request, timeout):
            requests.append(request)
            if request.full_url.endswith("/acl") and request.method == "GET":
                if request.headers.get("Accept") == "application/hujson":
                    return Response(
                        '{\n // preserve this comment\n "tagOwners": {"tag:other": []},\n}'
                    )
                return Response('{"tagOwners": {"tag:other": []}}')
            if request.full_url.endswith("/keys"):
                return Response('{"id":"client-id","key":"secret-value"}')
            return Response("{}")

        def run(args, **kwargs):
            processes.append((args, kwargs))
            return subprocess.CompletedProcess(args, 0, stdout="")

        with (
            patch("getpass.getpass", return_value="bootstrap"),
            patch("urllib.request.urlopen", side_effect=urlopen),
            patch("subprocess.run", side_effect=run),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            exec(PYTHON, {})

        policy = next(
            r.data.decode()
            for r in requests
            if r.full_url.endswith("/acl") and r.method == "POST"
        )
        policy_request = next(
            r for r in requests if r.full_url.endswith("/acl") and r.method == "POST"
        )
        self.assertEqual(policy_request.headers.get("If-match"), "same")
        self.assertIn("// preserve this comment", policy)
        self.assertIn('"tag:k8s": ["tag:k8s-operator"]', policy)
        self.assertNotIn("tag:gugum", policy)
        post = next(r for r in requests if r.full_url.endswith("/keys"))
        payload = json.loads(post.data)
        self.assertEqual(payload["scopes"], ["services", "devices:core", "auth_keys"])
        self.assertEqual(payload["keyType"], "client")
        self.assertEqual(payload["tags"], ["tag:k8s-operator"])
        self.assertTrue(
            any(
                r.method == "POST"
                and r.full_url.endswith("/dns/preferences")
                and json.loads(r.data) == {"magicDNS": True}
                for r in requests
            )
        )
        self.assertTrue(
            any(
                r.method == "PATCH"
                and r.full_url.endswith("/settings")
                and json.loads(r.data) == {"httpsEnabled": True}
                for r in requests
            )
        )
        secret = json.loads(processes[-1][1]["input"])
        self.assertEqual(
            secret["stringData"],
            {"client_id": "client-id", "client_secret": "secret-value"},
        )
        self.assertFalse(any("secret-value" in str(p[0]) for p in processes))

    def test_conflicting_tag_ownership_does_not_change_tailnet(self):
        requests = []

        def urlopen(request, timeout):
            requests.append(request)
            if request.headers.get("Accept") == "application/hujson":
                return Response('{"tagOwners":{"tag:k8s":[]}}')
            return Response('{"tagOwners":{"tag:k8s":[]}}')

        with (
            patch("getpass.getpass", return_value="bootstrap"),
            patch("urllib.request.urlopen", side_effect=urlopen),
            self.assertRaises(SystemExit),
        ):
            exec(PYTHON, {})
        self.assertTrue(all(r.method == "GET" for r in requests))

    def test_policy_revision_change_is_not_overwritten(self):
        requests = []

        def urlopen(request, timeout):
            requests.append(request)
            return Response("{}", "first" if len(requests) == 1 else "second")

        with (
            patch("getpass.getpass", return_value="bootstrap"),
            patch("urllib.request.urlopen", side_effect=urlopen),
            self.assertRaises(SystemExit),
        ):
            exec(PYTHON, {})
        self.assertTrue(all(r.method == "GET" for r in requests))


if __name__ == "__main__":
    unittest.main()
