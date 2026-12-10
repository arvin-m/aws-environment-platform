# Failure and recovery: a blocked cleanup and a lost result

This is a recorded run against the deployed platform on 2026-12-10, with one requester and one
approver. Two failures were caused on purpose: a destroy that could not finish, and a pipeline
result that never arrived. Commands and output are as printed, shortened where marked with `...`,
and with the AWS account ID replaced by `<account-id>`. Commands run directly against AWS rather
than through `envctl` are marked `as administrator`. Times are UTC.

For a run without failures, see the [walkthrough](walkthrough.md).

## A cleanup that cannot finish

### 1. Cause the failure

`recover-0001` was requested, approved, and `READY`. Deletion protection was then switched on for
its table, outside the platform, and the requester destroyed the environment:

```text
$ aws dynamodb update-table --table-name envplat-env-recover-0001-orders \
    --deletion-protection-enabled ...    # as administrator
true

$ envctl destroy recover-0001 --yes --wait    # as requester
Environment   recover-0001
State         FAILED
...
Operation     destroy failed (op-0f5ec0f4d28a498786d7f9301e1450e0), run 48489487922
```

The command exits non-zero. `envctl inspect` shows that the environment is not gone:

```text
Resources may exist              yes
Destroy attempts                 1
```

Terraform had removed everything except the protected table.

### 2. The platform retries, then stops

The reconciler runs every ten minutes. It retries a failed destroy once 30 minutes have passed
since the failure, and stops after three failures in a row. From its log, one line per sweep:

| Sweep | Outcome for `recover-0001` | Destroy run |
|---|---|---|
| 06:47 to 07:07 | `retry_waiting` | |
| 07:17:18 | `retried` | 48494363875, failed |
| 07:27 to 07:47 | `retry_waiting` | |
| 07:57:17 | `retried` | 48500138221, failed |
| 08:07:18 | `needs_attention` | none started |

Retries clear temporary faults. This fault was still there after the third attempt, so the
platform stopped and left it to a person. The `envplat-cleanup-failed` alarm fired at 08:08:56
and notified the `envplat-alerts` topic.

### 3. Find the cause

These steps follow the [cleanup failure runbook](runbooks/cleanup-failure.md).

```text
$ envctl inspect recover-0001    # as requester
State                            FAILED
Operation                        destroy failed (op-df62d03ec8a64b2bb97bdd9f731e4d5e), run 48500138221
Resources may exist              yes
Destroy attempts                 3
...

$ gh run view 48500138221 --log-failed
...
Error: deleting AWS DynamoDB Table (envplat-env-recover-0001-orders): ... ValidationException:
Resource cannot be deleted as it is currently protected against deletion. Disable deletion
protection first.

$ aws resourcegroupstaggingapi get-resources --tag-filters Key=EnvironmentId,Values=recover-0001 \
    --query 'ResourceTagMappingList[].ResourceARN'
[
    "arn:aws:dynamodb:us-east-1:<account-id>:table/envplat-env-recover-0001-orders"
]
```

The run names the cause, and the tag query confirms that the table is the only resource left.

### 4. Remove the cause and destroy again

Only the protection is changed by hand. The table itself is removed through the platform, which
keeps the Terraform state, the environment record, and the audit trail correct.

```text
$ aws dynamodb update-table --table-name envplat-env-recover-0001-orders \
    --no-deletion-protection-enabled ...    # as administrator
false

$ envctl destroy recover-0001 --yes --wait    # as requester
Environment   recover-0001
State         DESTROYED
...
Operation     destroy succeeded (op-5c76fd06d2fa404e83363c0793834d46), run 48502033983
```

Checked independently afterwards:

```text
$ aws resourcegroupstaggingapi get-resources --tag-filters Key=EnvironmentId,Values=recover-0001 \
    --query 'ResourceTagMappingList[].ResourceARN'
[]

$ aws iam list-roles --query "Roles[?starts_with(RoleName, 'envplat-env-recover-0001-')].RoleName"
[]

$ aws dynamodb describe-table --table-name envplat-env-recover-0001-orders
An error occurred (ResourceNotFoundException) ...
```

The 08:17 sweep counted no environment needing attention, and the alarm returned to OK at
08:23:56.

### 5. Audit trail

The trail from the first destroy onwards. It separates what a person asked for from what the
platform did on its own.

