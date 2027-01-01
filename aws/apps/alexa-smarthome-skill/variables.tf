variable "skill_id" {
  description = "Alexa skill ID (amzn1.ask.skill...) allowed to invoke the function; the chart's skillId."
  type        = string
}

variable "function_name" {
  description = "Lambda function name. The chart's lambdaArn must point at it."
  type        = string
  default     = "HomeAssistant"
}

variable "role_name" {
  description = "Execution role name. Defaults to the function name."
  type        = string
  default     = null
}

variable "runtime" {
  description = "Python runtime. The chart's lambda_function.py only uses the standard library."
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
  default     = "alexa-smarthome-skill"
}

variable "environment_variables" {
  description = "Environment of the function. The chart's lambda_function.py fails every request without BASE_URL (the Home Assistant URL); it also reads DEBUG and NOT_VERIFY_SSL. The Home Assistant token comes from the Alexa request; LONG_LIVED_ACCESS_TOKEN is only a DEBUG fallback and would land in the state in plain text."
  type        = map(string)
  default     = {}
}
