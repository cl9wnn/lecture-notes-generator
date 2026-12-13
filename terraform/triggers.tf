locals {
  invoke_worker = {
    invoke_container = {
      container_id       = yandex_serverless_container.app["worker"].id
      service_account_id = yandex_iam_service_account.app["trigger"].id
      path               = "/"
    }
  }
}

resource "yandex_serverless_triggers" "queue" {
  name      = "${var.prefix}-queue-trigger"
  folder_id = var.folder_id

  source = {
    ymq = {
      queue_arn          = yandex_message_queue.jobs.arn
      service_account_id = yandex_iam_service_account.app["trigger"].id
      visibility_timeout = "360s"
      batch_settings = {
        max_count = 1
        cutoff    = "1s"
      }
    }
  }

  action = [local.invoke_worker]

  depends_on = [
    yandex_serverless_container_iam_member.invoke["worker"],
    yandex_resourcemanager_folder_iam_member.application["trigger-queue"],
  ]
}

resource "yandex_serverless_triggers" "timer" {
  name      = "${var.prefix}-timer-trigger"
  folder_id = var.folder_id

  source = {
    timer = {
      cron_expression = "* * * * ? *"
    }
  }

  action = [local.invoke_worker]

  depends_on = [yandex_serverless_container_iam_member.invoke["worker"]]
}
