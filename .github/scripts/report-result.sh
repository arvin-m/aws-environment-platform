#!/usr/bin/env bash
# Store a pipeline result and send it to the results queue; usage: report-result.sh PHASE STATUS [OUTPUTS_JSON_FILE]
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

# Kept first, so the reconciler can restore the result if the message never arrives.
printf '%s' "$body" | aws s3 cp - "s3://$STATE_BUCKET/results/$ENVIRONMENT_ID/$OPERATION_ID.json" \
  --content-type application/json --only-show-errors
aws sqs send-message --queue-url "$RESULTS_QUEUE_URL" --message-body "$body" \
  --query MessageId --output text
