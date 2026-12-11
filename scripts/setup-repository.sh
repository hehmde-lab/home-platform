#!/usr/bin/env bash
# Create or update a commit-pinned checkout with an ephemeral read-only GitHub token.
set -Eeuo pipefail
set +x
umask 077

[[ $EUID -ne 0 ]] || { echo 'Run as the Pi administrator, without sudo.' >&2; exit 1; }
[[ ${HOME:-} == /* ]] || { echo 'A valid home directory is required.' >&2; exit 1; }
[[ ${1:-} == --checkout && $# == 2 && $2 =~ ^[0-9a-f]{40}$ ]] || {
  echo 'Usage: bash scripts/setup-repository.sh --checkout <full-commit-id>' >&2; exit 1;
}
for tool in git python3; do
  command -v "$tool" >/dev/null || { echo "Missing prerequisite: $tool" >&2; exit 1; }
done
SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
[[ -r "$SCRIPT_DIR/github-auth-git.py" ]] || { echo 'GitHub authentication helper missing.' >&2; exit 1; }
checkout="$HOME/home-platform"
remote='https://github.com/hehmde-lab/home-platform.git'
[[ ! -L $checkout ]] || { echo 'Refusing a symlinked checkout path.' >&2; exit 1; }
if [[ -e $checkout ]]; then
  [[ -d $checkout/.git && ! -L $checkout/.git ]] || {
    echo 'Checkout path already exists and is not a Git checkout; refusing to replace it.' >&2; exit 1;
  }
  [[ $(git -C "$checkout" remote get-url origin) == "$remote" ]] || {
    echo 'Checkout origin differs from the expected repository.' >&2; exit 1;
  }
  status=$(git -C "$checkout" status --porcelain --untracked-files=all) || {
    echo 'Cannot inspect checkout status; refusing to proceed.' >&2; exit 1;
  }
  [[ -z $status ]] || { echo 'Checkout has local changes; refusing to overwrite them.' >&2; exit 1; }
  if [[ $(git -C "$checkout" rev-parse HEAD) == "$2" ]] &&
     git -C "$checkout" merge-base --is-ancestor "$2" refs/remotes/origin/main; then
    echo "Home Platform checkout already matches commit $2."
    exit 0
  fi
fi

[[ -t 0 ]] || { echo 'A terminal is required for the GitHub read-only token.' >&2; exit 1; }
unset token
read -r -s -p 'GitHub fine-grained read-only repository token (input hidden): ' token
echo
[[ -n $token ]] || { echo 'A GitHub token is required.' >&2; exit 1; }
[[ ${#token} -le 2048 ]] || { echo 'GitHub token is unexpectedly long.' >&2; exit 1; }
run_authenticated_git() {
  printf '%s\n' "$token" | python3 "$SCRIPT_DIR/github-auth-git.py" "$@"
}
if [[ ! -e $checkout ]]; then
  run_authenticated_git clone -- "$remote" "$checkout" || {
    echo 'Cannot clone the repository. Check the token, its repository permission, and organization approval.' >&2; exit 1;
  }
fi
run_authenticated_git -C "$checkout" fetch --no-tags origin main || {
  echo 'Cannot fetch the repository. Check the token, its repository permission, and organization approval.' >&2; exit 1;
}
unset token
git -C "$checkout" cat-file -e "$2^{commit}"
git -C "$checkout" merge-base --is-ancestor "$2" refs/remotes/origin/main || {
  echo 'Requested commit is not on the fetched main branch.' >&2; exit 1;
}
git -C "$checkout" switch --detach "$2"
[[ $(git -C "$checkout" rev-parse HEAD) == "$2" ]] || { echo 'Checkout verification failed.' >&2; exit 1; }
echo "Home Platform checkout is ready at $checkout, commit $2."
