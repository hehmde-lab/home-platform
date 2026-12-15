#!/usr/bin/env bash
# Run from a trusted checkout with a reviewed application values file.
set -Eeuo pipefail
set +x
umask 077
# Prompted credentials must never inherit the export flag from the environment.
unset registry_user registry_token

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
CHART=$SCRIPT_DIR/../helm/application
. "$SCRIPT_DIR/platform-credentials.sh"

fail() {
  echo "$*" >&2
  exit 1
}

release_check() {
  python3 "$SCRIPT_DIR/application-release.py" "$@"
}

parse_arguments() {
  app=${APP_NAME:-}
  values=${APP_VALUES_FILE:-}
  overrides=${APP_OVERRIDES_FILE:-}
  downtime=${ALLOW_ROUTE_DOWNTIME:-false}
  kubeconfig=${KUBECONFIG:-/etc/rancher/k3s/k3s.yaml}
  mode=
  release_repo=
  while (($#)); do
    case "$1" in
    deploy | register | activate)
      [[ -z $mode ]] || fail "Specify only one mode"
      mode=$1
      ;;
    --app | --values | --overrides | --kubeconfig | --latest-release)
      (($# >= 2)) || fail "Missing value for $1"
      case "$1" in
      --app) app=$2 ;;
      --values) values=$2 ;;
      --overrides) overrides=$2 ;;
      --kubeconfig) kubeconfig=$2 ;;
      --latest-release) release_repo=$2 ;;
      esac
      shift
      ;;
    --verify-access) ;; # Legacy option. Activation always requires evidence.
    --allow-route-downtime) downtime=true ;;
    *) fail "Usage: $0 [deploy|register|activate] [--app NAME] [--values FILE] [--overrides FILE] [--kubeconfig FILE] [--latest-release OWNER/REPOSITORY] [--verify-access] [--allow-route-downtime]" ;;
    esac
    shift
  done
  mode=${mode:-deploy}
  if [[ -z $app ]]; then
    [[ -t 0 ]] || fail "Provide --app NAME or run interactively"
    read -r -p 'Application release and namespace: ' app
  fi
  [[ $app =~ ^[a-z0-9]+(-[a-z0-9]+)*$ && ${#app} -le 48 ]] || fail "Invalid application name"
  case "$app" in
  platform | tailscale | default | kube-*) fail "Reserved application namespace" ;;
  esac
  [[ $downtime == true || $downtime == false ]] || fail "Expected true or false for ALLOW_ROUTE_DOWNTIME"
  if [[ -n $release_repo ]]; then
    [[ $mode != activate && -z $values && -z $overrides ]] || fail "--latest-release cannot be combined with activate, --values or --overrides"
    [[ $release_repo =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || fail "Invalid repository"
  fi
  export KUBECONFIG=$kubeconfig
}

inspect_installation() {
  local existing active=false
  origin=$(kubectl -n platform get ingress platform-authentik-portal -o json | release_check portal) ||
    fail "Cannot determine the shared gateway origin"
  existing=$(helm list --namespace "$app" --filter "^$app$" -o json | release_check release "$app")
  if [[ -n $existing ]]; then
    active=$(helm get values "$app" --namespace "$app" --all -o json | release_check gateway "$origin" "$mode" "$downtime")
  fi

  publish=false
  if [[ $mode == activate ]]; then
    [[ $existing == deployed ]] || fail "Complete registration before activation"
  elif [[ $existing == failed && $downtime != true ]]; then
    fail "Inspect the failed release before rerunning with --allow-route-downtime"
  elif [[ $active == true && $downtime != true ]]; then
    [[ $mode == deploy ]] || fail "Refusing to close active routes without --allow-route-downtime"
    # An unchanged registration can use the previous revision's evidence.
    publish=true
  fi
}

download_release() {
  local metadata run sha attempt url
  metadata=$(gh run list --repo "$release_repo" --workflow publish-images.yml --branch main \
    --status success --limit 1 --json databaseId,headSha,attempt,url | release_check run)
  read -r run sha attempt url <<<"$metadata"
  gh run download "$run" --repo "$release_repo" --name release-manifest --dir "$tmp/manifest"
  release_check manifest "$release_repo" "$sha" "$run" "$attempt" "$tmp/overrides.json" <"$tmp/manifest/release.json"
  values=$tmp/values.yaml
  gh api "repos/$release_repo/contents/platform-values.yaml?ref=$sha" -H 'Accept: application/vnd.github.raw+json' >"$values"
  [[ -s $values ]] || fail "Missing application values"
  echo "Selected successful release: $url"
}

prepare_inputs() {
  local entered_values
  if [[ -n $release_repo ]]; then
    download_release
  else
    values=${values:-$SCRIPT_DIR/../../$app/platform-values.yaml}
    if [[ ! -f $values || ! -r $values ]]; then
      [[ -t 0 ]] || fail "Missing application values file: $values; use --values FILE"
      read -r -p "Application values file [$values]: " entered_values
      values=${entered_values:-$values}
    fi
  fi
  [[ -f $values && -r $values ]] || fail "Missing application values file: $values"
  inputs=(-f "$values")
  if [[ -n $overrides ]]; then
    [[ -f $overrides && -r $overrides ]] || fail "Missing application overrides"
    inputs+=(-f "$overrides")
  fi
}

inspect_inputs() {
  # Let Helm merge the real chart defaults without rendering any live lookups.
  local check=$tmp/check
  mkdir -p "$check/templates"
  cp "$CHART/values.yaml" "$check/values.yaml"
  printf 'apiVersion: v2\nname: preflight\nversion: 0.1.0\n' >"$check/Chart.yaml"
  cat >"$check/templates/settings.yaml" <<'TEMPLATE'
apiVersion: v1
kind: ConfigMap
metadata:
  name: preflight
data:
  setting: {{ dict "registry" .Values.registryPullSecret "components" (keys .Values.components) | toJson | b64enc | quote }}
TEMPLATE
  # Check the declared components before generated image overrides can add any.
  local manifest=
  if [[ -n $release_repo ]]; then manifest=$tmp/manifest/release.json; fi
  registry_secret=$(helm template preflight "$check" "${inputs[@]}" | release_check settings "$manifest")
  if [[ -n $release_repo ]]; then inputs+=(-f "$tmp/overrides.json"); fi
}

prepare_registry() {
  local registry_user registry_token
  [[ -n $registry_secret ]] || return 0
  kubectl create namespace "$app" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
  if secret_state "$app" "$registry_secret" .dockerconfigjson kubernetes.io/dockerconfigjson; then
    return 0
  else
    [[ $? == 2 ]] || fail "Cannot use application registry Secret"
  fi
  [[ -t 0 ]] || fail "A terminal is required to create the application registry Secret"
  read -r -p 'Application image registry username: ' registry_user
  read -r -s -p 'Application image registry read token (input hidden): ' registry_token
  echo
  [[ -n $registry_user && -n $registry_token && ${#registry_token} -le 2048 ]] || fail "Registry username and read token are required"
  create_registry_secret "$app" "$registry_secret"
  unset registry_token
}

upgrade_application() {
  local routes=$1
  shift
  helm upgrade "$app" "$CHART" --namespace "$app" --wait --wait-for-jobs --timeout 25m \
    "$@" --set-string "gateway.origin=$origin" \
    --set gateway.registration.enabled=true --set gateway.automaticReconciliation=true \
    --set gateway.routes.enabled="$routes" --set gateway.policyConfigured="$routes"
}

main() {
  parse_arguments "$@"
  if [[ $mode != activate ]]; then
    tmp=$(mktemp -d)
    trap 'rm -rf -- "$tmp"' EXIT
    prepare_inputs
    inspect_inputs
  fi

  # Read current routes after any release downloads and before cluster writes.
  inspect_installation
  if [[ $mode != activate ]]; then
    prepare_registry
    upgrade_application "$publish" --install --create-namespace --reset-values "${inputs[@]}"
    if [[ $publish == true || $mode == register ]]; then return 0; fi
  fi
  # Activate the registered revision, even if the local values or images changed.
  upgrade_application true --reset-then-reuse-values
}

main "$@"
