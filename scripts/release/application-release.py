"""Validate kubectl, Helm and GitHub release data for setup-application.sh."""

import base64
from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
import stat
import sys
from urllib.parse import quote

DNS_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
CHART_VERSION = r"0\.[1-9][0-9]*\.[1-9][0-9]*"
COMMIT = r"[a-f0-9]{40}"


def encoded_values_ref(ref):
    # Validate Git ref syntax before encoding the entire name as one URL segment.
    if (
        ref == "@"
        or ref.startswith("-")
        or ref.endswith(".")
        or ".." in ref
        or "@{" in ref
        or not ref.isprintable()
        or any(char in " ~^:?*[\\" for char in ref)
        or any(
            not part or part.startswith(".") or part.endswith(".lock")
            for part in ref.split("/")
        )
    ):
        raise ValueError("Expected --values-ref with a branch, tag or commit SHA")
    return quote(ref, safe="")


def chart_identity(metadata, filename, requested):
    # Check the package capability before accepting any deployment overrides.
    if "  home-platform.hehmde.dev/api-routing: shared-v1" not in metadata.splitlines():
        raise ValueError("Select an application chart with shared API routing")
    # Helm emits normalized YAML. Inspect only top-level scalar identity fields.
    fields = {}
    for line in metadata.splitlines():
        key, _, value = line.partition(":")
        if key not in ("name", "version", "appVersion"):
            continue
        scalar = re.fullmatch(r"""(['"]?)([a-z0-9.]+)\1""", value.strip())
        if not scalar or key in fields:
            raise ValueError("Invalid application chart metadata")
        fields[key] = scalar[2]
    version = fields.get("version", "")
    source = fields.get("appVersion", "")
    if (
        fields.get("name") != "application"
        or not re.fullmatch(CHART_VERSION, version)
        or filename != f"application-{version}.tgz"
        or not re.fullmatch(COMMIT, source)
    ):
        raise ValueError("Invalid application chart identity")
    if requested and version != requested:
        raise ValueError("Downloaded chart does not match the requested version")
    return f"{version} {source}"


def portal_origin(ingress):
    spec = ingress["spec"]
    rules = spec["rules"]
    if spec.get("ingressClassName") != "traefik" or len(rules) != 1:
        raise ValueError("Expected a single Traefik portal rule")
    host = rules[0]["host"]
    if not re.fullmatch(rf"{DNS_LABEL}\.{DNS_LABEL}\.ts\.net", host):
        raise ValueError("Expected the Tailscale HTTPS portal hostname")
    return "https://" + host


def release_status(records, app, mode, target, source, registered_revision):
    if not isinstance(records, list) or len(records) > 1:
        raise ValueError("Unexpected Helm release listing")
    if not records:
        if mode == "activate":
            raise ValueError("Complete registration before activation")
        return ""
    record = records[0]
    if record["name"] != app or not record["chart"].startswith("application-"):
        raise ValueError("Unexpected Helm release")
    if record["status"] not in ("deployed", "failed"):
        raise ValueError("Resolve existing Helm state: " + record["status"])
    version = record["chart"].removeprefix("application-")
    if version == "0.1.0" and mode != "activate":
        # Local chart installs predate the private workflow versions.
        return record["status"]
    commit = record.get("app_version", "")
    if not re.fullmatch(CHART_VERSION, version) or not re.fullmatch(COMMIT, commit):
        raise ValueError(
            "Unrecognized installed application chart. Register a published chart before activation."
        )
    if mode == "activate":
        if record["status"] != "deployed":
            raise ValueError("Complete registration before activation")
        if target and version != target:
            raise ValueError("Activation requires the registered chart version")
        revision = record.get("revision", "")
        if not re.fullmatch(r"[1-9][0-9]*", revision):
            raise ValueError("Invalid Helm registration revision")
        if not source:
            return f"{version} {commit} {revision}"
        if registered_revision != revision:
            raise ValueError(
                "Registration changed during chart download. Verify the new revision before activation."
            )
    if tuple(map(int, version.split("."))) > tuple(map(int, target.split("."))):
        raise ValueError("Refusing to downgrade the installed application chart")
    if target == version and source != commit:
        raise ValueError("Application chart source differs from the installed version")
    return record["status"]


def active_routes(values, origin, mode, downtime):
    gateway = values["gateway"]
    # Inspect the installed revision before resetting values for a route migration.
    if isinstance(gateway.get("routes"), dict):
        enabled = gateway["routes"]["enabled"]
        if mode == "activate" or (enabled and downtime != "true"):
            raise ValueError(
                "Register the new gateway routes before activation. "
                "Use --allow-route-downtime for active routes."
            )
    else:
        enabled = gateway["routesEnabled"]
    if not isinstance(enabled, bool):
        raise ValueError("Cannot determine current gateway state")
    if gateway.get("origin") != origin and (
        mode == "activate" or (enabled and downtime != "true")
    ):
        raise ValueError(
            "Gateway origin changed. Register with routes closed before activation. "
            "Use --allow-route-downtime for active routes."
        )
    return str(enabled).lower()


