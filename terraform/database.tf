resource "yandex_ydb_database_serverless" "jobs" {
  name                = "${var.prefix}-ydb"
  folder_id           = var.folder_id
  location_id         = "ru-central1"
  deletion_protection = false
}

locals {
  job_columns = {
    job_id           = { type = "Utf8", not_null = true }
    title            = { type = "Utf8", not_null = true }
    source_url       = { type = "Utf8", not_null = true }
    status           = { type = "Utf8", not_null = true }
    stage            = { type = "Utf8", not_null = true }
    created_at       = { type = "Timestamp", not_null = true }
    deadline_at      = { type = "Timestamp", not_null = true }
    next_run_at      = { type = "Timestamp", not_null = false }
    stage_version    = { type = "Uint64", not_null = true }
    attempts         = { type = "Uint32", not_null = true }
    error_message    = { type = "Utf8", not_null = false }
    pdf_key          = { type = "Utf8", not_null = false }
    lease_token      = { type = "Utf8", not_null = false }
    lease_until      = { type = "Timestamp", not_null = false }
    progress         = { type = "Utf8", not_null = false }
    files_cleaned_at = { type = "Timestamp", not_null = false }
  }
}

resource "yandex_ydb_table" "jobs" {
  path              = "${var.prefix}-jobs"
  connection_string = yandex_ydb_database_serverless.jobs.ydb_full_endpoint
  primary_key       = ["job_id"]

  dynamic "column" {
    for_each = local.job_columns
    content {
      name     = column.key
      type     = column.value.type
      not_null = column.value.not_null
    }
  }
}

resource "yandex_ydb_table_index" "jobs" {
  for_each = {
    created = ["created_at"]
    due     = ["next_run_at"]
    cleanup = ["files_cleaned_at", "status", "created_at"]
  }

  table_id = yandex_ydb_table.jobs.id
  name     = "${yandex_ydb_table.jobs.path}-${each.key}"
  type     = "global_sync"
  columns  = each.value
}
