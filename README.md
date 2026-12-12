# lecture-notes-generator
web app for Yandex Cloud

## Запуск веб-приложения

Нужен Python 3.11 или новее.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
uvicorn app.web:app --host 0.0.0.0 --port "${PORT:-8080}"
```

Для запуска укажите настройки существующих ресурсов Yandex Cloud в окружении.

| Переменная | Значение |
| --- | --- |
| `YDB_ENDPOINT` | gRPC endpoint базы YDB с префиксом `grpcs://` |
| `YDB_DATABASE` | Полный путь базы YDB |
| `YDB_JOBS_TABLE` | Имя таблицы задач, например `vvot07-jobs` |
| `YMQ_QUEUE_URL` | URL стандартной очереди задач |
| `OBJECT_STORAGE_BUCKET` | Имя приватного бакета |
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | Статический ключ сервисного аккаунта Yandex Cloud для работы с очередью и подписания ссылок на PDF |
| `YDB_TOKEN` | IAM-токен для запуска вне Yandex Serverless Containers. В облаке веб-приложение получает токен из метаданных контейнера. |

Таблица задач использует `job_id` типа `Utf8` как первичный ключ. Поля `title`, `source_url`, `status`, `stage`, `error_message` и `pdf_key` имеют тип `Utf8`. Поля `created_at`, `next_run_at` и `deadline_at` имеют тип `Timestamp`. Для `stage_version` используется `Uint64`, для `attempts` — `Uint32`. Поля `error_message` и `pdf_key` допускают `NULL`.
