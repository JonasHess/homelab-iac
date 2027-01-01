variable "function_name" {
  description = "Lambda function name."
  type        = string
}

variable "skill_id" {
  description = "Alexa skill ID (amzn1.ask.skill...) allowed to invoke the function."
  type        = string
}

variable "invoke_principal" {
  description = "Alexa service that calls the function: alexa-appkit.amazon.com for custom skills, alexa-connectedhome.amazon.com for smart home skills."
  type        = string
  default     = "alexa-appkit.amazon.com"

  validation {
    condition     = contains(["alexa-appkit.amazon.com", "alexa-connectedhome.amazon.com"], var.invoke_principal)
    error_message = "invoke_principal must be alexa-appkit.amazon.com or alexa-connectedhome.amazon.com."
  }
}

variable "role_name" {
  description = "Execution role name. Defaults to the function name."
  type        = string
  default     = null
}

variable "role_path" {
  description = "IAM path of the execution role. Roles the Lambda console created live under /service-role/."
  type        = string
  default     = "/"
}

variable "execution_policy_arns" {
  description = "Managed policies attached to the execution role; every other attachment is removed on apply."
  type        = list(string)
  default     = ["arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"]
}

variable "runtime" {
  description = "Lambda runtime."
  type        = string
  default     = "python3.12"
}

variable "timeout" {
  description = "Seconds before the function is stopped."
  type        = number
  default     = 3
}

variable "log_retention_days" {
  description = "Days the function's CloudWatch logs are kept. 0 keeps them forever."
  type        = number
  default     = 30
}

variable "permission_statement_id" {
  description = "Statement ID of the Alexa invoke permission. Set it to the existing ID when importing; a different ID replaces the permission, and Alexa cannot call the function in between."
  type        = string
  default     = "alexa-skill"
}
