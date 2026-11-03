#!/usr/bin/env bash
# Confirm no tagged resource or role remains for ENVIRONMENT_ID; the tagging API does not list IAM roles.
set -euo pipefail

remaining_roles() {
  local name tagged=0
  for name in $(aws iam list-roles --path-prefix /envplat/env/ \
    --query "Roles[?starts_with(RoleName, 'envplat-env-${ENVIRONMENT_ID}-')].RoleName" --output text); do
    if [[ $(aws iam list-role-tags --role-name "$name" \
      --query "Tags[?Key=='EnvironmentId'].Value" --output text) == "$ENVIRONMENT_ID" ]]; then
      tagged=$((tagged + 1))
    fi
  done
  echo "$tagged"
}

for attempt in $(seq 1 12); do
  resources=$(aws resourcegroupstaggingapi get-resources \
    --tag-filters "Key=EnvironmentId,Values=${ENVIRONMENT_ID}" \
    --query 'length(ResourceTagMappingList)' --output text)
  roles=$(remaining_roles)
  if [[ $resources == 0 && $roles == 0 ]]; then
    echo "no resources remain"
    exit 0
  fi
  echo "attempt $attempt: $resources tagged resources, $roles roles remain"
  sleep 10
done
echo "::error::resources remain after destroy"
exit 1
