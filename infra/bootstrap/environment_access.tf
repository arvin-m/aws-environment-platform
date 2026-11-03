locals {
  account_id = data.aws_caller_identity.current.account_id
  arn_prefix = "${var.region}:${local.account_id}"

  # Environment resources are named envplat-env-*, which control-plane names never match.
  env_tables     = "arn:aws:dynamodb:${local.arn_prefix}:table/envplat-env-*"
  env_functions  = "arn:aws:lambda:${local.arn_prefix}:function:envplat-env-*"
  env_log_groups = "arn:aws:logs:${local.arn_prefix}:log-group:/aws/lambda/envplat-env-*"
  env_roles      = "arn:aws:iam::${local.account_id}:role/envplat/env/*"
  apis           = "arn:aws:apigateway:${var.region}::/apis"
  managed_by     = "terraform/environment"
}

# Upper limit for every role an environment creates, whatever its own policy says.
data "aws_iam_policy_document" "environment_boundary" {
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
    resources = [local.env_tables, "${local.env_tables}/index/*"]
  }

  statement {
    sid       = "FunctionLogs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${local.env_log_groups}:*"]
  }
}

resource "aws_iam_policy" "environment_boundary" {
  name        = "envplat-environment-boundary"
  path        = "/envplat/"
  description = "Permissions boundary for roles created by environment templates."
  policy      = data.aws_iam_policy_document.environment_boundary.json
}

data "aws_iam_policy_document" "apply_environment" {
  statement {
    sid       = "Tables"
    actions   = ["dynamodb:*"]
    resources = [local.env_tables, "${local.env_tables}/*"]
  }

  statement {
    sid       = "Functions"
    actions   = ["lambda:*"]
    resources = [local.env_functions]
  }

  statement {
    sid       = "LogGroups"
    actions   = ["logs:*"]
    resources = [local.env_log_groups, "${local.env_log_groups}:*"]
  }

  statement {
    sid       = "DescribeLogGroups"
    actions   = ["logs:DescribeLogGroups"]
    resources = ["*"]
  }

  statement {
    sid       = "CreateBoundedRoles"
    actions   = ["iam:CreateRole", "iam:PutRolePolicy", "iam:DeleteRolePolicy"]
    resources = [local.env_roles]
    condition {
      test     = "StringEquals"
      variable = "iam:PermissionsBoundary"
      values   = [aws_iam_policy.environment_boundary.arn]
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
      "iam:ListRoleTags",
      "iam:TagRole",
      "iam:UntagRole",
    ]
    resources = [local.env_roles]
  }

  statement {
    sid       = "PassRolesToLambda"
    actions   = ["iam:PassRole"]
    resources = [local.env_roles]
    condition {
      test     = "StringEquals"
      variable = "iam:PassedToService"
      values   = ["lambda.amazonaws.com"]
    }
  }

  # HTTP APIs are addressed by generated ID, so ownership is checked by tag instead of name.
  statement {
    sid       = "CreateApis"
    actions   = ["apigateway:POST"]
    resources = [local.apis]
    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/ManagedBy"
      values   = [local.managed_by]
    }
  }

  # Tagging is its own action, checked when a child resource such as a stage is created with tags.
  statement {
    sid       = "TagNewApiResources"
    actions   = ["apigateway:TagResource"]
    resources = [local.apis, "${local.apis}/*"]
    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/ManagedBy"
      values   = [local.managed_by]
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
    resources = ["${local.apis}/*", "arn:aws:apigateway:${var.region}::/tags/*"]
    condition {
      test     = "StringEquals"
      variable = "aws:ResourceTag/ManagedBy"
      values   = [local.managed_by]
    }
  }

  statement {
    sid       = "HealthCheck"
    actions   = ["execute-api:Invoke"]
    resources = ["arn:aws:execute-api:${local.arn_prefix}:*/*/GET/health"]
  }

  statement {
    sid       = "VerifyRemoval"
    actions   = ["iam:ListRoles", "tag:GetResources"]
    resources = ["*"]
  }

  statement {
    sid       = "DenyUntaggedCreate"
    effect    = "Deny"
    actions   = ["dynamodb:CreateTable", "lambda:CreateFunction", "logs:CreateLogGroup"]
    resources = ["*"]
    condition {
      test     = "Null"
      variable = "aws:RequestTag/Project"
      values   = ["true"]
    }
  }

  statement {
    sid       = "DenyBoundaryChanges"
    effect    = "Deny"
    actions   = ["iam:DeleteRolePermissionsBoundary", "iam:PutRolePermissionsBoundary"]
    resources = ["*"]
  }

  statement {
    sid    = "DenyBoundaryPolicyEdits"
    effect = "Deny"
    actions = [
      "iam:CreatePolicyVersion",
      "iam:DeletePolicy",
      "iam:DeletePolicyVersion",
      "iam:SetDefaultPolicyVersion",
    ]
    resources = [aws_iam_policy.environment_boundary.arn]
  }
}

resource "aws_iam_role_policy" "apply_environment" {
  name   = "environment-resources"
  role   = aws_iam_role.pipeline["apply-environment"].id
  policy = data.aws_iam_policy_document.apply_environment.json
}

# Read-only access to the same resources, enough to refresh state during a plan.
data "aws_iam_policy_document" "plan" {
  statement {
    sid       = "Tables"
    actions   = ["dynamodb:Describe*", "dynamodb:GetResourcePolicy", "dynamodb:ListTagsOfResource"]
    resources = [local.env_tables]
  }

  statement {
    sid       = "Functions"
    actions   = ["lambda:Get*", "lambda:List*"]
    resources = [local.env_functions]
  }

  statement {
    sid       = "LogGroups"
    actions   = ["logs:DescribeLogGroups", "logs:ListTagsForResource", "logs:ListTagsLogGroup"]
    resources = ["*"]
  }

  statement {
    sid = "Roles"
    actions = [
      "iam:GetRole",
      "iam:GetRolePolicy",
      "iam:ListAttachedRolePolicies",
      "iam:ListRolePolicies",
    ]
    resources = [local.env_roles]
  }

  statement {
    sid       = "Apis"
    actions   = ["apigateway:GET"]
    resources = ["${local.apis}/*"]
  }
}

resource "aws_iam_role_policy" "plan" {
  name   = "environment-read"
  role   = aws_iam_role.pipeline["plan"].id
  policy = data.aws_iam_policy_document.plan.json
}
