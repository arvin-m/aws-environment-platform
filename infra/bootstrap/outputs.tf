output "state_bucket" {
  description = "Bucket holding Terraform state and saved plans."
  value       = aws_s3_bucket.state.bucket
}

output "pipeline_role_arns" {
  description = "Pipeline role ARNs by role name."
  value       = { for k, r in aws_iam_role.pipeline : k => r.arn }
}

output "environment_boundary_arn" {
  description = "Permissions boundary every environment role must carry."
  value       = aws_iam_policy.environment_boundary.arn
}

output "platform_boundary_arn" {
  description = "Permissions boundary every control-plane role must carry."
  value       = aws_iam_policy.platform_boundary.arn
}
