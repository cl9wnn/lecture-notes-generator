resource "yandex_iam_service_account" "app" {
  for_each = toset(concat(keys(local.containers), ["gateway", "trigger", "queue-admin"]))

  name      = "${var.prefix}-${each.key}"
  folder_id = var.folder_id
}

locals {
  service_accounts = {
    for name, account in yandex_iam_service_account.app : name => "serviceAccount:${account.id}"
  }
  folder_roles = {
    web-queue       = { account = "web", role = "ymq.writer" }
    worker-queue    = { account = "worker", role = "ymq.writer" }
    trigger-queue   = { account = "trigger", role = "ymq.reader" }
    queue-admin     = { account = "queue-admin", role = "ymq.admin" }
    worker-speech   = { account = "worker", role = "ai.speechkit-stt.user" }
    worker-language = { account = "worker", role = "ai.languageModels.user" }
  }
}

resource "yandex_resourcemanager_folder_iam_member" "application" {
  for_each = local.folder_roles

  folder_id = var.folder_id
  role      = each.value.role
  member    = local.service_accounts[each.value.account]

  # Queue creation immediately uses this newly granted role.
  sleep_after = each.key == "queue-admin" ? 60 : null
}

resource "yandex_ydb_database_iam_member" "runtime" {
  for_each = local.containers

  database_id = yandex_ydb_database_serverless.jobs.id
  role        = "ydb.editor"
  member      = local.service_accounts[each.key]
}

resource "yandex_storage_bucket_iam_binding" "runtime" {
  for_each = {
    web    = "storage.viewer"
    worker = "storage.editor"
  }

  bucket  = yandex_storage_bucket.notes.bucket
  role    = each.value
  members = [local.service_accounts[each.key]]
}

resource "yandex_container_registry_iam_binding" "pull" {
  registry_id = yandex_container_registry.app.id
  role        = "container-registry.images.puller"
  members     = [for name in keys(local.containers) : local.service_accounts[name]]
  sleep_after = 60
}

resource "yandex_lockbox_secret" "runtime" {
  for_each = local.containers

  name                = "${var.prefix}-${each.key}-keys"
  folder_id           = var.folder_id
  deletion_protection = false
}

resource "yandex_lockbox_secret_iam_member" "runtime" {
  for_each = local.containers

  secret_id   = yandex_lockbox_secret.runtime[each.key].id
  role        = "lockbox.payloadViewer"
  member      = local.service_accounts[each.key]
  sleep_after = 60
}

resource "yandex_iam_service_account_static_access_key" "runtime" {
  for_each = local.containers

  service_account_id = yandex_iam_service_account.app[each.key].id
  description        = "${var.prefix}-${each.key}-storage-and-queue"

  output_to_lockbox {
    secret_id            = yandex_lockbox_secret.runtime[each.key].id
    entry_for_access_key = "access-key-id"
    entry_for_secret_key = "secret-access-key"
  }
}

resource "yandex_serverless_container_iam_member" "invoke" {
  for_each = {
    web    = "gateway"
    worker = "trigger"
  }

  container_id = yandex_serverless_container.app[each.key].id
  role         = "serverless-containers.containerInvoker"
  member       = local.service_accounts[each.value]
  sleep_after  = 60
}
