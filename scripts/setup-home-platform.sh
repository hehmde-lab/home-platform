#!/usr/bin/env bash
# Run as root from a trusted copy on the Debian server.
set -Eeuo pipefail
set +x
umask 077

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
PLATFORM_CHART='oci://ghcr.io/hehmde-lab/home-platform/charts/home-platform'
ATLAS_LATEST='ghcr.io/hehmde-lab/home-platform/atlas:latest'
ATLAS_DIGEST='^ghcr[.]io/hehmde-lab/home-platform/atlas@sha256:[a-f0-9]{64}$'
BACKUP_LATEST='ghcr.io/hehmde-lab/home-platform/backup:latest'
BACKUP_DIGEST='^ghcr[.]io/hehmde-lab/home-platform/backup@sha256:[a-f0-9]{64}$'
. "$SCRIPT_DIR/lib/k3s-encryption-check.sh"
. "$SCRIPT_DIR/lib/platform-credentials.sh"

declare -A state

fail() {
  echo "$*" >&2
  exit 1
}

validate_gateway_name() {
  local LC_ALL=C
  [[ ${#1} -le 63 && $1 =~ ^[a-z0-9]([a-z0-9-]*[a-z0-9])?$ ]] ||
    fail 'Gateway name must be a lowercase DNS label of up to 63 letters, digits, or hyphens.'
}

select_stage() {
  [[ -z $stage || $stage == "$1" ]] || fail 'Choose only one setup stage.'
  stage=$1
}

parse_arguments() {
  local key value
  gateway_name=${HOME_PLATFORM_GATEWAY_NAME:-}
  requested_domain=
  migration_ready=${HOME_PLATFORM_SHARED_PROVIDER_MIGRATION_READY:-false}
  stage=
  # Explicit false values historically selected a platform-only upgrade.
  local manual=false
  for key in HOME_PLATFORM_PREPARE_ISOLATION HOME_PLATFORM_GATEWAY_READY HOME_PLATFORM_PUBLISH_INGRESS HOME_PLATFORM_SHARED_PROVIDER_MIGRATION_READY; do
    [[ -v $key ]] || continue
    manual=true
    value=${!key:-false}
    [[ $value == true || $value == false ]] || fail 'Gateway flags must be true or false.'
    [[ $value == true ]] || continue
    case $key in
    HOME_PLATFORM_PREPARE_ISOLATION) select_stage isolation ;;
    HOME_PLATFORM_GATEWAY_READY) select_stage gateway ;;
    HOME_PLATFORM_PUBLISH_INGRESS) select_stage publish ;;
    esac
  done
  while (($#)); do
    case "$1" in
    --gateway-name)
      (($# >= 2)) || fail 'Missing gateway name.'
      gateway_name=$2
      shift
      ;;
    --platform-only) select_stage platform ;;
    --prepare-isolation) select_stage isolation ;;
    --gateway-ready) select_stage gateway ;;
    --publish-ingress) select_stage publish ;;
    --shared-provider-migration-ready)
      migration_ready=true
      manual=true
      ;;
    *) fail "Usage: $0 [--gateway-name NAME] [--platform-only | --prepare-isolation | --gateway-ready | --publish-ingress] [--shared-provider-migration-ready]" ;;
    esac
    shift
  done
  [[ -z $gateway_name ]] || validate_gateway_name "$gateway_name"
  if [[ -z $stage ]]; then
    if $manual; then stage=platform; else stage=full; fi
  fi
}

