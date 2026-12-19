"""Private, per-repository credentials for setup-application.sh."""

import os
from pathlib import Path
import re
import stat
import sys
from tempfile import NamedTemporaryFile


def require_private(info, kind, permissions):
    if (
        info.st_uid != os.geteuid()
        or not kind(info.st_mode)
        or stat.S_IMODE(info.st_mode) != permissions
    ):
        raise ValueError("Unsafe GitHub release credential ownership or permissions")


def token_path(repository, save):
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise ValueError("Invalid repository")
    home = Path.home()
    directory = home / ".home-platform"
    if not save:
        # Existing CLI logins and one-off use do not require a private store.
        try:
            directory.lstat()
        except FileNotFoundError:
            return None
    info = home.lstat()
    if (
        not home.is_absolute()
        or home.resolve() != home
        or info.st_uid != os.geteuid()
        or info.st_mode & 0o022
    ):
        raise ValueError("Unsafe home directory for GitHub release credentials")

    # Check each parent before descending. Never follow symlinks or fix up
    # permissions on a directory that may already have been compromised.
    store = directory / "github"
    for folder in (directory, store):
        if save:
            folder.mkdir(mode=0o700, exist_ok=True)
        try:
            info = folder.lstat()
        except FileNotFoundError:
            if save:
                raise
            return None
        require_private(info, stat.S_ISDIR, 0o700)
    return store / (repository.lower().replace("/", "+") + ".token")


def main(command, repository):
    save = command == "save"
    path = token_path(repository, save)
    if path is None:
        return
    try:
        info = path.lstat()
    except FileNotFoundError:
        if not save:
            return
    else:
        require_private(info, stat.S_ISREG, 0o600)
        if info.st_nlink != 1:
            raise ValueError("Refusing linked GitHub release credentials")

    if save:
        tmp = NamedTemporaryFile(dir=path.parent, delete=False)
        try:
            with tmp:
                tmp.write(sys.stdin.buffer.read())
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)
    elif command == "read":
        sys.stdout.buffer.write(path.read_bytes())


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except (OSError, ValueError):
        sys.exit(
            "Cannot safely access GitHub release credentials under ~/.home-platform/github"
        )
