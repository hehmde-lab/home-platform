import importlib.util
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

path = Path(__file__).resolve().parents[1] / "scripts/tailscale/tailscale-domain.py"
spec = importlib.util.spec_from_file_location("tailscale_domain", path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class DomainTests(unittest.TestCase):
    def device(self, suffix="tail123.ts.net", **kwargs):
        return {
            "hostname": "tailscale-operator",
            "name": "operator." + suffix,
            "tags": ["tag:k8s-operator"],
            **kwargs,
        }

    def test_valid_operator(self):
        self.assertEqual(module.domain_from_devices([self.device()]), "tail123.ts.net")

    def test_wrong_device_or_tag_is_not_trusted(self):
        for device in [self.device(hostname="other"), self.device(tags=["tag:k8s"])]:
            with self.assertRaises(ValueError):
                module.domain_from_devices([device])

    def test_missing_ambiguous_and_malformed_fail_closed(self):
        for devices in [
            [],
            [self.device(), self.device("other.ts.net")],
            [self.device(name="operator.bad.example.com")],
        ]:
            with self.assertRaises(ValueError):
                module.domain_from_devices(devices)

    def test_waits_for_operator_even_with_unrelated_devices(self):
        import base64
        import json

        secret = {
            "data": {
                key: base64.b64encode(b"value").decode()
                for key in ("client_id", "client_secret")
            }
        }
        responses = iter(
            [
                {"access_token": "fake"},
                {"devices": [self.device(hostname="other")]},
                {"devices": [self.device()]},
            ]
        )

        def response(*args, **kwargs):
            return BytesIO(json.dumps(next(responses)).encode())

        with (
            patch.object(
                module.subprocess,
                "check_output",
                return_value=json.dumps(secret).encode(),
            ),
            patch.object(module.urllib.request, "urlopen", side_effect=response),
            patch.object(module.time, "sleep") as sleep,
            patch("builtins.print") as output,
        ):
            module.main()
        sleep.assert_called_once_with(5)
        output.assert_called_once_with("tail123.ts.net")


if __name__ == "__main__":
    unittest.main()