initialize_host() {
  local executable
  for executable in tailscale-bootstrap.py tailscale-domain.py tailscale-approve-gateway.py; do
    [[ -r "$SCRIPT_DIR/tailscale/$executable" ]] || fail "Tailscale bootstrap script missing: tailscale/$executable"
  done
  [[ -r "$SCRIPT_DIR/init-server.sh" ]] || fail 'Server initialization script missing.'
  [[ -r "$SCRIPT_DIR/release/platform-release.py" ]] || fail 'Platform release helper missing.'
  bash "$SCRIPT_DIR/init-server.sh"
  backup_enabled=false
  if [[ -f /etc/home-platform/backup/drive.json ]]; then backup_enabled=true; fi
  export KUBECONFIG=/etc/rancher/k3s/k3s.yaml
  export HELM_REGISTRY_CONFIG=/root/.config/helm/registry/config.json
  [[ -r $KUBECONFIG ]] || fail 'K3s kubeconfig missing; initialize the server first.'
  for executable in helm kubectl k3s openssl python3; do
    command -v "$executable" >/dev/null || fail "Missing $executable; initialize the server first."
  done
  require_k3s_secretbox
  kubectl get nodes >/dev/null
  architecture=$(uname -m)
}

chart_section() {
  awk -v header="$1:" '/^[^ #]/ {selected=($1==header)} selected'
}

atlas_chart_default() {
  local image atlas
  atlas=$(chart_section atlas <<<"$1")
  image=$(awk '$1 == "managedImage:" {print $2}' <<<"$atlas")
  if [[ $image == "$ATLAS_LATEST" ]]; then
    grep -Eq '^  resolvedImage: ""[[:space:]]*$' <<<"$atlas" ||
      fail 'Published Atlas chart cannot accept a resolved image.'
  elif [[ ! $image =~ $ATLAS_DIGEST ]]; then
    fail 'Cannot verify the managed Atlas image.'
  fi
  printf '%s\n' "$image"
}

resolve_platform_chart() {
  local path chart_metadata chart_values
  atlas_image=
  resolved_image=
  backup_image=
  backup_args=()
  for path in /root/.config /root/.config/helm /root/.config/helm/registry "$HELM_REGISTRY_CONFIG"; do
    [[ ! -L $path ]] || fail "Refusing symlinked Helm config path: $path"
  done
  if ! chart_metadata=$(helm show chart "$PLATFORM_CHART" 2>/dev/null); then
    login_to_ghcr
    chart_metadata=$(helm show chart "$PLATFORM_CHART") ||
      fail 'Cannot access the private platform chart; check package permission and publication.'
  fi
  if [[ -f $HELM_REGISTRY_CONFIG ]]; then chmod 600 "$HELM_REGISTRY_CONFIG"; fi
  chart_version=$(awk '/^version:/ {gsub(/"/, "", $2); print $2; exit}' <<<"$chart_metadata")
  chart_source=$(awk '/^appVersion:/ {gsub(/"/, "", $2); print $2; exit}' <<<"$chart_metadata")
  [[ $chart_version =~ ^0\.[1-9][0-9]*\.[1-9][0-9]*$ ]] || fail 'Published platform chart has an invalid workflow version.'
  [[ $chart_source =~ ^[0-9a-f]{40}$ ]] || fail 'Published platform chart has an invalid source commit.'
  echo "Using platform chart version $chart_version from commit $chart_source."

  grep -Fqx '  home-platform.hehmde.dev/api-routing: shared-v1' <<<"$chart_metadata" ||
    fail 'Select a platform chart with shared API validation.'
  chart_values=$(helm show values "$PLATFORM_CHART" --version "$chart_version")
  backup_defaults=$(chart_section backup <<<"$chart_values")
  if ! grep -Eq '^[[:space:]]+sharedGatewayProvider: false[[:space:]]*$' <<<"$chart_values"; then
    fail 'Cannot verify shared gateway provider support in the published platform chart.'
  fi
  if [[ $architecture == aarch64 ]]; then
    if ! grep -Eq '^[[:space:]]+useManagedImage: false[[:space:]]*$' <<<"$chart_values" ||
      ! grep -Eq '^[[:space:]]+discoverAllByDefault: false[[:space:]]*$' <<<"$chart_values" ||
      ! grep -Eq '^[[:space:]]+manualRunsEnabled: false[[:space:]]*$' <<<"$chart_values"; then
      fail 'Cannot verify managed Atlas image, discovery and manual run support in the published platform chart.'
    fi
    atlas_image=$(atlas_chart_default "$chart_values")
    echo 'Managed Atlas defaults to administrator manual runs for opted-in CronJobs behind the protected gateway. An explicit atlas.manualRunsEnabled=false disables this.' >&2
    echo 'When enabled, Atlas will list Deployments, CronJobs, Jobs, Services, Ingresses and NetworkPolicies cluster-wide, including future namespaces. An explicit atlas.namespaces list overrides this default.' >&2
    echo 'Atlas metrics default to listing Pods, ReplicaSets and PodMetrics in the same scope and reading platform/atlas-host-metrics. Setup manages the host collection timer. Set atlas.metricsEnabled=false to opt out.' >&2
  fi
}

