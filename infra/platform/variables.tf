variable "region" {
  description = "AWS region for the platform."
  type        = string
  default     = "us-east-1"
}

variable "result_senders" {
  description = "Pipeline roles allowed to send results, by role name."
  type        = list(string)
  default     = ["envplat-plan", "envplat-apply-environment"]
}

variable "result_max_receives" {
  description = "Receives before a result moves to the dead-letter queue."
  type        = number
  default     = 5
}

variable "platform_boundary_arn" {
  description = "Permissions boundary for control-plane roles."
  type        = string
}

variable "work_max_receives" {
  description = "Receives before a work message moves to the dead-letter queue."
  type        = number
  default     = 5
}

variable "work_visibility_seconds" {
  description = "Seconds a received work message stays hidden."
  type        = number
  default     = 180
}

variable "dispatch_max_retries" {
  description = "Retries before a stream record moves to the failure queue."
  type        = number
  default     = 10
}

variable "dispatch_max_record_age_seconds" {
  description = "Oldest stream record the pipe retries; below the 24-hour stream retention."
  type        = number
  default     = 82800
}

variable "login_domain_prefix" {
  description = "Globally unique prefix of the Cognito login domain."
  type        = string

  validation {
    condition     = can(regex("^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$", var.login_domain_prefix))
    error_message = "Set 1 to 63 lowercase letters, digits, or hyphens, with no hyphen at either end."
  }
}

variable "login_callback_url" {
  description = "Loopback address the CLI listens on during login."
  type        = string
  default     = "http://localhost:8765/callback"
}

variable "log_retention_days" {
  description = "Days to keep control-plane logs."
  type        = number
  default     = 14
}

variable "api_burst_limit" {
  description = "HTTP API burst limit, in requests."
  type        = number
  default     = 20
}

variable "api_rate_limit" {
  description = "HTTP API sustained limit, in requests per second."
  type        = number
  default     = 10
}

variable "github_app_client_id" {
  description = "Client ID of the GitHub App that dispatches workflows."
  type        = string
  sensitive   = true
}

variable "github_installation_id" {
  description = "Installation of the GitHub App on the repository."
  type        = string
  sensitive   = true
}

variable "github_repository" {
  description = "Repository whose workflows are dispatched, as owner/name."
  type        = string
  sensitive   = true
}

variable "worker_timeout_seconds" {
  description = "Dispatcher timeout; the work queue's visibility timeout must be at least six times this."
  type        = number
  default     = 30
}

variable "results_timeout_seconds" {
  description = "Results handler timeout; the results queue's visibility timeout must be at least six times this."
  type        = number
  default     = 10
}

variable "state_bucket" {
  description = "State bucket holding stored pipeline results; its name includes the account ID."
  type        = string
  sensitive   = true
}

variable "reconcile_schedule" {
  description = "How often the reconciler sweeps."
  type        = string
  default     = "rate(10 minutes)"
}

variable "alarm_email" {
  description = "Address that receives alarm notifications; empty sends none. Confirm the subscription email once."
  type        = string
  default     = ""
  sensitive   = true
}
