locals {
  control_items   = [aws_dynamodb_table.control.arn]
  control_actions = ["dynamodb:GetItem", "dynamodb:PutItem"]
  consume_actions = [
    "sqs:ChangeMessageVisibility",
    "sqs:DeleteMessage",
    "sqs:GetQueueAttributes",
    "sqs:ReceiveMessage",
  ]
}

# Dispatcher: work queue to GitHub.

resource "aws_iam_role" "worker" {
  name                 = "envplat-worker"
  path                 = "/envplat/platform/"
  assume_role_policy   = data.aws_iam_policy_document.assume_lambda.json
  permissions_boundary = var.platform_boundary_arn
}

data "aws_iam_policy_document" "worker" {
  statement {
    sid       = "ControlTable"
    actions   = local.control_actions
    resources = local.control_items
  }

  statement {
    sid       = "ConsumeWork"
    actions   = local.consume_actions
    resources = [aws_sqs_queue.work.arn]
  }

  statement {
    sid       = "ReadAppKey"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [aws_secretsmanager_secret.github_app_key.arn]
  }

  statement {
    sid       = "WriteLogs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.worker.arn}:*"]
  }
}

resource "aws_iam_role_policy" "worker" {
  name   = "worker"
  role   = aws_iam_role.worker.id
  policy = data.aws_iam_policy_document.worker.json
}

resource "aws_cloudwatch_log_group" "worker" {
  name              = "/aws/lambda/envplat-worker"
  retention_in_days = var.log_retention_days
}

resource "aws_lambda_function" "worker" {
  function_name    = "envplat-worker"
  role             = aws_iam_role.worker.arn
  runtime          = "python3.14"
  architectures    = ["arm64"]
  handler          = "envplat_backend.worker.handle_work"
  filename         = data.archive_file.backend.output_path
  source_code_hash = data.archive_file.backend.output_base64sha256
  memory_size      = 512
  timeout          = var.worker_timeout_seconds

  logging_config {
    log_format            = "JSON"
    application_log_level = "INFO"
    system_log_level      = "WARN"
  }

  environment {
    variables = {
      CONTROL_TABLE          = aws_dynamodb_table.control.name
      GITHUB_APP_CLIENT_ID   = var.github_app_client_id
      GITHUB_INSTALLATION_ID = var.github_installation_id
      GITHUB_REPOSITORY      = var.github_repository
      GITHUB_APP_KEY_SECRET  = aws_secretsmanager_secret.github_app_key.name
    }
  }

  depends_on = [aws_cloudwatch_log_group.worker, aws_iam_role_policy.worker]
}

resource "aws_lambda_event_source_mapping" "work" {
  event_source_arn        = aws_sqs_queue.work.arn
  function_name           = aws_lambda_function.worker.arn
  batch_size              = 1
  function_response_types = ["ReportBatchItemFailures"]
}

# Results: pipeline reports to environment state.

resource "aws_iam_role" "results" {
  name                 = "envplat-results"
  path                 = "/envplat/platform/"
  assume_role_policy   = data.aws_iam_policy_document.assume_lambda.json
  permissions_boundary = var.platform_boundary_arn
}

data "aws_iam_policy_document" "results_function" {
  statement {
    sid       = "ControlTable"
    actions   = concat(local.control_actions, ["dynamodb:UpdateItem"])
    resources = local.control_items
  }

  statement {
    sid       = "ConsumeResults"
    actions   = local.consume_actions
    resources = [aws_sqs_queue.results.arn]
  }

  statement {
    sid       = "WriteLogs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.results.arn}:*"]
  }
}

resource "aws_iam_role_policy" "results" {
  name   = "results"
  role   = aws_iam_role.results.id
  policy = data.aws_iam_policy_document.results_function.json
}

resource "aws_cloudwatch_log_group" "results" {
  name              = "/aws/lambda/envplat-results"
  retention_in_days = var.log_retention_days
}

resource "aws_lambda_function" "results" {
  function_name    = "envplat-results"
  role             = aws_iam_role.results.arn
  runtime          = "python3.14"
  architectures    = ["arm64"]
  handler          = "envplat_backend.worker.handle_results"
  filename         = data.archive_file.backend.output_path
  source_code_hash = data.archive_file.backend.output_base64sha256
  memory_size      = 512
  timeout          = var.results_timeout_seconds

  logging_config {
    log_format            = "JSON"
    application_log_level = "INFO"
    system_log_level      = "WARN"
  }

  environment {
    variables = {
      CONTROL_TABLE = aws_dynamodb_table.control.name
    }
  }

  depends_on = [aws_cloudwatch_log_group.results, aws_iam_role_policy.results]
}

resource "aws_lambda_event_source_mapping" "results" {
  event_source_arn        = aws_sqs_queue.results.arn
  function_name           = aws_lambda_function.results.arn
  batch_size              = 10
  function_response_types = ["ReportBatchItemFailures"]

  scaling_config {
    maximum_concurrency = 2
  }
}
