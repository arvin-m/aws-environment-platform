# Architecture

The platform provisions short-lived application environments in AWS from an approved template.
A request moves through policy validation, a reviewable Terraform plan, a separate human
approval, deployment, verification, and destruction, with every step recorded durably.

## Components

```mermaid
flowchart TB
    cli["envctl (CLI)"] -->|"JWT (Cognito)"| api["HTTP API + API Lambda<br/>authorization, policy, transitions"]
    api --> db[("DynamoDB<br/>requests, environments,<br/>operations, audit events")]
    db -->|stream| pipe["EventBridge Pipe"]
    pipe --> work[["SQS FIFO<br/>group = environment"]]
    work --> worker["Worker Lambda"]
    worker -->|"workflow_dispatch<br/>(GitHub App token)"| gha["GitHub Actions"]
    gha -->|"OIDC role"| tf["Terraform"]
    tf --> env["Application environment<br/>API Gateway + Lambda + DynamoDB"]
    tf --> state[("S3<br/>state, plans")]
    gha -->|"OIDC role"| results[["SQS<br/>pipeline results"]]
    results --> resultfn["Results Lambda"]
    resultfn --> db
    worker --> db
    sched["EventBridge schedule"] --> recon["Reconciler Lambda<br/>expiry, stuck operations, drift"]
    recon --> db
    recon -->|"run status,<br/>drift checks"| gha
```

The control plane (API, tables, queues, workers, state bucket) is deployed separately from the
environments it creates. Environment state lives under its own key, so destroying an
environment cannot reach control-plane resources.

## Request lifecycle

```mermaid
stateDiagram-v2
    [*] --> REQUESTED
    REQUESTED --> PLANNING
    PLANNING --> AWAITING_APPROVAL
    AWAITING_APPROVAL --> PLANNING: approval expired or request revised
    AWAITING_APPROVAL --> PROVISIONING: approved
    PROVISIONING --> READY: applied and health check passed
    READY --> DESTROYING: expiry or authorized destroy
    AWAITING_APPROVAL --> DESTROYED: rejected or withdrawn
    AWAITING_APPROVAL --> DESTROYING: destroy after a failed apply
    DESTROYING --> DESTROYED: resources verified removed
    PLANNING --> FAILED
    PROVISIONING --> FAILED
    DESTROYING --> FAILED
    FAILED --> PLANNING: planned again
    FAILED --> DESTROYING: cleanup or automatic retry
```

`FAILED` records which operation failed and the inventory known at that point. It never implies
that no resources exist; cleanup from `FAILED` goes through `DESTROYING` and its verification.

Every transition is a conditional write on the environment's version number. A transition that
loses the race is rejected, not merged.

## Reliability mechanisms

[Failure and recovery](../failure-recovery.md) shows a failed cleanup and a lost result on the
deployed platform.

| Concern | Mechanism |
|---|---|
| Request recorded but never dispatched | The state change and its pending operation are one DynamoDB write; the stream produced by that write is the dispatch. An operation still undispatched after 15 minutes is queued again by the reconciler. |
| Concurrent operations on one environment | FIFO message group per environment, plus version-checked writes as the guarantee. |
| Simultaneous requests for the last place | The active environment limits are conditions on the write that records a request, so requests that arrive together cannot both take it. |
| Duplicate delivery | Each operation has an ID; a worker that finds the operation already started resumes it instead of dispatching again. |
| Dispatch response lost | Each run is named with its operation ID, so the existing run is found before dispatching again. |
| Pipeline result lost | Each result is stored in the state bucket before it is sent. The reconciler finds finished runs that never reported and applies the stored result, or fails the operation if none exists. |
| Stale or replayed result | Results carry the operation ID and a one-time token; anything not matching the current operation is rejected. |
| Cleanup fails | The environment stays `FAILED` with `resources may exist` and the error. The reconciler retries the destroy twice, 30 minutes apart, then reports it as `needs_attention` for an operator. |
| Expiry overlaps deployment | The reconciler starts the expiry destroy only once no operation is in flight, so it never races a deployment. |
| Resources changed outside the platform | The reconciler starts a refresh-only plan for each `READY` environment once a day, or on request. Its report is recorded beside the lifecycle and never applied. |

## Trust boundaries

| Principal | Can | Cannot |
|---|---|---|
| Requester | Create requests, view and destroy own environments | Approve any request; view others' environments |
| Approver | Approve or reject requests | Approve a request they created |
| Operator | Retry, force cleanup, toggle provisioning off | Bypass the template allowlist |
| Control-plane roles | Read and write the control table; dispatch workflows (worker and reconciler); read stored results (reconciler) | Create application resources; read Terraform state |
| `plan` pipeline role | Read state, write plan files, run drift checks | Change any resource |
| `apply-environment` pipeline role | Manage allowlisted services tagged for an environment | Touch control-plane resources |
| `apply-platform` pipeline role | Manage the control plane | Run from any branch other than `main` |

