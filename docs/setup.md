# Setup

This guide deploys the platform into an AWS account. Everything it creates is owned by, and billed
to, the account whose credentials run the commands.

## Requirements

- An AWS account used only for the platform, with administrator credentials for the first
  deployment. Pipeline roles can create and delete IAM roles and application resources, so a
  separate account keeps them away from other workloads.
- An AWS budget with email alerts on that account.
- A GitHub repository holding this code, with Actions enabled and write access to `main` limited
  to people trusted to change deployments. A fork receives no settings or AWS access from the
  repository it was made from.
- Terraform 1.16, [uv](https://docs.astral.sh/uv/), the AWS CLI, and the GitHub CLI (`gh`), signed
  in.

Commands run from the repository root and use the region the Terraform configuration is written
for:

```bash
export AWS_REGION=us-east-1
account=$(aws sts get-caller-identity --query Account --output text)
```

## 1. Bootstrap the account

The bootstrap creates the Terraform state bucket, GitHub's OIDC provider, the three pipeline
roles, and the permissions boundaries. Read the identity GitHub puts in this repository's tokens:

```bash
gh api "repos/{owner}/{repo}/actions/oidc/customization/sub" --jq .sub_claim_prefix
```

Copy the example settings, then fill in the repository name and that prefix. Both files are
ignored by Git.

```bash
cp infra/bootstrap/terraform.tfvars.example infra/bootstrap/terraform.tfvars
cp infra/bootstrap/backend.hcl.example infra/bootstrap/backend.hcl
sed -i "s/<account-id>/$account/" infra/bootstrap/backend.hcl
```

The state bucket does not exist yet, so the first apply keeps its state in a local file:

```bash
printf 'terraform {\n  backend "local" {}\n}\n' > infra/bootstrap/backend_override.tf
terraform -chdir=infra/bootstrap init
terraform -chdir=infra/bootstrap apply
```

Move that state into the new bucket and answer `yes` to the copy:

```bash
rm infra/bootstrap/backend_override.tf
terraform -chdir=infra/bootstrap init -migrate-state -backend-config=backend.hcl
terraform -chdir=infra/bootstrap plan    # No changes
rm -f infra/bootstrap/terraform.tfstate*
```

## 2. Create the GitHub App

The platform starts workflow runs as a GitHub App. In **Settings > Developer settings > GitHub
Apps**, create one with:

- **Webhook:** inactive.
- **Repository permissions:** Actions read and write. Metadata read is added automatically.
- **Installation:** only on this account.

Note its client ID and generate a private key. Then install the App on this repository only. The
installation ID is the number at the end of the installation page's URL.

## 3. Configure the repository

| Name | Kind | Value |
|---|---|---|
| `AWS_REGION` | variable | `us-east-1` |
| `ENVPLAT_STATE_BUCKET` | secret | `envplat-tfstate-<account-id>-us-east-1` |
| `ENVPLAT_PLAN_ROLE_ARN` | secret | `arn:aws:iam::<account-id>:role/envplat/envplat-plan` |
| `ENVPLAT_APPLY_ENVIRONMENT_ROLE_ARN` | secret | `arn:aws:iam::<account-id>:role/envplat/envplat-apply-environment` |
| `ENVPLAT_APPLY_PLATFORM_ROLE_ARN` | secret | `arn:aws:iam::<account-id>:role/envplat/envplat-apply-platform` |
| `ENVPLAT_GITHUB_APP_CLIENT_ID` | secret | The App's client ID |
| `ENVPLAT_GITHUB_INSTALLATION_ID` | secret | The App's installation ID |
| `ENVPLAT_LOGIN_DOMAIN_PREFIX` | secret | Prefix of the login page's address. Unique across all of AWS, and cannot contain `aws`, `amazon`, or `cognito` |
| `ENVPLAT_ALARM_EMAIL` | secret, optional | Address that receives alarms |

Most of these are identifiers rather than credentials. They are stored as secrets so that GitHub
masks them in run logs.

```bash
gh variable set AWS_REGION --body "$AWS_REGION"
gh secret set ENVPLAT_STATE_BUCKET --body "envplat-tfstate-$account-us-east-1"
gh secret set ENVPLAT_PLAN_ROLE_ARN --body "arn:aws:iam::$account:role/envplat/envplat-plan"
gh secret set ENVPLAT_APPLY_ENVIRONMENT_ROLE_ARN \
  --body "arn:aws:iam::$account:role/envplat/envplat-apply-environment"
gh secret set ENVPLAT_APPLY_PLATFORM_ROLE_ARN \
  --body "arn:aws:iam::$account:role/envplat/envplat-apply-platform"
gh secret set ENVPLAT_GITHUB_APP_CLIENT_ID      # prompts for the value
gh secret set ENVPLAT_GITHUB_INSTALLATION_ID
gh secret set ENVPLAT_LOGIN_DOMAIN_PREFIX
```

## 4. Deploy the platform

Confirm that GitHub can assume a pipeline role, then deploy:

```bash
gh workflow run access-check.yml --ref main
gh workflow run platform.yml --ref main
```

The first deployment's log shows the generated API, user pool, and client IDs, which do not exist
until then. Later deployments mask them.

If the access check is refused, compare the `sub` it prints with `github_subject_prefix` in
`infra/bootstrap/terraform.tfvars`.

The deployment creates an empty secret for the App's private key. Store the key, then delete the
downloaded file:

```bash
aws secretsmanager put-secret-value --secret-id envplat-github-app-key \
  --secret-string file://path/to/private-key.pem --query Name
```

Until the key is stored, the reconciler fails on each sweep and its alarm fires. If
`ENVPLAT_ALARM_EMAIL` is set, AWS sends a confirmation email that must be accepted before alarms
arrive.

## 5. Create users

Accounts are created by an administrator; there is no sign-up. Each user belongs to one or more
of the groups `requester`, `approver`, and `operator`. Nobody can approve their own request, so a
working platform needs at least two people.

```bash
pool=$(aws cognito-idp list-user-pools --max-results 60 \
  --query "UserPools[?Name=='envplat-users'].Id" --output text)
aws cognito-idp admin-create-user --user-pool-id "$pool" --username sam \
  --message-action SUPPRESS --temporary-password '<temporary-password>' --query User.UserStatus
aws cognito-idp admin-add-user-to-group --user-pool-id "$pool" --username sam \
  --group-name requester
```

A password needs at least 14 characters with upper case, lower case, a digit, and a symbol. The
temporary one lasts three days and is replaced at first sign-in.

## 6. Run the first environment

Read the addresses the CLI needs from the platform's Terraform outputs:

```bash
cp infra/platform/backend.hcl.example infra/platform/backend.hcl
sed -i "s/<account-id>/$account/" infra/platform/backend.hcl
terraform -chdir=infra/platform init -backend-config=backend.hcl
```

Then configure and sign in as described in [envctl](cli.md), and take one environment through its
whole life:

```bash
envctl request demo-0001 --size small --hours 2 --wait    # requester
envctl approve demo-0001 --wait                           # approver
envctl inspect demo-0001                                  # requester
envctl destroy demo-0001 --wait                           # requester
```

The [walkthrough](walkthrough.md) shows the expected output of each step.

## Running costs

The platform has no servers, NAT gateways, or other resources billed by the hour. Estimated
monthly cost of an idle platform in `us-east-1`, from AWS list prices in December 2026 and
measured idle queue polling:

| Item | USD per month |
|---|---|
| Custom metrics | 0.90 |
| CloudWatch alarms | 0.60 |
| Secrets Manager | 0.42 |
| Queue polling by Lambda | 0.23 |
| Lambda, DynamoDB, S3, and logs | a few cents at most |
| **Total** | **about 2.20** |

CloudWatch and SQS have monthly free allowances that cover the metrics, alarms, and polling when
nothing else in the account uses them, which leaves about 0.42. Environments are billed by
request and storage, so an unused one costs almost nothing. Workflow runs in a private repository
use the GitHub plan's Actions minutes.

Spending is bounded by the [active environment limits](architecture/overview.md#active-environment-limits),
the maximum lifetime of each environment, and the
[provisioning switch](runbooks/disable-provisioning.md).

## Removing the platform

Remove the parts in this order, so nothing is left without the platform that manages it.

**1. Environments.** As an operator, stop new work and destroy what remains. Continue only when
every environment is `DESTROYED`.

```bash
envctl admin provisioning off
envctl list
```

**2. The platform.** The control table is protected from deletion, so lift that first. Terraform
needs the same inputs as the deployment, including the settings stored as repository secrets:

```bash
aws dynamodb update-table --table-name envplat-control --no-deletion-protection-enabled \
  --query TableDescription.TableName

settings=$(mktemp)
GITHUB_ENV=$settings .github/scripts/platform-env.sh
set -a; source "$settings"; set +a
export TF_VAR_state_bucket="envplat-tfstate-$account-us-east-1"
export TF_VAR_github_repository="<owner>/<repository>"
export TF_VAR_github_app_client_id="<client-id>"
export TF_VAR_github_installation_id="<installation-id>"
export TF_VAR_login_domain_prefix="<prefix>"

.github/scripts/build-backend.sh infra/platform/.build/backend
terraform -chdir=infra/platform destroy
```

This deletes every request, audit event, and user. Secrets Manager keeps the App key for seven
days, and its name cannot be reused until then.

**3. The bootstrap.** Move its state back to a local file, empty the versioned bucket, and destroy
the rest:

```bash
printf 'terraform {\n  backend "local" {}\n}\n' > infra/bootstrap/backend_override.tf
terraform -chdir=infra/bootstrap init -migrate-state
uv run python -c 'import boto3, sys; boto3.resource("s3").Bucket(sys.argv[1]).object_versions.delete()' \
  "envplat-tfstate-$account-us-east-1"
terraform -chdir=infra/bootstrap destroy
```

**4. GitHub.** Delete the GitHub App and the repository's secrets.
