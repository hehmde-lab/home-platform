"""Validate Helm JSON for managed setup, returning only non-secret named state."""

import json
import re
import sys

ATLAS_IMAGE = r"ghcr\.io/hehmde-lab/home-platform/atlas@sha256:[a-f0-9]{64}"
ATLAS_LATEST = "ghcr.io/hehmde-lab/home-platform/atlas:latest"
BACKUP_IMAGE = r"ghcr\.io/hehmde-lab/home-platform/backup@sha256:[a-f0-9]{64}"
BACKUP_LATEST = "ghcr.io/hehmde-lab/home-platform/backup:latest"
ATLAS_CONFLICT = (
    'Upgrade "home-platform" failed: conflict occurred while applying object '
    "platform/platform-atlas apps/v1, Kind=Deployment: Apply failed with 1 conflict: "
    'conflict with "helm" using apps/v1: .spec.template.spec.containers[name="atlas"].image'
)
IMAGE_PATH = (
    "f:spec",
    "f:template",
    "f:spec",
    "f:containers",
    'k:{"name":"atlas"}',
    "f:image",
)


def check_version(chart, target):
    installed = re.fullmatch(
        r"home-platform-0\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)", chart
    )
    if not installed:
        raise ValueError("Unrecognized installed chart version.")
    if not re.fullmatch(r"0\.[1-9][0-9]*\.[1-9][0-9]*", target):
        raise ValueError("Invalid published chart version.")
    if tuple(map(int, installed.groups())) > tuple(map(int, target.split(".")[1:])):
        raise ValueError(
            "Published chart is older than the installed release; refusing downgrade."
        )


def verify_release(releases, target, managed, source="", architecture=""):
    if not isinstance(releases, list):
        raise ValueError("Invalid Helm release listing.")
    if not managed:
        if releases:
            raise ValueError(
                "Existing unmanaged Home Platform release; follow recovery guidance."
            )
        return ""
    if len(releases) != 1 or releases[0].get("name") != "home-platform":
        raise ValueError(
            "Cannot find the managed Home Platform release; follow recovery guidance."
        )
    release = releases[0]
    revision = str(release.get("revision", ""))
    if release.get("status") == "deployed":
        check_version(release["chart"], target)
        return ""
    failed_chart = release.get("chart", "")
    failed_source = release.get("app_version", "")
    if (
        architecture != "aarch64"
        or release.get("status") != "failed"
        or not re.fullmatch(r"home-platform-0\.[1-9][0-9]*\.[1-9][0-9]*", failed_chart)
        or not re.fullmatch("[a-f0-9]{40}", failed_source)
        or (failed_chart == "home-platform-" + target and failed_source != source)
        or not re.fullmatch("[a-f0-9]{40}", source)
        or not re.fullmatch("[1-9][0-9]*", revision)
    ):
        raise ValueError(
            "Home Platform is not deployed; inspect the failed or pending release."
        )
    check_version(failed_chart, target)
    return f"{revision} {failed_chart.removeprefix('home-platform-')} {failed_source}"


def recovery_revision(history, target, source, failed_revision):
    if not isinstance(history, list) or len(history) != 2:
        raise ValueError("Expected the two latest Home Platform revisions.")
    previous, failed = history
    if (
        failed_revision < 2
        or failed.get("revision") != failed_revision
        or failed.get("status") != "failed"
        or failed.get("description") != ATLAS_CONFLICT
        or failed.get("chart") != "home-platform-" + target
        or failed.get("app_version") != source
        or not re.fullmatch("[a-f0-9]{40}", source)
        or previous.get("status") != "deployed"
        or previous.get("revision") != failed_revision - 1
        or not re.fullmatch("[a-f0-9]{40}", previous.get("app_version", ""))
    ):
        raise ValueError("Home Platform is not deployed; inspect the failed release.")
    check_version(previous["chart"], target)
    return previous["revision"]


def managed_selection(values, overrides):
    atlas = values.get("atlas", {})
    saved = overrides.get("atlas", {})
    return (
        flag(atlas, "enabled", True)
        and flag(saved, "enabled", True)
        and atlas.get("image", "") == ""
        and saved.get("image", "") == ""
        and saved.get("managedImage", ATLAS_LATEST) == ATLAS_LATEST
    )