wait_for_operator() {
  local attempt deployment
  for ((attempt = 0; attempt < 120; attempt++)); do
    deployment=$(kubectl -n tailscale get deployment operator --ignore-not-found -o name)
    [[ -z $deployment ]] || break
    sleep 5
  done
  kubectl -n tailscale rollout status deployment/operator --timeout=10m
}

verify_platform() {
  kubectl -n platform rollout status deployment/postgres --timeout=5m
  kubectl -n platform rollout status deployment/silo --timeout=5m
  wait_for_operator
  kubectl -n platform rollout status deployment/platform-authentik-server --timeout=10m
  kubectl -n platform rollout status deployment/platform-authentik-worker --timeout=10m
  secret_state platform platform-authentik-reconciler token Opaque ||
    fail 'Authentik reconciler Secret is missing or invalid; inspect bootstrap Job and recovery guidance.'
}

configure_atlas_metrics() {
  [[ $architecture == aarch64 ]] || return 0
  local deployed file source="$SCRIPT_DIR/metrics" units=/etc/systemd/system
  # Follow the final Deployment, including stored opt-outs and older charts.
  deployed=$(kubectl -n platform get deployment platform-atlas --ignore-not-found \
    -o jsonpath='{.metadata.annotations.meta\.helm\.sh/release-name}{":"}{.metadata.annotations.meta\.helm\.sh/release-namespace}{":"}{.spec.template.spec.containers[?(@.name=="atlas")].env[?(@.name=="ATLAS_METRICS")].value}') ||
    fail 'Cannot inspect Atlas metrics settings. Host timer unchanged.'
  case $deployed in
  home-platform:platform:true) ;;
  '' | home-platform:platform: | home-platform:platform:false)
    if [[ -f $units/atlas-host-metrics.timer ]]; then
      systemctl disable --now atlas-host-metrics.timer
      systemctl stop atlas-host-metrics.service atlas-host-token.service
      echo 'Atlas host metrics timer disabled.'
    fi
    return 0
    ;;
  *) fail 'Unexpected Atlas release ownership or metrics setting. Host timer unchanged.' ;;
  esac

  for file in host_metrics.py atlas-host-token.service atlas-host-metrics.{service,timer}; do
    [[ -s $source/$file ]] || fail "Missing metrics/$file. Copy the complete scripts directory."
  done
  [[ -s /var/lib/rancher/k3s/server/tls/server-ca.crt ]] || fail 'Missing K3s server CA for Atlas host metrics.'
  kubectl -n platform get configmap/atlas-host-metrics serviceaccount/atlas-host-publisher -o name
  install -d -m 0755 /usr/local/lib/atlas-host-metrics
  install -m 0644 "$source/host_metrics.py" /usr/local/lib/atlas-host-metrics/
  install -m 0644 "$source"/atlas-host-token.service "$source"/atlas-host-metrics.{service,timer} "$units/"
  systemctl daemon-reload
  systemctl start atlas-host-metrics.service ||
    fail 'Atlas host metrics publication failed. Check the atlas-host-token and atlas-host-metrics journals.'
  systemctl enable --now atlas-host-metrics.timer
  echo 'Atlas host metrics published and timer enabled.'
}

