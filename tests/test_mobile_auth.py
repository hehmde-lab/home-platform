import importlib.util
import json
import os
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

try:
    import jwt
    from cryptography.hazmat.primitives.asymmetric import rsa
except ImportError:
    jwt = None


@unittest.skipUnless(jwt, "requires pyjwt[crypto] from the Authentik image")
class MobileAuthTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = (
            Path(__file__).resolve().parents[1]
            / "helm/home-platform/files/mobile_auth.py"
        )
        spec = importlib.util.spec_from_file_location("mobile_auth", path)
        cls.module = importlib.util.module_from_spec(spec)
        with patch.dict(os.environ, PLATFORM_ORIGIN="https://test.example"):
            spec.loader.exec_module(cls.module)
        cls.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.rotated = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.public = cls.jwk(cls.key, "signer")

    @staticmethod
    def jwk(key, kid):
        return dict(
            jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True),
            kid=kid,
            alg="RS256",
            use="sig",
        )

    def setUp(self):
        self.module.issuer_keys.cache_clear()
        self.clock = self.enterContext(
            patch.object(self.module, "monotonic", return_value=100)
        )
        connection = self.enterContext(
            patch.object(self.module.http.client, "HTTPConnection")
        )
        self.connection = connection.return_value
        self.response = self.connection.getresponse.return_value
        self.response.status = 200
        self.serve(self.public)
        now = int(time.time())
        self.claims = {
            "iss": "https://test.example/application/o/example-mobile/",
            "aud": "example-mobile",
            "azp": "example-mobile",
            "scope": "openid offline_access example.mobile",
            "sub": "a" * 64,
            "platform_uid": "a" * 64,
            "platform_groups": ["example-users", "other-admins"],
            "platform_apps": ["example"],
            "platform_active": True,
            "platform_client": "example-mobile",
            "iat": now,
            "exp": now + 300,
            "uid": "Z" * 40,
        }

    def serve(self, *keys):
        self.response.read.return_value = json.dumps({"keys": keys}).encode()

    def sign(self, claims=None, key=None, kid="signer", **headers):
        return "Bearer " + jwt.encode(
            self.claims if claims is None else claims,
            key or self.key,
            algorithm="RS256",
            headers={"kid": kid, **headers},
        )

    def request(self, auth=None, path="example", **extra):
        env = {
            "PATH_INFO": "/authorize/" + path,
            "HTTP_X_AUTHENTIK_UID": "b" * 64,
            "HTTP_X_AUTHENTIK_GROUPS": "example-admins",
            "HTTP_X_PLATFORM_MOBILE": "other-mobile",
            "HTTP_HOST": "evil.invalid",
            **extra,
        }
        if auth is not None:
            env["HTTP_AUTHORIZATION"] = auth
        result = []
        self.assertEqual(
            self.module.application(
                env, lambda status, headers: result.extend([status[:3], dict(headers)])
            ),
            [],
        )
        return result

    def test_approved_identity_only_no_warm_provider_calls(self):
        auth = self.sign(
            dict(
                self.claims, platform_name="Данило", platform_email="user@example.test"
            )
        )
        for _ in range(4):
            status, headers = self.request(auth)
            self.assertEqual(status, "204")
            self.assertEqual(
                headers,
                {
                    "X-Platform-Mobile": "example-mobile",
                    "X-authentik-uid": "a" * 64,
                    "X-authentik-groups": "example-users",
                    "X-authentik-name": "Данило".encode().decode("latin1"),
                    "X-authentik-email": "user@example.test",
                },
            )
        self.connection.request.assert_called_once_with(
            "GET",
            "/application/o/example-mobile/jwks/",
            headers={"Host": "test.example", "X-Forwarded-Proto": "https"},
        )

    def test_renewed_claims_lose_access_without_a_live_lookup(self):
        admin = self.sign(
            dict(self.claims, platform_groups=["example-users", "example-admins"])
        )
        self.assertEqual(
            self.request(admin)[1]["X-authentik-groups"], "example-users|example-admins"
        )
        self.assertEqual(
            self.request(self.sign())[1]["X-authentik-groups"], "example-users"
        )
        for revoked in (
            {"platform_active": False},
            {"platform_active": 1},
            {"platform_groups": ["example-users-extra"]},
            {"platform_groups": ["example-admins"]},
            {"platform_groups": "example-users"},
            {"platform_apps": ["other"]},
            {"platform_apps": "example"},
        ):
            self.assertEqual(
                self.request(self.sign(self.claims | revoked)), ["403", {}]
            )
        self.assertEqual(self.request(admin)[0], "204")  # valid until expiry
        self.assertEqual(self.connection.request.call_count, 1)

    def test_invalid_access_token(self):
        now = self.claims["iat"]
        for overrides in (
            {"iss": "https://other.example/"},
            {"aud": ["example-mobile"]},
            {"aud": "other-mobile"},
            {"azp": "other-mobile"},
            {"platform_client": "other-mobile"},
            {"scope": "openid"},
            {"scope": "openid offline_access example.mobile example.mobile"},
            {"scope": "openid offline_access other.mobile"},
            {"sub": "b" * 64},
            {"platform_uid": "bad"},
            {"uid": "a" * 64},
            {"act": {"sub": "other"}},
            {"cnf": {}},
            {"nbf": now + 50},
            {"iat": now + 30},
            {"exp": now + 301},
            {"exp": str(now + 300)},
            {"iat": now - 300, "exp": now},
            {"platform_email": "bad\r\nX-admin: true"},
        ):
            with self.subTest(overrides=overrides):
                self.assertEqual(
                    self.request(self.sign(self.claims | overrides)), ["401", {}]
                )
        for field in (
            "uid",
            "azp",
            "scope",
            "iss",
            "sub",
            "platform_uid",
            "iat",
            "exp",
        ):
            claims = self.claims.copy()
            claims.pop(field)
            self.assertEqual(self.request(self.sign(claims)), ["401", {}])
        # Same-client ID token with custom mapping claims, but no access-only fields.
        identity = {
            k: v for k, v in self.claims.items() if k not in ("uid", "azp", "scope")
        }
        self.assertEqual(self.request(self.sign(identity)), ["401", {}])
        self.assertEqual(self.request(self.sign(key=self.rotated)), ["401", {}])
        self.assertEqual(self.request(self.sign(), path="other"), ["401", {}])

    def test_ambiguous_inputs_never_fetch_keys(self):
        auth = self.sign()
        for extra in (
            {"HTTP_COOKIE": "session=x"},
            {"HTTP_COOKIE": ""},
            {"HTTP_ORIGIN": ""},
            {"HTTP_ORIGIN": "https://test.example"},
        ):
            self.assertEqual(self.request(auth, **extra), ["401", {}])
        for value in (
            None,
            "",
            "Bearer opaque",
            "Basic x",
            auth + ",",
            "," + auth,
            auth + "," + auth,
            self.sign(jku="https://evil.invalid/"),
            self.sign(typ="refresh_token"),
            "Bearer "
            + jwt.encode(
                self.claims, "x" * 32, algorithm="HS256", headers={"kid": "signer"}
            ),
        ):
            self.assertEqual(self.request(value), ["401", {}])
        for path in ("example/other", "../example", "a" * 64):
            self.assertEqual(self.request(auth, path=path), ["401", {}])
        self.connection.request.assert_not_called()

    def test_coalesced_cold_start_and_rate_limited_rotation(self):
        auth = self.sign()
        with ThreadPoolExecutor(max_workers=4) as executor:
            statuses = list(executor.map(lambda _: self.request(auth)[0], range(12)))
        self.assertEqual(statuses, ["204"] * 12)
        for i in range(6):
            self.assertEqual(self.request(self.sign(kid=f"missing{i}")), ["401", {}])
        self.assertEqual(self.connection.request.call_count, 1)
        self.clock.return_value += 30
        self.serve(self.jwk(self.rotated, "rotated"))
        new = self.sign(key=self.rotated, kid="rotated")
        self.assertEqual(self.request(new)[0], "204")
        self.assertEqual(self.request(auth), ["401", {}])
        self.assertEqual(self.connection.request.call_count, 2)

    def test_expired_and_emergency_invalidated_keys_cannot_authorize(self):
        auth = self.sign()
        self.assertEqual(self.request(auth)[0], "204")
        self.response.read.side_effect = TimeoutError()
        self.clock.return_value += 3599
        self.assertEqual(self.request(auth)[0], "204")
        self.clock.return_value += 1
        for _ in range(3):
            self.assertEqual(self.request(auth), ["503", {}])
        self.assertEqual(self.connection.request.call_count, 2)
        self.response.read.side_effect = None
        self.clock.return_value += 30
        self.assertEqual(self.request(auth)[0], "204")
        self.serve(self.jwk(self.rotated, "rotated"))
        self.module.issuer_keys.cache_clear()
        self.assertEqual(self.request(auth), ["401", {}])

    def test_unavailable_or_ambiguous_keys(self):
        for keys in (
            [],
            [self.public, self.public],
            [dict(self.public, use="enc"), self.public],
            [dict(self.public, kty="EC")],
            [dict(self.public, use="enc")],
            [dict(self.public, alg="RS512")],
            [dict(self.public, kid=f"key{i}") for i in range(17)],
        ):
            self.module.issuer_keys.cache_clear()
            self.serve(*keys)
            self.assertEqual(self.request(self.sign()), ["503", {}])
        self.module.issuer_keys.cache_clear()
        self.response.status = 302
        self.assertEqual(self.request(self.sign()), ["503", {}])
