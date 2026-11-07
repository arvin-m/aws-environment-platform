output "results_queue_url" {
  description = "Queue that pipeline runs report to."
  value       = aws_sqs_queue.results.url
}

output "results_dlq_url" {
  description = "Results that could not be processed."
  value       = aws_sqs_queue.results_dlq.url
}

output "control_table" {
  description = "Table holding requests, environments, operations, and audit events."
  value       = aws_dynamodb_table.control.name
}

output "work_queue_url" {
  description = "FIFO queue the pipe delivers operations to."
  value       = aws_sqs_queue.work.url
}

output "api_url" {
  description = "Base URL of the platform API."
  value       = aws_apigatewayv2_stage.default.invoke_url
}

output "user_pool_id" {
  description = "Cognito user pool."
  value       = aws_cognito_user_pool.users.id
}

output "cli_client_id" {
  description = "Public app client used by the CLI."
  value       = aws_cognito_user_pool_client.cli.id
}

output "login_url" {
  description = "Base URL of the Cognito login pages."
  value       = "https://${aws_cognito_user_pool_domain.login.domain}.auth.${var.region}.amazoncognito.com"
}