check_storage() {
  local resource existing
  if ! $upgrading; then
    for resource in platform-postgres-data platform-silo-data; do
      existing=$(kubectl get pv "$resource" --ignore-not-found -o name)
      [[ -z $existing ]] || fail "Existing volume $resource requires the documented recovery procedure."
    done
    return
  fi
  # Never migrate MySQL or recover missing Silo state implicitly.
  for resource in deployment/mysql pvc/platform-mysql-data; do
    existing=$(kubectl -n platform get "$resource" --ignore-not-found -o name)
    [[ -z $existing ]] || fail "Legacy $resource exists; complete the database migration first."
  done
  existing=$(kubectl get pv platform-mysql-data --ignore-not-found -o name)
  [[ -z $existing ]] || fail 'Legacy MySQL volume exists; complete the database migration first.'
  for resource in pvc/platform-silo-data secret/platform-silo-admin; do
    existing=$(kubectl -n platform get "$resource" --ignore-not-found -o name)
    [[ -n $existing ]] || fail "Missing $resource; recover Silo before upgrading."
  done
  existing=$(kubectl get pv platform-silo-data --ignore-not-found -o name)
  [[ -n $existing ]] || fail 'Missing Silo persistent volume; recover Silo before upgrading.'
}

enabled() {
  [[ ${state[$1]} == true ]]
}

check_provider_migration() {
  local maps ingress
  maps=$(kubectl -n platform get configmaps -o name)
  if grep -Eq '^configmap/platform-application-registration(-[0-9]+)?$' <<<"$maps"; then
    fail 'Withdraw app routes, restrict direct access, and retire existing registrations and per-app providers before shared provider migration.'
  fi
  if enabled gateway; then
    ingress=$(kubectl get ingress --all-namespaces --field-selector metadata.name=platform-tailscale-gateway -o name)
    if enabled published || [[ -n $ingress ]]; then
      fail 'Disable gateway publication and verify that ingress is withdrawn before shared provider migration.'
    fi
    $migration_ready || fail 'After retiring per-app proxy providers and routes, use --shared-provider-migration-ready.'
  fi
}

platform_listing() {
  helm list --namespace platform --filter '^home-platform$' -o json
}

platform_values() {
  local values overrides='{}'
  local revision_args=()
  if [[ -n $1 ]]; then revision_args=(--revision "$1"); fi
  values=$(helm get values home-platform --namespace platform --all -o json "${revision_args[@]}") || return 1
  if [[ $architecture == aarch64 ]]; then
    # Only stored overrides survive --reset-then-reuse-values. Distinguish
    # explicit pins from inherited chart defaults without exposing either set.
    overrides=$(helm get values home-platform --namespace platform -o json "${revision_args[@]}") || return 1
  fi
  printf '[%s,%s]' "$values" "$overrides"
}

atlas_image_patch() {
  kubectl -n platform get deployment platform-atlas -o json --show-managed-fields |
    python3 "$SCRIPT_DIR/release/platform-release.py" patch "$previous_image" "$1"
}

check_release_unchanged() {
  local marker current
  marker=$(kubectl -n platform get configmap home-platform-fresh-install --ignore-not-found -o name)
  current=$(platform_listing)
  [[ $marker == configmap/home-platform-fresh-install && $current == "$release_listing" ]] ||
    fail 'Home Platform release changed during Atlas inspection. Restart setup.'
}

prepare_atlas_upgrade() {
  local patch
  patch=$(atlas_image_patch "$repair_mode")
  check_release_unchanged
  if [[ -n $patch ]]; then
    echo 'Removing the duplicate Helm Update claim on the Atlas image before upgrade.'
    kubectl -n platform patch deployment platform-atlas --type=json -p "$patch" -o name
    patch=$(atlas_image_patch required)
    [[ -z $patch ]] || fail 'Duplicate Atlas image ownership remains. Inspect the Deployment before retrying.'
    check_release_unchanged
  fi
  # Only the first upgrade in this stage changes the managed image.
  previous_image=
}

