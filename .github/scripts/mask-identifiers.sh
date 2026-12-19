#!/usr/bin/env bash
# Mask the deployed API, user pool, and client IDs in later steps; usage: mask-identifiers.sh TERRAFORM_DIR
set -euo pipefail

# Empty before the first deployment, when there is nothing to mask.
terraform -chdir="$1" output -json |
  jq -r '(.api_url.value // empty | split("/")[2] | split(".")[0]),
    (.user_pool_id.value // empty), (.cli_client_id.value // empty)' |
  while read -r value; do echo "::add-mask::$value"; done