def validate_run(run, sha):
    if (
        run["event"] != "workflow_dispatch"
        or run["head_branch"] != "main"
        or not re.fullmatch(COMMIT, run["head_sha"])
        or (sha and run["head_sha"] != sha)
    ):
        raise ValueError("Publication does not match the expected main commit")
    for key in ("id", "run_attempt"):
        if type(run[key]) is not int or run[key] < 1:
            raise ValueError("Invalid run metadata")
    if run["status"] == "completed":
        if not run["conclusion"]:
            raise ValueError("Missing publication conclusion")
        return
    if (
        run["status"]
        not in ("requested", "pending", "waiting", "queued", "in_progress")
        or run["conclusion"] is not None
    ):
        raise ValueError("Invalid publication status")


def selected_run(run, sha, expected_id=None):
    validate_run(run, sha)
    if expected_id is not None:
        if str(run["id"]) != expected_id:
            raise ValueError("Unexpected publication run ID")
        if run["status"] != "completed":
            return ""
    if run["conclusion"] != "success":
        raise ValueError(f"Publication run {run['id']} did not succeed")
    return f"{run['id']} {run['head_sha']} {run['run_attempt']} {run['html_url']}"


def find_publication(data, sha, unavailable_id=None):
    runs = data["workflow_runs"]
    if not isinstance(runs, list) or (not runs and data["total_count"] != 0):
        raise ValueError("Invalid publication list")
    if unavailable_id is None:
        if len(runs) > 1:
            raise ValueError("Expected at most one successful publication")
        return selected_run(runs[0], sha) if runs else ""
    for run in runs:
        validate_run(run, sha)
        if run["status"] != "completed":
            return run["id"]
        # A run can succeed between the two requests. Skip earlier releases
        # when the latest successful manifest was already missing or expired.
        if run["conclusion"] == "success" and run["id"] > int(unavailable_id or 0):
            return run["id"]
    return ""


def manifest_available(data):
    artifacts = data["artifacts"]
    if artifacts == [] and data["total_count"] == 0:
        return False
    if (
        not isinstance(artifacts, list)
        or len(artifacts) != 1
        or artifacts[0]["name"] != "release-manifest"
        or type(artifacts[0]["expired"]) is not bool
    ):
        raise ValueError("Invalid release-manifest artifact list")
    return not artifacts[0]["expired"]


def image_overrides(release, repo, sha, run, attempt):
    if (
        release.get("schemaVersion") != 1
        or release.get("source") != {"repository": repo, "sha": sha}
        or release.get("release") != f"run-{run}-{attempt}"
    ):
        raise ValueError("Release identity does not match the selected workflow run")
    components = release.get("components")
    if not isinstance(components, dict) or not components:
        raise ValueError("Invalid components")
    overrides = {}
    for name, item in components.items():
        expected = f"ghcr.io/{repo.lower()}/{name}"
        if (
            not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name)
            or item.get("repository") != expected
            or not re.fullmatch(r"sha256:[a-f0-9]{64}", item.get("digest", ""))
        ):
            raise ValueError("Invalid component record")
        overrides[name] = {"image": {"repository": expected, "digest": item["digest"]}}
    return {"components": overrides}


def preflight_settings(rendered):
    match = re.search(r'^  setting: "([A-Za-z0-9+/=]+)"$', rendered, re.M)
    if not match:
        raise ValueError("Cannot inspect application settings")
    return json.loads(base64.b64decode(match.group(1), validate=True))


def registry_secret(settings, manifest):
    if manifest:
        with open(manifest) as source:
            release = json.load(source)
        if set(settings["components"]) != set(release["components"]):
            raise ValueError("Release components do not match application values")
    registry = settings["registry"]
    if not isinstance(registry, dict) or not isinstance(registry.get("enabled"), bool):
        raise ValueError("Invalid registry configuration")
    if not registry["enabled"]:
        return ""
    name = registry.get("name")
    if (
        not isinstance(name, str)
        or len(name) > 253
        or not all(re.fullmatch(DNS_LABEL, label) for label in name.split("."))
    ):
        raise ValueError("Invalid registry Secret name")
    return name


def select_provision_images(tools, tmp):
    """Pin only the default helpers used by this registration's provisioning Jobs."""
    if not tools.get("jobs"):
        return
    overrides = {}
    for name, section, key, needed in (
        ("kubectl", "tooling", "kubectlImage", tools["database"] or tools["media"]),
        ("mc", "silo", "clientImage", tools["media"]),
    ):
        image = tools[name]
        if (
            needed
            and image.get("repository") == f"ghcr.io/hehmde-lab/home-platform/{name}"
            and image.get("tag") == "latest"
        ):
            from platform_image import latest_digest

            overrides[section] = {key: {"tag": latest_digest(name)}}
    if overrides:
        (tmp / "provision-images.json").write_text(json.dumps(overrides))


