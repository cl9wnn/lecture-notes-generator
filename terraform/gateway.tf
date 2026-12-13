locals {
  web_integration = {
    type               = "serverless_containers"
    container_id       = yandex_serverless_container.app["web"].id
    service_account_id = yandex_iam_service_account.app["gateway"].id
  }
}

resource "yandex_api_gateway" "web" {
  name              = "${var.prefix}-gateway"
  folder_id         = var.folder_id
  execution_timeout = "30"

  spec = yamlencode({
    openapi = "3.0.0"
    info = {
      title   = "Lecture Notes Generator"
      version = "1.0.0"
    }
    paths = {
      "/" = {
        get = {
          operationId                 = "showForm"
          responses                   = { "200" = { description = "Job creation form" } }
          x-yc-apigateway-integration = local.web_integration
        }
      }
      "/jobs" = {
        get = {
          operationId                 = "listJobs"
          responses                   = { "200" = { description = "Job list" } }
          x-yc-apigateway-integration = local.web_integration
        }
        post = {
          operationId = "createJob"
          requestBody = {
            content = {
              "application/x-www-form-urlencoded" = {
                schema = {
                  type = "object"
                  properties = {
                    title      = { type = "string" }
                    source_url = { type = "string" }
                  }
                }
              }
            }
          }
          responses = {
            "303" = { description = "Redirect to the job list" }
            "400" = { description = "A required field is empty" }
          }
          x-yc-apigateway-integration = local.web_integration
        }
      }
      "/jobs/{job_id}/pdf" = {
        get = {
          operationId = "downloadPdf"
          parameters = [{
            name     = "job_id"
            in       = "path"
            required = true
            schema   = { type = "string" }
          }]
          responses = {
            "303" = { description = "Redirect to the signed PDF URL" }
            "404" = { description = "PDF is unavailable" }
          }
          x-yc-apigateway-integration = local.web_integration
        }
      }
    }
  })

  log_options {
    disabled = true
  }

  depends_on = [yandex_serverless_container_iam_member.invoke["web"]]
}

output "app_url" {
  value       = "https://${yandex_api_gateway.web.domain}"
  description = "Public HTTPS URL of the lecture notes generator."
}
