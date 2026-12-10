resource "aws_iam_role" "reconciler" {
  name                 = "envplat-reconciler"
  path                 = "/envplat/platform/"
  assume_role_policy   = data.aws_iam_policy_document.assume_lambda.json
  permissions_boundary = var.platform_boundary_arn
}

data "aws_iam_policy_document" "reconciler" {
  statement {
    sid       = "ControlTable"
    actions   = ["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:Query", "dynamodb:UpdateItem"]
    resources = [aws_dynamodb_table.control.arn, "${aws_dynamodb_table.control.arn}/index/*"]
  }

  statement {
    sid       = "RedriveWork"
    actions   = ["sqs:SendMessage"]
    resources = [aws_sqs_queue.work.arn]
  }

  statement {
    sid       = "ReadAppKey"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [aws_secretsmanager_secret.github_app_key.arn]
  }

  statement {
    sid       = "ReadStoredResults"
    actions   = ["s3:GetObject"]
    resources = ["arn:aws:s3:::${var.state_bucket}/results/*"]
  }

  # Without ListBucket, a missing result reads as AccessDenied instead of NoSuchKey.
  statement {
    sid       = "ListStoredResults"
    actions   = ["s3:ListBucket"]
    resources = ["arn:aws:s3:::${var.state_bucket}"]
    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["results/*"]
    }
  }

  statement {
    sid       = "WriteLogs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.reconciler.arn}:*"]
  }
}

resource "aws_iam_role_policy" "reconciler" {
  name   = "reconciler"
  role   = aws_iam_role.reconciler.id
  policy = data.aws_iam_policy_document.reconciler.json
}

resource "aws_cloudwatch_log_group" "reconciler" {
  name              = "/aws/lambda/envplat-reconciler"
  retention_in_days = var.log_retention_days
}

resource "aws_lambda_function" "reconciler" {
  function_name    = "envplat-reconciler"
  role             = aws_iam_role.reconciler.arn
  runtime          = "python3.14"
  architectures    = ["arm64"]
  handler          = "envplat_backend.reconciler.handle"
  filename         = data.archive_file.backend.output_path
  source_code_hash = data.archive_file.backend.output_base64sha256
  memory_size      = 512
  timeout          = 120

  logging_config {
    log_format            = "JSON"
    application_log_level = "INFO"
    system_log_level      = "WARN"
  }

  environment {
    variables = {
      CONTROL_TABLE          = aws_dynamodb_table.control.name
      WORK_QUEUE_URL         = aws_sqs_queue.work.url
      STATE_BUCKET           = var.state_bucket
      GITHUB_APP_CLIENT_ID   = var.github_app_client_id
      GITHUB_INSTALLATION_ID = var.github_installation_id
      GITHUB_REPOSITORY      = var.github_repository
      GITHUB_APP_KEY_SECRET  = aws_secretsmanager_secret.github_app_key.name
    }
  }

  depends_on = [aws_cloudwatch_log_group.reconciler, aws_iam_role_policy.reconciler]
}

resource "aws_cloudwatch_event_rule" "reconcile" {
  name                = "envplat-reconcile"
  description         = "Expire environments and repair stuck operations."
  schedule_expression = var.reconcile_schedule
}

resource "aws_cloudwatch_event_target" "reconcile" {
  rule = aws_cloudwatch_event_rule.reconcile.name
  arn  = aws_lambda_function.reconciler.arn
}

resource "aws_lambda_permission" "reconcile" {
  statement_id  = "scheduled-sweep"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.reconciler.function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.reconcile.arn
}
