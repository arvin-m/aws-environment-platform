data "aws_caller_identity" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id
  bundle_dir = "${path.module}/.build/backend"
}
