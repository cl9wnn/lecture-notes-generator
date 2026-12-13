# Генератор конспектов лекций

Веб-приложение, развернутое в облаке **Yandex Cloud**. Формирует PDF-конспект по публичной ссылке на MP4 с Яндекс Диска. Сайт принимает задачи и показывает статусы, а воркер обрабатывает их в фоне. Схема компонентов и этапы конвейера описаны в [ARCHITECTURE.md](ARCHITECTURE.md).

## Развёртывание в Yandex Cloud

Выполняйте команды из корня репозитория в Ubuntu с Bash, Python 3, Yandex Cloud CLI, Terraform 1.4 или новее и Docker. Аккаунту развёртывания нужны права на создание ресурсов и управление IAM-привязками в выбранном каталоге.

### Подготовить окружение и реестр

Подставьте идентификаторы своего облака и каталога, а также свой префикс `vvotNN`. Используйте новый тег для каждой сборки, чтобы Terraform создал ревизии контейнеров с новым образом.

```bash
export TF_VAR_cloud_id='<идентификатор облака>'
export TF_VAR_folder_id='<идентификатор каталога>'
export TF_VAR_prefix='vvot07'
export TF_VAR_image_tag="$(git rev-parse --short HEAD)-$(date -u +%Y%m%d%H%M%S)"
export YC_TOKEN="$(yc iam create-token)"

terraform -chdir=terraform init
terraform -chdir=terraform apply -target=terraform_data.registry_images
```

Первый `apply` создаёт реестр и репозиторий для образа. Terraform также запоминает, какой репозиторий нужно очистить при удалении инфраструктуры.

### Собрать и опубликовать образ

```bash
image="$(terraform -chdir=terraform output -raw image_url)"
docker build --platform linux/amd64 --tag "$image" .

(
  set -e
  docker_config="$(mktemp -d)"
  trap 'rm -f -- "$docker_config/config.json"; rmdir -- "$docker_config"' EXIT
  printf '%s\n' "$YC_TOKEN" | docker --config "$docker_config" login cr.yandex --username iam --password-stdin
  docker --config "$docker_config" push --platform linux/amd64 "$image"
)
```

Один образ содержит FastAPI, шаблоны сайта в html, FFmpeg с Opus и шрифт DejaVu Sans. Переменная `APP_MODULE` выбирает `app.web:app` для сайта и `app.worker:app` для воркера. Порт задаёт Serverless Containers.

### Развернуть приложение

```bash
terraform -chdir=terraform plan
terraform -chdir=terraform apply
terraform -chdir=terraform output -raw app_url
```

Полный `apply` создаёт таблицу и индексы YDB, очередь, контейнеры, API Gateway и оба триггера. Шлюз даёт публичный адрес по HTTPS. Триггер очереди передаёт воркеру по одному сообщению за вызов, а таймер раз в минуту назначает готовые к запуску этапы, завершает просроченные задачи и удаляет временные файлы.

Ключи сайта и воркера Terraform записывает напрямую в Lockbox. Ключ, которым Terraform управляет очередью, хранится в локальном состоянии. Файлы состояния и сохранённые планы следует держать вне публичного репозитория. При истечении IAM-токена обновите `YC_TOKEN` перед следующей командой Terraform.


## Сервисы Yandex Cloud

- **API Gateway**, **Serverless Containers** и **Container Registry** принимают HTTPS-запросы, запускают сайт и воркер и хранят их общий образ.
- **Message Queue**, **Managed Service for YDB** и **Object Storage** отвечают за доставку этапов, состояние задач и хранение файлов.
- **IAM**, **Resource Manager** и **Lockbox** определяют каталог, права и передачу статических ключей.
- **SpeechKit** распознаёт речь, а **AI Studio** с YandexGPT составляет конспект. Исходное видео скачивается через API Яндекс Диска.
