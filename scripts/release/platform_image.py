"""Resolve promoted Home Platform images using setup's Helm registry login."""

import base64
import http.client
import json
import os
import re
import sys
from contextlib import closing

REGISTRY = "ghcr.io"
IMAGES = ("atlas", "backup", "kubectl", "mc")
ACCEPT = ", ".join(
    (
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
        "application/vnd.docker.distribution.manifest.v2+json",
    )
)


def resolve(config, repository):
    auth = config["auths"][REGISTRY]["auth"]
    if not isinstance(auth, str) or b":" not in base64.b64decode(auth, validate=True):
        raise ValueError("Invalid Helm login")

    # Keep both credentials on the fixed registry host, even on redirects.
    with closing(http.client.HTTPSConnection(REGISTRY, timeout=20)) as conn:
        conn.request(
            "GET",
            f"/token?service={REGISTRY}&scope=repository:{repository}:pull",
            headers={"Authorization": f"Basic {auth}"},
        )
        with conn.getresponse() as response:
            if response.status != 200:
                raise ValueError("Image token request failed")
            token = json.loads(response.read(65536))["token"]
            if not isinstance(token, str) or not re.fullmatch(r"[!-~]+", token):
                raise ValueError("Invalid registry token")

        conn.request(
            "HEAD",
            f"/v2/{repository}/manifests/latest",
            headers={"Authorization": f"Bearer {token}", "Accept": ACCEPT},
        )
        with conn.getresponse() as response:
            digest = response.getheader("Docker-Content-Digest", "")
            if response.status != 200 or not re.fullmatch(
                r"sha256:[a-f0-9]{64}", digest
            ):
                raise ValueError("Invalid manifest response")
            return digest


def latest_digest(image):
    if image not in IMAGES:
        raise ValueError("Unknown Home Platform image")
    try:
        with open(os.environ["HELM_REGISTRY_CONFIG"], encoding="utf-8") as file:
            return resolve(json.load(file), f"hehmde-lab/home-platform/{image}")
    except (http.client.HTTPException, OSError, KeyError, TypeError, ValueError):
        # Registry errors and login data may contain credentials.
        sys.exit(
            f"Cannot resolve {image}:latest from GHCR. Check connectivity and the "
            f"Helm registry login's read:packages access to home-platform/{image}."
        )


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in IMAGES:
        sys.exit("Expected a Home Platform image name")
    name = sys.argv[1]
    print(f"{REGISTRY}/hehmde-lab/home-platform/{name}@{latest_digest(name)}")
