"""Executed by Authentik's Django shell inside the protected bootstrap Job."""

import hmac
import json
import secrets
import sys

from django.contrib.contenttypes.models import ContentType
from django.db import connection, transaction
from guardian.models import RoleModelPermission, RoleObjectPermission
from authentik.core.models import Token, User
from authentik.outposts.models import Outpost
from authentik.rbac.models import InitialPermissions, Role

NAME = "platform-authentik-reconciler"
MARK = "home-platform/reconciler/v1"
GLOBAL = {
    "authentik_blueprints.view_blueprintinstance",
    "authentik_core.view_application",
    "authentik_core.view_group",
    "authentik_providers_proxy.view_proxyprovider",
    "authentik_flows.view_flow",
    "authentik_policies.view_policybinding",
}
OBJECT = {"authentik_outposts.view_outpost", "authentik_outposts.change_outpost"}
MOBILE_READ = {
    "authentik_providers_oauth2.view_oauth2provider",
    "authentik_providers_oauth2.view_scopemapping",
    "authentik_policies_expression.view_expressionpolicy",
    "authentik_crypto.view_certificatekeypair",
}


def exactly_one(query):
    values = list(query[:2])
    if len(values) > 1:
        raise RuntimeError("ambiguous reconciler identity")
    return values[0] if values else None


def provision(existing_token):
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_try_advisory_xact_lock(hashtext(%s))", [MARK])
            if not cursor.fetchone()[0]:
                raise RuntimeError("another reconciler bootstrap is running")
        user = exactly_one(
            User.objects.select_for_update().filter(username__iexact=NAME)
        )
        role = exactly_one(Role.objects.select_for_update().filter(name__iexact=NAME))
        token = exactly_one(
            Token.objects.including_expired()
            .select_for_update()
            .filter(identifier__iexact=NAME)
        )
        outpost = exactly_one(
            Outpost.objects.select_for_update().filter(
                name__iexact="authentik Embedded Outpost"
            )
        )
        if (
            not outpost
            or outpost.name != "authentik Embedded Outpost"
            or outpost.type != "proxy"
        ):
            raise RuntimeError("embedded outpost is missing or ambiguous")
        if any(x is not None for x in (user, role, token)) and not all(
            x is not None for x in (user, role, token)
        ):
            raise RuntimeError("incomplete reconciler identity requires recovery")
        if user is None:
            if existing_token is not None:
                raise RuntimeError(
                    "existing reconciler Secret has no matching identity"
                )
            user = User.objects.create(
                username=NAME,
                name=NAME,
                type="service_account",
                attributes={"home_platform_managed": MARK},
            )
            user.set_unusable_password()
            user.save()
            role = Role.objects.create(name=NAME, managed=MARK)
            role.users.add(user)
            role.assign_perms(sorted(GLOBAL))
            role.assign_perms(sorted(OBJECT), outpost)
            token = Token.objects.create(
                identifier=NAME,
                managed=MARK,
                user=user,
                intent="api",
                expiring=False,
                key=secrets.token_urlsafe(48),
            )
        if (
            user.username != NAME
            or user.type != "service_account"
            or not user.is_active
            or user.is_superuser
            or user.attributes != {"home_platform_managed": MARK}
            or user.groups.exists()
            or role.name != NAME
            or role.managed != MARK
            or role.groups.exists()
            or list(role.users.values_list("pk", flat=True)) != [user.pk]
            or list(user.roles.values_list("pk", flat=True)) != [role.pk]
            or InitialPermissions.objects.filter(role=role).exists()
        ):
            raise RuntimeError(
                "reconciler account or role differs from the expected ownership"
            )
        global_grants = {
            app + "." + codename
            for app, codename in RoleModelPermission.objects.filter(
                role=role
            ).values_list("permission__content_type__app_label", "permission__codename")
        }
        outpost_ct = ContentType.objects.get_for_model(outpost).pk
        object_grants = {
            (app + "." + codename, ct, pk)
            for app, codename, ct, pk in RoleObjectPermission.objects.filter(
                role=role
            ).values_list(
                "permission__content_type__app_label",
                "permission__codename",
                "content_type_id",
                "object_pk",
            )
        }
        if global_grants not in (GLOBAL, GLOBAL | MOBILE_READ) or object_grants != {
            (p, outpost_ct, str(outpost.pk)) for p in OBJECT
        }:
            raise RuntimeError("reconciler permissions differ from the expected scope")
        if global_grants == GLOBAL:
            role.assign_perms(sorted(MOBILE_READ))
        tokens = Token.objects.including_expired().filter(user=user)
        if (
            token.identifier != NAME
            or token.managed != MARK
            or token.user_id != user.pk
            or token.intent != "api"
            or token.expiring
            or tokens.count() != 1
            or not token.key
            or len(token.key) > 4096
        ):
            raise RuntimeError("reconciler token differs from the expected identity")
        if existing_token is not None and not hmac.compare_digest(
            token.key, existing_token
        ):
            raise RuntimeError(
                "reconciler token and Secret differ; use recovery procedure"
            )
        return token.key


try:
    payload = json.loads(sys.stdin.read(8193))
    token = provision(payload.get("token"))
    print("RECONCILER_TOKEN:" + token)
except Exception:
    print("RECONCILER_BOOTSTRAP_FAILED", file=sys.stderr)
    raise SystemExit(1)