| Time | Action | Actor | Detail |
|---|---|---|---|
| 06:42:09 | destroy | requester | `op-0f5ec0f4…` |
| 06:42:11 | dispatch | worker | `op-0f5ec0f4…` dispatched run 48489487922 |
| 06:42:46 | destroy-result | pipeline | `op-0f5ec0f4…` failed |
| 07:17:18 | retry-destroy | reconciler | `op-48b3cf74…` |
| 07:17:22 | dispatch | worker | `op-48b3cf74…` dispatched run 48494363875 |
| 07:18:04 | destroy-result | pipeline | `op-48b3cf74…` failed |
| 07:57:17 | retry-destroy | reconciler | `op-df62d03e…` |
| 07:57:22 | dispatch | worker | `op-df62d03e…` dispatched run 48500138221 |
| 07:57:55 | destroy-result | pipeline | `op-df62d03e…` failed |
| 08:09:49 | destroy | requester | `op-5c76fd06…` |
| 08:09:54 | dispatch | worker | `op-5c76fd06…` dispatched run 48502033983 |
| 08:10:43 | destroy-result | pipeline | `op-5c76fd06…` succeeded |

The two changes to deletion protection are not in this trail, because they were made directly in
AWS.

## A result that never arrives

A pipeline run reports by sending a message to a queue, and also stores a copy of the result in
S3. Without a repair, an environment whose message is lost would wait indefinitely for a run that
has already finished.

### 1. Lose the result

Delivery from the results queue was paused, and `recover-0002` was requested. When its plan run
finished, the result message was deleted from the queue and delivery was resumed. The run had
succeeded, but the platform had not heard from it:

```text
$ gh run view 48489645003 --json conclusion,updatedAt,displayTitle
{"conclusion":"success","displayTitle":"plan recover-0002 op-6c2a2f6978f94b869c61c95b03eda654","updatedAt":"2026-12-10T06:44:00Z"}

$ envctl status recover-0002    # as requester
Environment  recover-0002
State        PLANNING
...
Operation    plan pending (op-6c2a2f6978f94b869c61c95b03eda654)
Plan         -
```

### 2. The reconciler restores it

The reconciler looks up the run of every pending operation. When a run has been finished for five
minutes without a result, it reads the stored copy. The 06:57 sweep did this, with no action from
anyone (excerpt):

```text
{"timestamp": "2026-12-10T06:57:20Z", "message": "environment checked", ... "environment_id": "recover-0002", "operation_id": "op-6c2a2f6978f94b869c61c95b03eda654", "outcome": "restored"}
```

```text
$ envctl status recover-0002    # as requester
Environment   recover-0002
State         AWAITING_APPROVAL
...
Operation     plan succeeded (op-6c2a2f6978f94b869c61c95b03eda654), run 48489645003
Plan hash     4d8319aefab6102ebce0fb03a7c2f5624ff8a89674c586e246df0338c0f1256f
Plan changes  12 create
```

### 3. Carry on as normal

The restored result carries the plan's hash, so approval works as it does for any other plan. The
environment was approved, deployed, and destroyed, and the same checks found nothing left
afterwards.

| Time | Action | Actor | Detail |
|---|---|---|---|
| 06:43:15 | request | requester | `op-6c2a2f69…` |
| 06:43:20 | dispatch | worker | `op-6c2a2f69…` dispatched run 48489645003 |
| 06:57:20 | plan-result | reconciler | `op-6c2a2f69…` succeeded, restored from storage |
| 06:57:52 | approve | approver | `op-5d3a71aa…` |
| 06:57:57 | dispatch | worker | `op-5d3a71aa…` dispatched run 48491625450 |
| 06:58:54 | apply-result | pipeline | `op-5d3a71aa…` succeeded |
| 06:58:55 | destroy | requester | `op-d1d97e45…` |
| 06:58:57 | dispatch | worker | `op-d1d97e45…` dispatched run 48491758112 |
| 06:59:39 | destroy-result | pipeline | `op-d1d97e45…` succeeded |

A restored result is recorded under `reconciler` rather than `pipeline`, so the repair stays
visible. If no stored copy exists, the reconciler marks the operation as failed with the run's
conclusion instead, as described under [Reconciler](architecture/overview.md#reconciler).
