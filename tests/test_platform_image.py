"""Check the private registry boundary without sending network requests."""

import base64
import http.client
import json
import os
from pathlib import Path
import runpy
import unittest
from unittest.mock import MagicMock, mock_open, patch

latest_digest = runpy.run_path(
    str(Path(__file__).resolve().parents[1] / "scripts/release/platform_image.py")
)["latest_digest"]
LOGIN = base64.b64encode(b"fixture:private-password").decode()
CONFIG = {"auths": {"ghcr.io": {"auth": LOGIN}}}
DIGEST = "sha256:" + "9" * 64


def response(status=200, body=b'{"token":"private-bearer"}', digest=DIGEST):
    result = MagicMock(status=status)
    result.__enter__.return_value = result
    result.read.return_value = body
    result.getheader.return_value = digest
    return result


class PlatformImageTest(unittest.TestCase):
    def setUp(self):
        factory = self.enterContext(patch("http.client.HTTPSConnection"))
        self.factory = factory
        self.conn = factory.return_value
        self.enterContext(patch.dict(os.environ, HELM_REGISTRY_CONFIG="registry.json"))

    def run_resolver(self, config=CONFIG, image="atlas"):
        with patch("builtins.open", mock_open(read_data=json.dumps(config))):
            return latest_digest(image)

    def test_exchange_scoped_login_for_latest_manifest_digest(self):
        manifest = response()
        self.conn.getresponse.side_effect = [response(), manifest]
        self.assertEqual(self.run_resolver(), DIGEST)
        self.factory.assert_called_once_with("ghcr.io", timeout=20)
        auth, head = self.conn.request.call_args_list
        self.assertEqual(
            auth.args,
            (
                "GET",
                "/token?service=ghcr.io&scope=repository:hehmde-lab/home-platform/atlas:pull",
            ),
        )
        self.assertEqual(auth.kwargs["headers"], {"Authorization": "Basic " + LOGIN})
        self.assertEqual(
            head.args, ("HEAD", "/v2/hehmde-lab/home-platform/atlas/manifests/latest")
        )
        headers = head.kwargs["headers"]
        self.assertEqual(headers["Authorization"], "Bearer private-bearer")
        self.assertIn("application/vnd.oci.image.index.v1+json", headers["Accept"])
        manifest.getheader.assert_called_once_with("Docker-Content-Digest", "")
        self.conn.close.assert_called_once()

    def test_platform_packages_use_separate_pull_scopes(self):
        for name in ("backup", "mc", "kubectl"):
            with self.subTest(name=name):
                self.conn.reset_mock()
                self.conn.getresponse.side_effect = [response(), response()]
                self.assertEqual(self.run_resolver(image=name), DIGEST)
                auth, manifest = self.conn.request.call_args_list
                self.assertEqual(
                    auth.args[1],
                    f"/token?service=ghcr.io&scope=repository:hehmde-lab/home-platform/{name}:pull",
                )
                self.assertEqual(
                    manifest.args[1],
                    f"/v2/hehmde-lab/home-platform/{name}/manifests/latest",
                )

    def test_unknown_repository_never_reads_registry_login(self):
        with patch("builtins.open") as read:
            for name in ("", "example", "../mc", "backup:push", "mc&scope=extra"):
                with self.subTest(name=name), self.assertRaises(ValueError):
                    latest_digest(name)
            read.assert_not_called()
        self.factory.assert_not_called()

    def test_no_redirect_fallback_or_credential_disclosure(self):
        for responses in (
            [response(302)],
            [response(403)],
            [response(body=b"invalid")],
            [response(body=b'{"token":"bad\\nheader"}')],
            [response(), response(307)],
            [response(), response(404)],
            [response(), response(digest="")],
            [response(), response(digest=DIGEST + ",latest")],
            [http.client.HTTPException("private-bearer")],
            [TimeoutError("private-password")],
        ):
            with self.subTest(responses=responses):
                self.conn.reset_mock()
                self.conn.getresponse.side_effect = responses
                with self.assertRaises(SystemExit) as error:
                    self.run_resolver()
                self.assertEqual(self.conn.request.call_count, len(responses))
                self.assertIn("read:packages", str(error.exception))
                self.assertNotIn("private-", str(error.exception))
                self.assertNotIn(LOGIN, str(error.exception))

    def test_invalid_credentials_stop_before_network(self):
        for config in ({}, {"auths": {"ghcr.io": {"auth": "bad"}}}):
            with self.assertRaises(SystemExit):
                self.run_resolver(config)
        self.factory.assert_not_called()