def managed_image(values, overrides):
    atlas = values.get("atlas", {})
    if not managed_selection(values, overrides) or not flag(atlas, "useManagedImage"):
        return ""
    image = atlas.get("managedImage", "")
    if image == ATLAS_LATEST:
        image = atlas.get("resolvedImage", "")
        if image == "":
            return ATLAS_LATEST
    if not re.fullmatch(ATLAS_IMAGE, image):
        raise ValueError("Invalid managed Atlas image.")
    return image


def failed_image(values, overrides, chart_default):
    """A floating chart records the digest selected for that specific setup."""
    image = managed_image(values, overrides)
    if (
        not re.fullmatch(ATLAS_IMAGE, image)
        or values["atlas"]["managedImage"] != chart_default
        or (
            chart_default == ATLAS_LATEST
            and overrides.get("atlas", {}).get("resolvedImage") != image
        )
    ):
        raise ValueError(
            "Failed release does not target the published managed Atlas image."
        )
    return image


def image_claims(meta):
    for index, entry in enumerate(meta.get("managedFields", [])):
        fields = entry.get("fieldsV1", {})
        for key in IMAGE_PATH:
            if key not in fields:
                break
            fields = fields[key]
        else:
            if fields != {}:
                raise ValueError("Malformed Atlas image field claim.")
            yield index, entry


def atlas_patch(deployment, expected_image, *, required=True):
    """Relinquish only the duplicate Helm Update claim. Helm applies the new image."""
    meta = deployment.get("metadata", {})
    claims = list(image_claims(meta))
    # A healthy release without duplicate Helm ownership follows normal Helm
    # upgrade rules. Recovery and post-patch verification require Apply.
    if not required:
        operations = {
            e.get("operation") for _, e in claims if e.get("manager") == "helm"
        }
        if not {"Apply", "Update"} <= operations:
            return []

    annotations = meta.get("annotations", {})
    if (
        deployment.get("apiVersion") != "apps/v1"
        or deployment.get("kind") != "Deployment"
        or meta.get("name") != "platform-atlas"
        or meta.get("namespace") != "platform"
        or meta.get("deletionTimestamp")
        or meta.get("labels", {}).get("app.kubernetes.io/managed-by") != "Helm"
        or annotations.get("meta.helm.sh/release-name") != "home-platform"
        or annotations.get("meta.helm.sh/release-namespace") != "platform"
        or not all(
            isinstance(meta.get(k), str) and meta[k] for k in ("uid", "resourceVersion")
        )
    ):
        raise ValueError("Unexpected Atlas Deployment ownership or identity.")
    containers = deployment["spec"]["template"]["spec"]["containers"]
    indices = [i for i, c in enumerate(containers) if c.get("name") == "atlas"]
    if (
        len(indices) != 1
        or (
            expected_image != ATLAS_LATEST
            and not re.fullmatch(ATLAS_IMAGE, expected_image)
        )
        or containers[indices[0]].get("image") != expected_image
    ):
        raise ValueError("Live Atlas image differs from the deployed managed image.")

    owners = {}
    for i, entry in claims:
        operation = entry.get("operation")
        if (
            entry.get("manager") != "helm"
            or entry.get("apiVersion") != "apps/v1"
            or entry.get("fieldsType") != "FieldsV1"
            or entry.get("subresource")
            or operation not in ("Apply", "Update")
            or operation in owners
        ):
            raise ValueError("Unexpected Atlas image field manager.")
        owners[operation] = i
    if "Apply" not in owners:
        raise ValueError("No Helm Apply owner for the Atlas image.")
    if "Update" not in owners:
        return []
    field = f"/metadata/managedFields/{owners['Update']}/fieldsV1/" + "/".join(
        IMAGE_PATH
    )
    return [
        {"op": "test", "path": "/metadata/uid", "value": meta["uid"]},
        {
            "op": "test",
            "path": "/metadata/resourceVersion",
            "value": meta["resourceVersion"],
        },
        {
            "op": "test",
            "path": f"/spec/template/spec/containers/{indices[0]}/image",
            "value": expected_image,
        },
        {"op": "remove", "path": field},
    ]


def flag(section, key, default=False):
    value = section.get(key, default)
    if not isinstance(value, bool):
        raise ValueError(f"Expected a boolean for stored {key}.")
    return value


def backup_state(values, overrides):
    backup = values.get("backup", {})
    enabled = flag(backup, "enabled")
    image = overrides.get("backup", {}).get("image", BACKUP_LATEST)
    if image != BACKUP_LATEST and not re.fullmatch(BACKUP_IMAGE, image):
        raise ValueError("Invalid backup image override.")
    return {
        "backup": enabled,
        "backup_pin": "" if image == BACKUP_LATEST else image,
        "legacy_backup": enabled and "resolvedImage" not in backup,
    }


