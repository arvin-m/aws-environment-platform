#!/usr/bin/env bash
# Call GET /health with a SigV4-signed request until it returns 200; usage: health-check.sh BASE_URL
set -euo pipefail

url="${1%/}/health"
for attempt in $(seq 1 10); do
  # Credentials go through stdin config, not the command line.
  code=$(curl -sS -o /dev/null -w '%{http_code}' -K - "$url" <<CONFIG || true
aws-sigv4 = "aws:amz:${AWS_REGION}:execute-api"
user = "${AWS_ACCESS_KEY_ID}:${AWS_SECRET_ACCESS_KEY}"
header = "x-amz-security-token: ${AWS_SESSION_TOKEN}"
CONFIG
  )
  if [[ $code == 200 ]]; then
    echo "health check passed on attempt $attempt"
    exit 0
  fi
  echo "attempt $attempt: HTTP $code"
  sleep 6
done
echo "::error::health check failed"
exit 1
