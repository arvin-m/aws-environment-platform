resource "aws_sns_topic" "alerts" {
  name = "envplat-alerts"
}

data "aws_iam_policy_document" "alerts" {
  statement {
    sid       = "AlarmsPublish"
    actions   = ["sns:Publish"]
    resources = [aws_sns_topic.alerts.arn]
    principals {
      type        = "Service"
      identifiers = ["cloudwatch.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
  }
}

resource "aws_sns_topic_policy" "alerts" {
  arn    = aws_sns_topic.alerts.arn
  policy = data.aws_iam_policy_document.alerts.json
}

resource "aws_sns_topic_subscription" "alert_email" {
  count     = nonsensitive(var.alarm_email != "") ? 1 : 0
  topic_arn = aws_sns_topic.alerts.arn
  protocol  = "email"
  endpoint  = var.alarm_email
}

locals {
  metric_namespace = "EnvironmentPlatform"
  # The reconciler logs one "sweep" line per run with every outcome count, zeros included.
  sweep_metrics = {
    NeedsAttention      = "needs_attention"
    SweepErrors         = "error"
    DriftedEnvironments = "drifted"
  }
  dead_letter_queues = {
    work-dlq          = aws_sqs_queue.work_dlq.name
    results-dlq       = aws_sqs_queue.results_dlq.name
    dispatch-failures = aws_sqs_queue.dispatch_failures.name
  }
}

resource "aws_cloudwatch_log_metric_filter" "sweep" {
  for_each       = local.sweep_metrics
  name           = "envplat-sweep-${each.value}"
  log_group_name = aws_cloudwatch_log_group.reconciler.name
  pattern        = "{ $.message = \"sweep\" }"

  metric_transformation {
    name      = each.key
    namespace = local.metric_namespace
    value     = "$.${each.value}"
    unit      = "Count"
  }
}

resource "aws_cloudwatch_metric_alarm" "cleanup_failed" {
  alarm_name          = "envplat-cleanup-failed"
  alarm_description   = "Environments whose destroy failed after every automatic retry. See docs/runbooks/cleanup-failure.md."
  namespace           = local.metric_namespace
  metric_name         = "NeedsAttention"
  statistic           = "Maximum"
  period              = 900
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]

  depends_on = [aws_cloudwatch_log_metric_filter.sweep]
}

resource "aws_cloudwatch_metric_alarm" "reconciler_errors" {
  alarm_name          = "envplat-reconciler-errors"
  alarm_description   = "The reconciler failed, or could not check an environment. See docs/runbooks/reconciler-errors.md."
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]

  metric_query {
    id          = "errors"
    expression  = "FILL(invocation, 0) + FILL(sweep, 0)"
    label       = "Reconciler errors"
    return_data = true
  }

  metric_query {
    id = "invocation"
    metric {
      namespace   = "AWS/Lambda"
      metric_name = "Errors"
      dimensions  = { FunctionName = aws_lambda_function.reconciler.function_name }
      stat        = "Sum"
      period      = 900
    }
  }

  metric_query {
    id = "sweep"
    metric {
      namespace   = local.metric_namespace
      metric_name = "SweepErrors"
      stat        = "Sum"
      period      = 900
    }
  }

  depends_on = [aws_cloudwatch_log_metric_filter.sweep]
}

resource "aws_cloudwatch_metric_alarm" "dead_letters" {
  for_each            = local.dead_letter_queues
  alarm_name          = "envplat-${each.key}-messages"
  alarm_description   = "Messages that could not be processed are waiting in ${each.value}. See docs/runbooks/dead-letter-queues.md."
  namespace           = "AWS/SQS"
  metric_name         = "ApproximateNumberOfMessagesVisible"
  dimensions          = { QueueName = each.value }
  statistic           = "Maximum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]
}
