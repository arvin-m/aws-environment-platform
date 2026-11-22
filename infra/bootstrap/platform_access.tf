locals {
  platform_managed_by = "terraform/platform"

  # envplat-* also matches environment names, so those grants are paired with an explicit deny.
  control_table     = "arn:aws:dynamodb:${local.arn_prefix}:table/envplat-control"
  platform_queues   = "arn:aws:sqs:${local.arn_prefix}:envplat-*"
  platform_function = "arn:aws:lambda:${local.arn_prefix}:function:envplat-*"
  queue_triggers    = "arn:aws:lambda:${local.arn_prefix}:event-source-mapping:*"
  platform_lambda_logs = [
    "arn:aws:logs:${local.arn_prefix}:log-group:/aws/lambda/envplat-*",
    "arn:aws:logs:${local.arn_prefix}:log-group:/aws/lambda/envplat-*:*",
  ]
  platform_api_logs = [
    "arn:aws:logs:${local.arn_prefix}:log-group:/aws/apigateway/envplat-*",
    "arn:aws:logs:${local.arn_prefix}:log-group:/aws/apigateway/envplat-*:*",
  ]
  platform_roles   = "arn:aws:iam::${local.account_id}:role/envplat/platform/*"
  platform_pipes   = "arn:aws:pipes:${local.arn_prefix}:pipe/envplat-*"
  platform_rules   = "arn:aws:events:${local.arn_prefix}:rule/envplat-*"
  platform_secrets = "arn:aws:secretsmanager:${local.arn_prefix}:secret:envplat-*"
  platform_alerts  = "arn:aws:sns:${local.arn_prefix}:envplat-alerts"
  platform_alarms  = "arn:aws:cloudwatch:${local.arn_prefix}:alarm:envplat-*"
  user_pools       = "arn:aws:cognito-idp:${local.arn_prefix}:userpool/*"
}

