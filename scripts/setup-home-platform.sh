#!/usr/bin/env bash
# GitHub Packages and Tailscale tokens are prompted securely when needed.
# Run as root from a trusted copy on the initialized Debian server.
set -Eeuo pipefail
set +x
umask 077

[[ $EUID -eq 0 ]] || {
  echo 'Run as root (sudo bash scripts/setup-home-platform.sh).' >&2
  exit 1
}
[[ $# == 0 ]] || {
  echo 'Usage: sudo bash scripts/setup-home-platform.sh' >&2
  exit 1
}
# Gateway name is non-secret; an existing identity origin is reused unchanged.
gateway_name=${HOME_PLATFORM_GATEWAY_NAME:-}
prepare_isolation=${HOME_PLATFORM_PREPARE_ISOLATION:-false}
gateway_ready=${HOME_PLATFORM_GATEWAY_READY:-false}
publish_ingress=${HOME_PLATFORM_PUBLISH_INGRESS:-false}
migration_ready=${HOME_PLATFORM_SHARED_PROVIDER_MIGRATION_READY:-false}
for flag in "$prepare_isolation" "$gateway_ready" "$publish_ingress" "$migration_ready"; do
  [[ $flag == true || $flag == false ]] || {
    echo 'Gateway flags must be true or false.' >&2
    exit 1
  }
done
SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
. "$SCRIPT_DIR/k3s-encryption-check.sh"
[[ -r "$SCRIPT_DIR/tailscale-bootstrap.py" && -r "$SCRIPT_DIR/tailscale-domain.py" ]] || {
  echo 'Tailscale bootstrap script missing.' >&2
  exit 1
}
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml
export HELM_REGISTRY_CONFIG=/root/.config/helm/registry/config.json
PLATFORM_CHART='oci://ghcr.io/hehmde-lab/home-platform/charts/home-platform'
[[ -r $KUBECONFIG ]] || {
  echo 'K3s kubeconfig missing; initialize the server first.' >&2
  exit 1
}
for executable in helm kubectl k3s openssl python3; do
  command -v "$executable" >/dev/null || {
    echo "Missing $executable; initialize the server first." >&2
    exit 1
  }
done
require_k3s_secretbox
kubectl get nodes >/dev/null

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

# Fail before any setup mutation when interactive credentials will be required.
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

for path in /root/.config /root/.config/helm /root/.config/helm/registry "$HELM_REGISTRY_CONFIG"; do
  [[ ! -L $path ]] || {
    echo "Refusing symlinked Helm config path: $path" >&2
    exit 1
  }
done
if ! chart_metadata=$(helm show chart "$PLATFORM_CHART" 2>/dev/null); then
  [[ -t 0 ]] || {
    echo 'A terminal is required for GitHub Packages login.' >&2
    exit 1
  }
  echo 'Helm stores the GitHub classic read:packages token base64-encoded, not encrypted, in root-only config.'
  read -r -p 'GitHub username: ' username
  unset token
  read -r -s -p 'GitHub classic read:packages token (input hidden): ' token
  echo
  [[ -n $username && -n $token && ${#token} -le 2048 ]] || {
    echo 'A GitHub username and token are required.' >&2
    exit 1
  }
  mkdir -p /root/.config/helm/registry
  chmod 700 /root/.config/helm/registry
  if ! printf '%s' "$token" | helm registry login ghcr.io --username "$username" --password-stdin; then
    unset token
    echo 'GitHub Packages login failed.' >&2
    exit 1
  fi
  unset token
  [[ -f $HELM_REGISTRY_CONFIG && ! -L $HELM_REGISTRY_CONFIG ]] || {
    echo 'Helm registry config missing.' >&2
    exit 1
  }
  chmod 600 "$HELM_REGISTRY_CONFIG"
  chart_metadata=$(helm show chart "$PLATFORM_CHART") || {
    echo 'Cannot access the private platform chart; check package permission and publication.' >&2
    exit 1
  }
fi
if [[ -f $HELM_REGISTRY_CONFIG ]]; then chmod 600 "$HELM_REGISTRY_CONFIG"; fi
chart_version=$(awk '/^version:/ {gsub(/"/, "", $2); print $2; exit}' <<<"$chart_metadata")
chart_source=$(awk '/^appVersion:/ {gsub(/"/, "", $2); print $2; exit}' <<<"$chart_metadata")
[[ $chart_version =~ ^0\.[1-9][0-9]*\.[1-9][0-9]*$ ]] || {
  echo 'Published platform chart has an invalid workflow version.' >&2
  exit 1
}
[[ $chart_source =~ ^[0-9a-f]{40}$ ]] || {
  echo 'Published platform chart has an invalid source commit.' >&2
  exit 1
}
echo "Using platform chart version $chart_version from commit $chart_source."

if ! helm show values "$PLATFORM_CHART" --version "$chart_version" | grep -E '^[[:space:]]+sharedGatewayProvider: false[[:space:]]*$' >/dev/null; then
  echo 'Cannot verify shared gateway provider support in the published platform chart.' >&2
  exit 1
fi

verify_platform() {
  kubectl -n platform rollout status deployment/postgres --timeout=5m
  kubectl -n platform rollout status deployment/silo --timeout=5m
  for ((attempt = 0; attempt < 120; attempt++)); do
    [[ -n $(kubectl -n tailscale get deployment operator --ignore-not-found -o name) ]] && break
    sleep 5
  done
  kubectl -n tailscale rollout status deployment/operator --timeout=10m
}

# Compare canonical decimal version components without shell integer overflow.
decimal_less() {
  local left=$1 right=$2 LC_ALL=C
  ((${#left} < ${#right})) || { ((${#left} == ${#right})) && [[ $left < $right ]]; }
}

# An existing release must be owned by this setup flow. Never guess whether a
# missing or failed release is safe to adopt or upgrade.
marker=$(kubectl -n platform get configmap home-platform-fresh-install --ignore-not-found -o name)
create_marker=false
upgrading=false
if [[ -z $marker ]]; then
  if helm status home-platform --namespace platform >/dev/null 2>&1; then
    echo 'An existing Home Platform release was found; use the documented recovery procedure.' >&2
    exit 1
  fi
  for pv in platform-postgres-data platform-silo-data; do
    existing=$(kubectl get pv "$pv" --ignore-not-found -o name)
    [[ -z $existing ]] || {
      echo "Existing volume $pv requires the documented recovery procedure." >&2
      exit 1
    }
  done
  create_marker=true
else
  release_status=$(helm status home-platform --namespace platform -o json) || {
    echo 'Cannot inspect the managed Home Platform release; use the documented recovery procedure.' >&2
    exit 1
  }
  if ! python3 -c 'import json,sys; sys.exit(json.load(sys.stdin)["info"]["status"] != "deployed")' <<<"$release_status"; then
    echo 'Home Platform is not deployed; inspect the failed or pending release before retrying (see README recovery guidance).' >&2
    exit 1
  fi
  installed_chart=$(helm list --namespace platform --filter '^home-platform$' -o json | python3 -c 'import json,sys; a=[x["chart"] for x in json.load(sys.stdin) if x["name"] == "home-platform"]; sys.exit(1) if len(a)!=1 else print(a[0])') || {
    echo 'Cannot determine the installed chart version.' >&2
    exit 1
  }
  [[ $installed_chart =~ ^home-platform-(0\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*))$ ]] || {
    echo 'Unrecognized installed chart version.' >&2
    exit 1
  }
  installed_version=${BASH_REMATCH[1]}
  IFS=. read -r _ installed_major installed_minor <<<"$installed_version"
  IFS=. read -r _ target_major target_minor <<<"$chart_version"
  if decimal_less "$target_major" "$installed_major" || { [[ $target_major == "$installed_major" ]] && decimal_less "$target_minor" "$installed_minor"; }; then
    echo 'Published chart is older than the installed release; refusing downgrade.' >&2
    exit 1
  fi
  # MySQL migration and recovery of Silo are not implicit upgrades.
  for resource in deployment/mysql pvc/platform-mysql-data; do
    existing=$(kubectl -n platform get "$resource" --ignore-not-found -o name)
    [[ -z $existing ]] || {
      echo "Legacy $resource exists; complete the database migration first." >&2
      exit 1
    }
  done
  existing=$(kubectl get pv platform-mysql-data --ignore-not-found -o name)
  [[ -z $existing ]] || {
    echo 'Legacy MySQL volume exists; complete the database migration first.' >&2
    exit 1
  }
  for resource in pvc/platform-silo-data secret/platform-silo-admin; do
    existing=$(kubectl -n platform get "$resource" --ignore-not-found -o name)
    [[ -n $existing ]] || {
      echo "Missing $resource; recover Silo before upgrading." >&2
      exit 1
    }
  done
  existing=$(kubectl get pv platform-silo-data --ignore-not-found -o name)
  [[ -n $existing ]] || {
    echo 'Missing Silo persistent volume; recover Silo before upgrading.' >&2
    exit 1
  }
  upgrading=true
fi

# An existing identity is preserved; a new one needs a single gateway DNS label.
identity_enabled=false
slot_enabled=false
gateway_enabled=false
isolation_prepared=false
reconciler_enabled=false
shared_provider=false
upgrade_guard=false
if $upgrading; then
  identity_state=$(helm get values home-platform --namespace platform --all -o json | python3 -c '
import json, sys
values = json.load(sys.stdin)
identity = values.get("identity", {}).get("authentik", {})
print("true" if identity.get("enabled") is True else "false")
origin = identity.get("baseUrl") or ""
if not isinstance(origin, str) or "\n" in origin or "\r" in origin:
    sys.exit("Invalid stored Authentik origin.")
print(origin)
gateway = values.get("authorization", {})
tailscale = gateway.get("tailscale", {})
if identity.get("applicationBlueprint") or identity.get("applicationBlueprintConfigMap"):
    sys.exit("Migrate legacy Authentik blueprints before managed setup.")
if gateway.get("enabled") and identity.get("enabled") and not gateway.get("applicationOwnedGateway"):
    sys.exit("Review and migrate legacy gateway ownership before managed setup.")
for flag in (gateway.get("enabled"), identity.get("applicationRegistrationSlotEnabled"),
             all(tailscale.get(k) is True for k in ("enabled", "httpsIngress", "isolationManaged")),
             identity.get("reconciler", {}).get("enabled"), identity.get("sharedGatewayProvider"),
             tailscale.get("publishIngress") is not False):
    print("true" if flag is True else "false")
') || {
    echo 'Cannot inspect existing authentik settings.' >&2
    exit 1
  }
  mapfile -t identity_parts <<<"$identity_state"
  identity_enabled=${identity_parts[0]}
  existing_origin=${identity_parts[1]}
  gateway_enabled=${identity_parts[2]}
  slot_enabled=${identity_parts[3]}
  isolation_prepared=${identity_parts[4]}
  reconciler_enabled=${identity_parts[5]}
  shared_provider=${identity_parts[6]}
  ingress_published=${identity_parts[7]}
  if [[ $identity_enabled != true && $gateway_enabled == true ]]; then
    echo 'Disable and review the existing authorization gateway before initializing authentik.' >&2
    exit 1
  fi
  if [[ $identity_enabled == true ]]; then
    [[ -n $existing_origin ]] || {
      echo 'Existing authentik origin is missing; inspect the release.' >&2
      exit 1
    }
    if [[ -n $gateway_name && $existing_origin != "https://$gateway_name."* ]]; then
      echo 'Changing an existing authentik origin requires a separately reviewed Helm upgrade.' >&2
      exit 1
    fi
  fi
fi
# A previous app blueprint can recreate a conflicting proxy provider on import.
# Retire it through its owning release, never by deleting application resources here.
if $upgrading && ! $shared_provider; then
  maps=$(kubectl -n platform get configmaps -o name)
  if grep -Eq '^configmap/platform-application-registration(-[0-9]+)?$' <<<"$maps"; then
    echo 'Withdraw app routes, restrict direct access, and retire existing registrations and per-app providers before shared provider migration.' >&2
    exit 1
  fi
  if $gateway_enabled; then
    ingress=$(kubectl get ingress --all-namespaces --field-selector metadata.name=platform-tailscale-gateway -o name)
    if $ingress_published || [[ -n $ingress ]]; then
      echo 'Disable gateway publication and verify that ingress is withdrawn before shared provider migration.' >&2
      exit 1
    fi
    if ! $migration_ready; then
      echo 'After retiring per-app proxy providers and routes, set HOME_PLATFORM_SHARED_PROVIDER_MIGRATION_READY=true.' >&2
      exit 1
    fi
  fi
fi
if $slot_enabled; then
  condition=$(kubectl get validatingadmissionpolicy platform-protect-application-registration -o jsonpath='{.spec.matchConditions[0].name}')
  if [[ $condition == fixed-registration-slot ]]; then upgrade_guard=true; fi
fi
if $gateway_ready && ! ($isolation_prepared && $identity_enabled && $slot_enabled && $shared_provider); then
  echo 'Run with HOME_PLATFORM_PREPARE_ISOLATION=true first, then verify isolation, MFA, recovery, gateway ownership and reconciler permissions.' >&2
  exit 1
fi
if $publish_ingress && ! ($gateway_enabled && $reconciler_enabled && $isolation_prepared && $shared_provider); then
  echo 'Verify the isolated gateway and reconciler in a previous setup before publishing ingress.' >&2
  exit 1
fi
if $prepare_isolation && $gateway_enabled && ! $isolation_prepared; then
  echo 'Review isolation migration for the existing gateway before setup.' >&2
  exit 1
fi
if [[ $identity_enabled != true ]]; then
  if [[ -z $gateway_name ]]; then
    [[ -t 0 ]] || {
      echo 'Set HOME_PLATFORM_GATEWAY_NAME to the gateway name.' >&2
      exit 1
    }
    read -r -p 'Gateway name (for example platform-gateway): ' gateway_name
  fi
  [[ ${#gateway_name} -le 63 && $gateway_name =~ ^[a-z0-9]([a-z0-9-]*[a-z0-9])?$ ]] || {
    echo 'Gateway name must be a lowercase DNS label of up to 63 letters, digits, or hyphens.' >&2
    exit 1
  }
fi

if $create_marker; then
  kubectl create namespace platform --dry-run=client -o yaml | kubectl apply -f - >/dev/null
  kubectl -n platform create configmap home-platform-fresh-install >/dev/null
fi
kubectl create namespace tailscale --dry-run=client -o yaml | kubectl apply -f - >/dev/null

# Use pipes for Secret payloads: neither token nor dockerconfig enters argv or disk.
create_registry_secret() {
  local ns=$1
  if ! printf '%s\0%s' "$registry_user" "$registry_token" | python3 -c '
import base64, json, sys
user, token = sys.stdin.buffer.read().split(b"\0", 1)
auth = base64.b64encode(user + b":" + token).decode("ascii")
config = json.dumps({"auths": {"ghcr.io": {"auth": auth}}}, separators=(",", ":"))
json.dump({"apiVersion":"v1", "kind":"Secret", "metadata":{"name":"ghcr-pull", "namespace":sys.argv[1]}, "type":"kubernetes.io/dockerconfigjson", "stringData":{".dockerconfigjson":config}}, sys.stdout)
' "$ns" | kubectl create -f - >/dev/null 2>&1; then
    echo "Could not create image-pull Secret in $ns; inspect access and retry." >&2
    return 1
  fi
}
valid_registry_credentials() {
  # Character ranges must use byte ordering regardless of the operator's locale.
  local LC_ALL=C
  [[ $registry_user =~ ^[a-zA-Z0-9-]+$ && ${#registry_user} -le 39 && $registry_token =~ ^[!-~]+$ && ${#registry_token} -le 2048 ]]
}
if $need_registry; then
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
fi

# A missing directory is safe to create only before PostgreSQL has a volume.
[[ ! -L /var/lib/platform && ! -L /var/lib/platform/postgres ]] || {
  echo 'Unsafe PostgreSQL data path.' >&2
  exit 1
}
if [[ ! -d /var/lib/platform/postgres ]]; then
  existing=$(kubectl get pv/platform-postgres-data --ignore-not-found -o name)
  [[ -z $existing ]] || {
    echo 'PostgreSQL volume exists but its data directory is missing; recover it first.' >&2
    exit 1
  }
  existing=$(kubectl -n platform get pvc/platform-postgres-data --ignore-not-found -o name)
  [[ -z $existing ]] || {
    echo 'PostgreSQL claim exists but its data directory is missing; recover it first.' >&2
    exit 1
  }
  install -d -m 0700 -o 999 -g 999 /var/lib/platform/postgres
fi

# Persist generated values root-only so a lost cluster Secret can be restored.
credentials=/root/home-platform-credentials
install -d -m 0700 "$credentials"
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
    file="$credentials/$key"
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
ensure_secret platform-postgres-admin /var/lib/platform/postgres POSTGRES_PASSWORD
ensure_secret platform-silo-admin /var/lib/platform/silo MINIO_ROOT_USER MINIO_ROOT_PASSWORD

operator_secret=$(kubectl -n tailscale get secret operator-oauth --ignore-not-found -o name)
if [[ -z $operator_secret ]]; then
  python3 "$SCRIPT_DIR/tailscale-bootstrap.py"
else
  echo 'Using existing Tailscale operator credentials.'
fi

helm_args=(upgrade --install home-platform "$PLATFORM_CHART" --version "$chart_version" --namespace platform)
if $upgrading; then
  echo 'Helm upgrades may change or remove existing resources. Review the release and verify stateful backups and recovery before running setup.' >&2
  helm_args+=(--reset-then-reuse-values)
fi
if [[ $identity_enabled != true ]]; then
  # The operator must exist before its Tailscale DNS name can be discovered.
  operator_deployment=$(kubectl -n tailscale get deployment operator --ignore-not-found -o name)
  if ! $upgrading || [[ -z $operator_deployment ]]; then
    helm "${helm_args[@]}" --set tailscaleOperator.enabled=true --wait --timeout 10m
    if ! $upgrading; then
      upgrading=true
      helm_args+=(--reset-then-reuse-values)
    fi
  fi
  for ((attempt = 0; attempt < 120; attempt++)); do
    [[ -n $(kubectl -n tailscale get deployment operator --ignore-not-found -o name) ]] && break
    sleep 5
  done
  kubectl -n tailscale rollout status deployment/operator --timeout=10m
  tailnet_domain=$(python3 "$SCRIPT_DIR/tailscale-domain.py") || exit 1
  authentik_origin="https://$gateway_name.$tailnet_domain"
  echo "Using future Authentik origin $authentik_origin; verify the assigned gateway address before exposing it."
  helm_args+=(--set identity.authentik.enabled=true
    --set-string "identity.authentik.baseUrl=$authentik_origin")
else
  authentik_origin=$existing_origin
fi
helm_args+=(--set identity.authentik.bootstrap.automated=true --set tailscaleOperator.enabled=true
  --set identity.authentik.sharedGatewayProvider=true --set identity.authentik.applicationRegistrationGuardEnabled=true --wait --wait-for-jobs --timeout 25m)

# The worker chart verifies the live guard before mounting protected registrations.
# Retain the original mount while upgrading a deployed single-registration guard.
if ! $slot_enabled || $upgrade_guard; then
  helm "${helm_args[@]}" --set "identity.authentik.registrationGuardUpgrade=$upgrade_guard"
fi
helm_args+=(--set identity.authentik.registrationGuardUpgrade=false
  --set identity.authentik.applicationRegistrationSlotEnabled=true)
if $prepare_isolation && ! $isolation_prepared; then
  helm_args+=(--set authorization.tailscale.enabled=true --set authorization.tailscale.httpsIngress=true
    --set authorization.tailscale.isolationManaged=true --set authorization.tailscale.publishIngress=false)
fi
if $gateway_ready && ! $gateway_enabled; then
  domain=${authentik_origin#https://}
  [[ $domain =~ ^[a-z0-9][a-z0-9.-]*\.ts\.net$ ]] || {
    echo 'Expected a Tailscale gateway origin.' >&2
    exit 1
  }
  helm_args+=(--set-string "authorization.domain=$domain" --set-string "authorization.authHost=$domain"
    --set-string "authorization.tailscale.hostname=${domain%%.*}" --set authorization.tailscale.publishIngress=false
    --set authorization.tailscale.isolationAcknowledged=true --set identity.authentik.policyConfigured=true
    --set authorization.applicationOwnedGatewayMigrationAcknowledged=true --set authorization.applicationOwnedGateway=true
    --set authorization.enabled=true)
fi
if $gateway_ready; then helm_args+=(--set identity.authentik.reconciler.enabled=true); fi
if $publish_ingress; then helm_args+=(--set authorization.tailscale.publishIngress=true); fi
helm "${helm_args[@]}"
verify_platform
kubectl -n platform rollout status deployment/platform-authentik-server --timeout=10m
kubectl -n platform rollout status deployment/platform-authentik-worker --timeout=10m
if ! secret_state platform platform-authentik-reconciler token Opaque; then
  echo 'Authentik reconciler Secret is missing or invalid; inspect bootstrap Job and recovery guidance.' >&2
  exit 1
fi
echo 'Platform and Tailscale operator deployments rolled out; verify the operator node in the Tailscale console.'
echo "Back up $credentials securely outside this server; it contains administrator credentials."
