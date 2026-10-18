output "endpoint" {
  description = "Base URL of the orders API; requests must be SigV4-signed."
  value       = aws_apigatewayv2_stage.default.invoke_url
}

output "inventory" {
  description = "Resources created for this environment."
  value = {
    api_id         = aws_apigatewayv2_api.orders.id
    function_arn   = aws_lambda_function.orders.arn
    role_arn       = aws_iam_role.function.arn
    table_arn      = aws_dynamodb_table.orders.arn
    log_group_name = aws_cloudwatch_log_group.function.name
  }
}

output "template_version" {
  description = "Version of this template."
  value       = local.template_version
}
