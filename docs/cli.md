# envctl

`envctl` requests, reviews, approves, and removes environments through the platform API. It
signs in through the browser and keeps its session in the user configuration directory
(`~/.config/envctl` on Linux).

## Setup

From a clone, `uv run envctl` runs the CLI with the locked dependency versions. To install it as a
command on the `PATH` instead (dependencies resolved at install time):

```bash
uv tool install ./packages/cli
```

Point it at a [deployed platform](setup.md). The three values are outputs of the platform Terraform:

```bash
envctl configure \
  --api-url "$(terraform -chdir=infra/platform output -raw api_url)" \
  --login-url "$(terraform -chdir=infra/platform output -raw login_url)" \
  --client-id "$(terraform -chdir=infra/platform output -raw cli_client_id)"
```

`ENVCTL_API_URL`, `ENVCTL_LOGIN_URL`, and `ENVCTL_CLIENT_ID` override the saved values.
`ENVCTL_CONFIG_DIR` selects a different directory for settings and the session, which keeps two
identities apart on one machine, such as a requester and an approver.

## Signing in

```bash
envctl login
envctl whoami
```

`login` opens the Cognito sign-in page and waits for the redirect to
`http://localhost:8765/callback`. Under WSL the page opens in the Windows default browser, and
WSL forwards the redirect back. The URL is also printed, for machines where no browser opens.
`login --no-browser` only prints it.

A browser that is already signed in to the login page signs in again as the same user without
asking. To sign in as someone else, use `--no-browser` and open the URL in a new private window.
The access token lasts an hour and is refreshed automatically for up to twelve hours; after that,
sign in again. `logout` deletes the cached session.

## Commands

| Command | Who | Does |
|---|---|---|
| `request ENV_ID [--size] [--hours] [--request-id]` | Requester | Records the request and starts its plan. Refused once the owner or the platform has reached its limit of active environments. A repeated `--request-id` returns the original request instead of creating another. |
| `plan ENV_ID [--size] [--hours]` | Owner, operator | Plans again, revising the request if a size or expiry is given. |
| `approve ENV_ID` | Approver other than the owner | Shows the current plan, asks for confirmation, and approves that plan's hash and request revision. If the plan or request changes after it was shown, the approval is refused. |
| `reject ENV_ID` | Approver, owner | Rejects or withdraws a request before anything is deployed. |
| `destroy ENV_ID` | Owner, operator | Removes the environment after confirmation. |
| `drift-check ENV_ID` | Owner, approver, operator | Asks for a drift check on a `READY` environment; it starts within one reconciler sweep. Refused within an hour of the last check. |
| `status ENV_ID` | Anyone who can see it | State, current operation, plan, and drift. |
| `inspect ENV_ID` | Anyone who can see it | Everything in `status`, plus drifted resources, outputs, and the audit trail. |
| `list [--state]` | Everyone | Requesters see their own environments; approvers and operators see all. |
| `admin provisioning on\|off` | Operator | Stops or resumes new plans and deployments. Destroys continue. |

Every command accepts `--json` and prints the API response instead of a table. `request`, `plan`,
`approve`, and `destroy` accept `--wait`, which returns once the started operation finishes and
exits non-zero if it failed. `approve` and `destroy` need `--yes` together with `--json`, since a
script cannot answer the confirmation prompt.

A typical review:

```bash
envctl request demo-0001 --size small --hours 4 --wait   # requester
ENVCTL_CONFIG_DIR=~/.config/envctl-approver envctl approve demo-0001 --wait
envctl destroy demo-0001 --yes --wait
```
