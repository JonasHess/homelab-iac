variable "bucket_name" {
  description = "S3 bucket paperless-gpt uploads documents to for Textract OCR (the chart's AWS_OCR_BUCKET_NAME). Bucket names are global, so there is no default."
  type        = string
}

variable "user_name" {
  description = "IAM user whose access key paperless-gpt runs with. The key itself is not managed here, so it never lands in the state."
  type        = string
  default     = "paperless-gpt"
}

variable "object_expiration_days" {
  description = "Days after which any object left in the bucket is deleted. paperless-gpt deletes each upload once OCR is done; this only removes leftovers of interrupted runs, which are private documents."
  type        = number
  default     = 1
}
