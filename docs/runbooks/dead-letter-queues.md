# Dead-letter queues

A message lands in a dead-letter queue when it could not be processed after every retry. Each
queue has its own alarm.

| Queue | Holds | Usual cause |
|---|---|---|
| `envplat-work-dlq.fifo` | Work messages the worker failed on 5 times | GitHub unavailable or rejecting the App for a long period |
| `envplat-pipeline-results-dlq` | Pipeline results the results function failed on 5 times | Control table unavailable, or a result body that cannot be parsed |
| `envplat-dispatch-failures` | A description of each table stream batch the pipe could not deliver, not the work itself | Work queue unavailable, or a permission change on the pipe role |

## 1. Look at the messages

```bash
URL=$(aws sqs get-queue-url --queue-name QUEUE --query QueueUrl --output text)
aws sqs receive-message --queue-url "$URL" --max-number-of-messages 10 \
  --visibility-timeout 30 --query 'Messages[].Body'
```

Work and result messages carry `environment_id` and `operation_id`; use them in the Logs
Insights query in the [runbook index](README.md) to find why processing failed. A dispatch
failure describes the stream batch and the error instead; check the `envplat-dispatch` pipe's
state with `aws pipes describe-pipe --name envplat-dispatch`.

## 2. Decide

Nothing is lost by waiting, because the reconciler repairs both kinds of failure on its own:

- Undispatched work is queued again 15 minutes after the operation started.
- A run that finished without its result being applied is repaired from the stored result
  5 minutes after it finished.

So once the cause is fixed, the dead-letter messages are only a record. Check the environment
with `envctl inspect ENV_ID`, then either:

- **Discard** them after the environment has moved on:
  `aws sqs purge-queue --queue-url "$URL"`
- **Return** work or result messages to their source queue to be processed now:
  `aws sqs start-message-move-task --source-arn DLQ_ARN`. Dispatch failures cannot be
  returned; the reconciler's re-drive replaces them.

A returned message for an operation that is no longer pending is dropped by the worker, and a
returned result that does not match the current operation is refused, so returning is safe.

## 3. Confirm recovery

The alarm returns to OK once the queue is empty for a 5-minute period.