Pipeline roles trust GitHub's OIDC provider only for this repository, the `main` branch, and the
specific workflow file. Pull requests, including those from forks, receive no AWS role.

## Naming

Every IAM role and policy the platform creates uses the IAM path `/envplat/` and the name prefix
`envplat-`, and every resource carries the tag `Project = aws-environment-platform`. Platform
identities can therefore be listed and removed as a set without affecting other access in the
account:

```bash
aws iam list-roles --path-prefix /envplat/
```

Application environments additionally carry `EnvironmentId` and `RequestId` tags, which the
inventory and cleanup verification read.

Environment resources are named `envplat-env-<environment-id>-...` and their roles live under
`/envplat/env/`. Control-plane names never start with `envplat-env-`, so the
`apply-environment` role's name-scoped permissions cannot reach the control plane.

## Environment permissions

| Control | Effect |
|---|---|
| Permissions boundary `envplat-environment-boundary` | Every role an environment creates is capped at item access to `envplat-env-*` tables and writing its own logs, whatever its own policy says. |
| `iam:PermissionsBoundary` condition | `apply-environment` can create or change a role only under `/envplat/env/` and only with that boundary attached; it cannot remove or edit the boundary. |
| `iam:PassedToService` condition | Environment roles can be passed to Lambda only. |
| `aws:RequestTag/Project` deny | Tables, functions, and log groups cannot be created untagged. |
| `ManagedBy` tag on HTTP APIs | APIs have generated IDs, so `apply-environment` may change an API only if it carries `ManagedBy = terraform/environment`. |

## Control-plane permissions

| Control | Effect |
|---|---|
| Permissions boundary `envplat-platform-boundary` | Every control-plane role under `/envplat/platform/` is capped at the control table and its stream, platform queues, integration secrets, stored pipeline results, and its own logs. No such role can change IAM or create application resources. |
| `iam:PermissionsBoundary` condition | `apply-platform` can create a role only under `/envplat/platform/` with that boundary attached. |
| Explicit denies | `apply-platform` cannot read or write secret values, remove or edit the boundary, or touch `envplat-env-*` functions, logs, and roles. |
| `$default` JWT route | The API's only route requires a Cognito access token with the `envplat/api` scope, so an added path cannot be reached anonymously. |

## Dispatch

The pipe forwards a table change only when the item carries `pending_operation_id`. The FIFO
message group is the environment ID and the deduplication ID is the operation ID. Messages carry
identifiers only, so a worker always acts on the current item. Records the pipe cannot deliver
move to `envplat-dispatch-failures`.

`envplat-worker` takes one message at a time and starts the operation's workflow at most once:

1. A message whose operation is no longer the environment's pending one is dropped.
2. With provisioning disabled, a pending plan or apply is failed with that reason; destroys go ahead.
3. A `DISPATCH#<operation>` item means the run was already started. Otherwise the workflow's
   runs are searched for one named with the operation ID, which covers a dispatch whose response
   was lost.
4. Only then is the workflow dispatched, and the run ID GitHub returns is recorded in
   `DISPATCH#<operation>`. That item is separate from the environment record, so recording a run
   never produces another dispatch.

GitHub rejections that a retry cannot fix (400, 404, 410, 422) fail the operation. Anything else
returns the message to the queue, and after `work_max_receives` attempts it moves to
`envplat-work-dlq.fifo`.

The worker signs a JWT with the GitHub App's key, issued by the App's client ID, and exchanges it
for an installation token that is reused until five minutes before it expires. The key is read
from Secrets Manager; the App's client ID, installation ID, and repository are deploy-time
settings.

## Results

`envplat-results` applies each message from `envplat-pipeline-results` through the same state
machine as the API. A result is accepted only if its environment, operation ID, phase, and nonce
match the pending operation; a repeat of an accepted result changes nothing. Anything else is
recorded as a refused audit event and deleted, never retried. Messages that are not valid results
are retried and then kept in `envplat-pipeline-results-dlq`.

Workflows read the nonce from the event payload and mask it before any step runs, so it never
appears in run logs.

## Reconciler

`envplat-reconciler` runs every 10 minutes and acts only through the state machine, recording each
change as an audit event with actor `reconciler`.

| Finds | Does |
|---|---|
| `READY`, or `FAILED` after a plan or apply, past `expires_at` | Starts a destroy with reason `expired`; it runs through the worker and the destroy workflow like any other. |
| `AWAITING_APPROVAL` past `expires_at` | Closes it as `DESTROYED` when nothing was deployed; destroys it when an earlier apply may have left resources. |
| `FAILED` after a failed destroy | Starts another destroy 30 minutes after the failure, until three have run in a row, whatever the expiry. After that it only counts the environment as `needs_attention` each sweep and leaves it to an operator. |
| `READY` with no drift check in 24 hours, or with one requested | Dispatches `drift.yml` with a new check ID and nonce, then records the check. A failed dispatch records nothing, so the next sweep tries again. |
| A pending operation with no dispatch record after 15 minutes | Sends its work message again; the worker ignores duplicates. |
| A pending operation whose run finished more than 5 minutes ago, or no longer exists on GitHub | Reads `results/<environment>/<operation>.json` from the state bucket and applies it with the same checks as a delivered result. Without a stored result, fails the operation with the run's conclusion; a failed apply keeps `resources may exist`, so a destroy is still required. |

