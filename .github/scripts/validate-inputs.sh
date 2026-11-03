#!/usr/bin/env bash
# Check each named environment variable against its pattern; usage: validate-inputs.sh NAME...
set -euo pipefail

declare -A patterns=(
  [ENVIRONMENT_ID]='^[a-z][a-z0-9-]{2,30}[a-z0-9]$'
  [REQUEST_ID]='^[A-Za-z0-9-]{1,64}$'
  [OPERATION_ID]='^[A-Za-z0-9-]{1,64}$'
  [NONCE]='^[A-Za-z0-9_-]{16,128}$'
  [SIZE]='^(small|medium)$'
  [BUNDLE_SHA256]='^[0-9a-f]{64}$'
  [SOURCE_SHA]='^[0-9a-f]{40}$'
)

for name in "$@"; do
  pattern=${patterns[$name]:?no pattern for $name}
  value=${!name-}
  if [[ ! $value =~ $pattern ]]; then
    echo "::error::$name is invalid"
    exit 1
  fi
done
