# The value is set out of band, so the private key never enters Terraform state.
resource "aws_secretsmanager_secret" "github_app_key" {
  name                    = "envplat-github-app-key"
  description             = "Private key of the GitHub App that dispatches workflows."
  recovery_window_in_days = 7
}
