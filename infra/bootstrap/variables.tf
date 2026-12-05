variable "region" {
  description = "AWS region for the platform."
  type        = string
  default     = "us-east-1"
}

variable "github_repository" {
  description = "Repository allowed to assume pipeline roles, as owner/name."
  type        = string
}

variable "github_subject_prefix" {
  description = "Repository part of the OIDC sub claim, as reported by the repository's OIDC customization API."
  type        = string
}

variable "role_workflows" {
  description = "Workflow files on main that may assume each pipeline role."
  type        = map(list(string))
  default = {
    plan              = ["access-check.yml", "plan.yml", "drift.yml"]
    apply-environment = ["apply.yml", "destroy.yml"]
    apply-platform    = ["platform.yml"]
  }
}

variable "noncurrent_state_retention_days" {
  description = "Days to keep superseded state versions."
  type        = number
  default     = 30
}

variable "plan_retention_days" {
  description = "Days to keep saved plan files, which can contain sensitive values."
  type        = number
  default     = 7
}

variable "result_retention_days" {
  description = "Days to keep stored pipeline results, which the reconciler reads when a report is lost."
  type        = number
  default     = 7
}
