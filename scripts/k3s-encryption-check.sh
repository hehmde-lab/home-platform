#!/usr/bin/env bash
# Source this file; never print the encryption configuration or its keys.
require_k3s_secretbox() {
  local status
  if ! status=$(k3s secrets-encrypt status 2>/dev/null); then
    echo 'Cannot verify K3s Secrets encryption; stop and follow the recovery or migration runbook.' >&2
    return 1
  fi
  if ! grep -Eq '^Encryption Status:[[:space:]]*Enabled[[:space:]]*$' <<<"$status" ||
     ! grep -Eiq '^[[:space:]]*\*[[:space:]]+(secretbox|XSalsa20-POLY1305)([[:space:]]|$)' <<<"$status"; then
    echo 'K3s Secrets encryption with an active secretbox key is required; use the documented migration procedure.' >&2
    return 1
  fi
}
