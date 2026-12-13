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

resource "yandex_ydb_table_index" "created" {
  table_id = yandex_ydb_table.jobs.id
  name     = "${yandex_ydb_table.jobs.path}-created"
  type     = "global_sync"
  columns  = ["created_at"]
}

resource "yandex_ydb_table_index" "due" {
  table_id = yandex_ydb_table.jobs.id
  name     = "${yandex_ydb_table.jobs.path}-due"
  type     = "global_sync"
  columns  = ["next_run_at"]

  # YDB serializes schema changes on the same table.
  depends_on = [yandex_ydb_table_index.created]
}

resource "yandex_ydb_table_index" "cleanup" {
  table_id = yandex_ydb_table.jobs.id
  name     = "${yandex_ydb_table.jobs.path}-cleanup"
  type     = "global_sync"
  columns  = ["files_cleaned_at", "status", "created_at"]

  depends_on = [yandex_ydb_table_index.due]
}

moved {
  from = yandex_ydb_table_index.jobs["created"]
  to   = yandex_ydb_table_index.created
}

moved {
  from = yandex_ydb_table_index.jobs["due"]
  to   = yandex_ydb_table_index.due
}

moved {
  from = yandex_ydb_table_index.jobs["cleanup"]
  to   = yandex_ydb_table_index.cleanup
}
