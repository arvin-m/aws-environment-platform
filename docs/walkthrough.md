# Walkthrough: one environment from request to removal

This is a recorded run against the deployed platform on 2026-11-22: one requester and one
approver, every step through `envctl`, and no manual changes to platform state. Commands and
output are as printed, shortened where marked with `...`, and with the AWS account ID replaced by
`<account-id>`. Durations come from the audit timestamps at the end.

[Failure and recovery](failure-recovery.md) records a run in which things go wrong.

## 1. Request

The requester asks for a small `orders-api` environment for two hours. The platform validates the
request against policy, records it, and starts a plan in the same write; `--wait` returns once
the plan run has reported back.

```text
$ envctl request verify-0008 --hours 2 --wait    # as requester
Request ID: req-610aa9d33c6a4efb
Environment   verify-0008
State         AWAITING_APPROVAL
Template      orders-api 1.1.0, small
Expires       2026-11-22 07:06:05
Revision      1
Operation     plan succeeded (op-508d7ddc6a9a428690397ab8d35839de), run 44987924954
Plan hash     72c3b8fcf6d46d4f34d6b8d683b1638e34718cd297753e84c72a633954f20e56
Plan changes  12 create
Planned from  72a7d9029e68, template 1.1.0
Planned for   request revision 1
Planned at    2026-11-22 05:06:47
```

The plan bundle is stored as `plans/verify-0008/72c3b8fc….tar.gz`, named by the hash shown here.

## 2. Approve

A different user approves. `approve` shows the plan, then sends that plan's hash and request
revision; the apply fetches the bundle by that hash and checks it before applying. The
environment is `READY` only after the apply has passed a signed health check against the new API.

```text
$ envctl approve verify-0008 --yes --wait    # as approver
Environment   verify-0008
State         AWAITING_APPROVAL
...
Plan hash     72c3b8fcf6d46d4f34d6b8d683b1638e34718cd297753e84c72a633954f20e56
Plan changes  12 create
...
Environment   verify-0008
State         READY
Template      orders-api 1.1.0, small
Expires       2026-11-22 07:06:05
Revision      1
Operation     apply succeeded (op-a156d9ac079c4082b6c3d360fdbbf0c6), run 44987989579
Plan hash     72c3b8fcf6d46d4f34d6b8d683b1638e34718cd297753e84c72a633954f20e56
```

The requester could not have done this step: `approve` by the requester, or by any user who
created the request, is refused with `403`.

## 3. Use the environment

The environment's API accepts only requests signed with credentials from the account.

```text
$ curl https://90i3valn6l.execute-api.us-east-1.amazonaws.com/health    # unsigned
{"message":"Forbidden"}
[HTTP 403]

$ curl --aws-sigv4 ... https://90i3valn6l.execute-api.us-east-1.amazonaws.com/health
{"status": "ok"}
[HTTP 200]

$ curl --aws-sigv4 ... -X POST https://90i3valn6l.execute-api.us-east-1.amazonaws.com/orders -d '{"item": "notebook", "quantity": 2}'
{"order_id": "11645e09-caa5-4582-b84d-5f3b6718c8f1", "created_at": "2026-11-22T05:08:23.162993+00:00", "item": "notebook", "quantity": 2}
[HTTP 201]

$ curl --aws-sigv4 ... https://90i3valn6l.execute-api.us-east-1.amazonaws.com/orders/11645e09-caa5-4582-b84d-5f3b6718c8f1
{"quantity": 2, "order_id": "11645e09-caa5-4582-b84d-5f3b6718c8f1", "item": "notebook", "created_at": "2026-11-22T05:08:23.162993+00:00"}
[HTTP 200]
```

## 4. Trace it

Every operation ID the CLI shows names exactly one workflow run, started by the platform's GitHub
App rather than by a person:

```text
44987924954  plan verify-0008 op-508d7ddc6a9a428690397ab8d35839de  actor=envplat-dispatcher[bot]  success
44987989579  apply verify-0008 op-a156d9ac079c4082b6c3d360fdbbf0c6  actor=envplat-dispatcher[bot]  success
```

Every resource the apply created carries the environment and request IDs:

```text
$ aws resourcegroupstaggingapi get-resources --tag-filters Key=EnvironmentId,Values=verify-0008
arn:aws:apigateway:us-east-1::/apis/90i3valn6l  req-610aa9d33c6a4efb
arn:aws:logs:us-east-1:<account-id>:log-group:/aws/lambda/envplat-env-verify-0008-orders  req-610aa9d33c6a4efb
arn:aws:dynamodb:us-east-1:<account-id>:table/envplat-env-verify-0008-orders  req-610aa9d33c6a4efb
arn:aws:apigateway:us-east-1::/apis/90i3valn6l/stages/$default  req-610aa9d33c6a4efb
arn:aws:lambda:us-east-1:<account-id>:function:envplat-env-verify-0008-orders  req-610aa9d33c6a4efb
$ aws iam list-roles --path-prefix /envplat/env/
envplat-env-verify-0008-orders
```

`envctl inspect` shows the same inventory as recorded by the apply, with the approver and the
endpoint (excerpt):

```text
$ envctl inspect verify-0008    # as requester
Request ID               req-610aa9d33c6a4efb
Owner                    941814c8-f061-703f-6ae0-93e766d69d57
Approved                 by 94c82438-6041-708f-8258-41d7bb046128 at 2026-11-22 05:07:03
Resources may exist      yes
Output endpoint          https://90i3valn6l.execute-api.us-east-1.amazonaws.com/
```

Owner and approver are Cognito user IDs, not usernames, so a recreated username never inherits
another user's environments.

## 5. Destroy

The owner removes the environment. The destroy run checks that no tagged resource or environment
role remains before it reports success.

```text
$ envctl destroy verify-0008 --yes --wait    # as requester
Environment   verify-0008
State         DESTROYED
Template      orders-api 1.1.0, small
Expires       2026-11-22 07:06:05
Revision      1
Operation     destroy succeeded (op-0a8eae03355b4fe0a55cc74244a6541f), run 44988109537
```

Checked independently afterwards, with the same tag query and role listing as above:

```text
tagged resources: 0
environment roles: 0
$ curl https://90i3valn6l.execute-api.us-east-1.amazonaws.com/health
could not resolve host: the API no longer exists
```

## 6. Audit trail

Every decision and every pipeline report is recorded with its actor. From `envctl inspect --json`,
with user IDs shown as their role; times are UTC.

| Time | Action | Outcome | Actor | Detail |
|---|---|---|---|---|
| 05:06:09 | request | allowed | requester | `op-508d7ddc…` |
| 05:06:13 | dispatch | allowed | worker | `op-508d7ddc…` dispatched run 44987924954 |
| 05:06:47 | plan-result | allowed | pipeline | `op-508d7ddc…` succeeded |
| 05:07:03 | approve | allowed | approver | `op-a156d9ac…` |
| 05:07:05 | dispatch | allowed | worker | `op-a156d9ac…` dispatched run 44987989579 |
| 05:07:58 | apply-result | allowed | pipeline | `op-a156d9ac…` succeeded |
| 05:08:42 | destroy | allowed | requester | `op-0a8eae03…` |
| 05:08:44 | dispatch | allowed | worker | `op-0a8eae03…` dispatched run 44988109537 |
| 05:09:24 | destroy-result | allowed | pipeline | `op-0a8eae03…` succeeded |

In this run the plan took 34 seconds from dispatch to result, the apply 53 seconds, and the
destroy 40 seconds. Request to removal took a little over three minutes, including the time the
approver took to look.