# Upper limit for every control-plane role, whatever its own policy says.
data "aws_iam_policy_document" "platform_boundary" {
  statement {
    sid = "TableItems"
    actions = [
      "dynamodb:BatchGetItem",
      "dynamodb:BatchWriteItem",
      "dynamodb:ConditionCheckItem",
      "dynamodb:DeleteItem",
      "dynamodb:GetItem",
      "dynamodb:PutItem",
      "dynamodb:Query",
      "dynamodb:Scan",
      "dynamodb:UpdateItem",
    ]
    resources = [local.control_table, "${local.control_table}/index/*"]
  }

  statement {
    sid = "TableStream"
    actions = [
      "dynamodb:DescribeStream",
      "dynamodb:GetRecords",
      "dynamodb:GetShardIterator",
    ]
    resources = ["${local.control_table}/stream/*"]
  }

  statement {
    sid = "Queues"
    actions = [
      "sqs:ChangeMessageVisibility",
      "sqs:DeleteMessage",
      "sqs:GetQueueAttributes",
      "sqs:ReceiveMessage",
      "sqs:SendMessage",
    ]
    resources = [local.platform_queues]
  }

  statement {
    sid       = "ReadIntegrationSecrets"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [local.platform_secrets]
  }

  statement {
    sid       = "ReadPipelineResults"
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.state.arn}/results/*"]
  }

  # Lets a missing result read as NoSuchKey rather than AccessDenied.
  statement {
    sid       = "ListPipelineResults"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.state.arn]
    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["results/*"]
    }
  }

  statement {
    sid       = "WriteLogs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = local.platform_lambda_logs
  }

  statement {
    sid       = "DenyEnvironmentLogs"
    effect    = "Deny"
    actions   = ["logs:*"]
    resources = [local.env_log_groups, "${local.env_log_groups}:*"]
  }
}

resource "aws_iam_policy" "platform_boundary" {
  name        = "envplat-platform-boundary"
  path        = "/envplat/"
  description = "Permissions boundary for control-plane roles."
  policy      = data.aws_iam_policy_document.platform_boundary.json
}

data "aws_iam_policy_document" "apply_platform" {
  statement {
    sid       = "ControlTable"
    actions   = ["dynamodb:*"]
    resources = [local.control_table, "${local.control_table}/*"]
  }

  statement {
    sid       = "Queues"
    actions   = ["sqs:*"]
    resources = [local.platform_queues]
  }

  statement {
    sid       = "Functions"
    actions   = ["lambda:*"]
    resources = [local.platform_function]
  }

  # Queue triggers have generated IDs, so the function they invoke is the scope.
  statement {
    sid       = "CreateQueueTriggers"
    actions   = ["lambda:CreateEventSourceMapping"]
    resources = ["*"]
    condition {
      test     = "ArnLike"
      variable = "lambda:FunctionArn"
      values   = [local.platform_function]
    }
  }

  statement {
    sid = "ManageQueueTriggers"
    actions = [
      "lambda:DeleteEventSourceMapping",
      "lambda:GetEventSourceMapping",
      "lambda:UpdateEventSourceMapping",
    ]
    resources = [local.queue_triggers]
    condition {
      test     = "ArnLike"
      variable = "lambda:FunctionArn"
      values   = [local.platform_function]
    }
  }

  statement {
    sid       = "TagQueueTriggers"
    actions   = ["lambda:ListTags", "lambda:TagResource", "lambda:UntagResource"]
    resources = [local.queue_triggers]
  }

  statement {
    sid       = "ListQueueTriggers"
    actions   = ["lambda:ListEventSourceMappings"]
    resources = ["*"]
  }

  statement {
    sid       = "LogGroups"
    actions   = ["logs:*"]
    resources = concat(local.platform_lambda_logs, local.platform_api_logs)
  }

  # Access logging needs these account-level delivery calls, which have no resource scope.
  statement {
    sid = "LogDelivery"
    actions = [
      "logs:CreateLogDelivery",
      "logs:DeleteLogDelivery",
      "logs:DescribeLogGroups",
      "logs:DescribeResourcePolicies",
      "logs:GetLogDelivery",
      "logs:ListLogDeliveries",
      "logs:PutResourcePolicy",
      "logs:UpdateLogDelivery",
    ]
    resources = ["*"]
  }

  statement {
    sid = "Schedules"
    actions = [
      "events:DeleteRule",
      "events:DescribeRule",
      "events:ListTagsForResource",
      "events:ListTargetsByRule",
      "events:PutRule",
      "events:PutTargets",
      "events:RemoveTargets",
      "events:TagResource",
      "events:UntagResource",
    ]
    resources = [local.platform_rules]
  }

  statement {
    sid       = "Pipes"
    actions   = ["pipes:*"]
    resources = [local.platform_pipes]
  }

  # Subscriptions are named after their topic, so the second ARN covers them.
  statement {
    sid       = "AlertTopic"
    actions   = ["sns:*"]
    resources = [local.platform_alerts, "${local.platform_alerts}:*"]
  }

  statement {
    sid = "Alarms"
    actions = [
      "cloudwatch:DeleteAlarms",
      "cloudwatch:ListTagsForResource",
      "cloudwatch:PutMetricAlarm",
      "cloudwatch:TagResource",
      "cloudwatch:UntagResource",
    ]
    resources = [local.platform_alarms]
  }

  statement {
    sid       = "ReadAlarms"
    actions   = ["cloudwatch:DescribeAlarms"]
    resources = ["*"]
  }

  statement {
    sid = "IntegrationSecrets"
    actions = [
      "secretsmanager:CreateSecret",
      "secretsmanager:DeleteSecret",
      "secretsmanager:DescribeSecret",
      "secretsmanager:GetResourcePolicy",
      "secretsmanager:TagResource",
      "secretsmanager:UntagResource",
      "secretsmanager:UpdateSecret",
    ]
    resources = [local.platform_secrets]
  }

  statement {
    sid       = "CreateBoundedRoles"
    actions   = ["iam:CreateRole", "iam:PutRolePolicy", "iam:DeleteRolePolicy"]
    resources = [local.platform_roles]
    condition {
      test     = "StringEquals"
      variable = "iam:PermissionsBoundary"
      values   = [aws_iam_policy.platform_boundary.arn]
    }
  }

  statement {
    sid = "ManageRoles"
    actions = [
      "iam:DeleteRole",
      "iam:GetRole",
      "iam:GetRolePolicy",
      "iam:ListAttachedRolePolicies",
      "iam:ListInstanceProfilesForRole",
      "iam:ListRolePolicies",
      "iam:TagRole",
      "iam:UntagRole",
      "iam:UpdateAssumeRolePolicy",
    ]
    resources = [local.platform_roles]
  }

  # The queue policy names the pipeline roles that send results.
  statement {
    sid       = "ReadPipelineRoles"
    actions   = ["iam:GetRole"]
    resources = ["arn:aws:iam::${local.account_id}:role/envplat/*"]
  }

  statement {
    sid       = "PassRoles"
    actions   = ["iam:PassRole"]
    resources = [local.platform_roles]
    condition {
      test     = "StringEquals"
      variable = "iam:PassedToService"
      values   = ["lambda.amazonaws.com", "pipes.amazonaws.com"]
    }
  }

  statement {
    sid       = "CreateApis"
    actions   = ["apigateway:POST"]
    resources = [local.apis]
    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/ManagedBy"
      values   = [local.platform_managed_by]
    }
  }

  statement {
    sid       = "TagNewApiResources"
    actions   = ["apigateway:TagResource"]
    resources = [local.apis, "${local.apis}/*"]
    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/ManagedBy"
      values   = [local.platform_managed_by]
    }
  }

  statement {
    sid = "ManageApis"
    actions = [
      "apigateway:DELETE",
      "apigateway:GET",
      "apigateway:PATCH",
      "apigateway:POST",
      "apigateway:PUT",
      "apigateway:TagResource",
      "apigateway:UntagResource",
    ]
    resources = [
      "${local.apis}/*",
      "arn:aws:apigateway:${var.region}::/tags/*",
    ]
    condition {
      test     = "StringEquals"
      variable = "aws:ResourceTag/ManagedBy"
      values   = [local.platform_managed_by]
    }
  }

  statement {
    sid       = "CreateUserPools"
    actions   = ["cognito-idp:CreateUserPool"]
    resources = ["*"]
    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/ManagedBy"
      values   = [local.platform_managed_by]
    }
  }

  statement {
    sid = "ManageUserPools"
    actions = [
      "cognito-idp:CreateGroup",
      "cognito-idp:CreateResourceServer",
      "cognito-idp:CreateUserPoolClient",
      "cognito-idp:CreateUserPoolDomain",
      "cognito-idp:DeleteGroup",
      "cognito-idp:DeleteResourceServer",
      "cognito-idp:DeleteUserPool",
      "cognito-idp:DeleteUserPoolClient",
      "cognito-idp:DeleteUserPoolDomain",
      "cognito-idp:DescribeResourceServer",
      "cognito-idp:DescribeUserPool",
      "cognito-idp:DescribeUserPoolClient",
      "cognito-idp:GetGroup",
      "cognito-idp:GetUserPoolMfaConfig",
      "cognito-idp:ListTagsForResource",
      "cognito-idp:SetUserPoolMfaConfig",
      "cognito-idp:TagResource",
      "cognito-idp:UntagResource",
      "cognito-idp:UpdateGroup",
      "cognito-idp:UpdateResourceServer",
      "cognito-idp:UpdateUserPool",
      "cognito-idp:UpdateUserPoolClient",
      "cognito-idp:UpdateUserPoolDomain",
    ]
    resources = [local.user_pools]
    condition {
      test     = "StringEquals"
      variable = "aws:ResourceTag/ManagedBy"
      values   = [local.platform_managed_by]
    }
  }

  # This call takes a domain name, so it has no resource to scope or tag-check.
  statement {
    sid       = "ReadLoginDomains"
    actions   = ["cognito-idp:DescribeUserPoolDomain"]
    resources = ["*"]
  }

  statement {
    sid    = "DenyEnvironmentQueueTriggers"
    effect = "Deny"
    actions = [
      "lambda:CreateEventSourceMapping",
      "lambda:DeleteEventSourceMapping",
      "lambda:UpdateEventSourceMapping",
    ]
    resources = ["*"]
    condition {
      test     = "ArnLike"
      variable = "lambda:FunctionArn"
      values   = [local.env_functions]
    }
  }

  statement {
    sid    = "DenyEnvironmentResources"
    effect = "Deny"
    actions = [
      "lambda:*",
      "logs:*",
      "iam:*",
    ]
    resources = [
      local.env_functions,
      local.env_log_groups,
      "${local.env_log_groups}:*",
      local.env_roles,
    ]
  }

  # Deploys create the secret but never see its value.
  statement {
    sid       = "DenySecretValues"
    effect    = "Deny"
    actions   = ["secretsmanager:GetSecretValue", "secretsmanager:PutSecretValue"]
    resources = ["*"]
  }

  statement {
    sid    = "DenyBoundaryRemoval"
    effect = "Deny"
    actions = [
      "iam:DeleteRolePermissionsBoundary",
      "iam:PutRolePermissionsBoundary",
    ]
    resources = ["*"]
  }

  statement {
    sid    = "DenyBoundaryEdits"
    effect = "Deny"
    actions = [
      "iam:CreatePolicyVersion",
      "iam:DeletePolicy",
      "iam:DeletePolicyVersion",
      "iam:SetDefaultPolicyVersion",
    ]
    resources = [aws_iam_policy.platform_boundary.arn]
  }
}

resource "aws_iam_role_policy" "apply_platform_resources" {
  name   = "platform-resources"
  role   = aws_iam_role.pipeline["apply-platform"].id
  policy = data.aws_iam_policy_document.apply_platform.json
}
