#!/usr/bin/env bash
# Export account-derived platform settings, so no account identifier is stored in the repository.
set -euo pipefail

account=$(aws sts get-caller-identity --query Account --output text)
{
  echo "RESULTS_QUEUE_URL=https://sqs.${AWS_REGION}.amazonaws.com/${account}/envplat-pipeline-results"
  echo "TF_VAR_permissions_boundary_arn=arn:aws:iam::${account}:policy/envplat/envplat-environment-boundary"
  echo "TF_VAR_platform_boundary_arn=arn:aws:iam::${account}:policy/envplat/envplat-platform-boundary"
} >> "$GITHUB_ENV"
