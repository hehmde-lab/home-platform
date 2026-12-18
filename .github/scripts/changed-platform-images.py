"""Select the platform image builds for one complete push."""

import json
import re
import subprocess
import sys

IMAGES = [
    {
        "image": "atlas",
        "context": "./images/atlas",
        "upstream": "https://github.com/hehmde-lab/home-platform",
    },
    {
        "image": "backup",
        "context": "./images/backup",
        "upstream": "https://github.com/hehmde-lab/home-platform",
    },
    {
        "image": "mc",
        "context": "./images/mc",
        "upstream": "https://github.com/minio/mc",
    },
    {
        "image": "kubectl",
        "context": "./images/kubectl",
        "upstream": "https://github.com/kubernetes/kubernetes",
    },
]
ZERO = "0" * 40


def changed_images(before, after):
    if not all(re.fullmatch("[0-9a-f]{40}", sha) for sha in (before, after)):
        raise SystemExit("Expected two full push commit IDs")
    if after == ZERO:
        return []
    if before == ZERO:
        # A newly created branch has no previous tree.
        before = (
            subprocess.check_output(
                ["git", "hash-object", "-t", "tree", "--stdin"], input=b""
            )
            .decode()
            .strip()
        )

    # Keep both sides of moves, including paths containing tabs and newlines.
    paths = subprocess.check_output(
        ["git", "diff", "--no-renames", "--name-only", "-z", before, after, "--"]
    ).split(b"\0")
    return [
        image
        for image in IMAGES
        if any(path.startswith(image["context"][2:].encode() + b"/") for path in paths)
    ]


if __name__ == "__main__":
    try:
        print(json.dumps(changed_images(*sys.argv[1:]), separators=(",", ":")))
    except subprocess.CalledProcessError:
        sys.exit("Cannot compare push revisions. No images selected.")
