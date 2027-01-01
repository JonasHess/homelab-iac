output "function_arn" {
  description = "Value for the chart's lambdaArn."
  value       = aws_lambda_function.this.arn
}