published_values() {
  local version=$1 source=$2 metadata
  metadata=$(helm show chart "$PLATFORM_CHART" --version "$version") || return 1
  [[ $(awk '/^version:/ {gsub(/"/, "", $2); print $2}' <<<"$metadata") == "$version" &&
  $(awk '/^appVersion:/ {gsub(/"/, "", $2); print $2}' <<<"$metadata") == "$source" ]] ||
    fail 'Home Platform chart identity differs from the published release.'
  helm show values "$PLATFORM_CHART" --version "$version"
}

failed_atlas_image() {
  local revision=$1 version=$2 source=$3 defaults image=$atlas_image
  # The latest chart may have advanced after the failed attempt. Verify that
  # attempt against its own published chart, not today's tag or default.
  if [[ $version != "$chart_version" ]]; then
    defaults=$(published_values "$version" "$source") || return 1
    image=$(atlas_chart_default "$defaults") || return 1
  fi
  platform_values "$revision" | python3 "$SCRIPT_DIR/release/platform-release.py" failed-image "$image"
}

resolve_backup_image() {
  local pin=${state[backup_pin]:-} default identity version source previous
  [[ $architecture == aarch64 ]] || fail 'The managed backup export image requires ARM64.'
  grep -Eq '^  prepareGuard: false[[:space:]]*$' <<<"$backup_defaults" ||
    fail 'Published chart lacks backup support. Check chart publication before setup.'
  default=$(awk '/^  image:/ {print $2}' <<<"$backup_defaults")
  if [[ $default == "$BACKUP_LATEST" ]]; then
    grep -Eq '^  resolvedImage: ""[[:space:]]*$' <<<"$backup_defaults" ||
      fail 'Published backup chart cannot accept a resolved image.'
  elif [[ ! $default =~ $BACKUP_DIGEST ]]; then
    fail 'Cannot verify the published backup image.'
  fi

  # Older setup saved the chart default as an override. Only migrate that
  # exact value, using the deployed chart even during failed Atlas recovery.
  if [[ -n $pin && ${state[legacy_backup]:-false} == true ]]; then
    identity=$(python3 "$SCRIPT_DIR/release/platform-release.py" deployed-chart "$chart_version" <<<"$1")
    read -r version source <<<"$identity"
    previous=$(published_values "$version" "$source" | chart_section backup | awk '/^  image:/ {print $2}')
    [[ $previous =~ $BACKUP_DIGEST ]] || fail 'Cannot verify the previous backup image.'
    if [[ $pin == "$previous" ]]; then pin=; fi
  fi
  if [[ -z $pin && $default == "$BACKUP_LATEST" ]]; then
    backup_image=$(python3 "$SCRIPT_DIR/release/platform_image.py" backup)
    [[ $backup_image =~ $BACKUP_DIGEST ]] || fail 'Invalid resolved backup image.'
    backup_args=(--set-string "backup.image=$BACKUP_LATEST" --set-string "backup.resolvedImage=$backup_image")
  else
    backup_image=${pin:-$default}
    backup_args=(--set-string "backup.image=$backup_image")
  fi
  echo "Using backup image $backup_image."
}

