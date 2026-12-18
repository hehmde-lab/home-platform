"""Reconcile the providerless Atlas launcher inside Authentik's Django shell."""

import os
import re
from uuid import UUID

from authentik.core.models import Application
from authentik.policies.expression.models import ExpressionPolicy
from authentik.policies.models import Policy, PolicyBinding, PolicyBindingModel
from django.db import transaction

# Neither Authentik model has a managed field. Never adopt an unrelated record.
ATLAS_ID = UUID("775df2a4-10c9-4ecd-8796-45d443e48da0")
POLICY_ID = UUID("f33ae2ff-044c-43cb-95e8-62c00ff98754")
POLICY_NAME = "platform-atlas-administrator"


def configure_atlas(uid, launch_url, icon_enabled=False):
    if not re.fullmatch("[0-9a-f]{64}", uid):
        raise ValueError("Invalid administrator subject")
    if launch_url and not re.fullmatch(r"https://[a-z0-9.-]+/atlas/", launch_url):
        raise ValueError("Invalid Atlas launch URL")
    icon_url = (
        launch_url + ".well-known/app-icon.png" if launch_url and icon_enabled else ""
    )

    # A direct user binding disappears on account deletion. Keep the restriction
    # even when the original administrator no longer exists.
    expression = f'return request.user.is_active and request.user.uid == "{uid}"'
    with transaction.atomic():
        app = Application.objects.select_for_update().filter(slug="atlas").first()
        if app is None or app.pk != ATLAS_ID:
            if PolicyBindingModel.objects.filter(pk=ATLAS_ID).exists():
                raise RuntimeError("Atlas identifier already in use")
            if not launch_url:
                return
        policy = (
            ExpressionPolicy.objects.select_for_update()
            .filter(name=POLICY_NAME)
            .first()
        )
        if app is None and policy is None:
            # The parent records in Django multi-table inheritance must also
            # be new. Refuse an ID collision even if the object was renamed.
            if Policy.objects.filter(pk=POLICY_ID).exists():
                raise RuntimeError("Atlas policy identifier already in use")
            policy = ExpressionPolicy.objects.create(
                policy_uuid=POLICY_ID,
                policy_ptr_id=POLICY_ID,
                name=POLICY_NAME,
                expression=expression,
            )
            app = Application.objects.create(
                pbm_uuid=ATLAS_ID,
                policybindingmodel_ptr_id=ATLAS_ID,
                slug="atlas",
                name="Atlas",
                policy_engine_mode="all",
                meta_launch_url=launch_url,
                meta_icon=icon_url,
            )
            if app.pk != ATLAS_ID or policy.pk != POLICY_ID:
                raise RuntimeError("Unexpected Atlas application or policy identifier")
            PolicyBinding.objects.create(target=app, policy=policy, order=0)
            return

        if (
            app is None
            or app.pk != ATLAS_ID
            or app.name != "Atlas"
            or app.provider_id is not None
            or app.policy_engine_mode != "all"
            or policy is None
            or policy.pk != POLICY_ID
            or policy.expression != expression
        ):
            raise RuntimeError("Atlas application or policy ownership conflict")
        bindings = list(
            PolicyBinding.objects.including_expired()
            .select_for_update()
            .filter(target=app)
        )
        if len(bindings) != 1:
            raise RuntimeError("Expected exactly one Atlas policy binding")
        binding = bindings[0]
        if (
            binding.policy_id != POLICY_ID
            or binding.user_id is not None
            or binding.group_id is not None
            or binding.order != 0
            or not binding.enabled
            or binding.expiring
            or binding.negate
            or binding.failure_result
        ):
            raise RuntimeError("Unexpected Atlas administrator binding")

        hidden = not launch_url
        if (
            app.meta_launch_url != launch_url
            or app.meta_icon != icon_url
            or app.meta_hide != hidden
        ):
            app.meta_launch_url = launch_url
            app.meta_icon = icon_url
            app.meta_hide = hidden
            app.save(update_fields=["meta_launch_url", "meta_icon", "meta_hide"])


configure_atlas(
    os.environ["ATLAS_ADMIN_UID"],
    os.environ["ATLAS_LAUNCH_URL"],
    os.environ.get("ATLAS_ICON_ENABLED") == "true",
)
print("ATLAS_LAUNCHER_READY")
