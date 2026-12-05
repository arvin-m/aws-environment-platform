# Runbooks

Each alarm's description names the runbook to follow. Alarms notify the SNS topic
`envplat-alerts`; set `alarm_email` to receive them by email.

| Alarm | Runbook |
|---|---|
| `envplat-cleanup-failed` | [Cleanup failure](cleanup-failure.md) |
| `envplat-reconciler-errors` | [Reconciler errors](reconciler-errors.md) |
| `envplat-work-dlq-messages`, `envplat-results-dlq-messages`, `envplat-dispatch-failures-messages` | [Dead-letter queues](dead-letter-queues.md) |
| None; an operator decision | [Disabling provisioning](disable-provisioning.md) |
| None; `envctl status` and the `DriftedEnvironments` metric | [Drifted environment](drifted-environment.md) |

Commands assume an operator's `envctl` session and AWS credentials for the platform account.
Find a request's log lines across every function with CloudWatch Logs Insights:

```
fields @timestamp, @log, message, outcome, error
| filter environment_id = "demo-0001"
| sort @timestamp asc
```
