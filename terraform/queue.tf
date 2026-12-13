resource "yandex_iam_service_account_static_access_key" "queue_admin" {
  service_account_id = yandex_iam_service_account.app["queue-admin"].id
  description        = "${var.prefix}-terraform-queue-management"
}

resource "yandex_message_queue" "jobs" {
  name                       = "${var.prefix}-queue"
  region_id                  = "ru-central1"
  visibility_timeout_seconds = 360
  message_retention_seconds  = 86400
  access_key                 = sensitive(yandex_iam_service_account_static_access_key.queue_admin.access_key)
  secret_key                 = yandex_iam_service_account_static_access_key.queue_admin.secret_key

  depends_on = [yandex_resourcemanager_folder_iam_member.application["queue-admin"]]
}
