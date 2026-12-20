# AWS Environment Platform

A self-service platform for short-lived AWS environments. Developers request an environment from
an approved template with the `envctl` CLI. The platform plans it with Terraform, deploys it after
a second person approves the plan, and destroys it when it expires.

## Features

- **Policy checks:** requests are limited to approved templates, sizes, and lifetimes, with a cap
  on active environments per owner and across the platform.
- **Plan approval:** an approver other than the requester reviews the Terraform plan. The approval
  is tied to the plan's hash, and only that plan can be applied.
- **Automatic expiry:** every environment has an expiry time and is destroyed when it passes.
- **Verified cleanup:** an environment is marked destroyed only after a check finds no remaining
  resources. Failed destroys are retried, then raised as an alarm.
- **Recovery:** a scheduled reconciler re-queues operations that never started and restores
  pipeline results that were never delivered.
- **Drift detection:** running environments are checked daily for changes made outside Terraform.
- **Audit trail:** requests, approvals, refusals, and state changes are recorded for each
  environment.
- **No stored AWS keys:** GitHub Actions assumes short-lived IAM roles through OIDC.

## Architecture

```mermaid
flowchart TB
    cli["envctl (CLI)"] -->|"JWT (Cognito)"| api["HTTP API + API Lambda<br/>authorization, policy, transitions"]
    api --> db[("DynamoDB<br/>requests, environments,<br/>operations, audit events")]
    db -->|stream| pipe["EventBridge Pipe"]
    pipe --> work["SQS FIFO<br/>group = environment"]
    work --> worker["Worker Lambda"]
    worker -->|"workflow_dispatch<br/>(GitHub App token)"| gha["GitHub Actions"]
    gha -->|"OIDC role"| tf["Terraform"]
    tf --> env["Application environment<br/>API Gateway + Lambda + DynamoDB"]
    tf --> state[("S3<br/>state, plans, results")]
    gha -->|"OIDC role"| results["SQS<br/>pipeline results"]
    results --> resultfn["Results Lambda"]
    resultfn --> db
    sched["EventBridge schedule"] --> recon["Reconciler Lambda<br/>expiry, retries, lost results, drift"]
    recon --> db
    recon -->|"run status,<br/>drift checks"| gha
```

The control plane is serverless and deployed separately from the environments it creates, with its
own Terraform state and IAM role. The [architecture overview](docs/architecture/overview.md) covers
the state machine, permissions, failure handling, and monitoring.

## Getting started

