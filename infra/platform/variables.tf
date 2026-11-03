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
