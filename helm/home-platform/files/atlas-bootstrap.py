"""Run identity bootstrap, then reconcile the Atlas launcher on every upgrade."""

import os
import subprocess
import sys

import bootstrap


def ensure_atlas():
    launch_url = os.environ["ATLAS_LAUNCH_URL"]
    if launch_url and launch_url != os.environ["AUTHENTIK_WEB__BASE_URL"] + "/atlas/":
        raise RuntimeError("Atlas launcher must use the Authentik gateway")

    current = bootstrap.request("GET", bootstrap.CONFIG_PATH)
    uid = (current or {}).get("data", {}).get("administratorSubject")
    if not uid or not bootstrap.subject_matches(
        current, uid, os.environ["HELM_RELEASE"]
    ):
        raise RuntimeError("Cannot verify the retained platform administrator")

    secret = bootstrap.request("GET", bootstrap.SECRET_PATH)
    env = {
        **os.environ,
        "ATLAS_ADMIN_UID": uid,
        "AUTHENTIK_POSTGRESQL__HOST": "postgres",
        "AUTHENTIK_POSTGRESQL__NAME": "authentik",
        "AUTHENTIK_POSTGRESQL__USER": "authentik",
        "AUTHENTIK_POSTGRESQL__PASSWORD": bootstrap.decode(secret, "postgres-password"),
        "AUTHENTIK_SECRET_KEY": bootstrap.decode(secret, "secret-key"),
    }
    result = subprocess.run(
        ["ak", "shell", "-c", "exec(open('/bootstrap/atlas.py').read())"],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    if result.returncode or "ATLAS_LAUNCHER_READY" not in result.stdout.splitlines():
        raise RuntimeError("Verify Atlas launcher ownership and administrator policy")


if __name__ == "__main__":
    try:
        bootstrap.main()
        ensure_atlas()
    except Exception as error:
        print(f"Authentik bootstrap failed: {error}", file=sys.stderr)
        raise SystemExit(1)
