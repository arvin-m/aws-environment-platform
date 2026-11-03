data "aws_iam_role" "sender" {
  for_each = toset(var.result_senders)
  name     = each.value
}

resource "aws_sqs_queue" "results_dlq" {
  name                      = "envplat-pipeline-results-dlq"
  message_retention_seconds = 1209600
  sqs_managed_sse_enabled   = true
}

resource "aws_sqs_queue" "results" {
  name                       = "envplat-pipeline-results"
  message_retention_seconds  = 345600
  visibility_timeout_seconds = 60
  sqs_managed_sse_enabled    = true

  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.results_dlq.arn
    maxReceiveCount     = var.result_max_receives
  })
}

data "aws_iam_policy_document" "results" {
  statement {
    sid       = "PipelineSend"
    actions   = ["sqs:SendMessage"]
    resources = [aws_sqs_queue.results.arn]
    principals {
      type        = "AWS"
      identifiers = [for r in data.aws_iam_role.sender : r.arn]
    }
  }

  statement {
    sid       = "DenyInsecureTransport"
    effect    = "Deny"
    actions   = ["sqs:*"]
    resources = [aws_sqs_queue.results.arn]
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

resource "aws_sqs_queue_policy" "results" {
  queue_url = aws_sqs_queue.results.id
  policy    = data.aws_iam_policy_document.results.json
}
