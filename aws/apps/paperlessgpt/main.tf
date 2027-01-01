resource "aws_s3_bucket" "ocr" {
  bucket = var.bucket_name
}

resource "aws_s3_bucket_public_access_block" "ocr" {
  bucket = aws_s3_bucket.ocr.id

  block_public_acls       = true
  ignore_public_acls      = true
  block_public_policy     = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "ocr" {
  bucket = aws_s3_bucket.ocr.id

  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "ocr" {
  bucket = aws_s3_bucket.ocr.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
    bucket_key_enabled = true
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "ocr" {
  bucket = aws_s3_bucket.ocr.id

  rule {
    id     = "expire-leftover-uploads"
    status = "Enabled"

    filter {}

    expiration {
      days = var.object_expiration_days
    }

    abort_incomplete_multipart_upload {
      days_after_initiation = 1
    }
  }
}

resource "aws_iam_user" "paperlessgpt" {
  name = var.user_name
}

# Exactly what the OCR path calls: upload, let Textract read, delete, and the
# two asynchronous text detection calls. Textract reads the object with the
# caller's permissions, hence s3:GetObject. Textract has no resource-level
# permissions for these actions, so they need "*".
data "aws_iam_policy_document" "paperlessgpt" {
  statement {
    sid       = "OcrUploads"
    actions   = ["s3:PutObject", "s3:GetObject", "s3:DeleteObject"]
    resources = ["${aws_s3_bucket.ocr.arn}/*"]
  }

  statement {
    sid       = "TextractTextDetection"
    actions   = ["textract:StartDocumentTextDetection", "textract:GetDocumentTextDetection"]
    resources = ["*"]
  }
}

resource "aws_iam_user_policy" "paperlessgpt" {
  name   = "paperlessgpt-ocr"
  user   = aws_iam_user.paperlessgpt.name
  policy = data.aws_iam_policy_document.paperlessgpt.json
}

# Own the user's permissions completely: any other inline policy or attached
# managed policy (for example one added by hand in the console) is removed
# on apply.
resource "aws_iam_user_policies_exclusive" "paperlessgpt" {
  user_name    = aws_iam_user.paperlessgpt.name
  policy_names = [aws_iam_user_policy.paperlessgpt.name]
}

resource "aws_iam_user_policy_attachments_exclusive" "paperlessgpt" {
  user_name   = aws_iam_user.paperlessgpt.name
  policy_arns = []
}
