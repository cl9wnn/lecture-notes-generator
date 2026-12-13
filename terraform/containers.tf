locals {
  containers = {
    web    = { memory = 512, timeout = "30s", concurrency = 4 }
    worker = { memory = 2048, timeout = "300s", concurrency = 1 }
  }

  container_environment = {
    YDB_ENDPOINT          = "grpcs://${trimprefix(yandex_ydb_database_serverless.jobs.ydb_api_endpoint, "grpcs://")}"
    YDB_DATABASE          = yandex_ydb_database_serverless.jobs.database_path
    YDB_JOBS_TABLE        = yandex_ydb_table.jobs.path
    YDB_USE_INDEXES       = "true"
    YMQ_QUEUE_URL         = yandex_message_queue.jobs.id
    OBJECT_STORAGE_BUCKET = yandex_storage_bucket.notes.bucket
  }
}

resource "yandex_serverless_container" "app" {
  for_each = local.containers

  name               = "${var.prefix}-${each.key}"
  folder_id          = var.folder_id
  memory             = each.value.memory
  cores              = 1
  core_fraction      = 100
  concurrency        = each.value.concurrency
  execution_timeout  = each.value.timeout
  service_account_id = yandex_iam_service_account.app[each.key].id

  image {
    url = local.image_url
    environment = merge(
      local.container_environment,
      { APP_MODULE = "app.${each.key}:app" },
      each.key == "worker" ? { YC_FOLDER_ID = var.folder_id } : {},
    )
  }

  dynamic "secrets" {
    for_each = {
      AWS_ACCESS_KEY_ID     = "access-key-id"
      AWS_SECRET_ACCESS_KEY = "secret-access-key"
    }
    content {
      id                   = yandex_lockbox_secret.runtime[each.key].id
      version_id           = yandex_iam_service_account_static_access_key.runtime[each.key].output_to_lockbox_version_id
      key                  = secrets.value
      environment_variable = secrets.key
    }
  }

  log_options {
    disabled = true
  }

  depends_on = [
    terraform_data.registry_images,
    yandex_container_registry_iam_binding.pull,
    yandex_lockbox_secret_iam_member.runtime,
    yandex_resourcemanager_folder_iam_member.application,
    yandex_storage_bucket_iam_binding.runtime,
    yandex_ydb_database_iam_member.runtime,
    yandex_ydb_table_index.cleanup,
  ]
}
