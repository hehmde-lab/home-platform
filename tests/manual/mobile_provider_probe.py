"""Run only inside a disposable Authentik 2026.8.5 worker with its own database.

Start an isolated PostgreSQL and worker with AUTHENTIK_POSTGRESQL__NAME=sharedprobe.
Wait for the default blueprints. Copy helm/application/templates/_gateway.tpl to
/tmp/gateway.tpl and mobile_auth.py and authentik_gateway.py from
helm/home-platform/files to /tmp/ in the disposable worker.
Pipe this file to ak shell -c "exec(__import__('sys').stdin.read())" in that worker.
The authorization code is seeded. Token requests use Django's anonymous client.
No raw token, key material or account details should appear in the output.
"""

import os
import secrets
import sys
from pathlib import Path
from textwrap import dedent
from unittest.mock import patch

import jwt
from authentik.core.models import Application, Group, User
from authentik.crypto.models import CertificateKeyPair
from authentik.flows.models import Flow
from authentik.providers.oauth2.models import (
    AuthorizationCode,
    OAuth2Provider,
    ScopeMapping,
)
from authentik.providers.oauth2.utils import pkce_s256_challenge
from authentik.root.middleware import SessionMiddleware
from django.conf import settings
from django.db import transaction
from django.test import Client
from django.utils import timezone
from rest_framework.test import APIClient

if os.environ.get("AUTHENTIK_POSTGRESQL__NAME") != "sharedprobe":
    raise RuntimeError("Use an isolated sharedprobe database")
os.environ["PLATFORM_ORIGIN"] = "https://integration.invalid"
sys.path.insert(0, "/tmp")
import authentik_gateway
import mobile_auth

expr = dedent(
    Path("/tmp/gateway.tpl")
    .read_text()
    .split("id: mobile-scope")[1]
    .split("expression: |\n")[1]
    .split("  - model:")[0]
).replace("{{ $app }}", "example")


def validate_userinfo(client, token, uid):
    info = client.get(
        "/application/o/userinfo/", secure=True, HTTP_AUTHORIZATION="Bearer " + token
    ).json()
    return (
        info["platform_uid"] == info["sub"] == uid
        and info["platform_client"] == "example-mobile"
    )


