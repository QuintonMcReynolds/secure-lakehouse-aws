variable "project" {
  description = "Name prefix, and the Project tag the guardrails use to decide what they own."
  type        = string
  default     = "secure-lakehouse"
}

variable "region" {
  type    = string
  default = "us-east-1"
}

variable "guardrail_mode" {
  description = "audit = report only. enforce = report and fix. Start with audit."
  type        = string
  default     = "audit"
  validation {
    condition     = contains(["audit", "enforce"], var.guardrail_mode)
    error_message = "guardrail_mode must be audit or enforce."
  }
}

variable "alert_email" {
  description = "Receives alerts. AWS sends a confirmation link first. Empty = no subscription."
  type        = string
  default     = ""
}

variable "schedule_enabled" {
  description = "Run the Glue job nightly. Off by default because each run costs money."
  type        = bool
  default     = false
}
