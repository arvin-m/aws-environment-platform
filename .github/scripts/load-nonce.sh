#!/usr/bin/env bash
# Load the dispatch nonce from the event payload, masked before any step can print it.
set -euo pipefail

nonce=$(jq -r '.inputs.nonce // empty' "$GITHUB_EVENT_PATH")
# Checked before writing to GITHUB_ENV, where a newline would inject variables.
if [[ ! $nonce =~ ^[A-Za-z0-9_-]{16,128}$ ]]; then
  echo "::error::NONCE is invalid"
  exit 1
fi
echo "::add-mask::$nonce"
echo "NONCE=$nonce" >>"$GITHUB_ENV"
