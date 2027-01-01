locals {
  role_name = coalesce(var.role_name, var.function_name)
}

resource "aws_iam_role" "lambda" {
  name        = local.role_name
  description = "Allows Lambda functions to call AWS services on your behalf."

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "lambda.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

# The function only writes its own logs; it calls Home Assistant over HTTPS,
# not AWS. Other policies on the role are removed on apply.
resource "aws_iam_role_policy_attachments_exclusive" "lambda" {
  role_name   = aws_iam_role.lambda.name
  policy_arns = ["arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"]
}

resource "aws_iam_role_policies_exclusive" "lambda" {
  role_name    = aws_iam_role.lambda.name
  policy_names = []
}

resource "aws_cloudwatch_log_group" "lambda" {
  name              = "/aws/lambda/${var.function_name}"
  retention_in_days = var.log_retention_days
}

# The chart's deploy job uploads the real code with UpdateFunctionCode on
# every sync. This stub only exists so the function can be created; code
# changes are ignored below, so OpenTofu never overwrites the deployed code.
data "archive_file" "placeholder" {
  type        = "zip"
  # Under the root module's .terraform directory, which is never committed.
  output_path = "${path.root}/.terraform/tmp/${var.function_name}-placeholder.zip"

  source {
    filename = "lambda_function.py"
    content  = "def lambda_handler(event, context):\n    raise RuntimeError('code not deployed yet: run the alexa-smarthome-skill deploy job')\n"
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

  dynamic "environment" {
    for_each = length(var.environment_variables) > 0 ? [1] : []
    content {
      variables = var.environment_variables
    }
  }

  logging_config {
    log_format = "Text"
    log_group  = aws_cloudwatch_log_group.lambda.name
  }

  lifecycle {
    ignore_changes = [filename, source_code_hash]
  }
}

resource "aws_lambda_permission" "alexa" {
  statement_id       = var.permission_statement_id
  action             = "lambda:InvokeFunction"
  function_name      = aws_lambda_function.this.function_name
  principal          = "alexa-connectedhome.amazon.com"
  event_source_token = var.skill_id
}
