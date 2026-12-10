# Cleanup failure

`envplat-cleanup-failed` fires when an environment's destroy has failed three times in a row.
The reconciler retries a failed destroy 30 minutes after each failure; after the third it stops
and counts the environment as `needs_attention` on every sweep until an operator acts. Resources
may still exist and still cost money.

## 1. Find the environment

```bash
envctl list --state FAILED
envctl inspect ENV_ID
```

`Destroy attempts` shows 3, `Resources may exist` shows yes, and the operation line carries the
error. The audit trail lists each `destroy` and `retry-destroy` with its run.

## 2. Read the failing run

The run ID is on the operation line. The Terraform error in the destroy step names the resource
and the reason, for example deletion protection, a resource changed outside the platform, or a
permission the environment role lacks.

```bash
gh run view RUN_ID --log-failed
```

## 3. List what is left

Every environment resource carries the tag `EnvironmentId`:

```bash
aws resourcegroupstaggingapi get-resources \
  --tag-filters Key=EnvironmentId,Values=ENV_ID \
  --query 'ResourceTagMappingList[].ResourceARN'
aws iam list-roles --query "Roles[?starts_with(RoleName, 'envplat-env-ENV_ID-')].RoleName"
```

The tagging API can miss IAM roles, so roles are also checked by name.

## 4. Remove the cause, then destroy again

Fix what the run reported, outside the platform if needed. For example, for deletion protection:

```bash
aws dynamodb update-table --table-name envplat-env-ENV_ID-orders --no-deletion-protection-enabled
```

Then destroy through the platform, so state, inventory, and the audit trail stay correct:

```bash
envctl destroy ENV_ID --wait
```

Operators can destroy any environment, and the retry limit applies only to the reconciler. A
successful destroy moves the environment to `DESTROYED`, and the alarm returns to OK within
15 minutes.

## 5. Last resort: remove resources by hand

Only when the destroy workflow itself cannot run (for example, its state file is damaged), delete
the resources found in step 3 in the console or CLI, then confirm both commands in step 3 return
nothing. The environment record stays `FAILED`; leave it, since the reconciler only counts it and
no new environment can reuse its ID. Record what was removed in the environment's issue or ticket.

The record also keeps its place in the active environment limits. Release it once step 3 returns
nothing, using the owner shown by `envctl inspect demo-0001 --json`:

```bash
for key in ACTIVE#PLATFORM "ACTIVE#OWNER#<owner>"; do
  aws dynamodb update-item --table-name envplat-control \
    --key "{\"pk\": {\"S\": \"$key\"}, \"sk\": {\"S\": \"ACTIVE\"}}" \
    --update-expression "DELETE environment_ids :id" \
    --expression-attribute-values '{":id": {"SS": ["demo-0001"]}}'
done
```
