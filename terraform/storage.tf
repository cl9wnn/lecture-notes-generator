resource "yandex_storage_bucket" "notes" {
  folder_id     = var.folder_id
  bucket        = "${var.prefix}-notes-${substr(sha256(var.folder_id), 0, 12)}"
  force_destroy = true

  anonymous_access_flags {
    read        = false
    list        = false
    config_read = false
  }

  lifecycle_rule {
    id                                     = "${var.prefix}-temporary-files"
    prefix                                 = "tmp/"
    enabled                                = true
    abort_incomplete_multipart_upload_days = 1

    expiration {
      days = 1
    }
  }
}

output "object_storage_bucket" {
  value       = yandex_storage_bucket.notes.bucket
  description = "Private Object Storage bucket for lecture notes and temporary files."
}
