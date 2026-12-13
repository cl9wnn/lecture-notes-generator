resource "yandex_container_registry" "app" {
  name      = "${var.prefix}-registry"
  folder_id = var.folder_id
}

resource "yandex_container_repository" "app" {
  name = "${yandex_container_registry.app.id}/${var.prefix}-app"
}

# The image is published by Docker between applies. Remove it before the
# provider deletes the repository and registry during terraform destroy.
resource "terraform_data" "registry_images" {
  input = yandex_container_repository.app.name

  provisioner "local-exec" {
    when        = destroy
    interpreter = ["bash", "-c"]
    environment = {
      REGISTRY_REPOSITORY = self.input
    }
    command = <<-SCRIPT
      set -euo pipefail
      export YC_IAM_TOKEN="$${YC_TOKEN:?Set YC_TOKEN before running terraform destroy}"
      images=$(yc container image list --repository-name "$REGISTRY_REPOSITORY" --format json)
      printf '%s\n' "$images" | python3 -c 'import json, sys; print("\n".join(image["id"] for image in (json.load(sys.stdin) or [])))' |
        while IFS= read -r image_id; do
          if [ -n "$image_id" ]; then
            yc container image delete "$image_id"
          fi
        done
    SCRIPT
  }
}

locals {
  image_url = "cr.yandex/${yandex_container_repository.app.name}:${var.image_tag}"
}

output "image_url" {
  value       = local.image_url
  description = "Docker image reference to build and push before deploying the containers."
}