A result that arrives after the reconciler has failed its operation is refused as stale.

## Drift

A drift check is not an operation. `drift.yml` runs `terraform plan -refresh-only` with the
`plan` role and reports the resources whose real configuration no longer matches the state, with
the action Terraform would record for each, such as `update` or `delete`. Every apply ends with a
refresh-only apply, so the state holds what AWS reports rather than what the create calls returned,
and a check shows only changes made since. Nothing is applied by the check;
correcting drift is a decision for the owner, usually a destroy and a new request.

| Property | Mechanism |
|---|---|
| Never changes the lifecycle | The report is stored in its own fields. It does not change the state, the operation, or `pending_operation_id`, so it cannot start a dispatch. |
| Never blocks a deployment | The run uses its own concurrency group, `drift-<environment>`, and `-lock=false`, which is safe because a refresh-only plan never writes state. Starting a destroy drops any check still running. |
| Forged, old, or replayed reports | A report is accepted only if its environment, check ID, and nonce match the latest check and the environment is still `READY`. Anything else is a refused audit event; a repeat of an accepted report changes nothing. |
| Bounded pipeline minutes | One check per `READY` environment every 24 hours. `envctl drift-check` asks for one sooner, and is refused within an hour of the last. |

`envctl status` shows the last report, any check still running, and any pending request.

## Monitoring

Every function logs JSON. Each line carries the Lambda request ID, and the worker, results, and
reconciler lines also carry `environment_id`, `operation_id`, and `outcome`, so one query follows
an operation across all of them. Each reconciler run ends with one `sweep` line that holds every
outcome count, zeros included; metric filters turn `needs_attention`, `error`, and `drifted` into
the `EnvironmentPlatform` metrics `NeedsAttention`, `SweepErrors`, and `DriftedEnvironments`.
`drifted` counts `READY` environments whose last report found drift, and has no alarm.

| Alarm | Fires when |
|---|---|
| `envplat-cleanup-failed` | A sweep found an environment whose destroy failed three times in a row |
| `envplat-reconciler-errors` | The reconciler failed, or could not check an environment |
| `envplat-work-dlq-messages` | A work message failed 5 times |
| `envplat-results-dlq-messages` | A pipeline result failed 5 times |
| `envplat-dispatch-failures-messages` | The table stream could not reach the work queue |

Alarms notify the SNS topic `envplat-alerts`, which emails `alarm_email` when it is set. Each
alarm's description names its runbook in [`docs/runbooks`](../runbooks/README.md).

## Provisioning switch

The item `CONFIG` / `provisioning` in the control table holds `enabled`. When it is false or
missing, no new plan or apply is dispatched. Destroys continue, so disabling provisioning never
strands a running environment.

## Active environment limits

`Policy.max_active_per_owner` and `Policy.max_active` in `envplat_contracts` cap how many
environments can exist at once, for one owner and across the platform. An environment counts from
its request until it is `DESTROYED`. A `FAILED` one still counts, because its resources may exist.

The control table keeps the active IDs as string sets: `ACTIVE#PLATFORM`, and
`ACTIVE#OWNER#<sub>` for each owner. The write that records a request adds the ID to both, on the
condition that each has room. The write that records `DESTROYED` removes it, whether that came
from a destroy, a rejection, expiry, or a repair. A request over a limit is refused with `422`,
names the limit, and is audited. Lowering a limit affects only new requests.

## API

Every route sits behind the JWT authorizer. Role and ownership checks run in the backend before
the state machine, so a refused caller learns nothing about the environment's state.

| Route | Allowed callers |
|---|---|
| `POST /environments` | Requesters. Idempotent on `request_id`; validates policy, records the request, and starts its plan in one write. |
| `POST /environments/{id}/plan` | The owner, or an operator. A body with `size` or `expires_at` revises the request and invalidates the current plan. |
| `POST /environments/{id}/approve` | Approvers other than the requester. The body names the plan hash and request revision that were reviewed. |
| `POST /environments/{id}/reject` | Approvers, or the owner withdrawing the request. |
| `POST /environments/{id}/destroy` | The owner, or an operator for cleanup. |
| `POST /environments/{id}/drift-check` | The owner, approvers, and operators. Asks the next reconciler sweep to check a `READY` environment for drift; returns `202`. |
| `GET /environments`, `GET /environments/{id}`, `GET /environments/{id}/audit` | Requesters see their own environments; approvers and operators see all. |
| `PUT /admin/provisioning` | Operators. |

Identity is the token's `sub` claim, so a recreated username never inherits another user's
environments. Each change is one transaction holding the version-checked environment record and
its audit event; refused decisions are audited as well. Responses never include operation nonces.