inspect_installation() {
  local requested=$1 marker snapshot key value condition failed revision='' history=''
  local failure failed_version failed_source failed_image='' selected=$atlas_image
  marker=$(kubectl -n platform get configmap home-platform-fresh-install --ignore-not-found -o name)
  upgrading=false
  if [[ -n $marker ]]; then upgrading=true; fi
  # Helm 4 lists all statuses. Inspection errors must never imply a fresh host.
  release_listing=$(platform_listing)
  failure=$(python3 "$SCRIPT_DIR/release/platform-release.py" release "$chart_version" "$upgrading" "$chart_source" "$architecture" <<<"$release_listing")
  repair_mode=optional
  if [[ -n $failure ]]; then
    repair_mode=required
    read -r failed failed_version failed_source <<<"$failure"
    history=$(helm history home-platform --namespace platform --max 2 -o json)
    revision=$(python3 "$SCRIPT_DIR/release/platform-release.py" history "$failed_version" "$failed_source" "$failed" <<<"$history")
    failed_image=$(failed_atlas_image "$failed" "$failed_version" "$failed_source")
  fi
  check_storage
  state=()
  upgrade_guard=false
  default_manual_runs=true
  previous_image=
  if $upgrading; then
    snapshot=$(platform_values "$revision" |
      python3 "$SCRIPT_DIR/release/platform-release.py" state "$gateway_name" "$atlas_image")
    while IFS='=' read -r key value; do state[$key]=$value; done <<<"$snapshot"
    if [[ $architecture == aarch64 ]]; then
      default_manual_runs=${state[manual]}
      if [[ -n $failure && (-z ${state[image]} || ${state[image]} == "$failed_image") ]]; then
        fail 'Failed release is not a managed Atlas image upgrade. Inspect Helm history.'
      fi
    fi
    if ! enabled shared; then check_provider_migration; fi
    if enabled slots; then
      condition=$(kubectl get validatingadmissionpolicy platform-protect-application-registration -o jsonpath='{.spec.matchConditions[0].name}')
      if [[ $condition == fixed-registration-slot ]]; then upgrade_guard=true; fi
    fi
  else
    state=([identity]=false [gateway]=false [slots]=false [isolated]=false [shared]=false [reconciler]=false [published]=false [origin]='')
  fi
  # Resolve once for the whole run. Passing the digest alone does not install
  # Atlas before its administrator identity is available.
  if [[ -z $backup_image && ($backup_enabled == true || ${state[backup]:-false} == true) ]]; then
    resolve_backup_image "${history:-$release_listing}"
  fi
  if [[ $atlas_image == "$ATLAS_LATEST" && ${state[managed]:-true} == true ]]; then
    if [[ -z $resolved_image ]]; then
      resolved_image=$(python3 "$SCRIPT_DIR/release/platform_image.py" atlas)
      [[ $resolved_image =~ $ATLAS_DIGEST ]] || fail 'Invalid resolved Atlas image.'
      echo "Using Atlas image $resolved_image."
    fi
    selected=$resolved_image
  fi
  if [[ -n ${state[image]:-} && (${state[image]} != "$selected" || -n $failure) ]]; then
    previous_image=${state[image]}
  fi
  case $requested in
  gateway)
    enabled isolated && enabled identity && enabled slots && enabled shared ||
      fail 'Run with --prepare-isolation first, then verify isolation, MFA, recovery, gateway ownership and reconciler permissions.'
    ;;
  publish)
    enabled gateway && enabled reconciler && enabled isolated && enabled shared ||
      fail 'Verify the isolated gateway and reconciler in a previous setup before publishing ingress.'
    ;;
  isolation)
    if enabled gateway && ! enabled isolated; then fail 'Review isolation migration for the existing gateway before setup.'; fi
    ;;
  esac
}