def default_manual_runs(overrides, published_image):
    atlas = overrides.get("atlas", {})
    if not isinstance(atlas, dict):
        raise ValueError("Invalid stored Atlas overrides.")
    if "manualRunsEnabled" in atlas:
        flag(atlas, "manualRunsEnabled")
        return False
    image = atlas.get("image", "")
    managed = atlas.get("managedImage", published_image)
    if not isinstance(image, str) or not isinstance(managed, str):
        raise ValueError("Invalid stored Atlas image override.")
    return (image or managed) == published_image


def identity_state(values, gateway_name):
    identity = values.get("identity", {}).get("authentik", {})
    gateway = values.get("authorization", {})
    tailscale = gateway.get("tailscale", {})
    if identity.get("applicationBlueprint") or identity.get(
        "applicationBlueprintConfigMap"
    ):
        raise ValueError("Migrate legacy Authentik blueprints before managed setup.")
    enabled = flag(identity, "enabled")
    active = flag(gateway, "enabled")
    if active and not enabled:
        raise ValueError(
            "Disable and review the existing authorization gateway before initializing authentik."
        )
    if active and not flag(gateway, "applicationOwnedGateway"):
        raise ValueError(
            "Review and migrate legacy gateway ownership before managed setup."
        )
    origin = identity.get("baseUrl", "")
    if enabled:
        if not origin:
            raise ValueError(
                "Existing authentik origin is missing; inspect the release."
            )
        if not re.fullmatch(r"https://[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", origin):
            raise ValueError("Invalid stored Authentik origin.")
        if gateway_name and not origin.startswith(f"https://{gateway_name}."):
            raise ValueError(
                "Changing an existing authentik origin requires a separately reviewed Helm upgrade."
            )
    isolated = [
        flag(tailscale, k) for k in ("enabled", "httpsIngress", "isolationManaged")
    ]
    return {
        "origin": origin if enabled else "",
        "identity": enabled,
        "gateway": active,
        "slots": flag(identity, "applicationRegistrationSlotEnabled"),
        "isolated": all(isolated),
        "reconciler": flag(identity.get("reconciler", {}), "enabled"),
        "shared": flag(identity, "sharedGatewayProvider"),
        "published": flag(tailscale, "publishIngress", True),
    }


def main():
    data = json.load(sys.stdin)
    sys.stdout.reconfigure(newline="\n")
    if sys.argv[1] == "release":
        print(
            verify_release(
                data, sys.argv[2], sys.argv[3] == "true", sys.argv[4], sys.argv[5]
            )
        )
    elif sys.argv[1] == "history":
        print(recovery_revision(data, sys.argv[2], sys.argv[3], int(sys.argv[4])))
    elif sys.argv[1] == "deployed-chart":
        # First row of the verified release listing or two-revision history.
        release = data[0]
        check_version(release["chart"], sys.argv[2])
        source = release.get("app_version", "")
        if release.get("status") != "deployed" or not re.fullmatch(
            "[a-f0-9]{40}", source
        ):
            raise ValueError("Cannot verify the deployed backup chart.")
        print(release["chart"].removeprefix("home-platform-"), source)
    elif sys.argv[1] == "patch":
        patch = atlas_patch(data, sys.argv[2], required=sys.argv[3] != "optional")
        if patch:
            print(json.dumps(patch, separators=(",", ":")))
    elif sys.argv[1] == "failed-image":
        print(failed_image(*data, sys.argv[2]))
    elif sys.argv[1] == "state":
        values, overrides = data
        state = identity_state(values, sys.argv[2])
        state.update(backup_state(values, overrides))
        if sys.argv[3]:
            state["manual"] = default_manual_runs(overrides, sys.argv[3])
            state["managed"] = managed_selection(values, overrides)
            state["image"] = managed_image(values, overrides)
        # Bash reads fixed names and validated values as data, never as shell code.
        for key, value in state.items():
            print(f"{key}={str(value).lower()}")
    else:
        raise ValueError("Unknown release check.")


if __name__ == "__main__":
    try:
        main()
    except (AttributeError, KeyError, TypeError, json.JSONDecodeError):
        sys.exit("Malformed Helm release data; inspect the release.")
    except ValueError as error:
        sys.exit(str(error))
