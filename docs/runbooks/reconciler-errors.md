# Reconciler errors

`envplat-reconciler-errors` fires when the `envplat-reconciler` function fails, or when a sweep
could not check one or more environments. A failure on one environment does not stop the sweep
for the others.

## 1. Read the sweep's log lines

```
fields @timestamp, message, environment_id, operation_id, error
| filter message in ["environment check failed", "sweep"] or level = "ERROR"
| sort @timestamp desc
| limit 50
```

Run it against `/aws/lambda/envplat-reconciler`. An `environment check failed` line names the
environment and the error; a function failure has `errorType` and `stackTrace` instead.

## 2. Common causes

| Error | Meaning | Action |
|---|---|---|
| `GitHub returned 401` or `403` | The GitHub App's key or installation no longer works | Check the App is installed on the repository and the key in `envplat-github-app-key` is current |
| `GitHub returned 5xx` | GitHub is unavailable | None; the next sweep retries |
| `ConditionalCheckFailed` or a version conflict | Another component changed the environment during the sweep | None; the next sweep sees the new state |
| `Task timed out` | The sweep ran out of time | Look for a slow GitHub response in the same log stream |

## 3. Confirm recovery

The alarm returns to OK after a 15-minute period with no errors. The next `sweep` line shows
`"error": 0`.
