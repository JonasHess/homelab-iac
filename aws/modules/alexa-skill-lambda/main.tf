locals {
  role_name = coalesce(var.role_name, var.function_name)
}

resource "aws_iam_role" "lambda" {
  name = local.role_name
  path = var.role_path

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "lambda.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy_attachments_exclusive" "lambda" {
  role_name   = aws_iam_role.lambda.name
  policy_arns = var.execution_policy_arns
}

resource "aws_iam_role_policies_exclusive" "lambda" {
  role_name    = aws_iam_role.lambda.name
  policy_names = []
}

resource "aws_cloudwatch_log_group" "lambda" {
  name              = "/aws/lambda/${var.function_name}"
  retention_in_days = var.log_retention_days
}

# Code and environment belong to whoever deploys the function (a skill repo or
# deploy job), so OpenTofu only creates a stub and then ignores both. The
# environment may hold credentials; keeping it out of the configuration keeps
# them out of this public code. They are still in the state after an import.
data "archive_file" "placeholder" {
  type = "zip"
  # Under the root module's .terraform directory, which is never committed.
  output_path = "${path.root}/.terraform/tmp/${var.function_name}-placeholder.zip"

  source {
    filename = "lambda_function.py"
    content  = "def lambda_handler(event, context):\n    raise RuntimeError('code not deployed yet')\n"
  }
}

resource "aws_lambda_function" "this" {
  function_name = var.function_name
  role          = aws_iam_role.lambda.arn
  runtime       = var.runtime
  handler       = "lambda_function.lambda_handler"
  architectures = ["x86_64"]
  memory_size   = 128
  timeout       = var.timeout

  filename         = data.archive_file.placeholder.output_path
  source_code_hash = data.archive_file.placeholder.output_base64sha256

  logging_config {
    log_format = "Text"
    log_group  = aws_cloudwatch_log_group.lambda.name
  }

  lifecycle {
    ignore_changes = [filename, source_code_hash, environment]
  }
}

resource "aws_lambda_permission" "alexa" {
  statement_id       = var.permission_statement_id
  action             = "lambda:InvokeFunction"
  function_name      = aws_lambda_function.this.function_name
  principal          = var.invoke_principal
  event_source_token = var.skill_id
}
