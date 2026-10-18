# 0004. Dispatch through the table stream

**Status:** Accepted

## Context
Writing a record and then sending a queue message are two operations. A crash between them
leaves a request that is recorded and never dispatched.

## Decision
- Each state change is one conditional DynamoDB write that also records the pending operation.
- DynamoDB Streams delivers the change through an EventBridge Pipe to an SQS FIFO queue, with
  `MessageGroupId` set from the environment key.
- A scheduled reconciler re-drives operations that pass their deadline without progress.

## Consequences
- The record and its dispatch cannot diverge: the dispatch is produced by the write.
- Operations on one environment are processed in order; version-checked writes remain the
  correctness guarantee.
- Stream records are retained for 24 hours, so the reconciler, not the stream, is the recovery
  path for longer outages.
