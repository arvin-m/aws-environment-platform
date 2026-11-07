resource "aws_sqs_queue" "work_dlq" {
  name                      = "envplat-work-dlq.fifo"
  fifo_queue                = true
  message_retention_seconds = 1209600
  sqs_managed_sse_enabled   = true
}

resource "aws_sqs_queue" "work" {
  name                       = "envplat-work.fifo"
  fifo_queue                 = true
  message_retention_seconds  = 345600
  visibility_timeout_seconds = var.work_visibility_seconds
  sqs_managed_sse_enabled    = true

  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.work_dlq.arn
    maxReceiveCount     = var.work_max_receives
  })
}

# Stream records the pipe could not deliver.
resource "aws_sqs_queue" "dispatch_failures" {
  name                      = "envplat-dispatch-failures"
  message_retention_seconds = 1209600
  sqs_managed_sse_enabled   = true
}

data "aws_iam_policy_document" "assume_pipes" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["pipes.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
  }
}

resource "aws_iam_role" "dispatch_pipe" {
  name                 = "envplat-dispatch-pipe"
  path                 = "/envplat/platform/"
  assume_role_policy   = data.aws_iam_policy_document.assume_pipes.json
  permissions_boundary = var.platform_boundary_arn
}

data "aws_iam_policy_document" "dispatch_pipe" {
  statement {
    sid = "ReadStream"
    actions = [
      "dynamodb:DescribeStream",
      "dynamodb:GetRecords",
      "dynamodb:GetShardIterator",
    ]
    resources = [aws_dynamodb_table.control.stream_arn]
  }

  statement {
    sid       = "SendWork"
    actions   = ["sqs:SendMessage"]
    resources = [aws_sqs_queue.work.arn, aws_sqs_queue.dispatch_failures.arn]
  }
}

resource "aws_iam_role_policy" "dispatch_pipe" {
  name   = "dispatch"
  role   = aws_iam_role.dispatch_pipe.id
  policy = data.aws_iam_policy_document.dispatch_pipe.json
}

resource "aws_pipes_pipe" "dispatch" {
  name     = "envplat-dispatch"
  role_arn = aws_iam_role.dispatch_pipe.arn
  source   = aws_dynamodb_table.control.stream_arn
  target   = aws_sqs_queue.work.arn

  source_parameters {
    # Only items carrying a pending operation are dispatched.
    filter_criteria {
      filter {
        pattern = jsonencode({
          eventName = ["INSERT", "MODIFY"]
          dynamodb = {
            NewImage = { pending_operation_id = { S = [{ exists = true }] } }
          }
        })
      }
    }

    dynamodb_stream_parameters {
      starting_position             = "TRIM_HORIZON"
      batch_size                    = 1
      parallelization_factor        = 1
      maximum_retry_attempts        = var.dispatch_max_retries
      maximum_record_age_in_seconds = var.dispatch_max_record_age_seconds

      dead_letter_config {
        arn = aws_sqs_queue.dispatch_failures.arn
      }
    }
  }

  target_parameters {
    # The worker reads the current item, so the message carries identifiers only.
    # A plain string, because jsonencode escapes the angle brackets of pipe variables.
    input_template = "{\"environment_id\":\"<$.dynamodb.NewImage.environment_id.S>\",\"operation_id\":\"<$.dynamodb.NewImage.pending_operation_id.S>\"}"

    sqs_queue_parameters {
      message_group_id         = "$.dynamodb.NewImage.environment_id.S"
      message_deduplication_id = "$.dynamodb.NewImage.pending_operation_id.S"
    }
  }

  depends_on = [aws_iam_role_policy.dispatch_pipe]
}
