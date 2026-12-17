#!/usr/bin/env bash
# Run from a trusted copy of the setup scripts with reviewed application inputs.
set -Eeuo pipefail
set +ax
umask 077
# Prompted credentials must never inherit the export flag from the environment.
unset registry_user registry_token release_token
release_token=${GH_TOKEN:-${GITHUB_TOKEN:-}}
unset GH_TOKEN GITHUB_TOKEN

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
CHART=oci://ghcr.io/hehmde-lab/home-platform/charts/application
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
  chart_version=
  while (($#)); do
    case "$1" in
    deploy | register | activate)
      [[ -z $mode ]] || fail "Specify only one mode"
      mode=$1
      ;;
    --app | --values | --overrides | --kubeconfig | --latest-release | --chart-version)
      (($# >= 2)) || fail "Missing value for $1"
      case "$1" in
      --app) app=$2 ;;
      --values) values=$2 ;;
      --overrides) overrides=$2 ;;
      --kubeconfig) kubeconfig=$2 ;;
      --latest-release)
        [[ -n $2 ]] || fail "Expected --latest-release OWNER/REPOSITORY"
        release_repo=$2
        ;;
      --chart-version)
        [[ $2 =~ ^0\.[1-9][0-9]*\.[1-9][0-9]*$ ]] || fail "Expected --chart-version 0.RUN.ATTEMPT"
        chart_version=$2
        ;;
      esac
      shift
      ;;
    --verify-access) ;; # Legacy option. Activation always requires evidence.
    --allow-route-downtime) downtime=true ;;
    *) fail "Usage: $0 [deploy|register|activate] [--app NAME] [--chart-version VERSION] [--values FILE] [--overrides FILE] [--kubeconfig FILE] [--latest-release OWNER/REPOSITORY] [--verify-access] [--allow-route-downtime]" ;;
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

installed_release() {
  helm list --namespace "$app" --filter "^$app$" -o json |
    release_check release "$app" "$mode" "$chart_version" "$1" "$registered_revision"
}

download_chart() {
  local pin identity registered_source=''
  local args=(pull "$CHART" --destination "$tmp")
  registered_revision=
  if [[ $mode == activate ]]; then
    pin=$(installed_release "")
    read -r chart_version registered_source registered_revision <<<"$pin"
  fi
  if [[ -n $chart_version ]]; then args+=(--version "$chart_version"); fi
  if ! helm "${args[@]}" 2>/dev/null; then
    login_to_ghcr
    helm "${args[@]}" || fail "Cannot download the private application chart. Check package access and version."
  fi

  # One private directory and one archive for preflight and both upgrades.
  local packages=("$tmp"/*.tgz)
  [[ ${#packages[@]} == 1 && -f ${packages[0]} && ! -L ${packages[0]} ]] || fail "Expected one application chart archive"
  package=${packages[0]}
  identity=$(helm show chart "$package" | release_check chart "${package##*/}" "$chart_version")
  read -r chart_version chart_source <<<"$identity"
  [[ -z $registered_source || $registered_source == "$chart_source" ]] || fail "Downloaded chart source differs from registration"
  echo "Using application chart version $chart_version from commit $chart_source."
}

