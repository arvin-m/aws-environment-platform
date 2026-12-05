# Drifted environment

A drift report means a resource in the environment was changed outside the platform, for example
in the console. The platform never corrects drift itself.

See what changed:

```bash
envctl inspect demo-0001
```

Each `Drifted` row names a Terraform address and the action recorded for it: `update` for a
changed setting, `delete` for a resource that no longer exists.

Then decide with the owner:

- **Replace the environment.** Destroy it and request a new one. This is the usual answer, since
  environments are short-lived. The destroy removes what the state knows about; a `delete` row
  means that resource is already gone.
- **Undo the change by hand**, then confirm with a new check once an hour has passed since the
  last one:

  ```bash
  envctl drift-check demo-0001
  ```

  The check starts within one reconciler sweep. `envctl status` shows `none` once it reports no
  drift.

Find who made the change in CloudTrail, filtering by the resource name from the report.

A report of `check failed` means the drift run did not finish. Open the run from the `drift-result`
audit event; the next daily check, or a requested one, tries again.
