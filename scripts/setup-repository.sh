#!/usr/bin/env bash
# Prepare a Pi-local read-only deploy key and a commit-pinned Home Platform checkout.
set -Eeuo pipefail
umask 077

[[ $EUID -ne 0 ]] || { echo 'Run as the Pi administrator, without sudo.' >&2; exit 1; }
[[ ${HOME:-} == /* && $HOME != *[[:space:]\'\"\\]* ]] || {
  echo 'A home directory without whitespace or shell quotes is required.' >&2; exit 1;
}
case "${1:-}" in
  --prepare) [[ $# == 1 ]] || exit 1 ;;
  --checkout) [[ $# == 2 && $2 =~ ^[0-9a-f]{40}$ ]] || {
    echo 'Supply the full, lowercase 40-character commit ID.' >&2; exit 1;
  } ;;
  *) echo 'Usage: bash scripts/setup-repository.sh --prepare | --checkout <commit>' >&2; exit 1 ;;
esac
for tool in git ssh ssh-keygen; do
  command -v "$tool" >/dev/null || { echo "Missing prerequisite: $tool" >&2; exit 1; }
done

ssh_dir="$HOME/.ssh"
key="$ssh_dir/home-platform-deploy"
known_hosts="$ssh_dir/home-platform-github-known-hosts"
checkout="$HOME/home-platform"
# Published at https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/githubs-ssh-key-fingerprints
github_key='github.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl'
[[ ! -L $ssh_dir && ! -L $key && ! -L $key.pub && ! -L $known_hosts && ! -L $checkout ]] || {
  echo 'Refusing symlinked SSH or checkout paths.' >&2; exit 1;
}
mkdir -p "$ssh_dir"
chmod 700 "$ssh_dir"
if [[ ! -e $key && ! -e $key.pub ]]; then
  ssh-keygen -q -t ed25519 -N '' -C 'home-platform-pi-read-only' -f "$key"
elif [[ ! -f $key || ! -f $key.pub ]]; then
  echo 'Deploy key pair is incomplete; refusing to replace it.' >&2; exit 1
fi
chmod 600 "$key"
derived=$(ssh-keygen -y -f "$key")
[[ $(awk '{print $1, $2}' "$key.pub") == "$(awk '{print $1, $2}' <<<"$derived")" ]] || {
  echo 'Deploy public and private keys do not match.' >&2; exit 1;
}
if [[ -e $known_hosts ]]; then
  [[ $(cat "$known_hosts") == "$github_key" ]] || {
    echo 'Pinned GitHub host key file differs; verify it before proceeding.' >&2; exit 1;
  }
else
  printf '%s\n' "$github_key" > "$known_hosts"
fi
chmod 600 "$known_hosts"
if [[ $1 == --prepare ]]; then
  echo 'Register this public key as a read-only deploy key for hehmde-lab/home-platform:'
  cat "$key.pub"
  exit 0
fi

export GIT_TERMINAL_PROMPT=0
export GIT_SSH_COMMAND="ssh -F /dev/null -o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes -o GlobalKnownHostsFile=/dev/null -o UserKnownHostsFile=$known_hosts -i $key"
remote='git@github.com:hehmde-lab/home-platform.git'
if [[ ! -e $checkout ]]; then
  if ! git clone -- "$remote" "$checkout"; then
    echo 'Cannot clone the repository. Verify GitHub connectivity and register this public key as a read-only deploy key:' >&2
    cat "$key.pub" >&2
    exit 1
  fi
elif [[ ! -d $checkout/.git || -L $checkout/.git ]]; then
  echo 'Checkout path already exists and is not a Git checkout; refusing to replace it.' >&2; exit 1
fi
[[ $(git -C "$checkout" remote get-url origin) == "$remote" ]] || {
  echo 'Checkout origin differs from the expected repository.' >&2; exit 1;
}
status=$(git -C "$checkout" status --porcelain --untracked-files=all) || {
  echo 'Cannot inspect checkout status; refusing to proceed.' >&2; exit 1;
}
if [[ -n $status ]]; then
  echo 'Checkout has local changes; refusing to overwrite them.' >&2; exit 1
fi
if ! git -C "$checkout" fetch --no-tags origin main; then
  echo 'Cannot fetch the repository. Verify GitHub connectivity and this read-only deploy key:' >&2
  cat "$key.pub" >&2
  exit 1
fi
git -C "$checkout" cat-file -e "$2^{commit}"
git -C "$checkout" merge-base --is-ancestor "$2" refs/remotes/origin/main || {
  echo 'Requested commit is not on the fetched main branch.' >&2; exit 1;
}
git -C "$checkout" switch --detach "$2"
[[ $(git -C "$checkout" rev-parse HEAD) == "$2" ]] || { echo 'Checkout verification failed.' >&2; exit 1; }
echo "Home Platform checkout is ready at $checkout, commit $2."
