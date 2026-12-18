#!/usr/bin/env bash
# Helm credentials stay on the operator's host, separate from cluster pull Secrets.
CREDENTIALS_DIR=/root/home-platform-credentials

configure_helm_registry() {
  local path
  # Respect the operator's Helm location, including non-root application setup.
  if [[ -z ${HELM_REGISTRY_CONFIG:-} ]]; then
    export HELM_REGISTRY_CONFIG=${HELM_CONFIG_HOME:-${XDG_CONFIG_HOME:-${HOME:?Missing Helm config location}/.config}/helm}/registry/config.json
  fi
  path=$HELM_REGISTRY_CONFIG
  while [[ $path != / && $path != . ]]; do
    [[ ! -L $path ]] || fail "Refusing symlinked Helm config path: $path"
    path=$(dirname -- "$path")
  done
}

login_to_ghcr() {
  local username token directory
  [[ -t 0 ]] || {
    echo 'A terminal is required for GitHub Packages login.' >&2
    exit 1
  }
  configure_helm_registry
  directory=$(dirname -- "$HELM_REGISTRY_CONFIG")
  mkdir -p -- "$directory"
  if [[ $directory == /root/.config/helm/registry ]]; then chmod 700 "$directory"; fi
  echo 'Helm may store the GitHub token base64-encoded in your registry config.'
  unset username token
  read -r -p 'GitHub username: ' username
  read -r -s -p 'GitHub classic read:packages token (input hidden): ' token
  echo
  [[ -n $username && -n $token && ${#token} -le 2048 ]] || {
    echo 'A GitHub username and token are required.' >&2
    exit 1
  }
  if ! printf '%s' "$token" | helm registry login ghcr.io --username "$username" --password-stdin >/dev/null 2>&1; then
    unset token
    echo 'GitHub Packages login failed.' >&2
    exit 1
  fi
  unset token
  [[ -f $HELM_REGISTRY_CONFIG && ! -L $HELM_REGISTRY_CONFIG ]] || {
    echo 'Helm registry config missing.' >&2
    exit 1
  }
  chmod 600 -- "$HELM_REGISTRY_CONFIG"
}

# Read only the type and whether a required key is nonempty, never Secret data.
secret_state() {
  local ns=$1 name=$2 key=$3 expected_type=$4 state
  state=$(kubectl -n "$ns" get secret "$name" --ignore-not-found \
    -o "go-template={{.type}} {{if index .data \"$key\"}}present{{end}}") || return 1
  [[ -z $state ]] && return 2
  [[ $state == "$expected_type present" ]] || {
    echo "Existing Secret $ns/$name has the wrong type or is missing $key; inspect it before continuing." >&2
    return 1
  }
}

check_platform_secrets() {
  local namespace status
  need_registry=false
  namespace=$(kubectl get namespace platform --ignore-not-found -o name) || exit 1
  if [[ -z $namespace ]]; then
    need_registry=true
  elif secret_state platform ghcr-pull .dockerconfigjson kubernetes.io/dockerconfigjson; then
    :
  else
    status=$?
    [[ $status == 2 ]] || exit "$status"
    need_registry=true
  fi
  if [[ -n $namespace ]]; then
    if secret_state platform platform-authentik-reconciler token Opaque; then
      :
    else
      status=$?
      [[ $status == 2 ]] || exit "$status"
    fi
  fi
  if $need_registry; then
    [[ -t 0 ]] || {
      echo 'A terminal is required to provide missing registry credentials.' >&2
      exit 1
    }
  fi
}

# Use pipes for Secret payloads: neither token nor dockerconfig enters argv or disk.
create_registry_secret() {
  local ns=$1 name=${2:-ghcr-pull}
  if ! printf '%s\0%s' "$registry_user" "$registry_token" | python3 -c '
import base64, json, sys
user, token = sys.stdin.buffer.read().split(b"\0", 1)
auth = base64.b64encode(user + b":" + token).decode("ascii")
config = json.dumps({"auths": {"ghcr.io": {"auth": auth}}}, separators=(",", ":"))
json.dump({"apiVersion":"v1", "kind":"Secret", "metadata":{"name":sys.argv[2], "namespace":sys.argv[1]}, "type":"kubernetes.io/dockerconfigjson", "stringData":{".dockerconfigjson":config}}, sys.stdout)
' "$ns" "$name" | kubectl create -f - >/dev/null 2>&1; then
    echo "Could not create image-pull Secret in $ns; inspect access and retry." >&2
    return 1
  fi
}
valid_registry_credentials() {
  # Character ranges must use byte ordering regardless of the operator's locale.
  local LC_ALL=C
  [[ $registry_user =~ ^[a-zA-Z0-9-]+$ && ${#registry_user} -le 39 && $registry_token =~ ^[!-~]+$ && ${#registry_token} -le 2048 ]]
}

prepare_registry_secret() {
  local registry_user registry_token status
  if ! $need_registry; then return; fi
  read -r -p 'GHCR username for image pulls: ' registry_user
  unset registry_token
  read -r -s -p 'GHCR classic PAT with read:packages (input hidden): ' registry_token
  echo
  valid_registry_credentials || {
    unset registry_token
    echo 'A valid GHCR username and token are required.' >&2
    exit 1
  }
  if secret_state platform ghcr-pull .dockerconfigjson kubernetes.io/dockerconfigjson; then
    :
  else
    status=$?
    [[ $status == 2 ]] || {
      unset registry_token
      exit "$status"
    }
    create_registry_secret platform
  fi
  unset registry_token
}

ensure_secret() {
  local secret=$1 data_dir=$2
  shift 2
  local current
  current=$(kubectl -n platform get secret "$secret" --ignore-not-found -o name)
  if [[ -n $current ]]; then return; fi
  [[ -d $data_dir && ! -L $data_dir ]] || {
    echo "Missing or unsafe data directory $data_dir; initialize the server or recover data first." >&2
    exit 1
  }
  local args=() key file existing generated
  for key in "$@"; do
    file="$CREDENTIALS_DIR/$key"
    [[ ! -L $file ]] || {
      echo "Unsafe credentials path: $file" >&2
      exit 1
    }
    if [[ ! -f $file ]]; then
      existing=$(find "$data_dir" -mindepth 1 -maxdepth 1 -print -quit) || {
        echo "Cannot inspect $data_dir; refusing credential generation." >&2
        exit 1
      }
      if [[ -n $existing ]]; then
        echo "Existing $data_dir has data, but $file and $secret are missing; restore credentials first." >&2
        exit 1
      fi
      generated=$(openssl rand -hex 16)
      [[ $generated =~ ^[0-9a-f]{32}$ ]] || {
        echo 'Could not generate a valid administrator credential.' >&2
        exit 1
      }
      printf '%s' "$generated" >"$file"
      unset generated
      chmod 0600 "$file"
    fi
    args+=("--from-file=$key=$file")
  done
  kubectl -n platform create secret generic "$secret" "${args[@]}" >/dev/null
}

prepare_credentials() {
  local operator_secret
  prepare_registry_secret
  install -d -m 0700 "$CREDENTIALS_DIR"
  ensure_secret platform-postgres-admin /var/lib/platform/postgres POSTGRES_PASSWORD
  ensure_secret platform-silo-admin /var/lib/platform/silo MINIO_ROOT_USER MINIO_ROOT_PASSWORD

  operator_secret=$(kubectl -n tailscale get secret operator-oauth --ignore-not-found -o name)
  if [[ -z $operator_secret ]]; then
    python3 "$SCRIPT_DIR/tailscale/tailscale-bootstrap.py"
  else
    echo 'Using existing Tailscale operator credentials.'
  fi
}
