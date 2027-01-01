output "bucket_name" {
  value = aws_s3_bucket.ocr.id
}

output "user_name" {
  value = aws_iam_user.paperlessgpt.name
}
