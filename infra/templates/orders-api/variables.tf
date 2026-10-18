variable "environment_id" {
  description = "Unique environment identifier; used in every resource name."
  type        = string

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{2,30}[a-z0-9]$", var.environment_id))
    error_message = "environment_id must be 4 to 32 lowercase letters, digits, or hyphens, starting with a letter."
  }
}

variable "request_id" {
  description = "Platform request that created this environment."
  type        = string
}

variable "size" {
  description = "Environment size; selects Lambda memory and API throttling."
  type        = string
  default     = "small"

  validation {
    condition     = contains(["small", "medium"], var.size)
    error_message = "size must be small or medium."
  }
}

variable "region" {
  description = "AWS region."
  type        = string
  default     = "us-east-1"
}

variable "log_retention_days" {
  description = "CloudWatch log retention for the function."
  type        = number
  default     = 7
}

variable "permissions_boundary_arn" {
  description = "Permissions boundary attached to the function role, when the deploying role requires one."
  type        = string
  default     = null
}

variable "extra_tags" {
  description = "Additional tags; platform tags take precedence."
  type        = map(string)
  default     = {}
}
