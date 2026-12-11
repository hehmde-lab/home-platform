#!/usr/bin/env bash
set -Eeuo pipefail
set +x
umask 077

[[ ${GITHUB_REPOSITORY:-} == hehmde-lab/home-platform && ${GITHUB_REF:-} == refs/heads/main ]] || {
  echo 'Chart publication is restricted to Home Platform main.' >&2; exit 1;
}
[[ ${CHART_NAME:-} == application || ${CHART_NAME:-} == home-platform ]] || {
  echo 'Unsupported chart.' >&2; exit 1;
}
[[ ${GITHUB_RUN_NUMBER:-} =~ ^[1-9][0-9]*$ && ${GITHUB_RUN_ATTEMPT:-} =~ ^[1-9][0-9]*$ && ${GITHUB_SHA:-} =~ ^[0-9a-f]{40}$ ]] || {
  echo 'Invalid workflow run or source commit.' >&2; exit 1;
}
[[ -n ${GHCR_TOKEN:-} && -n ${GITHUB_ACTOR:-} && -d ${RUNNER_TEMP:-} ]] || {
  echo 'Missing registry or runner inputs.' >&2; exit 1;
}
version="0.${GITHUB_RUN_NUMBER}.${GITHUB_RUN_ATTEMPT}"
registry='ghcr.io/hehmde-lab/home-platform/charts'
registry_config="$RUNNER_TEMP/helm-chart-registry.json"
trap 'rm -f -- "$registry_config"' EXIT
python3 .github/scripts/chart-package-privacy.py "$CHART_NAME" before
mkdir -p "$RUNNER_TEMP/platform-charts"
helm package "helm/$CHART_NAME" --version "$version" --app-version "$GITHUB_SHA" --destination "$RUNNER_TEMP/platform-charts"
printf '%s' "$GHCR_TOKEN" | helm registry login ghcr.io --username "$GITHUB_ACTOR" --password-stdin --registry-config "$registry_config"
helm push "$RUNNER_TEMP/platform-charts/${CHART_NAME}-${version}.tgz" "oci://$registry" --registry-config "$registry_config"
python3 .github/scripts/chart-package-privacy.py "$CHART_NAME" after