choose_gateway_domain() {
  local current=${state[origin]#https://} answer
  [[ -z $gateway_name ]] || return 0
  if ! [[ -t 0 ]]; then
    [[ -n $current ]] || fail 'Supply --gateway-name NAME.'
    return 0
  fi
  if [[ -n $current ]]; then
    printf 'Gateway domain [%s] (Enter to keep, renaming requires migration): ' "$current" >&2
  else
    printf 'Gateway domain (short name or full MagicDNS hostname, without https://): ' >&2
  fi
  IFS= read -r answer || fail 'Cannot read the gateway domain.'
  if [[ -n $current ]]; then
    [[ -z $answer || $answer == "$current" || $answer == "${current%%.*}" ]] ||
      fail 'Changing an existing authentik origin requires a separately reviewed Helm upgrade.'
    return 0
  fi

  gateway_name=${answer%%.*}
  validate_gateway_name "$gateway_name"
  if [[ $answer == *.* ]]; then
    [[ ${answer#*.} =~ ^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.ts\.net$ ]] ||
      fail 'Expected a full MagicDNS hostname under the Tailscale tailnet domain.'
    requested_domain=$answer
  fi
}

prepare_installation() {
  choose_gateway_domain
  if ! $upgrading; then
    kubectl create namespace platform --dry-run=client -o yaml | kubectl apply -f - >/dev/null
    kubectl -n platform create configmap home-platform-fresh-install >/dev/null
  fi
  kubectl create namespace tailscale --dry-run=client -o yaml | kubectl apply -f - >/dev/null

  prepare_credentials
}

upgrade_platform() {
  local args=(upgrade --install home-platform "$PLATFORM_CHART" --version "$chart_version" --namespace platform)
  if $upgrading; then args+=(--reset-then-reuse-values); fi
  args+=("${backup_args[@]}")
  if [[ -n $resolved_image && ${state[managed]:-true} == true ]]; then
    args+=(--set-string "atlas.resolvedImage=$resolved_image")
    args+=(--set-string "atlas.resolvedIconImage=$resolved_image")
  fi
  if [[ -n $previous_image ]]; then prepare_atlas_upgrade; fi
  helm "${args[@]}" --set tailscaleOperator.enabled=true "$@"
  upgrading=true
}

initialize_identity() {
  local operator_deployment tailnet_domain
  operator_deployment=$(kubectl -n tailscale get deployment operator --ignore-not-found -o name)
  if ! $upgrading || [[ -z $operator_deployment ]]; then
    upgrade_platform --wait --timeout 10m
  fi
  wait_for_operator
  tailnet_domain=$(python3 "$SCRIPT_DIR/tailscale/tailscale-domain.py")
  [[ -z $requested_domain || $requested_domain == "$gateway_name.$tailnet_domain" ]] ||
    fail "Gateway domain must match the discovered tailnet domain $tailnet_domain."
  authentik_origin="https://$gateway_name.$tailnet_domain"
  echo "Using future Authentik origin $authentik_origin; verify the assigned gateway address before exposing it."
}

apply_stage() {
  local requested=$1 domain
  local args=(--set identity.authentik.bootstrap.automated=true
    --set identity.authentik.sharedGatewayProvider=true
    --set identity.authentik.applicationRegistrationGuardEnabled=true
    --wait --wait-for-jobs --timeout 25m)
  if enabled identity; then
    authentik_origin=${state[origin]}
  else
    initialize_identity
    args+=(--set identity.authentik.enabled=true --set-string "identity.authentik.baseUrl=$authentik_origin")
  fi

  # The worker must see a live guard before mounting registrations.
  if ! enabled slots || $upgrade_guard; then
    upgrade_platform "${args[@]}" --set "identity.authentik.registrationGuardUpgrade=$upgrade_guard"
  fi
  args+=(--set identity.authentik.registrationGuardUpgrade=false --set identity.authentik.applicationRegistrationSlotEnabled=true)
  # The ARM64 image needs the administrator identity from the preceding bootstrap.
  if [[ $architecture == aarch64 ]]; then
    args+=(--set atlas.useManagedImage=true --set atlas.discoverAllByDefault=true)
    if [[ $default_manual_runs == true ]]; then args+=(--set atlas.manualRunsEnabled=true); fi
  fi
  if $backup_enabled; then
    args+=(--set backup.enabled=true)
    local guard
    guard=$(kubectl get validatingadmissionpolicybinding home-platform-backup --ignore-not-found -o name)
    if [[ -z $guard ]]; then
      upgrade_platform "${args[@]}" --set backup.prepareGuard=true
    fi
    args+=(--set backup.prepareGuard=false)
  fi
  case $requested in
  isolation)
    if ! enabled isolated; then
      args+=(--set authorization.tailscale.enabled=true --set authorization.tailscale.httpsIngress=true
        --set authorization.tailscale.isolationManaged=true --set authorization.tailscale.publishIngress=false)
    fi
    ;;
  gateway)
    if ! enabled gateway; then
      domain=${authentik_origin#https://}
      [[ $domain =~ ^[a-z0-9][a-z0-9.-]*\.ts\.net$ ]] || fail 'Expected a Tailscale gateway origin.'
      args+=(--set-string "authorization.domain=$domain" --set-string "authorization.authHost=$domain"
        --set-string "authorization.tailscale.hostname=${domain%%.*}" --set authorization.tailscale.publishIngress=false
        --set authorization.tailscale.isolationAcknowledged=true --set identity.authentik.policyConfigured=true
        --set authorization.applicationOwnedGatewayMigrationAcknowledged=true --set authorization.applicationOwnedGateway=true
        --set authorization.enabled=true)
    fi
    args+=(--set identity.authentik.reconciler.enabled=true --set identity.authentik.mobileAuth=true)
    ;;
  publish)
    kubectl -n platform rollout status deployment/platform-mobile-auth --timeout=10m
    args+=(--set authorization.tailscale.publishIngress=true)
    ;;
  esac
  upgrade_platform "${args[@]}"
  if [[ $requested == gateway ]]; then
    kubectl -n platform rollout status deployment/platform-mobile-auth --timeout=10m
  fi
  if [[ $requested == publish ]] || { enabled gateway && enabled isolated && enabled published; }; then
    python3 "$SCRIPT_DIR/tailscale/tailscale-approve-gateway.py" "$authentik_origin"
  fi
  verify_platform
}

advance_stage() {
  local requested=$1
  printf '%s\n' "$2"
  # Recheck the live prerequisites after each Helm upgrade.
  require_k3s_secretbox
  secret_state platform ghcr-pull .dockerconfigjson kubernetes.io/dockerconfigjson ||
    fail 'Registry Secret missing or invalid; inspect the platform before continuing.'
  secret_state platform platform-authentik-reconciler token Opaque ||
    fail 'Reconciler Secret missing or invalid; inspect the platform before continuing.'
  inspect_installation "$requested"
  [[ $upgrading == true && ${state[origin]} == "$authentik_origin" ]] ||
    fail 'Platform identity changed during full setup; inspect the release and restart setup.'
  apply_stage "$requested"
}

main() {
  [[ $EUID -eq 0 ]] || fail 'Run as root (sudo bash scripts/setup-home-platform.sh).'
  parse_arguments "$@"
  if [[ $stage == full ]]; then
    echo 'Full setup will isolate Traefik, enable the gateway and publish ingress to the tailnet without pausing. Use --platform-only to stop before these stages.' >&2
  fi
  initialize_host
  check_platform_secrets
  resolve_platform_chart
  inspect_installation "$stage"
  if $upgrading; then
    echo 'Helm upgrades may change or remove existing resources. Verify stateful backups and recovery before running setup.' >&2
  fi
  prepare_installation
  apply_stage "$stage"
  if [[ $stage == full ]]; then
    advance_stage isolation 'Preparing Traefik isolation.'
    advance_stage gateway 'Enabling the shared gateway and Authentik reconciler.'
    advance_stage publish 'Publishing ingress to the tailnet.'
    echo 'Verify the assigned gateway address, DNS and TLS before enabling application routes.'
  fi
  echo 'Platform and Tailscale operator deployments rolled out; verify the operator node in the Tailscale console.'
  if [[ -n $backup_image ]]; then
    kubectl -n home-platform-backup get cronjob home-platform-backup -o name
    local installed_image
    installed_image=$(kubectl -n platform get podtemplate home-platform-backup-export -o jsonpath='{.template.spec.containers[0].image}')
    [[ $installed_image == "$backup_image" ]] || fail 'Live backup exporter image differs from the selected digest.'
    echo 'Backup schedule installed. Verify a recovery point and keep /etc/home-platform/backup securely offline.'
  fi
  configure_atlas_metrics
  echo "Back up $CREDENTIALS_DIR securely outside this server; it contains administrator credentials."
}

main "$@"