with transaction.atomic():
    key = CertificateKeyPair.objects.get(name="authentik Self-signed Certificate")
    callback = "lab.hehmde.mobile:/oauth2redirect/example"
    p = OAuth2Provider.objects.create(
        name="example-mobile",
        client_id="example-mobile",
        client_type="public",
        grant_types=["authorization_code", "refresh_token"],
        _redirect_uris=[
            dict(
                matching_mode="strict", redirect_uri_type="authorization", url=callback
            )
        ],
        authorization_flow=Flow.objects.get(
            slug="default-provider-authorization-explicit-consent"
        ),
        invalidation_flow=Flow.objects.get(slug="default-provider-invalidation-flow"),
        signing_key=key,
        include_claims_in_id_token=True,
        access_token_validity="minutes=5",
        refresh_token_validity="days=180",
        refresh_token_threshold="seconds=0",
        issuer_mode="per_provider",
        sub_mode="hashed_user_id",
    )
    primary = Application.objects.create(name="Example", slug="example")
    mobile = Application.objects.create(
        name="example-mobile",
        slug="example-mobile",
        provider=p,
        meta_launch_url="blank://blank",
    )
    mapping = ScopeMapping.objects.create(
        name="platform-example-mobile", scope_name="example.mobile", expression=expr
    )
    p.property_mappings.add(
        mapping,
        *ScopeMapping.objects.filter(
            managed__in=[
                "goauthentik.io/providers/oauth2/scope-openid",
                "goauthentik.io/providers/oauth2/scope-offline_access",
            ]
        ),
    )

    # Exercise the real API serializers with an ephemeral administrator.
    class Registration:
        def __init__(self):
            admin = User.objects.create(username="probe-admin")
            group = Group.objects.create(name="probe-admins", is_superuser=True)
            admin.groups.add(group)
            self.client = APIClient(HTTP_HOST="integration.invalid")
            self.client.force_authenticate(user=admin)

        def request(self, path):
            response = self.client.get("/api/v3/" + path, secure=True)
            print("PROBE registration", path.split("/")[0], response.status_code)
            assert response.status_code == 200
            return response.json()

    content = f'url: "{callback}"\n      expression: |\n' + "".join(
        "        " + line + "\n" for line in expr.splitlines()
    )
    authentik_gateway.verify_mobile_provider(
        Registration(), {"provider": p.pk, "slug": mobile.slug}, "example", content
    )

    u = User.objects.create(
        username="tester", name="Перевірка", email="example@example.invalid"
    )
    members, admins = [
        Group.objects.create(name="example-" + suffix) for suffix in ("users", "admins")
    ]
    u.groups.add(members, admins)
    # Seed a separate signed browser session. Token requests never share its cookies.
    browser = Client(HTTP_HOST="integration.invalid")
    browser.force_login(u)
    cookie = settings.SESSION_COOKIE_NAME
    browser.cookies[cookie] = SessionMiddleware.encode_session(
        browser.cookies[cookie].value, u
    )

    def check_browser():
        me = browser.get("/api/v3/core/users/me/", secure=True)
        assert me.status_code == 200 and me.wsgi_request.user.uid == u.uid
        print("PROBE browser session", me.status_code)

    check_browser()
    verifier = secrets.token_urlsafe(50)
    code = AuthorizationCode.objects.create(
        code=secrets.token_urlsafe(),
        nonce=secrets.token_urlsafe(),
        provider=p,
        user=u,
        auth_time=timezone.now(),
        scope=["openid", "offline_access", "example.mobile"],
        code_challenge_method="S256",
        code_challenge=pkce_s256_challenge(verifier),
    )
    c = Client(HTTP_HOST="integration.invalid")

    def exchange(**kwargs):
        response = c.post(
            "/application/o/token/", dict(client_id=p.client_id, **kwargs), secure=True
        )

        if (
            response.status_code == 400
            and response.json().get("error") == "invalid_grant"
        ):
            return None
        assert response.status_code == 200
        return response.json()

    tokens = exchange(
        grant_type="authorization_code",
        code=code.code,
        redirect_uri=callback,
        code_verifier=verifier,
    )
    discovery = c.get(
        "/application/o/example-mobile/.well-known/openid-configuration", secure=True
    ).json()
    print("PROBE discovery", discovery["issuer"], discovery["jwks_uri"])
    jwks = c.get("/application/o/example-mobile/jwks/", secure=True)
    print(
        "PROBE keys",
        [(k.get("alg"), k.get("use"), k.get("kty")) for k in jwks.json()["keys"]],
    )
    assert (
        discovery["issuer"]
        == os.environ["PLATFORM_ORIGIN"] + "/application/o/example-mobile/"
    )
    assert discovery["jwks_uri"] == discovery["issuer"] + "jwks/"
    assert validate_userinfo(c, tokens["access_token"], u.uid)
    with patch.object(mobile_auth.http.client, "HTTPConnection") as conn:
        response = conn.return_value.getresponse.return_value
        response.status = jwks.status_code
        response.read.return_value = jwks.content

        def validate(token):
            out = []
            mobile_auth.application(
                {
                    "PATH_INFO": "/authorize/example",
                    "HTTP_AUTHORIZATION": "Bearer " + token,
                },
                lambda status, headers: out.extend([status[:3], dict(headers)]),
            )
            return out[0], out[1].get("X-authentik-groups")

        for kind in ["access_token", "id_token"]:
            payload = jwt.decode(
                tokens[kind], key.public_key, algorithms=["RS256"], audience=p.client_id
            )
            print(
                "PROBE",
                kind,
                sorted(payload),
                payload.get("scope"),
                payload["exp"] - payload["iat"],
                payload.get("platform_uid") == u.uid,
                validate(tokens[kind]),
            )
            assert (
                payload["exp"] - payload["iat"] == 300
                and payload.get("platform_uid") == u.uid
            )
            assert validate(tokens[kind]) == (
                ("204", "example-users|example-admins")
                if kind == "access_token"
                else ("401", None)
            )
        assert validate(tokens["refresh_token"]) == ("401", None)
        original = tokens["access_token"]
        for state in [
            "no-admin",
            "admin-only",
            "withdrawn",
            "unregistered",
            "disabled",
            "inactive",
        ]:
            if state == "no-admin":
                u.groups.remove(admins)
            if state == "admin-only":
                u.groups.add(admins)
                u.groups.remove(members)
            if state == "withdrawn":
                u.groups.add(members)
                mobile.meta_launch_url = ""
                mobile.save()
            if state == "unregistered":
                mobile.meta_launch_url = "blank://blank"
                mobile.save()
                primary.slug = "retired"
                primary.save()
            if state == "disabled":
                primary.slug = "example"
                primary.save()
                mapping.scope_name = "example.disabled"
                mapping.expression = "return {}"
                mapping.save()
            if state == "inactive":
                mapping.scope_name = "example.mobile"
                mapping.expression = expr
                mapping.save()
                u.is_active = False
                u.save()
            prev = tokens["refresh_token"]
            tokens = exchange(grant_type="refresh_token", refresh_token=prev)
            if state == "inactive":
                assert tokens is None
                print("PROBE denied renewal", state)
                break
            assert tokens and prev != tokens["refresh_token"]
            check_browser()
            expected = {"no-admin": ("204", "example-users"), "disabled": ("401", None)}
            assert validate(tokens["access_token"]) == expected.get(
                state, ("403", None)
            )
            print(
                "PROBE",
                state,
                "rotated",
                prev != tokens["refresh_token"],
                validate(tokens["access_token"]),
            )
        print("PROBE original", validate(original), "fetches", conn.call_count)
        assert (
            validate(original) == ("204", "example-users|example-admins")
            and conn.call_count == 1
        )
    transaction.set_rollback(True)
