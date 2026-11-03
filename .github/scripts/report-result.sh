#!/usr/bin/env bash
# Send a pipeline result to the results queue; usage: report-result.sh PHASE STATUS [OUTPUTS_JSON_FILE]
set -euo pipefail

phase=$1
status=$2
outputs_file=${3:-}
outputs='{}'
if [[ -n $outputs_file && -s $outputs_file ]]; then
  outputs=$(<"$outputs_file")
fi

body=$(jq -cn \
  --arg operation_id "$OPERATION_ID" \
  --arg nonce "$NONCE" \
  --arg environment_id "$ENVIRONMENT_ID" \
  --arg phase "$phase" \
  --arg status "$status" \
  --arg run_id "$GITHUB_RUN_ID" \
  --arg run_attempt "$GITHUB_RUN_ATTEMPT" \
  --argjson outputs "$outputs" \
  '$ARGS.named | del(.outputs) + {outputs: $outputs}')

aws sqs send-message --queue-url "$RESULTS_QUEUE_URL" --message-body "$body" \
  --query MessageId --output text
