locals {
  oidc_host = "token.actions.githubusercontent.com"

  # State prefixes each role may write; reads follow the same prefixes.
  role_state_prefixes = {
    plan              = []
    apply-environment = ["environments/"]
    apply-platform    = ["platform/"]
  }
  role_read_prefixes = {
    plan              = ["environments/", "platform/"]
    apply-environment = ["environments/", "plans/"]
    apply-platform    = ["platform/", "plans/"]
  }
  # Roles whose workflows report results; each report is also kept under results/.
  result_writers = ["plan", "apply-environment"]
}

resource "aws_iam_openid_connect_provider" "github" {
  url            = "https://${local.oidc_host}"
  client_id_list = ["sts.amazonaws.com"]
}

data "aws_iam_policy_document" "trust" {
  for_each = var.role_workflows

  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]
    principals {
      type        = "Federated"
      identifiers = [aws_iam_openid_connect_provider.github.arn]
    }
    condition {
      test     = "StringEquals"
      variable = "${local.oidc_host}:aud"
      values   = ["sts.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "${local.oidc_host}:sub"
      values   = ["${var.github_subject_prefix}:ref:refs/heads/main"]
    }
    condition {
      test     = "StringEquals"
      variable = "${local.oidc_host}:job_workflow_ref"
      values = [
        for wf in each.value : "${var.github_repository}/.github/workflows/${wf}@refs/heads/main"
      ]
    }
  }
}

resource "aws_iam_role" "pipeline" {
  for_each = var.role_workflows

  name                 = "envplat-${each.key}"
  path                 = "/envplat/"
  assume_role_policy   = data.aws_iam_policy_document.trust[each.key].json
  max_session_duration = 3600
}

data "aws_iam_policy_document" "state_access" {
  for_each = var.role_workflows

  statement {
    sid       = "ListOwnPrefixes"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.state.arn]
    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = [for p in local.role_read_prefixes[each.key] : "${p}*"]
    }
  }

  statement {
    sid       = "ReadState"
    actions   = ["s3:GetObject"]
    resources = [for p in local.role_read_prefixes[each.key] : "${aws_s3_bucket.state.arn}/${p}*"]
  }

  # Plan acquires the state lock too, so every role may manage lock files where it reads state.
  statement {
    sid     = "ManageLocks"
    actions = ["s3:PutObject", "s3:DeleteObject"]
    resources = [
      for p in setsubtract(local.role_read_prefixes[each.key], ["plans/"]) :
      "${aws_s3_bucket.state.arn}/${p}*.tflock"
    ]
  }

  dynamic "statement" {
    for_each = length(local.role_state_prefixes[each.key]) > 0 ? [1] : []
    content {
      sid       = "WriteState"
      actions   = ["s3:PutObject", "s3:DeleteObject"]
      resources = [for p in local.role_state_prefixes[each.key] : "${aws_s3_bucket.state.arn}/${p}*"]
    }
  }

  dynamic "statement" {
    for_each = contains(local.result_writers, each.key) ? [1] : []
    content {
      sid       = "WriteResults"
      actions   = ["s3:PutObject"]
      resources = ["${aws_s3_bucket.state.arn}/results/*"]
    }
  }

  dynamic "statement" {
    for_each = each.key == "plan" ? [1] : []
    content {
      sid       = "WritePlans"
      actions   = ["s3:PutObject"]
      resources = ["${aws_s3_bucket.state.arn}/plans/*"]
    }
  }
}

resource "aws_iam_role_policy" "state_access" {
  for_each = var.role_workflows

  name   = "state-access"
  role   = aws_iam_role.pipeline[each.key].id
  policy = data.aws_iam_policy_document.state_access[each.key].json
}
