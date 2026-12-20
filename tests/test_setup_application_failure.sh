#!/usr/bin/env bash
set -eu
root=$(cd "$(dirname "$0")/.." && pwd)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cat >"$tmp/kubectl" <<'EOF'
#!/usr/bin/env bash
printf '%s\n' '{"spec":{"ingressClassName":"traefik","rules":[{"host":"test.example.ts.net"}]}}'
EOF
cat >"$tmp/helm" <<'EOF'
#!/usr/bin/env bash
case "$1" in
  pull)
    [[ $2 == oci://ghcr.io/hehmde-lab/home-platform/charts/application && $3 == --destination ]] || exit 2
    echo fixture >"$4/application-0.18.1.tgz"
    ;;
  show)
    case "$2" in
      chart) printf '%s\n' 'name: application' '  home-platform.hehmde.dev/api-routing: shared-v1' 'version: 0.18.1' 'appVersion: aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa' ;;
      values) echo 'registryPullSecret: {enabled: false}' ;;
      *) exit 2 ;;
    esac
    ;;
  list) echo '[]' ;;
  template) echo '  setting: "eyJyZWdpc3RyeSI6eyJlbmFibGVkIjpmYWxzZX19"' ;;
  upgrade) echo "$*" >> "$TEST_LOG"; exit 1 ;;
  *) exit 2 ;;
esac
EOF
if [[ $(uname -s) == MINGW* || $(uname -s) == MSYS* ]]; then
  cat >"$tmp/python3" <<'EOF'
#!/usr/bin/env bash
exec python "$@"
EOF
  chmod +x "$tmp/python3"
fi
chmod +x "$tmp/kubectl" "$tmp/helm"
printf 'components: {}\n' >"$tmp/values.yaml"
export TEST_LOG="$tmp/helm.log"
if PATH="$tmp:$PATH" bash "$root/scripts/setup-application.sh" --app example --values "$tmp/values.yaml" </dev/null >"$tmp/output" 2>&1; then
  echo 'Expected registration failure' >&2
  exit 1
fi
if [[ ! -f $TEST_LOG ]]; then
  cat "$tmp/output" >&2
  exit 1
fi
[[ $(wc -l <"$TEST_LOG") -eq 1 ]]
grep -q 'gateway.routesEnabled=false' "$TEST_LOG"
! grep -Eq 'REVIEWED|VERIFIED|confirm access' "$tmp/output"
