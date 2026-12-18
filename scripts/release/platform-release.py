"""Validate Helm JSON for managed setup, returning only non-secret named state."""

import json
import re
import sys


def verify_release(releases, target, managed):
    if not isinstance(releases, list):
        raise ValueError("Invalid Helm release listing.")
    if not managed:
        if releases:
            raise ValueError(
                "Existing unmanaged Home Platform release; follow recovery guidance."
            )
        return
    if len(releases) != 1 or releases[0].get("name") != "home-platform":
        raise ValueError(
            "Cannot find the managed Home Platform release; follow recovery guidance."
        )
    release = releases[0]
    if release.get("status") != "deployed":
        raise ValueError(
            "Home Platform is not deployed; inspect the failed or pending release."
        )
    installed = re.fullmatch(
        r"home-platform-0\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)", release["chart"]
    )
    if not installed:
        raise ValueError("Unrecognized installed chart version.")
    if not re.fullmatch(r"0\.[1-9][0-9]*\.[1-9][0-9]*", target):
        raise ValueError("Invalid published chart version.")
    if tuple(map(int, installed.groups())) > tuple(map(int, target.split(".")[1:])):
        raise ValueError(
            "Published chart is older than the installed release; refusing downgrade."
        )


def flag(section, key, default=False):
    value = section.get(key, default)
    if not isinstance(value, bool):
        raise ValueError(f"Expected a boolean for stored {key}.")
    return value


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
    if sys.argv[1] == "release":
        verify_release(data, sys.argv[2], sys.argv[3] == "true")
    elif sys.argv[1] == "atlas":
        sys.stdout.reconfigure(newline="\n")
        print(str(default_manual_runs(data, sys.argv[2])).lower())
    elif sys.argv[1] == "identity":
        # Bash reads fixed names and validated values as data, never as shell code.
        sys.stdout.reconfigure(newline="\n")
        for key, value in identity_state(data, sys.argv[2]).items():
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
