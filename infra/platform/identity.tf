resource "aws_cognito_user_pool" "users" {
  name           = "envplat-users"
  user_pool_tier = "ESSENTIALS"

  admin_create_user_config {
    allow_admin_create_user_only = true
  }

  password_policy {
    minimum_length                   = 14
    require_lowercase                = true
    require_uppercase                = true
    require_numbers                  = true
    require_symbols                  = true
    temporary_password_validity_days = 3
  }

  account_recovery_setting {
    recovery_mechanism {
      name     = "admin_only"
      priority = 1
    }
  }
}

resource "aws_cognito_user_pool_domain" "login" {
  domain       = var.login_domain_prefix
  user_pool_id = aws_cognito_user_pool.users.id
}

resource "aws_cognito_resource_server" "api" {
  identifier   = "envplat"
  name         = "envplat-api"
  user_pool_id = aws_cognito_user_pool.users.id

  scope {
    scope_name        = "api"
    scope_description = "Call the platform API"
  }
}

resource "aws_cognito_user_pool_client" "cli" {
  name         = "envplat-cli"
  user_pool_id = aws_cognito_user_pool.users.id

  generate_secret                      = false
  allowed_oauth_flows_user_pool_client = true
  allowed_oauth_flows                  = ["code"]
  allowed_oauth_scopes                 = ["openid", local.api_scope]
  callback_urls                        = [var.login_callback_url]
  supported_identity_providers         = ["COGNITO"]
  explicit_auth_flows                  = ["ALLOW_REFRESH_TOKEN_AUTH"]
  prevent_user_existence_errors        = "ENABLED"

  access_token_validity  = 60
  id_token_validity      = 60
  refresh_token_validity = 12

  token_validity_units {
    access_token  = "minutes"
    id_token      = "minutes"
    refresh_token = "hours"
  }
}

resource "aws_cognito_user_group" "role" {
  for_each = toset(["requester", "approver", "operator"])

  name         = each.value
  user_pool_id = aws_cognito_user_pool.users.id
}