Deploying the platform requires an AWS account, a GitHub repository, Terraform 1.16, and
[uv](https://docs.astral.sh/uv/). The [setup guide](docs/setup.md) has the full requirements, the
deployment steps, and the [running costs](docs/setup.md#running-costs).

Once the platform is deployed and `envctl` is [configured](docs/cli.md#setup):

```bash
envctl login
envctl request demo-0001 --size small --hours 2 --wait    # as a requester
envctl approve demo-0001 --wait                           # as an approver
envctl inspect demo-0001                                  # state, outputs, and audit trail
envctl destroy demo-0001 --wait                           # as the requester
```

The [walkthrough](docs/walkthrough.md) shows the output of each step.

## How it works

1. **Request:** the API checks the caller's role and the policy, then records the request in
   DynamoDB. The table stream queues the work, and a Lambda worker starts the GitHub Actions run.
2. **Plan:** the workflow runs `terraform plan` with a role that cannot change resources, stores
   the plan in S3 under its hash, and reports the result through SQS.
3. **Approve:** an approver reviews the plan in `envctl`. The apply workflow fetches the plan by
   the approved hash, applies it, and runs a health check before the environment becomes `READY`.
4. **Destroy:** on expiry or request, the destroy workflow removes the resources and checks that
   none remain.

### Roles

| Role | Can |
|---|---|
| Requester | Request environments; view and destroy their own |
| Approver | View all environments; approve or reject requests made by others |
| Operator | View all environments; plan again, destroy, and turn provisioning on or off |

## Configuration

### Policy

Request rules are the defaults of `Policy` in
[`envplat_contracts/policy.py`](packages/contracts/src/envplat_contracts/policy.py). The API
enforces them and the CLI reads its defaults from them.

| Field | Default | Effect |
|---|---|---|
| `templates` | `orders-api`: `1.1.0` | Templates and versions that can be requested |
| `sizes` | `medium`, `small` | Allowed sizes |
| `min_lifetime` | 1 hour | Shortest allowed time to expiry |
| `max_lifetime` | 7 days | Longest allowed time to expiry |
| `max_active_per_owner` | 3 | Active environments allowed per owner |
| `max_active` | 10 | Active environments allowed across the platform |

### Platform

Terraform variables of [`infra/platform`](infra/platform/variables.tf). The deployment workflow
sets the required ones from the repository settings listed in
[Setup](docs/setup.md#3-configure-the-repository).

| Variable | Default | Effect |
|---|---|---|
| `region` | `us-east-1` | Region of the control plane |
| `login_domain_prefix` | required | Prefix of the Cognito sign-in page address |
| `github_app_client_id` | required | GitHub App that dispatches workflows |
| `github_installation_id` | required | The App's installation on the repository |
| `github_repository` | required | Repository whose workflows are dispatched, as `owner/name` |
| `state_bucket` | required | Bucket holding Terraform state and stored results |
| `platform_boundary_arn` | required | Permissions boundary for control-plane roles |
| `alarm_email` | empty | Address that receives alarms; empty sends none |
| `reconcile_schedule` | `rate(10 minutes)` | How often the reconciler sweeps |
| `log_retention_days` | 14 | Days to keep control-plane logs |
| `api_rate_limit` | 10 | Sustained API requests per second |
| `api_burst_limit` | 20 | API burst size |
| `login_callback_url` | `http://localhost:8765/callback` | Loopback address the CLI listens on during sign-in |
| `result_senders` | `envplat-plan`, `envplat-apply-environment` | Pipeline roles allowed to send results |
| `work_max_receives` | 5 | Work message attempts before the dead-letter queue |
| `result_max_receives` | 5 | Result attempts before the dead-letter queue |
| `work_visibility_seconds` | 180 | Seconds a received work message stays hidden |
| `worker_timeout_seconds` | 30 | Worker timeout; the work queue's visibility must be at least six times this |
| `results_timeout_seconds` | 10 | Results handler timeout |
| `dispatch_max_retries` | 10 | Pipe retries before a record moves to the failure queue |
| `dispatch_max_record_age_seconds` | 82800 | Oldest stream record the pipe retries |

### CLI

`envctl configure` saves the API address, sign-in address, and client ID. `ENVCTL_API_URL`,
`ENVCTL_LOGIN_URL`, and `ENVCTL_CLIENT_ID` override them, and `ENVCTL_CONFIG_DIR` selects another
settings directory. The [`envctl` reference](docs/cli.md) lists every command.

## Customizing the template

Environments are built from [`infra/templates/orders-api`](infra/templates/orders-api), a small
orders service on API Gateway, Lambda, and DynamoDB whose code is in
[`sample-apps/orders-api`](sample-apps/orders-api). A template takes `environment_id`,
`request_id`, `size`, and `permissions_boundary_arn`, and must output `endpoint`, `inventory`, and
`template_version`.

To release a changed template, raise its version and allow that version in the policy:

```hcl
# infra/templates/orders-api/main.tf
locals {
  template_version = "1.2.0"
}
```

```python
# packages/contracts/src/envplat_contracts/policy.py
templates: Mapping[str, frozenset[str]] = field(
    default_factory=lambda: {"orders-api": frozenset({"1.1.0", "1.2.0"})}
)
```

Resources must be named `envplat-env-<environment_id>-...`, carry the platform tags, and attach
the permissions boundary to any role. The `apply-environment` role has no permission to create
them otherwise. Additional AWS services must be allowed in that role's policy in
[`infra/bootstrap/environment_access.tf`](infra/bootstrap/environment_access.tf).

## Project layout

```
packages/
  contracts/         Shared models, policy, and the state machine (envplat_contracts)
  backend/           API, worker, results, and reconciler Lambdas (envplat_backend)
  cli/               The envctl command-line client
sample-apps/
  orders-api/        Application code deployed into each environment
infra/
  bootstrap/         State bucket, OIDC provider, pipeline roles, permissions boundaries
  platform/          The control plane: API, Cognito, table, queues, Lambdas, alarms
  templates/
    orders-api/      The environment template
.github/
  workflows/         CI, platform deployment, and the plan, apply, destroy, and drift pipelines
  scripts/           Steps shared by the workflows
tests/
  contracts/ backend/ cli/ orders_api/   Unit tests per package
  scenarios/         End-to-end failure scenarios against an in-memory platform
docs/                Guides, architecture, decision records, and runbooks
```

## Development

```bash
uv sync --all-packages --locked    # install every package and the dev tools
make check                          # all checks, as run in CI
make lint                           # ruff check and format check
make typecheck                      # mypy, strict
make test                           # pytest
make terraform                      # terraform fmt check and validate
make format                         # apply ruff and terraform formatting
uv run envctl --help                # run the CLI from the clone
```

Tests run offline and need no AWS or GitHub credentials.

## Documentation

- [Setup](docs/setup.md)
- [`envctl` reference](docs/cli.md)
- [Architecture overview](docs/architecture/overview.md)
- [Walkthrough](docs/walkthrough.md)
- [Failure and recovery](docs/failure-recovery.md)
- [Runbooks](docs/runbooks/README.md)
- [Decision records](docs/decisions/README.md)

## License

[MIT](LICENSE)