inspect_installation() {
  local existing active=false
  origin=$(kubectl -n platform get ingress platform-authentik-portal -o json | release_check portal) ||
    fail "Cannot determine the shared gateway origin"
  existing=$(installed_release "$chart_source")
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

release_gh() {
  GH_HOST=github.com GH_PROMPT_DISABLED=1 GH_TOKEN=$release_token gh "$@"
}

lookup_publication() {
  # Debian 13's gh run list cannot export the run attempt needed to verify the manifest.
  release_gh api "repos/$release_repo/actions/workflows/publish-images.yml/runs?branch=main&status=success&per_page=1" \
    --jq '[.workflow_runs[] | {databaseId: .id, headSha: .head_sha, attempt: .run_attempt, url: .html_url}]' >"$tmp/runs.json"
}

select_publication() {
  local denied="Cannot read publish-images.yml runs for $release_repo. Check the repository name, connectivity, authentication and Actions read access."
  command -v gh >/dev/null ||
    fail "GitHub CLI (gh) is required for --latest-release. On a managed Debian 13 server run sudo bash \"$SCRIPT_DIR/init-server.sh\". Alternatively use --values and --overrides."

  # Query the workflow directly. Older gh auth status can succeed with an expired token.
  if ! lookup_publication; then
    if [[ -n $release_token ]]; then
      fail "$denied Check GH_TOKEN or GITHUB_TOKEN in the setup environment."
    fi
    [[ -t 0 ]] || fail "$denied Supply GH_TOKEN or GITHUB_TOKEN in the setup environment."
    echo "$denied" >&2
    echo "For this run only, provide a GitHub token with Actions and Contents read access to $release_repo." >&2
    IFS= read -r -s -p 'GitHub release token (input hidden, Enter to cancel): ' release_token ||
      fail "GitHub token entry cancelled."
    echo >&2
    [[ -n $release_token ]] || fail "GitHub token entry cancelled."
    lookup_publication || fail "$denied"
  fi
  publication=$(release_check run <"$tmp/runs.json")
}

download_release() {
  local run sha attempt url
  read -r run sha attempt url <<<"$publication"
  icon_commit=$sha
  release_gh run download "$run" --repo "$release_repo" --name release-manifest --dir "$tmp/manifest"
  release_check manifest "$release_repo" "$sha" "$run" "$attempt" "$tmp/overrides.json" <"$tmp/manifest/release.json"
  values=$tmp/values.yaml
  release_gh api "repos/$release_repo/contents/platform-values.yaml?ref=$sha" -H 'Accept: application/vnd.github.raw+json' >"$values"
  [[ -s $values ]] || fail "Missing application values"
  echo "Selected successful release: $url"
}

prepare_inputs() {
  local entered_values
  if [[ -n $release_repo ]]; then
    icon_values=$values
    download_release
  else
    values=${values:-$SCRIPT_DIR/../../$app/platform-values.yaml}
    if [[ ! -f $values || ! -r $values ]]; then
      [[ -t 0 ]] || fail "Missing application values file: $values; use --values FILE"
      read -r -p "Application values file [$values]: " entered_values
      values=${entered_values:-$values}
    fi
    icon_values=$values
  fi
  [[ -f $values && -r $values ]] || fail "Missing application values file: $values"
  inputs=(-f "$values")
  if [[ -n $overrides ]]; then
    [[ -f $overrides && -r $overrides ]] || fail "Missing application overrides"
    inputs+=(-f "$overrides")
  fi
}

check_chart_defaults() {
  # Inspect the package alone so overrides cannot disguise an older chart.
  local check=$tmp/check
  mkdir -p "$check/templates"
  helm show values "$package" >"$check/values.yaml"
  printf 'apiVersion: v2\nname: preflight\nversion: 0.1.0\n' >"$check/Chart.yaml"
  cat >"$check/templates/settings.yaml" <<'TEMPLATE'
{{- $g := .Values.gateway }}
{{- if or (ne $g.registration.enabled false) (ne $g.automaticReconciliation false) (ne $g.routesEnabled false) (ne $g.policyConfigured false) }}
{{- fail "Expected managed gateway controls disabled by default" }}
{{- end }}
{{- if or (not (kindIs "slice" $g.routes)) (not .Values.componentDefaults.service.port) }}
{{- fail "Expected gateway.routes to be a list" }}
{{- end }}
apiVersion: v1
kind: ConfigMap
metadata: { name: capabilities }
data:
  setting: {{ dict "icon" $g.icon | toJson | b64enc | quote }}
TEMPLATE
  helm template capabilities "$check" >"$tmp/capabilities.yaml" || fail "Select an application chart with managed gateway and component route support"
}

prepare_icon() {
  local requirement path status
  if [[ -f $tmp/icon-source ]]; then
    read -r requirement path <"$tmp/icon-source"
    if [[ -n $icon_values ]]; then
      release_check local-icon "$icon_values" "$path" "$requirement" "$tmp/icon.json"
    elif release_gh api "repos/$release_repo/contents/$path?ref=$icon_commit" --include >"$tmp/icon-response" 2>"$tmp/icon-error"; then
      release_check github-icon "$path" "$tmp/icon.json" <"$tmp/icon-response"
    else
      # Only a confirmed missing implicit default is optional.
      IFS= read -r status <"$tmp/icon-response" || status=
      [[ $requirement == optional && $status =~ ^HTTP/[^[:space:]]+[[:space:]]404([[:space:]]|$) ]] ||
        fail "Cannot read gateway.icon $path at $icon_commit in $release_repo"
    fi
  fi
  if [[ -f $tmp/icon.json ]]; then inputs+=(-f "$tmp/icon.json"); fi
}

inspect_inputs() {
  # Let Helm merge the same defaults without rendering any live lookups.
  local check=$tmp/check
  cat >"$check/templates/settings.yaml" <<'TEMPLATE'
apiVersion: v1
kind: ConfigMap
metadata:
  name: preflight
data:
  setting: {{ dict "registry" .Values.registryPullSecret "components" (keys .Values.components) "icon" .Values.gateway.icon "iconPng" .Values.gateway.iconPng | toJson | b64enc | quote }}
TEMPLATE
  # Check the declared components before generated image overrides can add any.
  local manifest=
  if [[ -n $release_repo ]]; then manifest=$tmp/manifest/release.json; fi
  # Mask the packaged default only for inspection so an explicit default path
  # remains distinguishable from an optional icon that the app never declared.
  printf 'gateway: {icon: null}\n' >"$tmp/implicit-icon.yaml"
  registry_secret=$(helm template preflight "$check" -f "$tmp/implicit-icon.yaml" "${inputs[@]}" | release_check settings "$manifest" "$tmp")
  prepare_icon
  unset release_token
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
  helm upgrade "$app" "$package" --namespace "$app" --wait --wait-for-jobs --timeout 25m \
    "$@" --set-string "gateway.origin=$origin" \
    --set gateway.registration.enabled=true --set gateway.automaticReconciliation=true \
    --set gateway.routesEnabled="$routes" --set gateway.policyConfigured="$routes"
}

main() {
  parse_arguments "$@"
  tmp=$(mktemp -d)
  trap 'rm -rf -- "$tmp"' EXIT
  if [[ -n $release_repo ]]; then
    unset GH_DEBUG DEBUG
    select_publication
  fi
  download_chart
  check_chart_defaults
  if [[ $mode != activate ]]; then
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
