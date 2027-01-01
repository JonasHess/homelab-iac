variable "name" {
  description = "Repository name, e.g. portal-document-downloader."
  type        = string
}

variable "keep_tagged_images" {
  description = "How many tagged images (newest first) survive; older tagged images expire."
  type        = number
  default     = 3

  validation {
    condition     = var.keep_tagged_images >= 1
    error_message = "keep_tagged_images must be at least 1, or every image would expire."
  }
}

variable "untagged_expire_days" {
  description = "Days after push when an untagged image expires. Children of a live multi-platform index are never expired by this."
  type        = number
  default     = 7
}