def write_icon(output, data):
    if data is not None:
        if not 0 < len(data) <= 32768:
            raise ValueError("gateway.icon must be a nonempty file of at most 32 KiB")
        if (
            not data.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
            or b"IDAT" not in data
            or not data.endswith(b"\x00\x00\x00\x00IEND\xaeB\x60\x82")
        ):
            raise ValueError("gateway.icon must be a PNG")
        for offset in (16, 20):
            if not 1 <= int.from_bytes(data[offset : offset + 4], "big") <= 256:
                raise ValueError("gateway.icon dimensions must be 1 to 256 pixels")
    encoded = base64.b64encode(data or b"").decode("ascii")
    output.write_text(json.dumps({"gateway": {"icon": None, "iconPng": encoded}}))


def select_icon(settings, tmp):
    path = settings.get("icon")
    if settings.get("iconPng") is not None:
        if path is not None:
            raise ValueError("Choose only one of gateway.icon and gateway.iconPng")
        return
    default = preflight_settings((tmp / "capabilities.yaml").read_text()).get("icon")
    if default is None:
        if path is not None:
            raise ValueError("Select an application chart with gateway.icon support")
        return
    required = path is not None
    if path == "":
        write_icon(tmp / "icon.json", None)
        return
    if not required:
        path = default
    if (
        not isinstance(path, str)
        or len(path) > 255
        or not re.fullmatch(
            r"(?:\./)?(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*\.png",
            path,
        )
    ):
        raise ValueError("Expected gateway.icon to be a relative PNG path")
    mode = "required" if required else "optional"
    (tmp / "icon-source").write_text(f"{mode} {path.removeprefix('./')}\n")


def read_local_icon(directory, path):
    if os.name == "nt":
        target = directory
        for part in path.split("/"):
            target /= part
            if target.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise ValueError("gateway.icon cannot follow links")
        if not target.is_file():
            raise ValueError("gateway.icon must be a regular file")
        with target.open("rb") as source:
            return source.read(32769)
    # On the managed host, do not follow even an intermediate symlink. Keep
    # each directory pinned while opening its child, including on rename.
    with ExitStack() as stack:
        parent = os.open(directory, os.O_DIRECTORY)
        stack.callback(os.close, parent)
        *folders, filename = path.split("/")
        for folder in folders:
            parent = os.open(folder, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            stack.callback(os.close, parent)
        fd = os.open(filename, os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        stack.callback(os.close, fd)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("gateway.icon must be a regular file")
        return os.read(fd, 32769)


def local_icon(values, path, mode, output):
    try:
        data = read_local_icon(Path(values).parent, path)
    except FileNotFoundError:
        if mode == "optional":
            return
        raise ValueError(f"Missing gateway.icon file: {path}") from None
    except OSError:
        raise ValueError(f"Cannot safely read gateway.icon file: {path}") from None
    write_icon(Path(output), data)


def github_icon(path, output):
    # gh api --include emits an HTTP status line and headers before the JSON.
    headers, separator, body = sys.stdin.read().replace("\r\n", "\n").partition("\n\n")
    if not separator or not re.match(r"HTTP/\S+ 200(?:\s|$)", headers):
        raise ValueError("Invalid GitHub response for gateway.icon")
    record = json.loads(body)
    if (
        not isinstance(record, dict)
        or record.get("type") != "file"
        or record.get("path") != path
        or record.get("encoding") != "base64"
    ):
        raise ValueError("Expected a PNG file for gateway.icon")
    data = base64.b64decode(record["content"].replace("\n", ""), validate=True)
    if len(data) != record["size"]:
        raise ValueError("Incomplete GitHub file for gateway.icon")
    write_icon(Path(output), data)


def main():
    command, *args = sys.argv[1:]
    sys.stdout.reconfigure(newline="\n")
    if command == "values-ref":
        print(encoded_values_ref(*args))
        return
    if command == "chart":
        print(chart_identity(sys.stdin.read(), *args))
        return
    if command == "settings":
        manifest, tmp = args
        settings = preflight_settings(sys.stdin.read())
        print(registry_secret(settings, manifest))
        select_icon(settings, Path(tmp))
        select_provision_images(settings.get("tools", {}), Path(tmp))
        return
    if command == "local-icon":
        local_icon(*args)
        return
    if command == "github-icon":
        github_icon(*args)
        return
    data = json.load(sys.stdin)
    if command == "portal":
        print(portal_origin(data))
    elif command == "release":
        print(release_status(data, *args))
    elif command == "gateway":
        print(active_routes(data, *args))
    elif command == "run":
        print(find_publication(data, *args))
    elif command == "poll":
        print(selected_run(data, *args))
    elif command == "artifact":
        print(str(manifest_available(data)).lower())
    elif command == "manifest":
        overrides = image_overrides(data, *args[:-1])
        with open(args[-1], "w") as output:
            json.dump(overrides, output)
        print(json.dumps(data, indent=2))
    else:
        raise ValueError("Unknown application release check")


if __name__ == "__main__":
    try:
        main()
    except (AttributeError, KeyError, TypeError, json.JSONDecodeError):
        sys.exit("Malformed application release data")
    except ValueError as error:
        sys.exit(str(error))
