terraform {
  required_version = ">= 1.4.0"

  required_providers {
    yandex = {
      source  = "yandex-cloud/yandex"
      version = "~> 0.222"
    }
  }
}

provider "yandex" {
  cloud_id  = var.cloud_id
  folder_id = var.folder_id
}

variable "cloud_id" {
  type        = string
  description = "Yandex Cloud ID."
}

variable "folder_id" {
  type        = string
  description = "Yandex Cloud folder ID."
}

variable "prefix" {
  type        = string
  description = "Shared prefix for resource names."

  validation {
    condition     = can(regex("^[a-z]([a-z0-9-]{0,42}[a-z0-9])?$", var.prefix))
    error_message = "The prefix must have 1–44 characters, start with a lowercase letter, and contain only lowercase letters, digits, or hyphens. It must not end with a hyphen."
  }
}

variable "image_tag" {
  type        = string
  description = "Tag of the application image published to Container Registry."

  validation {
    condition     = can(regex("^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$", var.image_tag))
    error_message = "Provide a valid Docker image tag of up to 128 characters."
  }
}
