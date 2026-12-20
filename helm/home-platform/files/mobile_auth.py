"""Private ForwardAuth. Only the gateway registration selects the app and issuer."""

import http.client
import json
import os
import re
from functools import lru_cache
from threading import Lock
from time import monotonic

import jwt

ORIGIN = os.environ["PLATFORM_ORIGIN"]
KEY_TTL = 3600
RETRY_INTERVAL = 30
MAX_JWKS_BYTES = 65536


class Denied(Exception):
    pass


class Unavailable(Exception):
    pass


def unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON member")
    return result


def fetch_keys(client):
    # Fixed in-cluster destination. No caller headers, credentials or redirects.
    headers = {"Host": ORIGIN.removeprefix("https://"), "X-Forwarded-Proto": "https"}
    connection = http.client.HTTPConnection("platform-authentik", 9000, timeout=4)
    try:
        connection.request("GET", f"/application/o/{client}/jwks/", headers=headers)
        response = connection.getresponse()
        if response.status != 200:
            raise Unavailable
        body = response.read(MAX_JWKS_BYTES + 1)
        if len(body) > MAX_JWKS_BYTES:
            raise Unavailable
        keys = json.loads(body, object_pairs_hook=unique_fields)["keys"]
    finally:
        connection.close()

    if not isinstance(keys, list) or not 1 <= len(keys) <= 16:
        raise Unavailable
    result = {}
    seen = set()
    for key in keys:
        kid = key["kid"]
        if not isinstance(kid, str) or not kid or kid in seen:
            raise Unavailable
        seen.add(kid)
        if key.get("use") == "enc":
            continue
        if (
            key.get("kty") != "RSA"
            or key.get("use", "sig") != "sig"
            or key.get("alg", "RS256") != "RS256"
            or "d" in key
        ):
            raise Unavailable
        result[kid] = jwt.PyJWK(key, algorithm="RS256").key
    if not result:
        raise Unavailable
    return result


class IssuerKeys:
    def __init__(self, client):
        self.client = client
        self.lock = Lock()
        self.keys = {}
        self.expires = self.retry_at = 0
        self.failed = False

    def resolve(self, kid):
        with self.lock:
            now = monotonic()
            if now < self.expires and kid in self.keys:
                return self.keys[kid]
            if now < self.retry_at:
                if self.failed or now >= self.expires:
                    raise Unavailable
                raise Denied
            # One refresh per issuer, even if every request presents a new kid.
            self.retry_at = now + RETRY_INTERVAL
            try:
                self.keys = fetch_keys(self.client)
            except Exception:
                self.failed = True
                raise Unavailable from None
            self.expires = now + KEY_TTL
            self.failed = False
            if kid not in self.keys:
                raise Denied
            return self.keys[kid]


# Issuer is a function of the fixed origin and registered client. Restart the
# listener after emergency key withdrawal to discard all in-memory keys.
issuer_keys = lru_cache(maxsize=128)(IssuerKeys)


def parse_segment(segment):
    data = jwt.utils.base64url_decode(segment).decode("utf-8")
    value = json.loads(data, object_pairs_hook=unique_fields)
    if not isinstance(value, dict):
        raise Denied
    return value


def verify_access_token(app, token):
    client = app + "-mobile"
    try:
        protected, payload, _ = token.split(".")
        header = parse_segment(protected)
        # Enforce JSON types before PyJWT coerces NumericDate fields.
        fields = parse_segment(payload)
        kid = header.get("kid")
        if (
            not isinstance(kid, str)
            or not re.fullmatch(r"[!-~]{1,128}", kid)
            or header != {"kid": kid, "alg": "RS256", "typ": "JWT"}
            or any(type(fields.get(k)) is not int for k in ("iat", "exp"))
            or ("nbf" in fields and type(fields["nbf"]) is not int)
            or not 0 < fields["exp"] - fields["iat"] <= 300
        ):
            raise Denied
        claims = jwt.decode(
            token,
            issuer_keys(client).resolve(kid),
            algorithms=["RS256"],
            issuer=f"{ORIGIN}/application/o/{client}/",
            audience=client,
            options={
                "strict_aud": True,
                "require": ["exp", "iat", "sub", "uid", "azp"],
            },
        )
    except (
        ValueError,
        TypeError,
        OverflowError,
        RecursionError,
        jwt.InvalidTokenError,
    ):
        raise Denied from None

    # Authentik 2026.8.5 to_access_token adds a fresh uid, azp and scope.
    # A same-client ID token can carry the same custom platform claims.
    uid = claims.get("platform_uid")
    scope = claims.get("scope")
    if (
        claims["azp"] != client
        or claims.get("platform_client") != client
        or "act" in claims
        or "cnf" in claims
        or not isinstance(claims["uid"], str)
        or not re.fullmatch("[A-Za-z0-9]{40}", claims["uid"])
        or not isinstance(uid, str)
        or not re.fullmatch("[a-f0-9]{64}", uid)
        or claims["sub"] != uid
        or not isinstance(scope, str)
        or sorted(scope.split(" "))
        != sorted(["openid", "offline_access", app + ".mobile"])
    ):
        raise Denied
    return claims


def authorize(app, token):
    claims = verify_access_token(app, token)
    groups = claims.get("platform_groups")
    apps = claims.get("platform_apps")
    if (
        claims.get("platform_active") is not True
        or not isinstance(apps, list)
        or not all(isinstance(value, str) for value in apps)
        or app not in apps
        or not isinstance(groups, list)
        or not all(isinstance(value, str) for value in groups)
        or app + "-users" not in groups
    ):
        raise PermissionError
    allowed = [
        app + suffix for suffix in ("-users", "-admins") if app + suffix in groups
    ]
    result = [
        ("X-Platform-Mobile", app + "-mobile"),
        ("X-authentik-uid", claims["platform_uid"]),
        ("X-authentik-groups", "|".join(allowed)),
    ]
    email = claims.get("platform_email")
    if email:
        if not isinstance(email, str) or not re.fullmatch("[!-~]{1,254}", email):
            raise Denied
        result.append(("X-authentik-email", email))
    name = claims.get("platform_name")
    if isinstance(name, str) and 0 < len(name) <= 255 and name.isprintable():
        # WSGI response strings map one-to-one to Latin-1 bytes on the wire.
        result.append(("X-authentik-name", name.encode("utf-8").decode("latin-1")))
    return result


def application(environ, start_response):
    route = re.fullmatch(r"/authorize/([a-z0-9]+(?:-[a-z0-9]+)*)", environ["PATH_INFO"])
    auth = environ.get("HTTP_AUTHORIZATION", "")
    # Gunicorn joins duplicate headers with commas, including empty values.
    if (
        not route
        or len(route[1]) > 63
        or "HTTP_COOKIE" in environ
        or "HTTP_ORIGIN" in environ
        or len(auth) > 16384
        or not re.fullmatch(
            r"Bearer [A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+", auth
        )
    ):
        start_response("401 Unauthorized", [])
        return []
    try:
        headers = authorize(route[1], auth[7:])
    except Denied:
        start_response("401 Unauthorized", [])
    except PermissionError:
        start_response("403 Forbidden", [])
    except Exception:
        # Keep credentials and provider payloads out of exception logs.
        start_response("503 Service Unavailable", [])
    else:
        start_response("204 No Content", headers)
    return []
