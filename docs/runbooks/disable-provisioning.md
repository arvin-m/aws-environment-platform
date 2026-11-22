# Disabling provisioning

Turn provisioning off to stop new spending quickly, for example after a budget alert, a suspected
misuse, or a template problem. Destroys continue, so expiry keeps cleaning up.

```bash
envctl admin provisioning off
```

While it is off:

- New requests, plans, and approvals are refused with "provisioning is disabled by an operator",
  and each refusal is recorded.
- A plan or apply already queued but not yet dispatched fails with the same reason.
- Runs already started are not stopped. Cancel one with `gh run cancel RUN_ID` if needed; the
  reconciler then fails its operation once the run has finished without a result.
- Destroys, by owners, operators, or expiry, run as normal.

To see what still exists:

```bash
envctl list --state READY
envctl list --state PROVISIONING
envctl list --state FAILED
```

Turn it back on with:

```bash
envctl admin provisioning on
```

The setting is the item `CONFIG` / `provisioning` in the control table, and each change is
audited under `CONFIG`.
